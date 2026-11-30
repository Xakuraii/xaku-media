use std::env;
use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::sync::mpsc;
use std::sync::Arc;
use std::thread;

use serde::{Deserialize, Serialize};

use _xaku_native::transfer::{TransferEngine, TransferRequest, ENGINE_VERSION};

#[derive(Debug, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
enum Command {
    Ping {
        id: Option<String>,
    },
    Configure {
        max_concurrent: Option<usize>,
        max_per_host: Option<usize>,
        max_speed_kbps: Option<u64>,
    },
    Download(TransferRequest),
    DownloadBatch {
        tasks: Vec<TransferRequest>,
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
enum ControlEvent {
    Ready {
        version: &'static str,
    },
    Pong {
        id: Option<String>,
        version: &'static str,
    },
    Failed {
        task_id: String,
        error: String,
        code: &'static str,
        status_code: Option<u16>,
        retry_after_seconds: Option<f64>,
        transient: bool,
    },
}

fn main() {
    let (writer_tx, writer_rx) = mpsc::channel::<String>();
    let writer_handle = thread::spawn(move || {
        let stdout = io::stdout();
        let mut out = BufWriter::new(stdout.lock());
        while let Ok(line) = writer_rx.recv() {
            if out.write_all(line.as_bytes()).is_err() {
                break;
            }
            if out.write_all(b"\n").is_err() {
                break;
            }
            let _ = out.flush();
        }
    });

    let emit_line = {
        let tx = writer_tx.clone();
        move |line: String| {
            let _ = tx.send(line);
        }
    };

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

    let engine = Arc::new(TransferEngine::new(
        initial_global,
        initial_per_host,
        Arc::new({
            let tx = writer_tx.clone();
            move |ev| {
                if let Ok(line) = serde_json::to_string(&ev) {
                    let _ = tx.send(line);
                }
            }
        }),
    ));

    if let Ok(line) = serde_json::to_string(&ControlEvent::Ready {
        version: ENGINE_VERSION,
    }) {
        emit_line(line);
    }

    let stdin = io::stdin();
    for line_res in BufReader::new(stdin.lock()).lines() {
        let Ok(line) = line_res else {
            break;
        };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let cmd: Command = match serde_json::from_str(trimmed) {
            Ok(c) => c,
            Err(e) => {
                if let Ok(err_line) = serde_json::to_string(&ControlEvent::Failed {
                    task_id: String::new(),
                    error: format!("Invalid command JSON: {e}"),
                    code: "INTERNAL_ERROR",
                    status_code: None,
                    retry_after_seconds: None,
                    transient: false,
                }) {
                    emit_line(err_line);
                }
                continue;
            }
        };

        match cmd {
            Command::Ping { id } => {
                if let Ok(pong) = serde_json::to_string(&ControlEvent::Pong {
                    id,
                    version: ENGINE_VERSION,
                }) {
                    emit_line(pong);
                }
            }
            Command::Configure {
                max_concurrent,
                max_per_host,
                max_speed_kbps,
            } => {
                engine.reconfigure(max_concurrent, max_per_host, max_speed_kbps);
            }
            Command::Download(req) => {
                engine.submit(req);
            }
            Command::DownloadBatch { tasks } => {
                engine.submit_batch(tasks);
            }
            Command::Cancel { task_id } => {
                engine.cancel(&task_id);
            }
            Command::Pause { task_id } => {
                engine.pause(&task_id);
            }
            Command::Shutdown => {
                engine.shutdown();
                break;
            }
        }
    }

    engine.shutdown();
    drop(writer_tx);
    drop(engine);
    let _ = writer_handle.join();
}
