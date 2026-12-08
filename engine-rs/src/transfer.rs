use std::collections::{HashMap, VecDeque};
use std::ffi::OsStr;
use std::io::SeekFrom;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use futures_util::StreamExt;
use reqwest::header::{
    HeaderMap, HeaderName, HeaderValue, ACCEPT_RANGES, COOKIE, RANGE, RETRY_AFTER, USER_AGENT,
};
use reqwest::{Client, StatusCode};
use serde::{Deserialize, Serialize};
use tokio::fs::{self, OpenOptions};
use tokio::io::{AsyncSeekExt, AsyncWriteExt, BufWriter};
use tokio::runtime::Runtime;
use tokio::sync::{Notify, Semaphore};

use crate::security::{build_http_client, is_blocked_url};

pub const ENGINE_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const DEFAULT_CHUNK_SIZE: usize = 1024 * 1024;
pub const PROGRESS_INTERVAL: Duration = Duration::from_millis(150);
const SEGMENTED_MIN_BYTES: u64 = 8 * 1024 * 1024;
const SEGMENTED_PARTS: u64 = 4;
pub const DESCRIPTIVE_UA: &str = "XakuMedia/1.5 (+https://github.com/Xakuraii/xaku-media)";

#[derive(Debug, Clone, Deserialize)]
pub struct TransferRequest {
    pub task_id: String,
    pub url: String,
    pub destination_path: String,
    #[serde(default)]
    pub temp_path: Option<String>,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    #[serde(default)]
    pub cookies: HashMap<String, String>,
    #[serde(default = "default_timeout_seconds")]
    pub timeout_seconds: f64,
    #[serde(default = "default_chunk_size")]
    pub chunk_size: usize,
    #[serde(default)]
    pub preserve_partial_on_error: bool,
    #[serde(default)]
    pub allow_private: bool,
    #[serde(default)]
    pub alternate_ua: Option<String>,
    #[serde(default)]
    pub max_retries: u32,
    #[serde(default = "default_retry_backoff")]
    pub retry_backoff_secs: f64,
    #[serde(default = "default_stall_threshold")]
    pub stall_threshold_secs: f64,
    #[serde(default)]
    pub max_speed_kbps: u64,
    #[serde(default = "default_min_free_bytes")]
    pub min_free_bytes: u64,
}

fn default_timeout_seconds() -> f64 {
    30.0
}
fn default_chunk_size() -> usize {
    DEFAULT_CHUNK_SIZE
}
fn default_retry_backoff() -> f64 {
    1.0
}
fn default_stall_threshold() -> f64 {
    20.0
}
fn default_min_free_bytes() -> u64 {
    16 * 1024 * 1024
}

