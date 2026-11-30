use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::dash_xml;
use crate::library_scan::{self, BatchRecordItem};
use crate::transfer::{
    EventQueue, TransferEngine, TransferEvent, TransferRequest, ENGINE_VERSION,
};

#[pyfunction]
fn version() -> &'static str {
    ENGINE_VERSION
}

#[pyfunction]
#[pyo3(signature = (root, max_depth=5))]
fn discover_manifest_dirs(py: Python<'_>, root: &str, max_depth: usize) -> Vec<String> {
    let root_owned = root.to_string();
    py.allow_threads(move || {
        library_scan::discover_manifest_dirs(Path::new(&root_owned), max_depth)
            .into_iter()
            .map(|p| p.to_string_lossy().to_string())
            .collect()
    })
}

#[pyfunction]
#[pyo3(signature = (root, include_items=true))]
fn scan_download_library_json(
    py: Python<'_>,
    root: &str,
    include_items: bool,
) -> PyResult<String> {
    let root_owned = root.to_string();
    let json = py.allow_threads(move || {
        let snap = library_scan::scan_download_library(Path::new(&root_owned), include_items);
        serde_json::to_string(&snap)
    });
    json.map_err(|e| PyValueError::new_err(format!("Failed to serialize snapshot: {e}")))
}

#[pyfunction]
fn record_manifest_entries_batch(
    py: Python<'_>,
    entries: Vec<(String, String, String)>,
) -> usize {
    let items: Vec<BatchRecordItem> = entries
        .into_iter()
        .map(|(directory, identity, entry_json)| BatchRecordItem {
            directory,
            identity,
            entry_json,
        })
        .collect();
    py.allow_threads(move || library_scan::record_manifest_entries_batch(items))
}

#[pyfunction]
fn quick_manifest_url_lookup(
    py: Python<'_>,
    root: &str,
    candidate_urls: Vec<String>,
) -> Vec<String> {
    let root_owned = root.to_string();
    py.allow_threads(move || {
        library_scan::quick_manifest_url_lookup(Path::new(&root_owned), &candidate_urls)
            .into_iter()
            .collect()
    })
}

#[pyfunction]
fn parse_dash_mpd(
    py: Python<'_>,
    xml_string: &str,
) -> PyResult<(Py<PyList>, Option<f64>)> {
    let xml_owned = xml_string.to_string();
    let (formats, duration) = py.allow_threads(move || dash_xml::parse_dash_mpd(&xml_owned));
    let out_list = PyList::empty(py);
    for fmt in formats {
        let d = PyDict::new(py);
        d.set_item("format_id", fmt.format_id)?;
        d.set_item("container", fmt.container)?;
        d.set_item("resolution", fmt.resolution)?;
        d.set_item("video_codec", fmt.video_codec)?;
        d.set_item("audio_codec", fmt.audio_codec)?;
        d.set_item("width", fmt.width)?;
        d.set_item("height", fmt.height)?;
        d.set_item("url", fmt.url)?;
        d.set_item("requires_merge", fmt.requires_merge)?;
        d.set_item("format_note", fmt.format_note)?;
        out_list.append(d)?;
    }
    Ok((out_list.unbind(), duration))
}

#[pyclass]
pub struct PyRustEngine {
    engine: Arc<TransferEngine>,
    queue: Arc<EventQueue>,
}

#[pymethods]
impl PyRustEngine {
    #[new]
    #[pyo3(signature = (max_concurrent=4, max_per_host=4, max_speed_kbps=0))]
    fn new(max_concurrent: usize, max_per_host: usize, max_speed_kbps: u64) -> Self {
        let queue = Arc::new(EventQueue::default());
        let q_sink = Arc::clone(&queue);
        let engine = Arc::new(TransferEngine::new(
            max_concurrent,
            max_per_host,
            Arc::new(move |ev| q_sink.push(ev)),
        ));
        if max_speed_kbps > 0 {
            engine.reconfigure(None, None, Some(max_speed_kbps));
        }
        Self { engine, queue }
    }

    #[pyo3(signature = (max_concurrent=None, max_per_host=None, max_speed_kbps=None))]
    fn configure(
        &self,
        max_concurrent: Option<usize>,
        max_per_host: Option<usize>,
        max_speed_kbps: Option<u64>,
    ) {
        self.engine
            .reconfigure(max_concurrent, max_per_host, max_speed_kbps);
    }

