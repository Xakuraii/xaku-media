use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::dash_xml;
use crate::library_scan::{self, BatchRecordItem};
use crate::media_analysis;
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

#[pyfunction]
#[pyo3(signature = (download_root, sources_json, collection_rel_dir=None))]
fn sc_enumerate_media_json(
    py: Python<'_>,
    download_root: &str,
    sources_json: &str,
    collection_rel_dir: Option<&str>,
) -> PyResult<String> {
    let root_owned = download_root.to_string();
    let src_owned = sources_json.to_string();
    let col_owned = collection_rel_dir.map(str::to_string);
    py.allow_threads(move || {
        let specs: Vec<media_analysis::SourceDirSpec> = serde_json::from_str(&src_owned)
            .map_err(|e| PyValueError::new_err(format!("Invalid sources_json: {e}")))?;
        let entries = media_analysis::scanner::enumerate_media_files(
            &root_owned,
            &specs,
            col_owned.as_deref(),
        )
        .map_err(PyValueError::new_err)?;
        serde_json::to_string(&entries)
            .map_err(|e| PyValueError::new_err(format!("Failed serializing entries: {e}")))
    })
}

#[pyfunction]
fn sc_hash_files_batch_json(py: Python<'_>, items_json: &str) -> PyResult<String> {
    let items_owned = items_json.to_string();
    py.allow_threads(move || {
        let pairs: Vec<(String, String)> = serde_json::from_str(&items_owned)
            .map_err(|e| PyValueError::new_err(format!("Invalid items_json: {e}")))?;
        let res = media_analysis::exact_hash::hash_files_batch(pairs)
            .map_err(PyValueError::new_err)?;
        serde_json::to_string(&res)
            .map_err(|e| PyValueError::new_err(format!("Failed serializing hashes: {e}")))
    })
}

#[pyfunction]
fn sc_analyze_images_batch_json(py: Python<'_>, items_json: &str) -> PyResult<String> {
    let items_owned = items_json.to_string();
    py.allow_threads(move || {
        let inputs: Vec<media_analysis::ImageAnalysisInput> = serde_json::from_str(&items_owned)
            .map_err(|e| PyValueError::new_err(format!("Invalid image inputs json: {e}")))?;
        let res = media_analysis::image_hash::analyze_images_batch(inputs)
            .map_err(PyValueError::new_err)?;
        serde_json::to_string(&res)
            .map_err(|e| PyValueError::new_err(format!("Failed serializing image analysis: {e}")))
    })
}

#[pyfunction]
fn sc_hash_video_frames_raw_json(
    py: Python<'_>,
    width: u32,
    height: u32,
    timestamps_json: &str,
    raw_rgb: &[u8],
) -> PyResult<String> {
    let ts_owned = timestamps_json.to_string();
    let bytes_owned = raw_rgb.to_vec();
    py.allow_threads(move || {
        let timestamps: Vec<f64> = serde_json::from_str(&ts_owned)
            .map_err(|e| PyValueError::new_err(format!("Invalid timestamps_json: {e}")))?;
        let fps = media_analysis::image_hash::hash_video_frames_raw_bytes(
            width,
            height,
            &timestamps,
            &bytes_owned,
        )
        .map_err(PyValueError::new_err)?;
        serde_json::to_string(&fps)
            .map_err(|e| PyValueError::new_err(format!("Failed serializing frame hashes: {e}")))
    })
}

#[pyfunction]
fn sc_detect_duplicates_json(py: Python<'_>, request_json: &str) -> PyResult<String> {
    let req_owned = request_json.to_string();
    py.allow_threads(move || {
        let req: media_analysis::DuplicateDetectionRequest = serde_json::from_str(&req_owned)
            .map_err(|e| PyValueError::new_err(format!("Invalid detect request json: {e}")))?;
        let resp = media_analysis::detect_duplicates(req).map_err(PyValueError::new_err)?;
        serde_json::to_string(&resp)
            .map_err(|e| PyValueError::new_err(format!("Failed serializing detect response: {e}")))
    })
}

#[pymodule]
pub fn _xaku_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(discover_manifest_dirs, m)?)?;
    m.add_function(wrap_pyfunction!(scan_download_library_json, m)?)?;
    m.add_function(wrap_pyfunction!(record_manifest_entries_batch, m)?)?;
    m.add_function(wrap_pyfunction!(quick_manifest_url_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(parse_dash_mpd, m)?)?;
    m.add_function(wrap_pyfunction!(sc_enumerate_media_json, m)?)?;
    m.add_function(wrap_pyfunction!(sc_hash_files_batch_json, m)?)?;
    m.add_function(wrap_pyfunction!(sc_analyze_images_batch_json, m)?)?;
    m.add_function(wrap_pyfunction!(sc_hash_video_frames_raw_json, m)?)?;
    m.add_function(wrap_pyfunction!(sc_detect_duplicates_json, m)?)?;
    m.add_class::<PyRustEngine>()?;
    Ok(())
}