#[derive(Debug, Clone, Serialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum TransferEvent {
    Progress {
        task_id: String,
        status: String,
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

pub struct TaskControl {
    cancelled: AtomicBool,
    paused: AtomicBool,
    notify: Notify,
}

impl TaskControl {
    pub fn new() -> Self {
        Self {
            cancelled: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            notify: Notify::new(),
        }
    }

    pub fn cancel(&self) {
        self.cancelled.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    pub fn pause(&self) {
        self.paused.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::SeqCst)
    }

    pub fn is_paused(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }

    pub fn is_interrupted(&self) -> bool {
        self.is_cancelled() || self.is_paused()
    }
}

#[derive(Debug, Clone)]
pub struct HostAdapterState {
    pub current_limit: usize,
    pub in_flight: usize,
    pub consecutive_successes: u32,
    pub cooldown_until: Option<Instant>,
    pub notify: Arc<Notify>,
}

impl HostAdapterState {
    fn new(configured_limit: usize) -> Self {
        Self {
            current_limit: configured_limit.max(1),
            in_flight: 0,
            consecutive_successes: 0,
            cooldown_until: None,
            notify: Arc::new(Notify::new()),
        }
    }
}

/// Coordinates adaptive per-host concurrency with AIMD rate-limit backoff.
pub struct HostLimiter {
    configured_limit: Mutex<usize>,
    hosts: Mutex<HashMap<String, HostAdapterState>>,
}

impl HostLimiter {
    pub fn new(initial_limit: usize) -> Self {
        Self {
            configured_limit: Mutex::new(initial_limit.clamp(1, 32)),
            hosts: Mutex::new(HashMap::new()),
        }
    }

    pub fn set_configured_limit(&self, new_limit: usize) {
        let clamped = new_limit.clamp(1, 32);
        *self.configured_limit.lock().unwrap() = clamped;
        let mut map = self.hosts.lock().unwrap();
        for entry in map.values_mut() {
            entry.current_limit = clamped;
            entry.notify.notify_waiters();
        }
    }

    pub fn current_limit_for(&self, host: &str) -> usize {
        let map = self.hosts.lock().unwrap();
        map.get(host)
            .map(|h| h.current_limit)
            .unwrap_or_else(|| *self.configured_limit.lock().unwrap())
    }

    pub fn report_rate_limit(&self, host: &str, retry_after_secs: Option<f64>) {
        let configured = *self.configured_limit.lock().unwrap();
        let mut map = self.hosts.lock().unwrap();
        let entry = map
            .entry(host.to_string())
            .or_insert_with(|| HostAdapterState::new(configured));
        entry.current_limit = (entry.current_limit / 2).max(1);
        entry.consecutive_successes = 0;
        let wait = retry_after_secs.unwrap_or(1.5).clamp(0.1, 30.0);
        let target = Instant::now() + Duration::from_secs_f64(wait);
        entry.cooldown_until = Some(match entry.cooldown_until {
            Some(existing) if existing > target => existing,
            _ => target,
        });
    }

    pub fn report_success(&self, host: &str) {
        let configured = *self.configured_limit.lock().unwrap();
        let mut map = self.hosts.lock().unwrap();
        let entry = map
            .entry(host.to_string())
            .or_insert_with(|| HostAdapterState::new(configured));
        entry.consecutive_successes = entry.consecutive_successes.saturating_add(1);
        let threshold = (entry.current_limit as u32).max(2);
        if entry.current_limit < configured && entry.consecutive_successes >= threshold {
            entry.current_limit += 1;
            entry.consecutive_successes = 0;
            entry.notify.notify_waiters();
        }
    }

    async fn acquire(self: &Arc<Self>, host: &str, ctrl: &TaskControl) -> Result<HostPermit, ()> {
        loop {
            if ctrl.is_interrupted() {
                return Err(());
            }
            let (notify, sleep_until) = {
                let configured = *self.configured_limit.lock().unwrap();
                let mut map = self.hosts.lock().unwrap();
                let entry = map
                    .entry(host.to_string())
                    .or_insert_with(|| HostAdapterState::new(configured));
                if let Some(until) = entry.cooldown_until {
                    let now = Instant::now();
                    if now < until {
                        (entry.notify.clone(), Some(until - now))
                    } else {
                        entry.cooldown_until = None;
                        if entry.in_flight < entry.current_limit {
                            entry.in_flight += 1;
                            return Ok(HostPermit {
                                limiter: Arc::clone(self),
                                host: host.to_string(),
                            });
                        }
                        (entry.notify.clone(), None)
                    }
                } else if entry.in_flight < entry.current_limit {
                    entry.in_flight += 1;
                    return Ok(HostPermit {
                        limiter: Arc::clone(self),
                        host: host.to_string(),
                    });
                } else {
                    (entry.notify.clone(), None)
                }
            };

            if let Some(wait_dur) = sleep_until {
                tokio::select! {
                    _ = tokio::time::sleep(wait_dur) => {}
                    _ = ctrl.notify.notified() => return Err(()),
                }
            } else {
                tokio::select! {
                    _ = notify.notified() => {}
                    _ = tokio::time::sleep(Duration::from_millis(150)) => {}
                    _ = ctrl.notify.notified() => return Err(()),
                }
            }
        }
    }

    fn release(&self, host: &str) {
        let mut map = self.hosts.lock().unwrap();
        if let Some(entry) = map.get_mut(host) {
            entry.in_flight = entry.in_flight.saturating_sub(1);
            entry.notify.notify_waiters();
        }
    }
}

struct HostPermit {
    limiter: Arc<HostLimiter>,
    host: String,
}

impl Drop for HostPermit {
    fn drop(&mut self) {
        self.limiter.release(&self.host);
    }
}

struct SpeedLimiter {
    bytes_per_sec: AtomicU64,
    next_slot_ns: Mutex<Instant>,
}

impl SpeedLimiter {
    fn new(kbps: u64) -> Self {
        Self {
            bytes_per_sec: AtomicU64::new(kbps.saturating_mul(1024)),
            next_slot_ns: Mutex::new(Instant::now()),
        }
    }

    fn set_kbps(&self, kbps: u64) {
        self.bytes_per_sec
            .store(kbps.saturating_mul(1024), Ordering::Relaxed);
    }

    async fn throttle(&self, bytes: usize, ctrl: &TaskControl) -> bool {
        let rate = self.bytes_per_sec.load(Ordering::Relaxed);
        if rate == 0 || bytes == 0 {
            return true;
        }
        let chunk_dur = Duration::from_secs_f64(bytes as f64 / rate as f64);
        let sleep_dur = {
            let mut slot = self.next_slot_ns.lock().unwrap();
            let now = Instant::now();
            let scheduled = if *slot > now {
                *slot + chunk_dur
            } else {
                now + chunk_dur
            };
            *slot = scheduled;
            scheduled.saturating_duration_since(now)
        };
        if sleep_dur > Duration::from_millis(2) {
            tokio::select! {
                _ = tokio::time::sleep(sleep_dur) => {}
                _ = ctrl.notify.notified() => return false,
            }
        }
        true
    }
}

#[derive(Default)]
pub struct EventQueue {
    inner: Mutex<EventBuffer>,
    cv: Condvar,
}

#[derive(Default)]
struct EventBuffer {
    events: VecDeque<TransferEvent>,
    progress_index: HashMap<String, usize>,
    base_offset: usize,
    closed: bool,
}

impl EventQueue {
    pub fn push(&self, ev: TransferEvent) {
        let mut buf = self.inner.lock().unwrap();
        match &ev {
            TransferEvent::Progress {
                task_id, status, ..
            } => {
                if status == "downloading" {
                    if let Some(&abs_idx) = buf.progress_index.get(task_id) {
                        if abs_idx >= buf.base_offset {
                            let rel = abs_idx - buf.base_offset;
                            if rel < buf.events.len()
                                && matches!(
                                    &buf.events[rel],
                                    TransferEvent::Progress { status: s, .. } if s == "downloading"
                                )
                            {
                                buf.events[rel] = ev;
                                self.cv.notify_all();
                                return;
                            }
                        }
                    }
                    let abs_idx = buf.base_offset + buf.events.len();
                    buf.progress_index.insert(task_id.clone(), abs_idx);
                    buf.events.push_back(ev);
                } else {
                    buf.progress_index.remove(task_id);
                    buf.events.push_back(ev);
                }
            }
            TransferEvent::Completed { task_id, .. }
            | TransferEvent::Paused { task_id, .. }
            | TransferEvent::Cancelled { task_id }
            | TransferEvent::Failed { task_id, .. } => {
                buf.progress_index.remove(task_id);
                buf.events.push_back(ev);
            }
        }
        self.cv.notify_all();
    }

    pub fn close(&self) {
        let mut buf = self.inner.lock().unwrap();
        buf.closed = true;
        self.cv.notify_all();
    }

    pub fn poll(&self, timeout: Duration, max_events: usize) -> Vec<TransferEvent> {
        let limit = max_events.max(1);
        let mut buf = self.inner.lock().unwrap();
        if buf.events.is_empty() && !buf.closed && !timeout.is_zero() {
            let res = self.cv.wait_timeout(buf, timeout).unwrap();
            buf = res.0;
        }
        let take_n = buf.events.len().min(limit);
        let mut out = Vec::with_capacity(take_n);
        for _ in 0..take_n {
            if let Some(ev) = buf.events.pop_front() {
                buf.base_offset += 1;
                out.push(ev);
            }
        }
        if buf.events.is_empty() {
            buf.progress_index.clear();
            buf.base_offset = 0;
        }
        out
    }
}

pub type EventSink = Arc<dyn Fn(TransferEvent) + Send + Sync>;

pub struct TransferEngine {
    runtime: Runtime,
    client: Client,
    permissive_client: Client,
    global_sem: Mutex<Arc<Semaphore>>,
    host_limiter: Arc<HostLimiter>,
    speed_limiter: Arc<SpeedLimiter>,
    controls: Mutex<HashMap<String, Arc<TaskControl>>>,
    sink: EventSink,
}

impl TransferEngine {
    pub fn new(max_concurrent: usize, max_per_host: usize, sink: EventSink) -> Self {
        let workers = std::thread::available_parallelism()
            .map(|n| n.get().clamp(4, 16))
            .unwrap_or(6);
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(workers)
            .enable_all()
            .build()
            .expect("Failed to start Tokio runtime");
        Self {
            runtime,
            client: build_http_client(false),
            permissive_client: build_http_client(true),
            global_sem: Mutex::new(Arc::new(Semaphore::new(max_concurrent.clamp(1, 32)))),
            host_limiter: Arc::new(HostLimiter::new(max_per_host)),
            speed_limiter: Arc::new(SpeedLimiter::new(0)),
            controls: Mutex::new(HashMap::new()),
            sink,
        }
    }

    pub fn reconfigure(
        &self,
        max_concurrent: Option<usize>,
        max_per_host: Option<usize>,
        max_speed_kbps: Option<u64>,
    ) {
        if let Some(mc) = max_concurrent {
            *self.global_sem.lock().unwrap() = Arc::new(Semaphore::new(mc.clamp(1, 32)));
        }
        if let Some(mph) = max_per_host {
            self.host_limiter.set_configured_limit(mph);
        }
        if let Some(kbps) = max_speed_kbps {
            self.speed_limiter.set_kbps(kbps);
        }
    }

    pub fn submit(self: &Arc<Self>, req: TransferRequest) {
        let ctrl = Arc::new(TaskControl::new());
        {
            let mut map = self.controls.lock().unwrap();
            map.insert(req.task_id.clone(), ctrl.clone());
        }
        let engine = Arc::clone(self);
        self.runtime.spawn(async move {
            engine.execute_task(req, ctrl).await;
        });
    }

    pub fn submit_batch(self: &Arc<Self>, requests: Vec<TransferRequest>) -> usize {
        let count = requests.len();
        for req in requests {
            self.submit(req);
        }
        count
    }

    pub fn cancel(&self, task_id: &str) -> bool {
        if let Some(ctrl) = self.controls.lock().unwrap().get(task_id).cloned() {
            ctrl.cancel();
            true
        } else {
            false
        }
    }

    pub fn pause(&self, task_id: &str) -> bool {
        if let Some(ctrl) = self.controls.lock().unwrap().get(task_id).cloned() {
            ctrl.pause();
            true
        } else {
            false
        }
    }

    pub fn active_count(&self) -> usize {
        self.controls.lock().unwrap().len()
    }

    pub fn shutdown(&self) {
        let ctrls: Vec<Arc<TaskControl>> = self.controls.lock().unwrap().values().cloned().collect();
        for ctrl in ctrls {
            ctrl.cancel();
        }
    }

    fn emit(&self, ev: TransferEvent) {
        (self.sink)(ev);
    }

    async fn execute_task(self: Arc<Self>, req: TransferRequest, ctrl: Arc<TaskControl>) {
        let task_id = req.task_id.clone();
        let result = self.execute_task_inner(&req, &ctrl).await;
        self.controls.lock().unwrap().remove(&task_id);
        match result {
            Ok((bytes_downloaded, total_bytes)) => {
                self.emit(TransferEvent::Completed {
                    task_id,
                    destination_path: req.destination_path,
                    bytes_downloaded,
                    total_bytes,
                });
            }
            Err(fail) => {
                let temp = resolve_temp_path(&req);
                if ctrl.is_cancelled() {
                    let _ = fs::remove_file(&temp).await;
                    self.emit(TransferEvent::Cancelled { task_id });
                    return;
                }
                if ctrl.is_paused() {
                    let bytes = fs::metadata(&temp).await.map(|m| m.len()).unwrap_or(0);
                    self.emit(TransferEvent::Paused {
                        task_id,
                        bytes_downloaded: bytes,
                    });
                    return;
                }
                if fail.unlink_part || !req.preserve_partial_on_error {
                    let _ = fs::remove_file(&temp).await;
                }
                self.emit(TransferEvent::Failed {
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

    async fn execute_task_inner(
        &self,
        req: &TransferRequest,
        ctrl: &Arc<TaskControl>,
    ) -> Result<(u64, Option<u64>), TransferFailure> {
        let (_parsed, host) =
            is_blocked_url(&req.url, req.allow_private).map_err(|msg| TransferFailure {
                error: msg,
                code: "INVALID_URL",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: false,
            })?;

        let dest = PathBuf::from(&req.destination_path);
        let temp = resolve_temp_path(req);

        if let Some(parent) = dest.parent() {
            fs::create_dir_all(parent).await.map_err(|e| TransferFailure {
                error: format!("Cannot prepare directory: {e}"),
                code: "INSUFFICIENT_DISK_SPACE",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: false,
            })?;
        }
        if let Some(tparent) = temp.parent() {
            fs::create_dir_all(tparent)
                .await
                .map_err(|e| TransferFailure {
                    error: format!("Cannot prepare temp directory: {e}"),
                    code: "INSUFFICIENT_DISK_SPACE",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: false,
                    unlink_part: false,
                })?;
        }

        if let Some(free) = free_disk_space_bytes(&dest) {
            if req.min_free_bytes > 0 && free < req.min_free_bytes {
                return Err(TransferFailure {
                    error: format!(
                        "Insufficient disk space: {free} bytes available, {} required.",
                        req.min_free_bytes
                    ),
                    code: "INSUFFICIENT_DISK_SPACE",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: false,
                    unlink_part: false,
                });
            }
        }

        if req.max_speed_kbps > 0 {
            self.speed_limiter.set_kbps(req.max_speed_kbps);
        }

        let effective_chunk = req
            .chunk_size
            .clamp(16 * 1024, 4 * 1024 * 1024);
        let timeout_dur = Duration::from_secs_f64(req.timeout_seconds.max(1.0));

        let mut attempt: u32 = 0;
        loop {
            if ctrl.is_interrupted() {
                return Err(TransferFailure {
                    error: if ctrl.is_paused() {
                        "Paused".into()
                    } else {
                        "Cancelled".into()
                    },
                    code: if ctrl.is_paused() {
                        "DOWNLOAD_PAUSED"
                    } else {
                        "DOWNLOAD_CANCELLED"
                    },
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: ctrl.is_cancelled(),
                });
            }

            let global_sem = self.global_sem.lock().unwrap().clone();
            let global_permit = tokio::select! {
                res = global_sem.acquire_owned() => {
                    res.map_err(|_| TransferFailure {
                        error: "Worker shutting down".into(),
                        code: "DOWNLOAD_CANCELLED",
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: false,
                    })?
                }
                _ = ctrl.notify.notified() => {
                    return Err(TransferFailure {
                        error: "Interrupted while queued".into(),
                        code: if ctrl.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: ctrl.is_cancelled(),
                    });
                }
            };

            let host_permit = match self.host_limiter.acquire(&host, ctrl).await {
                Ok(p) => p,
                Err(()) => {
                    return Err(TransferFailure {
                        error: "Interrupted while queued".into(),
                        code: if ctrl.is_paused() {
                            "DOWNLOAD_PAUSED"
                        } else {
                            "DOWNLOAD_CANCELLED"
                        },
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: ctrl.is_cancelled(),
                    });
                }
            };

            let transfer_res = self
                .run_single_attempt(
                    req,
                    ctrl,
                    &host,
                    &dest,
                    &temp,
                    timeout_dur,
                    effective_chunk,
                )
                .await;

            drop(host_permit);
            drop(global_permit);

            match transfer_res {
                Ok(done) => {
                    self.host_limiter.report_success(&host);
                    return Ok(done);
                }
                Err(fail) => {
                    if fail.status_code == Some(429) || fail.status_code == Some(503) {
                        self.host_limiter
                            .report_rate_limit(&host, fail.retry_after_seconds);
                    }
                    if ctrl.is_interrupted() || !fail.transient || attempt >= req.max_retries {
                        return Err(fail);
                    }
                    if fail.unlink_part {
                        let _ = fs::remove_file(&temp).await;
                    }
                    attempt += 1;
                    let base = req.retry_backoff_secs.max(0.2) * (1_u64 << (attempt - 1).min(5)) as f64;
                    let delay = fail.retry_after_seconds.unwrap_or(base).clamp(0.1, 60.0);
                    let jitter = jitter_factor(&req.task_id, attempt);
                    let sleep_secs = (delay * jitter).clamp(0.1, 60.0);

                    let existing_bytes = fs::metadata(&temp).await.map(|m| m.len()).unwrap_or(0);
                    self.emit(TransferEvent::Progress {
                        task_id: req.task_id.clone(),
                        status: "retry_scheduled".into(),
                        bytes_downloaded: existing_bytes,
                        total_bytes: None,
                        progress_percent: 0.0,
                        speed_bytes_sec: 0.0,
                        avg_speed_bytes_sec: 0.0,
                        eta_seconds: Some((sleep_secs * 10.0).round() / 10.0),
                        detail_message: format!(
                            "Retry {attempt}/{} in {sleep_secs:.1}s ({})",
                            req.max_retries, fail.error
                        ),
                        current_operation: format!("Retry {attempt}/{} scheduled...", req.max_retries),
                        host: host.clone(),
                    });

                    tokio::select! {
                        _ = tokio::time::sleep(Duration::from_secs_f64(sleep_secs)) => {}
                        _ = ctrl.notify.notified() => {
                            return Err(TransferFailure {
                                error: if ctrl.is_paused() { "Paused".into() } else { "Cancelled".into() },
                                code: if ctrl.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: ctrl.is_cancelled(),
                            });
                        }
                    }
                }
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn run_single_attempt(
        &self,
        req: &TransferRequest,
        ctrl: &Arc<TaskControl>,
        host: &str,
        dest: &Path,
        temp: &Path,
        timeout: Duration,
        chunk_size: usize,
    ) -> Result<(u64, Option<u64>), TransferFailure> {
        let existing_bytes = fs::metadata(temp).await.map(|m| m.len()).unwrap_or(0);
        let client = if req.allow_private {
            &self.permissive_client
        } else {
            &self.client
        };

        self.emit(TransferEvent::Progress {
            task_id: req.task_id.clone(),
            status: "connecting".into(),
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
        for (k, v) in &req.headers {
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
        if !req.cookies.is_empty() && !header_map.contains_key(COOKIE) {
            let cookie_str = req
                .cookies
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

        self.emit(TransferEvent::Progress {
            task_id: req.task_id.clone(),
            status: "waiting_for_response".into(),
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
            res = tokio::time::timeout(timeout, client.get(&req.url).headers(header_map.clone()).send()) => {
                match res {
                    Ok(Ok(r)) => r,
                    Ok(Err(e)) => {
                        return Err(TransferFailure {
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
                        });
                    }
                    Err(_) => {
                        return Err(TransferFailure {
                            error: "Connection timed out waiting for server response".into(),
                            code: "NETWORK_TIMEOUT",
                            status_code: None,
                            retry_after_seconds: None,
                            transient: true,
                            unlink_part: false,
                        });
                    }
                }
            }
            _ = ctrl.notify.notified() => {
                return Err(TransferFailure {
                    error: "Interrupted".into(),
                    code: if ctrl.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: ctrl.is_cancelled(),
                });
            }
        };

        if response.status() == StatusCode::FORBIDDEN {
            let alt = req
                .alternate_ua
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
                    response = match tokio::time::timeout(
                        timeout,
                        client.get(&req.url).headers(header_map.clone()).send(),
                    )
                    .await
                    {
                        Ok(Ok(r)) => r,
                        Ok(Err(e)) => {
                            return Err(TransferFailure {
                                error: format!("Connection interrupted: {e}"),
                                code: if e.is_timeout() {
                                    "NETWORK_TIMEOUT"
                                } else {
                                    "DOWNLOAD_ERROR"
                                },
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: false,
                            });
                        }
                        Err(_) => {
                            return Err(TransferFailure {
                                error: "Connection timed out waiting for server response".into(),
                                code: "NETWORK_TIMEOUT",
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: false,
                            });
                        }
                    };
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
                response
                    .headers()
                    .get(RETRY_AFTER)
                    .and_then(|v| v.to_str().ok()),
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
                atomic_replace(temp, dest)
                    .await
                    .map_err(|e| TransferFailure {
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
                response
                    .headers()
                    .get(RETRY_AFTER)
                    .and_then(|v| v.to_str().ok()),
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
        let accepts_ranges = response
            .headers()
            .get(ACCEPT_RANGES)
            .and_then(|v| v.to_str().ok())
            .map(|v| v.to_ascii_lowercase().contains("bytes"))
            .unwrap_or(false);
        let content_length_hdr = response.content_length();
        let (range_start, range_total) = parse_content_range(content_range_hdr.as_deref());

        let (append_mode, mut bytes_downloaded) =
            if status == StatusCode::PARTIAL_CONTENT && existing_bytes > 0 {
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
        if let (Some(total), Some(free)) = (total_bytes, free_disk_space_bytes(dest)) {
            let remaining = total.saturating_sub(bytes_downloaded);
            if remaining > 0 && free < remaining.saturating_add(1024 * 1024) {
                return Err(TransferFailure {
                    error: format!(
                        "Insufficient disk space: {free} bytes available for {remaining} remaining bytes."
                    ),
                    code: "INSUFFICIENT_DISK_SPACE",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: false,
                    unlink_part: false,
                });
            }
        }

        let stall_dur = if req.stall_threshold_secs > 0.0 {
            Duration::from_secs_f64(req.stall_threshold_secs.max(1.0)).min(timeout)
        } else {
            timeout
        };
        let unlimited_speed = req.max_speed_kbps == 0
            && self.speed_limiter.bytes_per_sec.load(Ordering::Relaxed) == 0;
        let use_segmented = !append_mode
            && existing_bytes == 0
            && status == StatusCode::OK
            && accepts_ranges
            && unlimited_speed
            && self.host_limiter.current_limit_for(host) >= 2
            && matches!(total_bytes, Some(t) if t >= SEGMENTED_MIN_BYTES);

        if use_segmented {
            if let Some(total) = total_bytes {
                return self
                    .run_segmented_transfer(
                        req,
                        ctrl,
                        client,
                        &header_map,
                        host,
                        dest,
                        temp,
                        response,
                        total,
                        timeout,
                        stall_dur,
                        chunk_size,
                    )
                    .await;
            }
        }

        let file = if append_mode {
            OpenOptions::new().create(true).append(true).open(temp).await
        } else {
            OpenOptions::new()
                .create(true)
                .write(true)
                .truncate(true)
                .open(temp)
                .await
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
        let stalled_notice_dur = (stall_dur / 2).max(Duration::from_secs(3)).min(stall_dur);
        let zombie_window_dur = stall_dur.max(Duration::from_secs(12));
        let mut stalled_emitted = false;
        let mut idle_since = Instant::now();
        let mut window_start = Instant::now();
        let mut window_bytes: u64 = 0;

        loop {
            let wait_slice = stall_dur.min(Duration::from_secs(2));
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
                maybe_chunk = tokio::time::timeout(wait_slice, stream.next()) => {
                    match maybe_chunk {
                        Ok(Some(Ok(chunk))) => {
                            stalled_emitted = false;
                            idle_since = Instant::now();
                            if chunk.is_empty() {
                                continue;
                            }
                            if !self.speed_limiter.throttle(chunk.len(), ctrl).await {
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
                            window_bytes += chunk.len() as u64;
                            let now = Instant::now();
                            if unlimited_speed && now.duration_since(window_start) >= zombie_window_dur {
                                let elapsed_secs = now.duration_since(window_start).as_secs_f64();
                                if elapsed_secs > 0.0 && (window_bytes as f64 / elapsed_secs) < 2048.0 {
                                    let _ = writer.flush().await;
                                    return Err(TransferFailure {
                                        error: format!("Transfer rate dropped below 2 KB/s on {host}"),
                                        code: "NETWORK_TIMEOUT",
                                        status_code: None,
                                        retry_after_seconds: None,
                                        transient: true,
                                        unlink_part: false,
                                    });
                                }
                                window_start = now;
                                window_bytes = 0;
                            }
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
                                self.emit(TransferEvent::Progress {
                                    task_id: req.task_id.clone(),
                                    status: "downloading".into(),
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
                        Ok(Some(Err(e))) => {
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
                        Ok(None) => break,
                        Err(_) => {
                            let stalled_for = idle_since.elapsed();
                            if stalled_for >= stall_dur || stalled_for >= timeout {
                                let _ = writer.flush().await;
                                return Err(TransferFailure {
                                    error: format!("No data received from {host} for {}s", stalled_for.as_secs()),
                                    code: "NETWORK_TIMEOUT",
                                    status_code: None,
                                    retry_after_seconds: None,
                                    transient: true,
                                    unlink_part: false,
                                });
                            }
                            if stalled_for >= stalled_notice_dur && !stalled_emitted {
                                stalled_emitted = true;
                                let pct = total_bytes
                                    .filter(|&t| t > 0)
                                    .map(|t| ((bytes_downloaded as f64 / t as f64) * 100.0).min(100.0))
                                    .unwrap_or(0.0);
                                self.emit(TransferEvent::Progress {
                                    task_id: req.task_id.clone(),
                                    status: "stalled".into(),
                                    bytes_downloaded,
                                    total_bytes,
                                    progress_percent: (pct * 10.0).round() / 10.0,
                                    speed_bytes_sec: 0.0,
                                    avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
                                    eta_seconds: None,
                                    detail_message: format!(
                                        "No data from {host} for {}s",
                                        stalled_for.as_secs()
                                    ),
                                    current_operation: format!("Stalled ({host})..."),
                                    host: host.to_string(),
                                });
                            }
                        }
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
                    error: format!(
                        "Incomplete transfer: received {bytes_downloaded} of {expected} bytes."
                    ),
                    code: "DOWNLOAD_ERROR",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: true,
                    unlink_part: false,
                });
            }
        }

        self.emit(TransferEvent::Progress {
            task_id: req.task_id.clone(),
            status: "verifying".into(),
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

        self.emit(TransferEvent::Progress {
            task_id: req.task_id.clone(),
            status: "finalizing".into(),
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

        atomic_replace(temp, dest)
            .await
            .map_err(|e| TransferFailure {
                error: format!("Final rename failed: {e}"),
                code: "INSUFFICIENT_DISK_SPACE",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: false,
            })?;

        Ok((bytes_downloaded, total_bytes))
    }

    #[allow(clippy::too_many_arguments)]
    async fn run_segmented_transfer(
        &self,
        req: &TransferRequest,
        ctrl: &Arc<TaskControl>,
        client: &Client,
        base_headers: &HeaderMap,
        host: &str,
        dest: &Path,
        temp: &Path,
        initial_response: reqwest::Response,
        total: u64,
        timeout: Duration,
        stall_dur: Duration,
        chunk_size: usize,
    ) -> Result<(u64, Option<u64>), TransferFailure> {
        let base_file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(temp)
            .await
            .map_err(|e| TransferFailure {
                error: format!("Filesystem open failed: {e}"),
                code: "INSUFFICIENT_DISK_SPACE",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: false,
            })?;
        base_file.set_len(total).await.map_err(|e| TransferFailure {
            error: format!("Filesystem preallocate failed: {e}"),
            code: "INSUFFICIENT_DISK_SPACE",
            status_code: None,
            retry_after_seconds: None,
            transient: false,
            unlink_part: true,
        })?;

        let parts = SEGMENTED_PARTS.max(2);
        let seg_size = total / parts;
        let mut ranges: Vec<(u64, u64)> = Vec::with_capacity(parts as usize);
        for i in 0..parts {
            let start = i * seg_size;
            let end = if i + 1 == parts {
                total - 1
            } else {
                (i + 1) * seg_size - 1
            };
            ranges.push((start, end));
        }

        let total_written = Arc::new(AtomicU64::new(0));
        let abort_flag = Arc::new(AtomicBool::new(false));
        let abort_notify = Arc::new(Notify::new());

        let mut tail_handles = Vec::with_capacity(ranges.len() - 1);
        for &(start, end) in &ranges[1..] {
            let expected_len = end - start + 1;
            let client_c = client.clone();
            let url_c = req.url.clone();
            let mut hdrs = base_headers.clone();
            hdrs.remove(RANGE);
            if let Ok(val) = HeaderValue::from_str(&format!("bytes={start}-{end}")) {
                hdrs.insert(RANGE, val);
            }
            let temp_c = temp.to_path_buf();
            let ctrl_c = Arc::clone(ctrl);
            let written_c = Arc::clone(&total_written);
            let abort_c = Arc::clone(&abort_flag);
            let notify_c = Arc::clone(&abort_notify);
            let host_c = host.to_string();
            let tail_buf = chunk_size.min(512 * 1024);

            tail_handles.push(tokio::spawn(async move {
                let resp = tokio::select! {
                    res = tokio::time::timeout(timeout, client_c.get(&url_c).headers(hdrs).send()) => {
                        match res {
                            Ok(Ok(r)) => r,
                            Ok(Err(e)) => return Err(TransferFailure {
                                error: format!("Segment connection interrupted: {e}"),
                                code: if e.is_timeout() { "NETWORK_TIMEOUT" } else { "DOWNLOAD_ERROR" },
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: true,
                            }),
                            Err(_) => return Err(TransferFailure {
                                error: format!("Segment timed out connecting to {host_c}"),
                                code: "NETWORK_TIMEOUT",
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: true,
                            }),
                        }
                    }
                    _ = ctrl_c.notify.notified() => return Err(TransferFailure {
                        error: if ctrl_c.is_paused() { "Paused".into() } else { "Cancelled".into() },
                        code: if ctrl_c.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: true,
                    }),
                    _ = notify_c.notified() => return Err(TransferFailure {
                        error: "Sibling segment aborted".into(),
                        code: "DOWNLOAD_ERROR",
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: true,
                    }),
                };

                if resp.status() != StatusCode::PARTIAL_CONTENT {
                    let code_u16 = resp.status().as_u16();
                    return Err(TransferFailure {
                        error: format!("Segment range rejected with HTTP {code_u16}"),
                        code: "DOWNLOAD_ERROR",
                        status_code: Some(code_u16),
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: true,
                    });
                }

                let mut seg_file = OpenOptions::new()
                    .write(true)
                    .open(&temp_c)
                    .await
                    .map_err(|e| TransferFailure {
                        error: format!("Segment file open failed: {e}"),
                        code: "INSUFFICIENT_DISK_SPACE",
                        status_code: None,
                        retry_after_seconds: None,
                        transient: false,
                        unlink_part: true,
                    })?;
                seg_file
                    .seek(SeekFrom::Start(start))
                    .await
                    .map_err(|e| TransferFailure {
                        error: format!("Segment seek failed: {e}"),
                        code: "INSUFFICIENT_DISK_SPACE",
                        status_code: None,
                        retry_after_seconds: None,
                        transient: false,
                        unlink_part: true,
                    })?;
                let mut writer = BufWriter::with_capacity(tail_buf, seg_file);
                let mut stream = resp.bytes_stream();
                let mut seg_written: u64 = 0;
                let mut idle_since = Instant::now();
                let wait_slice = stall_dur.min(Duration::from_secs(2));

                while seg_written < expected_len {
                    if abort_c.load(Ordering::SeqCst) {
                        return Err(TransferFailure {
                            error: "Sibling segment aborted".into(),
                            code: "DOWNLOAD_ERROR",
                            status_code: None,
                            retry_after_seconds: None,
                            transient: true,
                            unlink_part: true,
                        });
                    }
                    tokio::select! {
                        _ = ctrl_c.notify.notified() => {
                            return Err(TransferFailure {
                                error: if ctrl_c.is_paused() { "Paused".into() } else { "Cancelled".into() },
                                code: if ctrl_c.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: true,
                            });
                        }
                        _ = notify_c.notified() => {
                            return Err(TransferFailure {
                                error: "Sibling segment aborted".into(),
                                code: "DOWNLOAD_ERROR",
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: true,
                            });
                        }
                        maybe_chunk = tokio::time::timeout(wait_slice, stream.next()) => {
                            match maybe_chunk {
                                Ok(Some(Ok(chunk))) => {
                                    idle_since = Instant::now();
                                    if chunk.is_empty() {
                                        continue;
                                    }
                                    let remain = (expected_len - seg_written) as usize;
                                    let take = chunk.len().min(remain);
                                    if let Err(e) = writer.write_all(&chunk[..take]).await {
                                        return Err(TransferFailure {
                                            error: format!("Segment write failed: {e}"),
                                            code: "INSUFFICIENT_DISK_SPACE",
                                            status_code: None,
                                            retry_after_seconds: None,
                                            transient: false,
                                            unlink_part: true,
                                        });
                                    }
                                    seg_written += take as u64;
                                    written_c.fetch_add(take as u64, Ordering::Relaxed);
                                }
                                Ok(Some(Err(e))) => {
                                    return Err(TransferFailure {
                                        error: format!("Segment stream error: {e}"),
                                        code: if e.is_timeout() { "NETWORK_TIMEOUT" } else { "DOWNLOAD_ERROR" },
                                        status_code: None,
                                        retry_after_seconds: None,
                                        transient: true,
                                        unlink_part: true,
                                    });
                                }
                                Ok(None) => break,
                                Err(_) => {
                                    if idle_since.elapsed() >= stall_dur {
                                        return Err(TransferFailure {
                                            error: format!("Segment stalled on {host_c}"),
                                            code: "NETWORK_TIMEOUT",
                                            status_code: None,
                                            retry_after_seconds: None,
                                            transient: true,
                                            unlink_part: true,
                                        });
                                    }
                                }
                            }
                        }
                    }
                }

                if seg_written != expected_len {
                    return Err(TransferFailure {
                        error: format!("Incomplete segment: {seg_written} of {expected_len} bytes"),
                        code: "DOWNLOAD_ERROR",
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: true,
                    });
                }
                writer.flush().await.map_err(|e| TransferFailure {
                    error: format!("Segment flush failed: {e}"),
                    code: "INSUFFICIENT_DISK_SPACE",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: false,
                    unlink_part: true,
                })?;
                Ok(seg_written)
            }));
        }

        // Segment 0 consumes [0..seg0_end] from the already-open 200 OK stream.
        let (seg0_start, seg0_end) = ranges[0];
        let seg0_expected = seg0_end - seg0_start + 1;
        let mut seg0_writer = BufWriter::with_capacity(chunk_size.min(512 * 1024), base_file);
        let mut seg0_stream = initial_response.bytes_stream();
        let mut seg0_written: u64 = 0;
        let mut idle_since = Instant::now();
        let mut last_emit = Instant::now();
        let mut last_emit_bytes: u64 = 0;
        let mut avg_speed = 0.0_f64;
        let wait_slice = stall_dur.min(Duration::from_secs(2));
        let mut seg0_err: Option<TransferFailure> = None;

        while seg0_written < seg0_expected {
            if abort_flag.load(Ordering::SeqCst) {
                break;
            }
            tokio::select! {
                _ = ctrl.notify.notified() => {
                    seg0_err = Some(TransferFailure {
                        error: if ctrl.is_paused() { "Paused".into() } else { "Cancelled".into() },
                        code: if ctrl.is_paused() { "DOWNLOAD_PAUSED" } else { "DOWNLOAD_CANCELLED" },
                        status_code: None,
                        retry_after_seconds: None,
                        transient: true,
                        unlink_part: true,
                    });
                    break;
                }
                _ = abort_notify.notified() => {
                    break;
                }
                maybe_chunk = tokio::time::timeout(wait_slice, seg0_stream.next()) => {
                    match maybe_chunk {
                        Ok(Some(Ok(chunk))) => {
                            idle_since = Instant::now();
                            if chunk.is_empty() {
                                continue;
                            }
                            let remain = (seg0_expected - seg0_written) as usize;
                            let take = chunk.len().min(remain);
                            if let Err(e) = seg0_writer.write_all(&chunk[..take]).await {
                                seg0_err = Some(TransferFailure {
                                    error: format!("Filesystem write failed: {e}"),
                                    code: "INSUFFICIENT_DISK_SPACE",
                                    status_code: None,
                                    retry_after_seconds: None,
                                    transient: false,
                                    unlink_part: true,
                                });
                                break;
                            }
                            seg0_written += take as u64;
                            let combined = total_written.fetch_add(take as u64, Ordering::Relaxed) + take as u64;
                            let now = Instant::now();
                            let dt = now.duration_since(last_emit);
                            if dt >= PROGRESS_INTERVAL {
                                let secs = dt.as_secs_f64();
                                let delta = combined.saturating_sub(last_emit_bytes);
                                let speed = if secs > 0.0 { delta as f64 / secs } else { 0.0 };
                                avg_speed = if avg_speed <= 0.0 { speed } else { 0.35 * speed + 0.65 * avg_speed };
                                let pct = ((combined as f64 / total as f64) * 100.0).min(100.0);
                                let eta = if combined < total && speed > 0.0 {
                                    Some((total - combined) as f64 / speed)
                                } else {
                                    None
                                };
                                self.emit(TransferEvent::Progress {
                                    task_id: req.task_id.clone(),
                                    status: "downloading".into(),
                                    bytes_downloaded: combined,
                                    total_bytes: Some(total),
                                    progress_percent: (pct * 10.0).round() / 10.0,
                                    speed_bytes_sec: (speed * 10.0).round() / 10.0,
                                    avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
                                    eta_seconds: eta.map(|e| (e * 10.0).round() / 10.0),
                                    detail_message: format!("Downloading ({host})..."),
                                    current_operation: format!("Downloading ({host})..."),
                                    host: host.to_string(),
                                });
                                last_emit = now;
                                last_emit_bytes = combined;
                            }
                        }
                        Ok(Some(Err(e))) => {
                            seg0_err = Some(TransferFailure {
                                error: format!("Connection interrupted: {e}"),
                                code: if e.is_timeout() { "NETWORK_TIMEOUT" } else { "DOWNLOAD_ERROR" },
                                status_code: None,
                                retry_after_seconds: None,
                                transient: true,
                                unlink_part: true,
                            });
                            break;
                        }
                        Ok(None) => break,
                        Err(_) => {
                            if idle_since.elapsed() >= stall_dur {
                                seg0_err = Some(TransferFailure {
                                    error: format!("No data received from {host} for {}s", stall_dur.as_secs()),
                                    code: "NETWORK_TIMEOUT",
                                    status_code: None,
                                    retry_after_seconds: None,
                                    transient: true,
                                    unlink_part: true,
                                });
                                break;
                            }
                        }
                    }
                }
            }
        }
        drop(seg0_stream);

        if seg0_err.is_none() && seg0_written != seg0_expected {
            seg0_err = Some(TransferFailure {
                error: format!("Incomplete segment 0: {seg0_written} of {seg0_expected} bytes"),
                code: "DOWNLOAD_ERROR",
                status_code: None,
                retry_after_seconds: None,
                transient: true,
                unlink_part: true,
            });
        }
        if let Some(err) = seg0_err {
            abort_flag.store(true, Ordering::SeqCst);
            abort_notify.notify_waiters();
            for handle in tail_handles {
                let _ = handle.await;
            }
            let _ = seg0_writer.flush().await;
            drop(seg0_writer);
            let _ = fs::remove_file(temp).await;
            return Err(err);
        }

        if let Err(e) = seg0_writer.flush().await {
            abort_flag.store(true, Ordering::SeqCst);
            abort_notify.notify_waiters();
            for handle in tail_handles {
                let _ = handle.await;
            }
            drop(seg0_writer);
            let _ = fs::remove_file(temp).await;
            return Err(TransferFailure {
                error: format!("Filesystem flush failed: {e}"),
                code: "INSUFFICIENT_DISK_SPACE",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: true,
            });
        }
        drop(seg0_writer);

        // Emit progress while awaiting remaining tail segments so UI stays live.
        let mut first_tail_err: Option<TransferFailure> = None;
        for handle in tail_handles {
            let mut handle = handle;
            loop {
                tokio::select! {
                    res = &mut handle => {
                        match res {
                            Ok(Ok(_)) => {}
                            Ok(Err(fail)) => {
                                if first_tail_err.is_none() {
                                    first_tail_err = Some(fail);
                                }
                                abort_flag.store(true, Ordering::SeqCst);
                                abort_notify.notify_waiters();
                            }
                            Err(join_err) => {
                                if first_tail_err.is_none() {
                                    first_tail_err = Some(TransferFailure {
                                        error: format!("Segment task failed: {join_err}"),
                                        code: "DOWNLOAD_ERROR",
                                        status_code: None,
                                        retry_after_seconds: None,
                                        transient: true,
                                        unlink_part: true,
                                    });
                                }
                                abort_flag.store(true, Ordering::SeqCst);
                                abort_notify.notify_waiters();
                            }
                        }
                        break;
                    }
                    _ = tokio::time::sleep(PROGRESS_INTERVAL) => {
                        let combined = total_written.load(Ordering::Relaxed);
                        let now = Instant::now();
                        let dt = now.duration_since(last_emit);
                        let secs = dt.as_secs_f64();
                        let delta = combined.saturating_sub(last_emit_bytes);
                        let speed = if secs > 0.0 { delta as f64 / secs } else { 0.0 };
                        avg_speed = if avg_speed <= 0.0 { speed } else { 0.35 * speed + 0.65 * avg_speed };
                        let pct = ((combined as f64 / total as f64) * 100.0).min(100.0);
                        self.emit(TransferEvent::Progress {
                            task_id: req.task_id.clone(),
                            status: "downloading".into(),
                            bytes_downloaded: combined,
                            total_bytes: Some(total),
                            progress_percent: (pct * 10.0).round() / 10.0,
                            speed_bytes_sec: (speed * 10.0).round() / 10.0,
                            avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
                            eta_seconds: None,
                            detail_message: format!("Downloading ({host})..."),
                            current_operation: format!("Downloading ({host})..."),
                            host: host.to_string(),
                        });
                        last_emit = now;
                        last_emit_bytes = combined;
                    }
                }
            }
        }

        if let Some(fail) = first_tail_err {
            let _ = fs::remove_file(temp).await;
            return Err(fail);
        }

        let final_written = total_written.load(Ordering::Relaxed);
        if final_written != total {
            let _ = fs::remove_file(temp).await;
            return Err(TransferFailure {
                error: format!("Incomplete segmented transfer: {final_written} of {total} bytes."),
                code: "DOWNLOAD_ERROR",
                status_code: None,
                retry_after_seconds: None,
                transient: true,
                unlink_part: true,
            });
        }

        self.emit(TransferEvent::Progress {
            task_id: req.task_id.clone(),
            status: "verifying".into(),
            bytes_downloaded: total,
            total_bytes: Some(total),
            progress_percent: 100.0,
            speed_bytes_sec: 0.0,
            avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
            eta_seconds: Some(0.0),
            detail_message: "Verifying downloaded file...".into(),
            current_operation: "Verifying downloaded file...".into(),
            host: host.to_string(),
        });
        self.emit(TransferEvent::Progress {
            task_id: req.task_id.clone(),
            status: "finalizing".into(),
            bytes_downloaded: total,
            total_bytes: Some(total),
            progress_percent: 100.0,
            speed_bytes_sec: 0.0,
            avg_speed_bytes_sec: (avg_speed * 10.0).round() / 10.0,
            eta_seconds: Some(0.0),
            detail_message: "Finalizing file...".into(),
            current_operation: "Finalizing file...".into(),
            host: host.to_string(),
        });
        atomic_replace(temp, dest)
            .await
            .map_err(|e| TransferFailure {
                error: format!("Final rename failed: {e}"),
                code: "INSUFFICIENT_DISK_SPACE",
                status_code: None,
                retry_after_seconds: None,
                transient: false,
                unlink_part: true,
            })?;
        Ok((total, Some(total)))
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

fn resolve_temp_path(req: &TransferRequest) -> PathBuf {
    req.temp_path
        .as_ref()
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(format!("{}.part", req.destination_path)))
}

fn jitter_factor(task_id: &str, attempt: u32) -> f64 {
    let mut h: u64 = 14695981039346656037;
    for b in task_id.as_bytes() {
        h ^= u64::from(*b);
        h = h.wrapping_mul(1099511628211);
    }
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.subsec_nanos() as u64)
        .unwrap_or(0);
    let mix = h ^ nanos ^ u64::from(attempt).wrapping_mul(2654435761);
    0.85 + ((mix % 300) as f64 / 1000.0)
}

pub fn parse_retry_after(raw: Option<&str>) -> Option<f64> {
    let s = raw?.trim();
    if s.is_empty() {
        return None;
    }
    if let Ok(secs) = s.parse::<f64>() {
        return Some(secs.clamp(0.05, 300.0));
    }
    None
}

pub fn parse_content_range(raw: Option<&str>) -> (Option<u64>, Option<u64>) {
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

#[cfg(windows)]
pub fn free_disk_space_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;

    unsafe extern "system" {
        fn GetDiskFreeSpaceExW(
            lp_directory_name: *const u16,
            lp_free_bytes_available_to_caller: *mut u64,
            lp_total_number_of_bytes: *mut u64,
            lp_total_number_of_free_bytes: *mut u64,
        ) -> i32;
    }

    let mut check = if path.is_dir() {
        path.to_path_buf()
    } else {
        path.parent().unwrap_or(path).to_path_buf()
    };
    while !check.exists() {
        if !check.pop() {
            return None;
        }
    }
    let wide: Vec<u16> = OsStr::new(check.as_os_str())
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();
    let mut avail: u64 = 0;
    let mut total: u64 = 0;
    let mut free: u64 = 0;
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut avail, &mut total, &mut free) };
    if ok != 0 {
        Some(avail)
    } else {
        None
    }
}

#[cfg(not(windows))]
pub fn free_disk_space_bytes(_path: &Path) -> Option<u64> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adaptive_host_limiter_reduces_and_recovers() {
        let limiter = HostLimiter::new(4);
        assert_eq!(limiter.current_limit_for("cdn.example.com"), 4);

        limiter.report_rate_limit("cdn.example.com", Some(0.1));
        assert_eq!(limiter.current_limit_for("cdn.example.com"), 2);

        limiter.report_rate_limit("cdn.example.com", Some(0.1));
        assert_eq!(limiter.current_limit_for("cdn.example.com"), 1);

        limiter.report_success("cdn.example.com");
        assert_eq!(limiter.current_limit_for("cdn.example.com"), 1);
        limiter.report_success("cdn.example.com");
        assert_eq!(limiter.current_limit_for("cdn.example.com"), 2);

        limiter.report_success("cdn.example.com");
        limiter.report_success("cdn.example.com");
        assert_eq!(limiter.current_limit_for("cdn.example.com"), 3);
    }

    #[test]
    fn event_queue_coalesces_progress_per_task() {
        let queue = EventQueue::default();
        queue.push(TransferEvent::Progress {
            task_id: "t1".into(),
            status: "downloading".into(),
            bytes_downloaded: 100,
            total_bytes: Some(1000),
            progress_percent: 10.0,
            speed_bytes_sec: 10.0,
            avg_speed_bytes_sec: 10.0,
            eta_seconds: Some(90.0),
            detail_message: "a".into(),
            current_operation: "a".into(),
            host: "example.com".into(),
        });
        queue.push(TransferEvent::Progress {
            task_id: "t1".into(),
            status: "downloading".into(),
            bytes_downloaded: 500,
            total_bytes: Some(1000),
            progress_percent: 50.0,
            speed_bytes_sec: 50.0,
            avg_speed_bytes_sec: 30.0,
            eta_seconds: Some(10.0),
            detail_message: "b".into(),
            current_operation: "b".into(),
            host: "example.com".into(),
        });
        queue.push(TransferEvent::Completed {
            task_id: "t1".into(),
            destination_path: "out.mp4".into(),
            bytes_downloaded: 1000,
            total_bytes: Some(1000),
        });
        let drained = queue.poll(Duration::from_millis(0), 10);
        assert_eq!(drained.len(), 2);
        match &drained[0] {
            TransferEvent::Progress { bytes_downloaded, .. } => assert_eq!(*bytes_downloaded, 500),
            other => panic!("Expected progress, got {other:?}"),
        }
        assert!(matches!(drained[1], TransferEvent::Completed { .. }));
    }

    #[test]
    fn windows_disk_space_returns_positive_bytes() {
        let avail = free_disk_space_bytes(Path::new("."));
        #[cfg(windows)]
        assert!(avail.unwrap_or(0) > 0);
        #[cfg(not(windows))]
        let _ = avail;
    }

    #[test]
    fn segmented_parallel_range_download_completes_exact_bytes() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let payload: Arc<Vec<u8>> = Arc::new(
            (0..(9 * 1024 * 1024))
                .map(|i| ((i * 31 + 7) % 251) as u8)
                .collect(),
        );
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind port");
        let port = listener.local_addr().unwrap().port();
        let req_count = Arc::new(AtomicU64::new(0));
        let req_count_srv = Arc::clone(&req_count);
        let payload_srv = Arc::clone(&payload);
        let stop_srv = Arc::new(AtomicBool::new(false));
        let stop_srv_flag = Arc::clone(&stop_srv);

        let srv_handle = std::thread::spawn(move || {
            listener.set_nonblocking(true).ok();
            let mut handlers = Vec::new();
            while !stop_srv_flag.load(Ordering::Relaxed) {
                match listener.accept() {
                    Ok((mut sock, _)) => {
                        sock.set_nonblocking(false).ok();
                        let p = Arc::clone(&payload_srv);
                        let rc = Arc::clone(&req_count_srv);
                        handlers.push(std::thread::spawn(move || {
                            let mut buf = [0u8; 4096];
                            let n = sock.read(&mut buf).unwrap_or(0);
                            let req_str = String::from_utf8_lossy(&buf[..n]);
                            rc.fetch_add(1, Ordering::SeqCst);
                            let mut range_bounds: Option<(usize, usize)> = None;
                            for line in req_str.lines() {
                                if let Some(rest) = line.strip_prefix("Range: bytes=")
                                    .or_else(|| line.strip_prefix("range: bytes="))
                                {
                                    if let Some((a, b)) = rest.trim().split_once('-') {
                                        if let Ok(s) = a.parse::<usize>() {
                                            let e = b.parse::<usize>().unwrap_or(p.len() - 1);
                                            range_bounds = Some((s, e.min(p.len() - 1)));
                                        }
                                    }
                                }
                            }
                            if let Some((s, e)) = range_bounds {
                                let slice = &p[s..=e];
                                let hdr = format!(
                                    "HTTP/1.1 206 Partial Content\r\nAccept-Ranges: bytes\r\nContent-Range: bytes {s}-{e}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                    p.len(),
                                    slice.len()
                                );
                                let _ = sock.write_all(hdr.as_bytes());
                                let _ = sock.write_all(slice);
                            } else {
                                let hdr = format!(
                                    "HTTP/1.1 200 OK\r\nAccept-Ranges: bytes\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                    p.len()
                                );
                                let _ = sock.write_all(hdr.as_bytes());
                                let _ = sock.write_all(&p);
                            }
                        }));
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(Duration::from_millis(5));
                    }
                    Err(_) => break,
                }
            }
            for h in handlers {
                let _ = h.join();
            }
        });

        let temp_dir = std::env::temp_dir().join(format!("xaku-seg-test-{}", std::process::id()));
        std::fs::create_dir_all(&temp_dir).unwrap();
        let dest = temp_dir.join("big.bin");
        let events = Arc::new(EventQueue::default());
        let events_sink = Arc::clone(&events);
        let engine = Arc::new(TransferEngine::new(
            4,
            6,
            Arc::new(move |ev| events_sink.push(ev)),
        ));
        engine.submit(TransferRequest {
            task_id: "seg-1".into(),
            url: format!("http://127.0.0.1:{port}/big.bin"),
            destination_path: dest.to_string_lossy().into(),
            temp_path: None,
            headers: HashMap::new(),
            cookies: HashMap::new(),
            timeout_seconds: 15.0,
            chunk_size: DEFAULT_CHUNK_SIZE,
            preserve_partial_on_error: true,
            allow_private: true,
            alternate_ua: None,
            max_retries: 1,
            retry_backoff_secs: 0.2,
            stall_threshold_secs: 5.0,
            max_speed_kbps: 0,
            min_free_bytes: 0,
        });

        let deadline = Instant::now() + Duration::from_secs(15);
        let mut completed = false;
        while Instant::now() < deadline {
            for ev in events.poll(Duration::from_millis(100), 32) {
                match ev {
                    TransferEvent::Completed { .. } => completed = true,
                    TransferEvent::Failed { error, .. } => panic!("Unexpected failure: {error}"),
                    _ => {}
                }
            }
            if completed {
                break;
            }
        }
        stop_srv.store(true, Ordering::Relaxed);
        let _ = srv_handle.join();
        assert!(completed, "Segmented transfer did not complete");
        assert!(
            req_count.load(Ordering::SeqCst) >= 4,
            "Expected initial + 3 range requests"
        );
        let got = std::fs::read(&dest).unwrap();
        assert_eq!(got.len(), payload.len());
        assert_eq!(got, *payload);
        let _ = std::fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn stall_threshold_recovers_with_transient_resume() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let payload: Arc<Vec<u8>> = Arc::new((0..65536).map(|i| (i % 251) as u8).collect());
        let half = payload.len() / 2;
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind port");
        let port = listener.local_addr().unwrap().port();
        let hits = Arc::new(AtomicU64::new(0));
        let hits_srv = Arc::clone(&hits);
        let payload_srv = Arc::clone(&payload);
        let stop_srv = Arc::new(AtomicBool::new(false));
        let stop_srv_flag = Arc::clone(&stop_srv);

        let srv_handle = std::thread::spawn(move || {
            listener.set_nonblocking(true).ok();
            let mut handlers = Vec::new();
            while !stop_srv_flag.load(Ordering::Relaxed) {
                match listener.accept() {
                    Ok((mut sock, _)) => {
                        sock.set_nonblocking(false).ok();
                        let p = Arc::clone(&payload_srv);
                        let h = Arc::clone(&hits_srv);
                        let stop_h = Arc::clone(&stop_srv_flag);
                        handlers.push(std::thread::spawn(move || {
                            let mut buf = [0u8; 4096];
                            let _ = sock.read(&mut buf);
                            let hit = h.fetch_add(1, Ordering::SeqCst) + 1;
                            if hit == 1 {
                                let hdr = format!(
                                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                    p.len()
                                );
                                let _ = sock.write_all(hdr.as_bytes());
                                let _ = sock.write_all(&p[..half]);
                                let _ = sock.flush();
                                // Hold connection open silently past stall_threshold_secs=1.0
                                for _ in 0..30 {
                                    if stop_h.load(Ordering::Relaxed) {
                                        break;
                                    }
                                    std::thread::sleep(Duration::from_millis(100));
                                }
                            } else {
                                let rem = &p[half..];
                                let hdr = format!(
                                    "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {half}-{}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                    p.len() - 1,
                                    p.len(),
                                    rem.len()
                                );
                                let _ = sock.write_all(hdr.as_bytes());
                                let _ = sock.write_all(rem);
                            }
                        }));
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(Duration::from_millis(5));
                    }
                    Err(_) => break,
                }
            }
            for h in handlers {
                let _ = h.join();
            }
        });

        let temp_dir = std::env::temp_dir().join(format!("xaku-stall-test-{}", std::process::id()));
        std::fs::create_dir_all(&temp_dir).unwrap();
        let dest = temp_dir.join("resume.bin");
        let events = Arc::new(EventQueue::default());
        let events_sink = Arc::clone(&events);
        let engine = Arc::new(TransferEngine::new(
            2,
            2,
            Arc::new(move |ev| events_sink.push(ev)),
        ));
        engine.submit(TransferRequest {
            task_id: "stall-1".into(),
            url: format!("http://127.0.0.1:{port}/resume.bin"),
            destination_path: dest.to_string_lossy().into(),
            temp_path: None,
            headers: HashMap::new(),
            cookies: HashMap::new(),
            timeout_seconds: 20.0,
            chunk_size: DEFAULT_CHUNK_SIZE,
            preserve_partial_on_error: true,
            allow_private: true,
            alternate_ua: None,
            max_retries: 2,
            retry_backoff_secs: 0.2,
            stall_threshold_secs: 1.0,
            max_speed_kbps: 0,
            min_free_bytes: 0,
        });

        let deadline = Instant::now() + Duration::from_secs(10);
        let mut completed = false;
        while Instant::now() < deadline {
            for ev in events.poll(Duration::from_millis(100), 32) {
                match ev {
                    TransferEvent::Completed { .. } => completed = true,
                    TransferEvent::Failed { error, .. } => panic!("Unexpected failure: {error}"),
                    _ => {}
                }
            }
            if completed {
                break;
            }
        }
        stop_srv.store(true, Ordering::Relaxed);
        let _ = srv_handle.join();
        assert!(completed, "Stall recovery did not complete before timeout");
        assert!(hits.load(Ordering::SeqCst) >= 2);
        assert_eq!(std::fs::read(&dest).unwrap(), *payload);
        let _ = std::fs::remove_dir_all(&temp_dir);
    }
}
