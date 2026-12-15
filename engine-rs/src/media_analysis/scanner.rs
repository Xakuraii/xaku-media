use std::collections::HashSet;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use rayon::prelude::*;

use super::{bounded_rayon_pool, ScannedMediaEntry, SourceDirSpec};

const IMAGE_EXTS: &[&str] = &["jpg", "jpeg", "png", "webp", "gif", "bmp", "tiff", "tif"];
const VIDEO_EXTS: &[&str] = &["mp4", "mkv", "webm", "mov", "avi", "m4v", "flv", "ts"];
const SKIP_DIR_NAMES: &[&str] = &[
    ".xakumedia-quarantine",
    ".git",
    "__pycache__",
    "node_modules",
];
const SKIP_FILE_NAMES: &[&str] = &[
    "xakumedia-library.json",
    "collection.json",
    "fingerprints.json",
    "review_history.json",
    "thumbs.db",
    "desktop.ini",
];

fn classify_extension(ext_lower: &str) -> Option<&'static str> {
    if IMAGE_EXTS.contains(&ext_lower) {
        Some("image")
    } else if VIDEO_EXTS.contains(&ext_lower) {
        Some("video")
    } else {
        None
    }
}

fn is_temporary_or_skipped_filename(name_lower: &str) -> bool {
    if name_lower.starts_with('.') || SKIP_FILE_NAMES.contains(&name_lower) {
        return true;
    }
    if name_lower.ends_with(".part")
        || name_lower.ends_with(".tmp")
        || name_lower.ends_with(".ytdl")
        || name_lower.ends_with(".bak")
        || name_lower.ends_with(".json")
        || name_lower.ends_with(".lock")
        || name_lower.ends_with(".aria2")
    {
        return true;
    }
    // Common sidecar/thumbnail prefixes generated internally
    name_lower.contains(".thumb.") || name_lower.ends_with("_thumb.jpg")
}

fn collect_files_iterative(
    start_dir: &Path,
    download_root: &Path,
    source_id: Option<&str>,
    origin: &str,
    platform: &str,
    skip_collections_root: bool,
) -> Vec<(PathBuf, Option<String>, String, String)> {
    let mut results = Vec::new();
    let mut stack = Vec::new();
    let mut visited_dirs: HashSet<PathBuf> = HashSet::new();

    if let Ok(canon) = start_dir.canonicalize() {
        if visited_dirs.insert(canon) {
            stack.push(start_dir.to_path_buf());
        }
    } else {
        return results;
    }

    while let Some(dir) = stack.pop() {
        let entries = match fs::read_dir(&dir) {
            Ok(rd) => rd,
            Err(_) => continue,
        };
        for entry in entries.flatten() {
            let path = entry.path();
            let ft = match entry.file_type() {
                Ok(ft) => ft,
                Err(_) => continue,
            };
            // Never traverse symlinks / NTFS junctions to avoid loops or escaping Download Root
            if ft.is_symlink() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().to_string();
            let name_lower = name.to_ascii_lowercase();

            if ft.is_dir() {
                if SKIP_DIR_NAMES.contains(&name_lower.as_str()) || name_lower.starts_with('.') {
                    continue;
                }
                if skip_collections_root
                    && dir == download_root
                    && name_lower == "collections"
                {
                    continue;
                }
                if let Ok(canon) = path.canonicalize() {
                    if !canon.starts_with(download_root) {
                        continue;
                    }
                    if visited_dirs.insert(canon) {
                        stack.push(path);
                    }
                }
            } else if ft.is_file() {
                if is_temporary_or_skipped_filename(&name_lower) {
                    continue;
                }
                let ext_lower = path
                    .extension()
                    .and_then(|s| s.to_str())
                    .map(|s| s.to_ascii_lowercase())
                    .unwrap_or_default();
                if classify_extension(&ext_lower).is_some() {
                    results.push((
                        path,
                        source_id.map(str::to_string),
                        origin.to_string(),
                        platform.to_string(),
                    ));
                }
            }
        }
    }
    results
}

