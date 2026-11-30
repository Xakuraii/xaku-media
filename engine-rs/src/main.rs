use std::collections::HashMap;
use std::env;
use std::net::{IpAddr, Ipv4Addr};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::StreamExt;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, COOKIE, RANGE, RETRY_AFTER, USER_AGENT};
use reqwest::redirect::Policy;
use reqwest::{Client, StatusCode};
use serde::{Deserialize, Serialize};
use tokio::fs::{self, OpenOptions};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader, BufWriter};
use tokio::sync::{mpsc, Notify, Semaphore};
use url::Url;

const VERSION: &str = "0.1.0";
const DEFAULT_CHUNK_SIZE: usize = 512 * 1024;
const PROGRESS_INTERVAL: Duration = Duration::from_millis(250);
const DESCRIPTIVE_UA: &str = "XakuMedia/1.5 (+https://github.com/Xakuraii/xaku-media)";

#[derive(Debug, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
enum Command {
    Ping {
        id: Option<String>,
    },
    Configure {
        max_concurrent: Option<usize>,
        max_per_host: Option<usize>,
    },
    Download {
        task_id: String,
        url: String,
        destination_path: String,
        temp_path: Option<String>,
        headers: Option<HashMap<String, String>>,
        cookies: Option<HashMap<String, String>>,
        timeout_seconds: Option<f64>,
        chunk_size: Option<usize>,
        preserve_partial_on_error: Option<bool>,
        allow_private: Option<bool>,
        alternate_ua: Option<String>,
    },
    Cancel {
        task_id: String,
    },
    Pause {
        task_id: String,
    },
    Shutdown,
}

#[derive(Debug, Serialize)]
#[serde(tag = "event", rename_all = "snake_case")]
enum Event {
    Ready {
        version: &'static str,
    },
    Pong {
        id: Option<String>,
        version: &'static str,
    },
    Progress {
        task_id: String,
        status: &'static str,
        bytes_downloaded: u64,
        total_bytes: Option<u64>,
        progress_percent: f64,
        speed_bytes_sec: f64,
        avg_speed_bytes_sec: f64,
        eta_seconds: Option<f64>,
        detail_message: String,
        current_operation: String,
        host: String,
    },
    Completed {
        task_id: String,
        destination_path: String,
        bytes_downloaded: u64,
        total_bytes: Option<u64>,
    },
    Paused {
        task_id: String,
        bytes_downloaded: u64,
    },
    Cancelled {
        task_id: String,
    },
    Failed {
        task_id: String,
        error: String,
        code: String,
        status_code: Option<u16>,
        retry_after_seconds: Option<f64>,
        transient: bool,
    },
}

struct TaskControl {
    cancelled: AtomicBool,
    paused: AtomicBool,
    notify: Notify,
}

impl TaskControl {
    fn new() -> Self {
        Self {
            cancelled: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            notify: Notify::new(),
        }
    }

    fn cancel(&self) {
        self.cancelled.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    fn pause(&self) {
        self.paused.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::SeqCst)
    }

    fn is_paused(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }
}

struct WorkerState {
    client: Client,
    permissive_client: Client,
    global_sem: Mutex<Arc<Semaphore>>,
    max_per_host: Mutex<usize>,
    host_sems: Mutex<HashMap<String, Arc<Semaphore>>>,
    controls: Mutex<HashMap<String, Arc<TaskControl>>>,
    writer_tx: mpsc::UnboundedSender<String>,
}

impl WorkerState {
    fn emit(&self, ev: &Event) {
        if let Ok(line) = serde_json::to_string(ev) {
            let _ = self.writer_tx.send(line);
        }
    }

    fn global_semaphore(&self) -> Arc<Semaphore> {
        self.global_sem.lock().unwrap().clone()
    }

    fn host_semaphore(&self, host: &str) -> Arc<Semaphore> {
        let limit = *self.max_per_host.lock().unwrap();
        let mut map = self.host_sems.lock().unwrap();
        map.entry(host.to_string())
            .or_insert_with(|| Arc::new(Semaphore::new(limit)))
            .clone()
    }

    fn reconfigure(&self, max_concurrent: Option<usize>, max_per_host: Option<usize>) {
        if let Some(mc) = max_concurrent {
            let clamped = mc.clamp(1, 32);
            *self.global_sem.lock().unwrap() = Arc::new(Semaphore::new(clamped));
        }
        if let Some(mph) = max_per_host {
            let clamped = mph.clamp(1, 32);
            *self.max_per_host.lock().unwrap() = clamped;
            self.host_sems.lock().unwrap().clear();
        }
    }
}