    fn submit_json(&self, spec_json: &str) -> PyResult<()> {
        let req: TransferRequest = serde_json::from_str(spec_json)
            .map_err(|e| PyValueError::new_err(format!("Invalid transfer spec JSON: {e}")))?;
        self.engine.submit(req);
        Ok(())
    }

    fn submit_batch_json(&self, specs_json: &str) -> PyResult<usize> {
        let reqs: Vec<TransferRequest> = serde_json::from_str(specs_json)
            .map_err(|e| PyValueError::new_err(format!("Invalid batch specs JSON: {e}")))?;
        Ok(self.engine.submit_batch(reqs))
    }

    fn cancel(&self, task_id: &str) -> bool {
        self.engine.cancel(task_id)
    }

    fn pause(&self, task_id: &str) -> bool {
        self.engine.pause(task_id)
    }

    fn active_count(&self) -> usize {
        self.engine.active_count()
    }

    #[pyo3(signature = (timeout_ms=100, max_events=256))]
    fn poll_events(
        &self,
        py: Python<'_>,
        timeout_ms: u64,
        max_events: usize,
    ) -> PyResult<Py<PyList>> {
        let q = Arc::clone(&self.queue);
        let events = py.allow_threads(move || {
            q.poll(Duration::from_millis(timeout_ms), max_events)
        });
        let out = PyList::empty(py);
        for ev in events {
            let d = event_to_pydict(py, ev)?;
            out.append(d)?;
        }
        Ok(out.unbind())
    }

    fn shutdown(&self) {
        self.engine.shutdown();
        self.queue.close();
    }
}

fn event_to_pydict<'py>(py: Python<'py>, ev: TransferEvent) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    match ev {
        TransferEvent::Progress {
            task_id,
            status,
            bytes_downloaded,
            total_bytes,
            progress_percent,
            speed_bytes_sec,
            avg_speed_bytes_sec,
            eta_seconds,
            detail_message,
            current_operation,
            host,
        } => {
            d.set_item("event", "progress")?;
            d.set_item("task_id", task_id)?;
            d.set_item("status", status)?;
            d.set_item("bytes_downloaded", bytes_downloaded)?;
            d.set_item("total_bytes", total_bytes)?;
            d.set_item("progress_percent", progress_percent)?;
            d.set_item("speed_bytes_sec", speed_bytes_sec)?;
            d.set_item("avg_speed_bytes_sec", avg_speed_bytes_sec)?;
            d.set_item("eta_seconds", eta_seconds)?;
            d.set_item("detail_message", detail_message)?;
            d.set_item("current_operation", current_operation)?;
            d.set_item("host", host)?;
        }
        TransferEvent::Completed {
            task_id,
            destination_path,
            bytes_downloaded,
            total_bytes,
        } => {
            d.set_item("event", "completed")?;
            d.set_item("task_id", task_id)?;
            d.set_item("destination_path", destination_path)?;
            d.set_item("bytes_downloaded", bytes_downloaded)?;
            d.set_item("total_bytes", total_bytes)?;
        }
        TransferEvent::Paused {
            task_id,
            bytes_downloaded,
        } => {
            d.set_item("event", "paused")?;
            d.set_item("task_id", task_id)?;
            d.set_item("bytes_downloaded", bytes_downloaded)?;
        }
        TransferEvent::Cancelled { task_id } => {
            d.set_item("event", "cancelled")?;
            d.set_item("task_id", task_id)?;
        }
        TransferEvent::Failed {
            task_id,
            error,
            code,
            status_code,
            retry_after_seconds,
            transient,
        } => {
            d.set_item("event", "failed")?;
            d.set_item("task_id", task_id)?;
            d.set_item("error", error)?;
            d.set_item("code", code)?;
            d.set_item("status_code", status_code)?;
            d.set_item("retry_after_seconds", retry_after_seconds)?;
            d.set_item("transient", transient)?;
        }
    }
    Ok(d)
}

#[pymodule]
pub fn _xaku_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(discover_manifest_dirs, m)?)?;
    m.add_function(wrap_pyfunction!(scan_download_library_json, m)?)?;
    m.add_function(wrap_pyfunction!(record_manifest_entries_batch, m)?)?;
    m.add_function(wrap_pyfunction!(quick_manifest_url_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(parse_dash_mpd, m)?)?;
    m.add_class::<PyRustEngine>()?;
    Ok(())
}