fn inspect_scanned_entry(
    download_root: &Path,
    file_path: PathBuf,
    source_id: Option<String>,
    origin: String,
    platform: String,
) -> ScannedMediaEntry {
    let rel_str = file_path
        .strip_prefix(download_root)
        .ok()
        .map(|p| {
            p.components()
                .map(|c| c.as_os_str().to_string_lossy().to_string())
                .collect::<Vec<_>>()
                .join("/")
        })
        .unwrap_or_else(|| file_path.to_string_lossy().replace('\\', "/"));

    let filename = file_path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("unknown")
        .to_string();
    let ext_lower = file_path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    let media_type = classify_extension(&ext_lower).unwrap_or("image").to_string();

    let meta = match fs::metadata(&file_path) {
        Ok(m) => m,
        Err(e) => {
            return ScannedMediaEntry {
                source_id,
                origin,
                platform,
                relative_path: rel_str,
                filename,
                media_type,
                extension: ext_lower,
                file_size: 0,
                mtime_ns: 0,
                readable: false,
                error: Some(format!("Metadata error: {e}")),
            };
        }
    };

    let file_size = meta.len();
    let mtime_ns = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos().min(i64::MAX as u128) as i64)
        .unwrap_or(0);

    if file_size == 0 {
        return ScannedMediaEntry {
            source_id,
            origin,
            platform,
            relative_path: rel_str,
            filename,
            media_type,
            extension: ext_lower,
            file_size: 0,
            mtime_ns,
            readable: false,
            error: Some("Zero-byte empty media file".to_string()),
        };
    }

    // Verify first bytes are readable (detects locked or permission-denied files upfront)
    let mut header = [0u8; 16];
    let readable_res = File::open(&file_path).and_then(|mut f| f.read(&mut header));
    match readable_res {
        Ok(0) => ScannedMediaEntry {
            source_id,
            origin,
            platform,
            relative_path: rel_str,
            filename,
            media_type,
            extension: ext_lower,
            file_size,
            mtime_ns,
            readable: false,
            error: Some("Unreadable empty stream".to_string()),
        },
        Ok(_) => ScannedMediaEntry {
            source_id,
            origin,
            platform,
            relative_path: rel_str,
            filename,
            media_type,
            extension: ext_lower,
            file_size,
            mtime_ns,
            readable: true,
            error: None,
        },
        Err(e) => ScannedMediaEntry {
            source_id,
            origin,
            platform,
            relative_path: rel_str,
            filename,
            media_type,
            extension: ext_lower,
            file_size,
            mtime_ns,
            readable: false,
            error: Some(format!("Read check failed: {e}")),
        },
    }
}

/// Enumerate media across all linked source directories and optionally an existing collection dir.
pub fn enumerate_media_files(
    download_root_str: &str,
    sources: &[SourceDirSpec],
    collection_rel_dir: Option<&str>,
) -> Result<Vec<ScannedMediaEntry>, String> {
    let download_root = PathBuf::from(download_root_str)
        .canonicalize()
        .map_err(|e| format!("Invalid download_root '{download_root_str}': {e}"))?;

    let mut raw_paths: Vec<(PathBuf, Option<String>, String, String)> = Vec::new();
    let mut seen_rel: HashSet<PathBuf> = HashSet::new();

    for src in sources {
        let joined = download_root.join(&src.relative_path);
        let Ok(canon_src) = joined.canonicalize() else {
            continue;
        };
        if !canon_src.starts_with(&download_root) || !canon_src.is_dir() {
            continue;
        }
        // Extra defense: refuse scanning Collections inside source traversal
        if let Ok(rel) = canon_src.strip_prefix(&download_root) {
            if rel
                .components()
                .next()
                .map(|c| c.as_os_str().to_string_lossy().eq_ignore_ascii_case("collections"))
                .unwrap_or(false)
            {
                continue;
            }
        }
        for item in collect_files_iterative(
            &canon_src,
            &download_root,
            Some(&src.source_id),
            "source",
            &src.platform,
            true,
        ) {
            if seen_rel.insert(item.0.clone()) {
                raw_paths.push(item);
            }
        }
    }

    if let Some(col_rel) = collection_rel_dir {
        let joined = download_root.join(col_rel);
        if let Ok(canon_col) = joined.canonicalize() {
            if canon_col.starts_with(&download_root) && canon_col.is_dir() {
                for sub in ["images", "videos"] {
                    let sub_dir = canon_col.join(sub);
                    if sub_dir.is_dir() {
                        for item in collect_files_iterative(
                            &sub_dir,
                            &download_root,
                            None,
                            "collection",
                            "Collection",
                            false,
                        ) {
                            if seen_rel.insert(item.0.clone()) {
                                raw_paths.push(item);
                            }
                        }
                    }
                }
            }
        }
    }

    let pool = bounded_rayon_pool()?;
    let entries: Vec<ScannedMediaEntry> = pool.install(|| {
        raw_paths
            .into_par_iter()
            .map(|(path, source_id, origin, platform)| {
                inspect_scanned_entry(&download_root, path, source_id, origin, platform)
            })
            .collect()
    });
    Ok(entries)
}