fn is_ip_private_or_local(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => is_v4_private_or_local(v4),
        IpAddr::V6(v6) => {
            if let Some(mapped) = v6.to_ipv4_mapped() {
                return is_v4_private_or_local(mapped);
            }
            v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || (v6.segments()[0] & 0xfe00) == 0xfc00
                || (v6.segments()[0] & 0xffc0) == 0xfe80
        }
    }
}

fn is_v4_private_or_local(v4: Ipv4Addr) -> bool {
    let oct = v4.octets();
    v4.is_private()
        || v4.is_loopback()
        || v4.is_link_local()
        || v4.is_broadcast()
        || v4.is_multicast()
        || v4.is_unspecified()
        || (oct[0] == 100 && (oct[1] & 0xc0) == 64)
}

fn is_blocked_url(url_str: &str, allow_private: bool) -> Result<(Url, String), String> {
    let parsed = Url::parse(url_str.trim()).map_err(|e| format!("Malformed URL: {e}"))?;
    let scheme = parsed.scheme().to_ascii_lowercase();
    if scheme != "http" && scheme != "https" {
        return Err(format!("Unsupported URL scheme '{scheme}'."));
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "URL is missing hostname.".to_string())?
        .to_ascii_lowercase();

    if !allow_private {
        const BLOCKED_HOSTS: [&str; 8] = [
            "localhost",
            "localhost.localdomain",
            "ip6-localhost",
            "ip6-loopback",
            "instance-data",
            "metadata",
            "metadata.google.internal",
            "metadata.internal",
        ];
        const BLOCKED_SUFFIXES: [&str; 6] = [
            ".localhost",
            ".local",
            ".internal",
            ".localdomain",
            ".lan",
            ".home.arpa",
        ];
        if BLOCKED_HOSTS.contains(&host.as_str())
            || BLOCKED_SUFFIXES.iter().any(|s| host.ends_with(s))
        {
            return Err(format!("Blocked local hostname '{host}'."));
        }
        let host_clean = host.trim_start_matches('[').trim_end_matches(']');
        if let Ok(ip) = host_clean.parse::<IpAddr>() {
            if is_ip_private_or_local(ip) {
                return Err(format!("Access to private/local IP '{ip}' is blocked."));
            }
        }
    }
    Ok((parsed, host))
}

fn build_http_client(allow_private: bool) -> Client {
    let policy = Policy::custom(move |attempt| {
        if attempt.previous().len() >= 8 {
            return attempt.error("Too many redirects");
        }
        let target = attempt.url().as_str();
        if let Err(msg) = is_blocked_url(target, allow_private) {
            return attempt.error(msg);
        }
        attempt.follow()
    });
    Client::builder()
        .pool_max_idle_per_host(32)
        .pool_idle_timeout(Duration::from_secs(15))
        .tcp_keepalive(Duration::from_secs(30))
        .connect_timeout(Duration::from_secs(10))
        .redirect(policy)
        .build()
        .expect("Failed to construct reqwest Client")
}

fn parse_retry_after(raw: Option<&str>) -> Option<f64> {
    let s = raw?.trim();
    if s.is_empty() {
        return None;
    }
    if let Ok(secs) = s.parse::<f64>() {
        return Some(secs.clamp(0.05, 300.0));
    }
    None
}

fn parse_content_range(raw: Option<&str>) -> (Option<u64>, Option<u64>) {
    let Some(s) = raw.map(str::trim) else {
        return (None, None);
    };
    let lower = s.to_ascii_lowercase();
    let Some(rest) = lower.strip_prefix("bytes ") else {
        return (None, None);
    };
    let Some((range_part, total_part)) = rest.split_once('/') else {
        return (None, None);
    };
    let total = total_part.trim().parse::<u64>().ok();
    let start = if range_part.trim() == "*" {
        None
    } else if let Some((s, _end)) = range_part.split_once('-') {
        s.trim().parse::<u64>().ok()
    } else {
        None
    };
    (start, total)
}

async fn atomic_replace(src: &Path, dst: &Path) -> std::io::Result<()> {
    match fs::rename(src, dst).await {
        Ok(()) => Ok(()),
        Err(_) => {
            fs::copy(src, dst).await?;
            let _ = fs::remove_file(src).await;
            Ok(())
        }
    }
}

struct TransferFailure {
    error: String,
    code: &'static str,
    status_code: Option<u16>,
    retry_after_seconds: Option<f64>,
    transient: bool,
    unlink_part: bool,
}

async fn execute_download(
    state: Arc<WorkerState>,
    ctrl: Arc<TaskControl>,
    cmd: Command,
) {
    let Command::Download {
        task_id,
        url,
        destination_path,
        temp_path,
        headers,
        cookies,
        timeout_seconds,
        chunk_size,
        preserve_partial_on_error,
        allow_private,
        alternate_ua,
    } = cmd
    else {
        return;
    };

    let allow_priv = allow_private.unwrap_or(false);
    let preserve_partial = preserve_partial_on_error.unwrap_or(false);
    let effective_chunk = chunk_size.unwrap_or(DEFAULT_CHUNK_SIZE).clamp(16 * 1024, 4 * 1024 * 1024);
    let timeout_dur = Duration::from_secs_f64(timeout_seconds.unwrap_or(30.0).max(1.0));

    let (_parsed_url, host) = match is_blocked_url(&url, allow_priv) {
        Ok(res) => res,
        Err(msg) => {
            state.emit(&Event::Failed {
                task_id,
                error: msg,
                code: "SSRF_BLOCKED".into(),
                status_code: None,
                retry_after_seconds: None,
                transient: false,
            });
            return;
        }
    };

    let dest = PathBuf::from(&destination_path);
    let temp = temp_path
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(format!("{destination_path}.part")));

    if let Some(parent) = dest.parent() {
        if let Err(e) = fs::create_dir_all(parent).await {
            state.emit(&Event::Failed {
                task_id,
                error: format!("Failed to create destination folder: {e}"),
                code: "INSUFFICIENT_DISK_SPACE".into(),
                status_code: None,
                retry_after_seconds: None,
                transient: false,
            });
            return;
        }
    }

    if let Ok(meta) = fs::metadata(&dest).await {
        if meta.len() > 0 {
            state.emit(&Event::Completed {
                task_id,
                destination_path: dest.to_string_lossy().to_string(),
                bytes_downloaded: meta.len(),
                total_bytes: Some(meta.len()),
            });
            return;
        }
    }

    let g_sem = state.global_semaphore();
    let h_sem = state.host_semaphore(&host);
    let _g_permit = match g_sem.acquire_owned().await {
        Ok(p) => p,
        Err(_) => return,
    };
    let _h_permit = match h_sem.acquire_owned().await {
        Ok(p) => p,
        Err(_) => return,
    };

    if ctrl.is_cancelled() {
        state.emit(&Event::Cancelled { task_id });
        return;
    }
    if ctrl.is_paused() {
        let existing = fs::metadata(&temp).await.map(|m| m.len()).unwrap_or(0);
        state.emit(&Event::Paused {
            task_id,
            bytes_downloaded: existing,
        });
        return;
    }

    let res = run_transfer(
        &state,
        &ctrl,
        &task_id,
        &url,
        &host,
        &dest,
        &temp,
        headers.unwrap_or_default(),
        cookies.unwrap_or_default(),
        timeout_dur,
        effective_chunk,
        allow_priv,
        alternate_ua,
    )
    .await;

    match res {
        Ok((bytes_downloaded, total_bytes)) => {
            state.emit(&Event::Completed {
                task_id,
                destination_path: dest.to_string_lossy().to_string(),
                bytes_downloaded,
                total_bytes,
            });
        }
        Err(fail) => {
            if ctrl.is_cancelled() {
                let _ = fs::remove_file(&temp).await;
                state.emit(&Event::Cancelled { task_id });
                return;
            }
            if ctrl.is_paused() {
                let bytes = fs::metadata(&temp).await.map(|m| m.len()).unwrap_or(0);
                state.emit(&Event::Paused {
                    task_id,
                    bytes_downloaded: bytes,
                });
                return;
            }
            if fail.unlink_part || (!preserve_partial && !fail.transient) || !preserve_partial {
                let _ = fs::remove_file(&temp).await;
            }
            state.emit(&Event::Failed {
                task_id,
                error: fail.error,
                code: fail.code.into(),
                status_code: fail.status_code,
                retry_after_seconds: fail.retry_after_seconds,
                transient: fail.transient,
            });
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn run_transfer(
    state: &WorkerState,
    ctrl: &TaskControl,
    task_id: &str,
    url: &str,
    host: &str,
    dest: &Path,
    temp: &Path,
    extra_headers: HashMap<String, String>,
    cookies: HashMap<String, String>,
    timeout: Duration,
    chunk_size: usize,
    allow_private: bool,
    alternate_ua: Option<String>,
) -> Result<(u64, Option<u64>), TransferFailure> {
    let existing_bytes = fs::metadata(temp).await.map(|m| m.len()).unwrap_or(0);
    let client = if allow_private {
        &state.permissive_client
    } else {
        &state.client
    };

    state.emit(&Event::Progress {
        task_id: task_id.to_string(),
        status: "connecting",
        bytes_downloaded: existing_bytes,
        total_bytes: None,
        progress_percent: 0.0,
        speed_bytes_sec: 0.0,
        avg_speed_bytes_sec: 0.0,
        eta_seconds: None,
        detail_message: format!("Connecting to {host}..."),
        current_operation: format!("Connecting to {host}..."),
        host: host.to_string(),
    });

    let mut header_map = HeaderMap::new();
    for (k, v) in &extra_headers {
        if let (Ok(name), Ok(val)) = (
            HeaderName::from_bytes(k.as_bytes()),
            HeaderValue::from_str(v),
        ) {
            header_map.insert(name, val);
        }
    }
    if !header_map.contains_key(USER_AGENT) {
        header_map.insert(USER_AGENT, HeaderValue::from_static(DESCRIPTIVE_UA));
    }
    if !cookies.is_empty() && !header_map.contains_key(COOKIE) {
        let cookie_str = cookies
            .iter()
            .map(|(k, v)| format!("{k}={v}"))
            .collect::<Vec<_>>()
            .join("; ");
        if let Ok(val) = HeaderValue::from_str(&cookie_str) {
            header_map.insert(COOKIE, val);
        }
    }
    if existing_bytes > 0 {
        if let Ok(val) = HeaderValue::from_str(&format!("bytes={existing_bytes}-")) {
            header_map.insert(RANGE, val);
        }
    }

    state.emit(&Event::Progress {
        task_id: task_id.to_string(),
        status: "waiting_for_response",
        bytes_downloaded: existing_bytes,
        total_bytes: None,
        progress_percent: 0.0,
        speed_bytes_sec: 0.0,
        avg_speed_bytes_sec: 0.0,
        eta_seconds: None,
        detail_message: "Waiting for server response...".into(),
        current_operation: "Waiting for server response...".into(),
        host: host.to_string(),
    });

    let mut response = tokio::select! {
        res = client.get(url).headers(header_map.clone()).timeout(timeout).send() => {
            res.map_err(|e| TransferFailure {
                error: if e.is_timeout() {
                    format!("Connection timed out: {e}")
                } else {
                    format!("Connection interrupted: {e}")
                },
                code: if e.is_timeout() { "NETWORK_TIMEOUT" } else { "DOWNLOAD_ERROR" },
                status_code: None,
                retry_after_seconds: None,
                transient: true,
                unlink_part: false,
            })?
        }
        _ = ctrl.notify.notified() => {
            return Err(TransferFailure {
                error: "Interrupted".into(),
                code: "DOWNLOAD_CANCELLED",
                status_code: None,
                retry_after_seconds: None,
                transient: true,
                unlink_part: ctrl.is_cancelled(),
            });
        }
    };

    if response.status() == StatusCode::FORBIDDEN {
        let alt = alternate_ua
            .as_deref()
            .filter(|ua| !ua.is_empty())
            .unwrap_or(DESCRIPTIVE_UA);
        let cur_ua = header_map
            .get(USER_AGENT)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        if cur_ua != alt {
            if let Ok(val) = HeaderValue::from_str(alt) {
                header_map.insert(USER_AGENT, val);
                response = client
                    .get(url)
                    .headers(header_map)
                    .timeout(timeout)
                    .send()
                    .await
                    .map_err(|e| TransferFailure {
                        error: format!("Connection interrupted: {e}"),
                        code: if e.is_timeout() { "NETWORK_TIMEOUT" } else { "DOWNLOAD_ERROR" },
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: false,
                    })?;
            }
        }
    }

    let status = response.status();
    let code_u16 = status.as_u16();
    if status == StatusCode::UNAUTHORIZED || status == StatusCode::FORBIDDEN {
        return Err(TransferFailure {
            error: format!("Access denied ({code_u16})"),
            code: "PRIVATE_MEDIA",
            status_code: Some(code_u16),
            retry_after_seconds: None,
            transient: false,
            unlink_part: true,
        });
    }
    if status == StatusCode::NOT_FOUND || status == StatusCode::GONE {
        return Err(TransferFailure {
            error: format!("Media not found ({code_u16})"),
            code: "MEDIA_UNAVAILABLE",
            status_code: Some(code_u16),
            retry_after_seconds: None,
            transient: false,
            unlink_part: true,
        });
    }
    if status == StatusCode::TOO_MANY_REQUESTS {
        let ra = parse_retry_after(
            response.headers().get(RETRY_AFTER).and_then(|v| v.to_str().ok()),
        );
        return Err(TransferFailure {
            error: "Rate limited by server (429)".into(),
            code: "RATE_LIMITED",
            status_code: Some(429),
            retry_after_seconds: ra,
            transient: true,
            unlink_part: false,
        });
    }
    if status == StatusCode::RANGE_NOT_SATISFIABLE {
        let (_s, total_416) = parse_content_range(
            response
                .headers()
                .get(reqwest::header::CONTENT_RANGE)
                .and_then(|v| v.to_str().ok()),
        );
        if existing_bytes > 0 && (total_416.is_none() || total_416 == Some(existing_bytes)) {
            atomic_replace(temp, dest).await.map_err(|e| TransferFailure {
                error: format!("Filesystem move failed: {e}"),
                code: "INSUFFICIENT_DISK_SPACE",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: false,
            })?;
            return Ok((existing_bytes, Some(existing_bytes)));
        }
        return Err(TransferFailure {
            error: "HTTP error 416: Range Not Satisfiable".into(),
            code: "DOWNLOAD_ERROR",
            status_code: Some(416),
            retry_after_seconds: None,
            transient: true,
            unlink_part: true,
        });
    }
    if status.is_server_error() {
        let ra = parse_retry_after(
            response.headers().get(RETRY_AFTER).and_then(|v| v.to_str().ok()),
        );
        return Err(TransferFailure {
            error: format!("Server temporarily unavailable ({code_u16})"),
            code: "DOWNLOAD_ERROR",
            status_code: Some(code_u16),
            retry_after_seconds: ra,
            transient: true,
            unlink_part: false,
        });
    }
    if status.is_client_error() {
        return Err(TransferFailure {
            error: format!("HTTP error {code_u16}"),
            code: "DOWNLOAD_ERROR",
            status_code: Some(code_u16),
            retry_after_seconds: None,
            transient: false,
            unlink_part: true,
        });
    }

    let content_range_hdr = response
        .headers()
        .get(reqwest::header::CONTENT_RANGE)
        .and_then(|v| v.to_str().ok())
        .map(str::to_string);
    let content_length_hdr = response.content_length();
    let (range_start, range_total) = parse_content_range(content_range_hdr.as_deref());

    let (append_mode, mut bytes_downloaded) = if status == StatusCode::PARTIAL_CONTENT && existing_bytes > 0 {
        match range_start {
            Some(s) if s == existing_bytes => (true, existing_bytes),
            Some(0) => (false, 0),
            Some(s) => {
                return Err(TransferFailure {
                    error: format!("Unexpected Content-Range offset ({s} != {existing_bytes})"),
                    code: "DOWNLOAD_ERROR",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: true,
                });
            }
            None => {
                return Err(TransferFailure {
                    error: "HTTP 206 missing Content-Range header".into(),
                    code: "DOWNLOAD_ERROR",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: true,
                });
            }
        }
    } else if status == StatusCode::PARTIAL_CONTENT {
        (true, existing_bytes)
    } else {
        (false, 0)
    };

    let total_bytes = range_total.or_else(|| content_length_hdr.map(|len| bytes_downloaded + len));

    let file = if append_mode {
        OpenOptions::new().create(true).append(true).open(temp).await
    } else {
        OpenOptions::new().create(true).write(true).truncate(true).open(temp).await
    }
    .map_err(|e| TransferFailure {
        error: format!("Filesystem open failed: {e}"),
        code: "INSUFFICIENT_DISK_SPACE",
        status_code: None,
        retry_after_seconds: None,
        transient: false,
        unlink_part: false,
    })?;

    let mut writer = BufWriter::with_capacity(chunk_size, file);
    let mut stream = response.bytes_stream();
    let mut last_emit = Instant::now();
    let mut last_emit_bytes = bytes_downloaded;
    let mut avg_speed = 0.0_f64;

    loop {
        tokio::select! {
            _ = ctrl.notify.notified() => {
                let _ = writer.flush().await;
                return Err(TransferFailure {
                    error: if ctrl.is_paused() { "Paused".into() } else { "Cancelled".into() },
                    code: if ctrl.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: ctrl.is_cancelled(),
                });
            }
            maybe_chunk = tokio::time::timeout(timeout, stream.next()) => {
                let opt = maybe_chunk.map_err(|_| TransferFailure {
                    error: "Connection timed out reading stream".into(),
                    code: "NETWORK_TIMEOUT",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: false,
                })?;
                match opt {
                    Some(Ok(chunk)) => {
                        if chunk.is_empty() {
                            continue;
                        }
                        if let Err(e) = writer.write_all(&chunk).await {
                            return Err(TransferFailure {
                                error: format!("Filesystem write failed: {e}"),
                                code: "INSUFFICIENT_DISK_SPACE",
                                status_code: None,
                                retry_after_seconds: None,
                                transient: false,
                                unlink_part: true,
                            });
                        }
                        bytes_downloaded += chunk.len() as u64;
                        let now = Instant::now();
                        let dt = now.duration_since(last_emit);
                        if dt >= PROGRESS_INTERVAL {
                            let secs = dt.as_secs_f64();
                            let delta = bytes_downloaded - last_emit_bytes;
                            let speed = if secs > 0.0 { delta as f64 / secs } else { 0.0 };
                            avg_speed = if avg_speed <= 0.0 { speed } else { 0.35 * speed + 0.65 * avg_speed };
                            let pct = total_bytes
                                .filter(|&t| t > 0)
                                .map(|t| ((bytes_downloaded as f64 / t as f64) * 100.0).min(100.0))
                                .unwrap_or(0.0);
                            let eta = total_bytes
                                .filter(|&t| bytes_downloaded < t && speed > 0.0)
                                .map(|t| (t - bytes_downloaded) as f64 / speed);
                            state.emit(&Event::Progress {
                                task_id: task_id.to_string(),
                                status: "downloading",
                                bytes_downloaded,
                                total_bytes,
                                progress_percent: (pct * 10.0).round() / 10.0,
                                speed_bytes_sec: (speed * 10.0).round() / 10.0,
                                avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
                                eta_seconds: eta.map(|e| (e * 10.0).round() / 10.0),
                                detail_message: format!("Downloading ({host})..."),
                                current_operation: format!("Downloading ({host})..."),
                                host: host.to_string(),
                            });
                            last_emit = now;
                            last_emit_bytes = bytes_downloaded;
                        }
                    }
                    Some(Err(e)) => {
                        let _ = writer.flush().await;
                        return Err(TransferFailure {
                            error: format!("Connection interrupted: {e}"),
                            code: if e.is_timeout() { "NETWORK_TIMEOUT" } else { "DOWNLOAD_ERROR" },
                            status_code: None,
                            retry_after_seconds: None,
                            transient: true,
                            unlink_part: false,
                        });
                    }
                    None => break,
                }
            }
        }
    }

    writer.flush().await.map_err(|e| TransferFailure {
        error: format!("Filesystem flush failed: {e}"),
        code: "INSUFFICIENT_DISK_SPACE",
        status_code: None,
        retry_after_seconds: None,
        transient: false,
        unlink_part: true,
    })?;
    drop(writer);

    if let Some(expected) = total_bytes {
        if bytes_downloaded != expected {
            return Err(TransferFailure {
                error: format!("Incomplete transfer: received {bytes_downloaded} of {expected} bytes."),
                code: "DOWNLOAD_ERROR",
                status_code: None,
                retry_after_seconds: None,
                transient: true,
                unlink_part: false,
            });
        }
    }

    state.emit(&Event::Progress {
        task_id: task_id.to_string(),
        status: "verifying",
        bytes_downloaded,
        total_bytes: total_bytes.or(Some(bytes_downloaded)),
        progress_percent: 100.0,
        speed_bytes_sec: 0.0,
        avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
        eta_seconds: Some(0.0),
        detail_message: "Verifying downloaded file...".into(),
        current_operation: "Verifying downloaded file...".into(),
        host: host.to_string(),
    });

    state.emit(&Event::Progress {
        task_id: task_id.to_string(),
        status: "finalizing",
        bytes_downloaded,
        total_bytes: total_bytes.or(Some(bytes_downloaded)),
        progress_percent: 100.0,
        speed_bytes_sec: 0.0,
        avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
        eta_seconds: Some(0.0),
        detail_message: "Finalizing file...".into(),
        current_operation: "Finalizing file...".into(),
        host: host.to_string(),
    });

    atomic_replace(temp, dest).await.map_err(|e| TransferFailure {
        error: format!("Final rename failed: {e}"),
        code: "INSUFFICIENT_DISK_SPACE",
        status_code: None,
        retry_after_seconds: None,
        transient: false,
        unlink_part: false,
    })?;

    Ok((bytes_downloaded, total_bytes))
}

#[tokio::main]
async fn main() {
    let (writer_tx, mut writer_rx) = mpsc::unbounded_channel::<String>();
    let writer_handle = tokio::spawn(async move {
        let mut stdout = BufWriter::new(tokio::io::stdout());
        while let Some(line) = writer_rx.recv().await {
            if stdout.write_all(line.as_bytes()).await.is_err() {
                break;
            }
            if stdout.write_all(b"\n").await.is_err() {
                break;
            }
            let _ = stdout.flush().await;
        }
    });

    let initial_global = env::var("XAKUMEDIA_MAX_CONCURRENT")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(16)
        .clamp(1, 32);
    let initial_per_host = env::var("XAKUMEDIA_MAX_PER_HOST")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(8)
        .clamp(1, 32);

    let state = Arc::new(WorkerState {
        client: build_http_client(false),
        permissive_client: build_http_client(true),
        global_sem: Mutex::new(Arc::new(Semaphore::new(initial_global))),
        max_per_host: Mutex::new(initial_per_host),
        host_sems: Mutex::new(HashMap::new()),
        controls: Mutex::new(HashMap::new()),
        writer_tx,
    });

    state.emit(&Event::Ready { version: VERSION });

    let mut lines = BufReader::new(tokio::io::stdin()).lines();
    let mut handles = Vec::new();
    while let Ok(Some(line)) = lines.next_line().await {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let cmd: Command = match serde_json::from_str(trimmed) {
            Ok(c) => c,
            Err(e) => {
                state.emit(&Event::Failed {
                    task_id: String::new(),
                    error: format!("Invalid command JSON: {e}"),
                    code: "INTERNAL_ERROR".into(),
                    status_code: None,
                    retry_after_seconds: None,
                    transient: false,
                });
                continue;
            }
        };

        match cmd {
            Command::Ping { id } => {
                state.emit(&Event::Pong {
                    id,
                    version: VERSION,
                });
            }
            Command::Configure {
                max_concurrent,
                max_per_host,
            } => {
                state.reconfigure(max_concurrent, max_per_host);
            }
            Command::Cancel { task_id } => {
                if let Some(ctrl) = state.controls.lock().unwrap().get(&task_id).cloned() {
                    ctrl.cancel();
                }
            }
            Command::Pause { task_id } => {
                if let Some(ctrl) = state.controls.lock().unwrap().get(&task_id).cloned() {
                    ctrl.pause();
                }
            }
            Command::Shutdown => {
                let ctrls: Vec<Arc<TaskControl>> =
                    state.controls.lock().unwrap().values().cloned().collect();
                for c in ctrls {
                    c.pause();
                }
                break;
            }
            cmd @ Command::Download { .. } => {
                let task_id = match &cmd {
                    Command::Download { task_id, .. } => task_id.clone(),
                    _ => String::new(),
                };
                let ctrl = Arc::new(TaskControl::new());
                state
                    .controls
                    .lock()
                    .unwrap()
                    .insert(task_id.clone(), ctrl.clone());
                let st = state.clone();
                let handle = tokio::spawn(async move {
                    execute_download(st.clone(), ctrl, cmd).await;
                    st.controls.lock().unwrap().remove(&task_id);
                });
                handles.push(handle);
                handles.retain(|h| !h.is_finished());
            }
        }
    }

    for h in handles {
        let _ = tokio::time::timeout(Duration::from_secs(2), h).await;
    }
    drop(state);
    let _ = tokio::time::timeout(Duration::from_secs(1), writer_handle).await;
}
