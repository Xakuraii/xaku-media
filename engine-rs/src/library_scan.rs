use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use url::Url;

pub const MANIFEST_FILENAME: &str = "xakumedia-library.json";
pub const MANIFEST_VERSION: u32 = 1;

fn is_skip_dir(name: &str) -> bool {
    name.starts_with('.')
        || matches!(
            name,
            "node_modules" | "__pycache__" | ".git" | ".venv" | "venv"
        )
}

fn infer_media_type(folder_name: &str, suffix_lower: &str) -> &'static str {
    match suffix_lower {
        ".mp4" | ".webm" | ".mkv" | ".mov" | ".avi" | ".flv" | ".ts" | ".m4v" => "video",
        ".mp3" | ".m4a" | ".wav" | ".aac" | ".flac" | ".ogg" | ".opus" => "audio",
        ".jpg" | ".jpeg" | ".png" | ".webp" | ".gif" | ".bmp" | ".avif" | ".svg" => "image",
        _ => {
            let lower = folder_name.to_ascii_lowercase();
            if lower == "videos" {
                "video"
            } else if lower == "audio" {
                "audio"
            } else {
                "image"
            }
        }
    }
}

fn is_media_ext(suffix_lower: &str) -> bool {
    matches!(
        suffix_lower,
        ".jpg"
            | ".jpeg"
            | ".png"
            | ".webp"
            | ".gif"
            | ".bmp"
            | ".avif"
            | ".svg"
            | ".mp4"
            | ".webm"
            | ".mkv"
            | ".mov"
            | ".avi"
            | ".flv"
            | ".ts"
            | ".m4v"
            | ".mp3"
            | ".m4a"
            | ".wav"
            | ".aac"
            | ".flac"
            | ".ogg"
            | ".opus"
    )
}

pub fn discover_manifest_dirs(root: &Path, max_depth: usize) -> Vec<PathBuf> {
    if !root.is_dir() {
        return Vec::new();
    }
    let found: Mutex<Vec<PathBuf>> = Mutex::new(Vec::new());

    fn walk_dir(dir: &Path, depth: usize, max_depth: usize, found: &Mutex<Vec<PathBuf>>) {
        let Ok(rd) = fs::read_dir(dir) else {
            return;
        };
        let mut has_manifest = false;
        let mut subdirs: Vec<PathBuf> = Vec::new();
        for entry in rd.flatten() {
            let name_os = entry.file_name();
            let Some(name) = name_os.to_str() else {
                continue;
            };
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            if ft.is_symlink() {
                continue;
            }
            if name == MANIFEST_FILENAME && ft.is_file() {
                has_manifest = true;
            } else if depth < max_depth
                && !is_skip_dir(name)
                && !(depth == 0 && name.eq_ignore_ascii_case("Collections"))
                && ft.is_dir()
            {
                subdirs.push(entry.path());
            }
        }
        if has_manifest {
            found.lock().unwrap().push(dir.to_path_buf());
        }
        if !subdirs.is_empty() {
            subdirs.par_iter().for_each(|sub| {
                walk_dir(sub, depth + 1, max_depth, found);
            });
        }
    }

    walk_dir(root, 0, max_depth, &found);
    let mut dirs = found.into_inner().unwrap();
    dirs.sort_by(|a, b| {
        a.to_string_lossy()
            .to_ascii_lowercase()
            .cmp(&b.to_string_lossy().to_ascii_lowercase())
    });
    dirs
}

fn classify_manifest_rel(rel_parts: &[String], root_name: &str) -> (String, String, String) {
    if rel_parts.len() >= 3 {
        return (
            rel_parts[0].clone(),
            rel_parts[1].clone(),
            rel_parts[2..].join("/"),
        );
    }
    if rel_parts.len() == 2 {
        return (rel_parts[0].clone(), rel_parts[1].clone(), "Files".into());
    }
    if rel_parts.len() == 1 {
        return (rel_parts[0].clone(), rel_parts[0].clone(), "Files".into());
    }
    let r = if root_name.is_empty() {
        "Library"
    } else {
        root_name
    };
    (r.to_string(), "Root".into(), "Files".into())
}

fn iso_from_system_time(st: SystemTime) -> String {
    let secs = st.duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
    // Minimal UTC ISO-8601 formatter matching Python datetime UTC output cleanly
    let days = (secs / 86400) as i64;
    let rem = secs % 86400;
    let hh = rem / 3600;
    let mm = (rem % 3600) / 60;
    let ss = rem % 60;
    // Civil from days since 1970-01-01 (Howard Hinnant algorithm)
    let z = days + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let yr = y + i64::from(m <= 2);
    format!("{yr:04}-{m:02}-{d:02}T{hh:02}:{mm:02}:{ss:02}+00:00")
}

#[derive(Debug, Clone, Serialize)]
pub struct LibraryEntry {
    pub identity: String,
    pub status: String,
    pub media_type: String,
    pub filename: Option<String>,
    pub file_path: Option<String>,
    pub size_bytes: Option<u64>,
    pub extension: Option<String>,
    pub title: String,
    pub author: String,
    pub platform: String,
    pub provider: Option<String>,
    pub provider_media_id: Option<String>,
    pub attachment_index: u64,
    pub source_url: Option<String>,
    pub original_url: Option<String>,
    pub post_url: Option<String>,
    pub updated_at: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct FolderSnapshot {
    pub name: String,
    pub media_type: String,
    pub path: String,
    pub downloaded_count: usize,
    pub skipped_count: usize,
    pub video_count: usize,
    pub image_count: usize,
    pub size_bytes: u64,
    pub items: Vec<LibraryEntry>,
}

#[derive(Debug, Clone, Serialize)]
pub struct UserSnapshot {
    pub name: String,
    pub path: String,
    pub downloaded_count: usize,
    pub skipped_count: usize,
    pub video_count: usize,
    pub image_count: usize,
    pub size_bytes: u64,
    pub preview_path: Option<String>,
    pub folders: Vec<FolderSnapshot>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PlatformSnapshot {
    pub name: String,
    pub path: String,
    pub user_count: usize,
    pub downloaded_count: usize,
    pub skipped_count: usize,
    pub video_count: usize,
    pub image_count: usize,
    pub size_bytes: u64,
    pub users: Vec<UserSnapshot>,
}

#[derive(Debug, Clone, Serialize)]
pub struct LibraryTotals {
    pub platforms: usize,
    pub users: usize,
    pub downloaded: usize,
    pub skipped: usize,
    pub videos: usize,
    pub images: usize,
    pub size_bytes: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct LibrarySnapshot {
    pub root_dir: String,
    pub totals: LibraryTotals,
    pub platforms: Vec<PlatformSnapshot>,
}

fn val_str(v: &Value, k: &str) -> Option<String> {
    v.get(k).and_then(|x| x.as_str()).map(|s| s.to_string())
}

fn scan_kind_folder(
    folder: &Path,
    platform_name: &str,
    user_name: &str,
    include_items: bool,
) -> FolderSnapshot {
    let manifest_file = folder.join(MANIFEST_FILENAME);
    let parsed_manifest: Value = fs::read(&manifest_file)
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or(Value::Null);

    let mut by_filename: HashMap<String, (&str, &Value)> = HashMap::new();
    let mut skipped_entries: Vec<LibraryEntry> = Vec::new();
    let mut skipped_count: usize = 0;

    let folder_name = folder
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default();

    if let Some(items_map) = parsed_manifest.get("items").and_then(|v| v.as_object()) {
        for (identity, entry) in items_map {
            if !entry.is_object() {
                continue;
            }
            let status = entry.get("status").and_then(|v| v.as_str()).unwrap_or("");
            if status == "skipped" {
                skipped_count += 1;
                if include_items {
                    skipped_entries.push(LibraryEntry {
                        identity: val_str(entry, "identity")
                            .unwrap_or_else(|| identity.clone()),
                        status: "skipped".into(),
                        media_type: val_str(entry, "media_type")
                            .unwrap_or_else(|| infer_media_type(&folder_name, "").to_string()),
                        filename: None,
                        file_path: None,
                        size_bytes: None,
                        extension: None,
                        title: val_str(entry, "title")
                            .or_else(|| val_str(entry, "provider_media_id"))
                            .unwrap_or_else(|| "Skipped item".into()),
                        author: val_str(entry, "author")
                            .unwrap_or_else(|| user_name.to_string()),
                        platform: platform_name.to_string(),
                        provider: val_str(entry, "provider"),
                        provider_media_id: val_str(entry, "provider_media_id"),
                        attachment_index: entry
                            .get("attachment_index")
                            .and_then(|x| x.as_u64())
                            .unwrap_or(0),
                        source_url: val_str(entry, "source_url"),
                        original_url: val_str(entry, "original_url"),
                        post_url: val_str(entry, "post_url"),
                        updated_at: val_str(entry, "updated_at")
                            .or_else(|| val_str(entry, "first_seen_at")),
                    });
                }
            } else if status == "downloaded" {
                if let Some(fname) = entry.get("filename").and_then(|v| v.as_str()) {
                    if !fname.is_empty() {
                        by_filename.insert(fname.to_string(), (identity.as_str(), entry));
                    }
                }
            }
        }
    }

    let mut disk_entries: Vec<LibraryEntry> = Vec::new();
    let mut downloaded_count = 0usize;
    let mut videos = 0usize;
    let mut images = 0usize;
    let mut size_bytes = 0u64;

    if let Ok(rd) = fs::read_dir(folder) {
        let mut files: Vec<(String, PathBuf, fs::DirEntry)> = Vec::new();
        for de in rd.flatten() {
            let Ok(ft) = de.file_type() else {
                continue;
            };
            if !ft.is_file() {
                continue;
            }
            let fname = de.file_name().to_string_lossy().to_string();
            if fname == MANIFEST_FILENAME || fname.starts_with(".xakumedia-") {
                continue;
            }
            if let Some(dot) = fname.rfind('.') {
                let suffix_lower = fname[dot..].to_ascii_lowercase();
                if suffix_lower == ".part" || suffix_lower == ".tmp" || !is_media_ext(&suffix_lower) {
                    continue;
                }
                files.push((fname, de.path(), de));
            }
        }

        if include_items {
            files.sort_by(|a, b| a.0.to_ascii_lowercase().cmp(&b.0.to_ascii_lowercase()));
        }

        for (fname, path, de) in files {
            let dot = fname.rfind('.').unwrap();
            let suffix_lower = fname[dot..].to_ascii_lowercase();
            let stem = &fname[..dot];
            let matched = by_filename.get(&fname).copied();
            let entry_val = matched.map(|(_, v)| v);
            let media_type = entry_val
                .and_then(|e| val_str(e, "media_type"))
                .unwrap_or_else(|| infer_media_type(&folder_name, &suffix_lower).to_string());

            downloaded_count += 1;
            if media_type == "video" {
                videos += 1;
            } else if media_type == "image" {
                images += 1;
            }

            if !include_items {
                continue;
            }

            let meta = de.metadata().ok();
            let fsize = meta.as_ref().map(|m| m.len()).unwrap_or(0);
            size_bytes += fsize;
            let updated_at = entry_val
                .and_then(|e| val_str(e, "updated_at"))
                .or_else(|| meta.and_then(|m| m.modified().ok()).map(iso_from_system_time));

            disk_entries.push(LibraryEntry {
                identity: entry_val
                    .and_then(|e| val_str(e, "identity"))
                    .unwrap_or_else(|| format!("file:{fname}")),
                status: "downloaded".into(),
                media_type,
                filename: Some(fname.clone()),
                file_path: Some(path.to_string_lossy().to_string()),
                size_bytes: Some(fsize),
                extension: Some(suffix_lower.trim_start_matches('.').to_string()),
                title: entry_val
                    .and_then(|e| val_str(e, "title"))
                    .unwrap_or_else(|| stem.to_string()),
                author: entry_val
                    .and_then(|e| val_str(e, "author"))
                    .unwrap_or_else(|| user_name.to_string()),
                platform: platform_name.to_string(),
                provider: entry_val.and_then(|e| val_str(e, "provider")),
                provider_media_id: entry_val.and_then(|e| val_str(e, "provider_media_id")),
                attachment_index: entry_val
                    .and_then(|e| e.get("attachment_index").and_then(|x| x.as_u64()))
                    .unwrap_or(0),
                source_url: entry_val.and_then(|e| val_str(e, "source_url")),
                original_url: entry_val.and_then(|e| val_str(e, "original_url")),
                post_url: entry_val.and_then(|e| val_str(e, "post_url")),
                updated_at,
            });
        }
    }

    let mut items = Vec::new();
    if include_items {
        items.reserve(disk_entries.len() + skipped_entries.len());
        items.extend(disk_entries);
        items.extend(skipped_entries);
    }

    FolderSnapshot {
        name: folder_name,
        media_type: infer_media_type(
            folder
                .file_name()
                .map(|s| s.to_string_lossy())
                .unwrap_or_default()
                .as_ref(),
            "",
        )
        .to_string(),
        path: folder.to_string_lossy().to_string(),
        downloaded_count,
        skipped_count,
        video_count: videos,
        image_count: images,
        size_bytes,
        items,
    }
}

pub fn scan_download_library(root: &Path, include_items: bool) -> LibrarySnapshot {
    let root_str = root.to_string_lossy().to_string();
    if !root.exists() || !root.is_dir() {
        return LibrarySnapshot {
            root_dir: root_str,
            totals: LibraryTotals {
                platforms: 0,
                users: 0,
                downloaded: 0,
                skipped: 0,
                videos: 0,
                images: 0,
                size_bytes: 0,
            },
            platforms: Vec::new(),
        };
    }

    let manifest_dirs = discover_manifest_dirs(root, 5);
    let root_name = root
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| "Library".into());

    let scanned: Vec<(String, String, Vec<String>, FolderSnapshot)> = manifest_dirs
        .par_iter()
        .filter_map(|folder| {
            let rel = folder.strip_prefix(root).ok()?;
            let rel_parts: Vec<String> = rel
                .components()
                .filter_map(|c| c.as_os_str().to_str().map(|s| s.to_string()))
                .collect();
            if rel_parts.iter().any(|p| p.starts_with('.')) {
                return None;
            }
            let (platform_name, user_name, kind_label) = classify_manifest_rel(&rel_parts, &root_name);
            let mut folder_info = scan_kind_folder(folder, &platform_name, &user_name, include_items);
            folder_info.name = kind_label;
            if folder_info.downloaded_count == 0 && folder_info.skipped_count == 0 {
                return None;
            }
            Some((platform_name, user_name, rel_parts, folder_info))
        })
        .collect();

    // Group platform -> user -> folders deterministically
    let mut tree: BTreeMap<String, (PathBuf, BTreeMap<String, (PathBuf, Vec<FolderSnapshot>)>)> =
        BTreeMap::new();

    for (platform_name, user_name, rel_parts, folder_info) in scanned {
        let plat_key = platform_name.to_ascii_lowercase();
        let user_key = user_name.to_ascii_lowercase();
        let platform_path = if !rel_parts.is_empty() {
            root.join(&platform_name)
        } else {
            root.to_path_buf()
        };
        let user_path = if rel_parts.len() >= 2 {
            root.join(&platform_name).join(&user_name)
        } else {
            platform_path.clone()
        };

        let (_, users_map) = tree
            .entry(format!("{plat_key}\0{platform_name}"))
            .or_insert_with(|| (platform_path, BTreeMap::new()));
        let (_, folders_vec) = users_map
            .entry(format!("{user_key}\0{user_name}"))
            .or_insert_with(|| (user_path, Vec::new()));
        folders_vec.push(folder_info);
    }

    let mut platforms = Vec::new();
    let mut total_users = 0usize;
    let mut total_downloaded = 0usize;
    let mut total_skipped = 0usize;
    let mut total_videos = 0usize;
    let mut total_images = 0usize;
    let mut total_size = 0u64;

    for (plat_k, (plat_path, users_map)) in tree {
        let platform_name = plat_k.split_once('\0').map(|(_, n)| n).unwrap_or(&plat_k).to_string();
        let mut users = Vec::new();
        for (user_k, (user_path, mut folders)) in users_map {
            let user_name = user_k.split_once('\0').map(|(_, n)| n).unwrap_or(&user_k).to_string();
            folders.sort_by(|a, b| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase()));
            if folders.is_empty() {
                continue;
            }
            let u_dl: usize = folders.iter().map(|f| f.downloaded_count).sum();
            let u_skip: usize = folders.iter().map(|f| f.skipped_count).sum();
            let u_vid: usize = folders.iter().map(|f| f.video_count).sum();
            let u_img: usize = folders.iter().map(|f| f.image_count).sum();
            let u_size: u64 = folders.iter().map(|f| f.size_bytes).sum();
            let preview_path = folders.iter().find_map(|f| {
                f.items.iter().find_map(|it| {
                    if it.status == "downloaded" && it.media_type == "image" {
                        it.file_path.clone()
                    } else {
                        None
                    }
                })
            });
            users.push(UserSnapshot {
                name: user_name,
                path: user_path.to_string_lossy().to_string(),
                downloaded_count: u_dl,
                skipped_count: u_skip,
                video_count: u_vid,
                image_count: u_img,
                size_bytes: u_size,
                preview_path,
                folders,
            });
        }
        if users.is_empty() {
            continue;
        }
        let p_dl: usize = users.iter().map(|u| u.downloaded_count).sum();
        let p_skip: usize = users.iter().map(|u| u.skipped_count).sum();
        let p_vid: usize = users.iter().map(|u| u.video_count).sum();
        let p_img: usize = users.iter().map(|u| u.image_count).sum();
        let p_size: u64 = users.iter().map(|u| u.size_bytes).sum();
        total_users += users.len();
        total_downloaded += p_dl;
        total_skipped += p_skip;
        total_videos += p_vid;
        total_images += p_img;
        total_size += p_size;
        platforms.push(PlatformSnapshot {
            name: platform_name,
            path: plat_path.to_string_lossy().to_string(),
            user_count: users.len(),
            downloaded_count: p_dl,
            skipped_count: p_skip,
            video_count: p_vid,
            image_count: p_img,
            size_bytes: p_size,
            users,
        });
    }

    LibrarySnapshot {
        root_dir: root_str,
        totals: LibraryTotals {
            platforms: platforms.len(),
            users: total_users,
            downloaded: total_downloaded,
            skipped: total_skipped,
            videos: total_videos,
            images: total_images,
            size_bytes: total_size,
        },
        platforms,
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct BatchRecordItem {
    pub directory: String,
    pub identity: String,
    pub entry_json: String,
}

pub fn record_manifest_entries_batch(items: Vec<BatchRecordItem>) -> usize {
    if items.is_empty() {
        return 0;
    }
    let mut by_dir: HashMap<String, Vec<(String, String)>> = HashMap::new();
    for item in items {
        by_dir
            .entry(item.directory)
            .or_default()
            .push((item.identity, item.entry_json));
    }

    let groups: Vec<(String, Vec<(String, String)>)> = by_dir.into_iter().collect();
    let written: usize = groups
        .par_iter()
        .map(|(dir_str, dir_entries)| {
            let dir = PathBuf::from(dir_str);
            if fs::create_dir_all(&dir).is_err() {
                return 0;
            }
            let manifest_file = dir.join(MANIFEST_FILENAME);
            let mut root: Value = fs::read(&manifest_file)
                .ok()
                .and_then(|b| serde_json::from_slice(&b).ok())
                .filter(|v: &Value| v.get("items").and_then(|i| i.as_object()).is_some())
                .unwrap_or_else(|| serde_json::json!({"version": MANIFEST_VERSION, "items": {}}));

            let now_iso = iso_from_system_time(SystemTime::now());
            let mut added = 0usize;
            if let Some(items_obj) = root.get_mut("items").and_then(|v| v.as_object_mut()) {
                for (identity, entry_raw) in dir_entries {
                    let Ok(mut entry_val) = serde_json::from_str::<Value>(entry_raw) else {
                        continue;
                    };
                    if let Some(prev) = items_obj.get(identity).and_then(|v| v.as_object()) {
                        let first_seen = prev
                            .get("first_seen_at")
                            .or_else(|| prev.get("updated_at"))
                            .cloned();
                        if let (Some(fs_val), Some(obj)) = (first_seen, entry_val.as_object_mut()) {
                            obj.entry("first_seen_at".to_string()).or_insert(fs_val);
                        }
                    } else if let Some(obj) = entry_val.as_object_mut() {
                        let upd = obj
                            .get("updated_at")
                            .cloned()
                            .unwrap_or_else(|| Value::String(now_iso.clone()));
                        obj.insert("first_seen_at".to_string(), upd);
                    }
                    items_obj.insert(identity.clone(), entry_val);
                    added += 1;
                }
            }

            let (dl_cnt, sk_cnt) = root
                .get("items")
                .and_then(|v| v.as_object())
                .map(|m| {
                    let mut d = 0usize;
                    let mut s = 0usize;
                    for e in m.values() {
                        match e.get("status").and_then(|x| x.as_str()) {
                            Some("downloaded") => d += 1,
                            Some("skipped") => s += 1,
                            _ => {}
                        }
                    }
                    (d, s)
                })
                .unwrap_or((0, 0));

            if let Some(root_obj) = root.as_object_mut() {
                root_obj.insert("version".into(), serde_json::json!(MANIFEST_VERSION));
                root_obj.insert("updated_at".into(), Value::String(now_iso));
                root_obj.insert(
                    "counts".into(),
                    serde_json::json!({
                        "downloaded": dl_cnt,
                        "skipped": sk_cnt,
                        "total": dl_cnt + sk_cnt
                    }),
                );
            }

            let temp = dir.join(format!(
                "{}.{:?}.tmp",
                MANIFEST_FILENAME,
                std::thread::current().id()
            ));
            if let Ok(serialized) = serde_json::to_vec_pretty(&root) {
                if fs::write(&temp, &serialized).is_ok() {
                    for attempt in 0..5 {
                        match fs::rename(&temp, &manifest_file) {
                            Ok(()) => return added,
                            Err(_) if attempt < 4 => {
                                std::thread::sleep(std::time::Duration::from_millis(
                                    10 * (attempt + 1),
                                ));
                            }
                            Err(_) => {
                                let _ = fs::remove_file(&temp);
                                return 0;
                            }
                        }
                    }
                }
            }
            0
        })
        .sum();
    written
}

fn url_stem_token(url_str: &str) -> Vec<String> {
    let mut tokens = Vec::new();
    let Ok(parsed) = Url::parse(url_str.trim()) else {
        return tokens;
    };
    let path = parsed.path();
    let trimmed = path.trim_matches('/');
    if trimmed.is_empty() {
        return tokens;
    }
    let last_seg = trimmed.rsplit('/').next().unwrap_or("");
    let stem = match last_seg.rsplit_once('.') {
        Some((s, _)) => s,
        None => last_seg,
    };
    let stem_low = stem.to_ascii_lowercase();
    const GENERIC: [&str; 15] = [
        "video",
        "image",
        "img",
        "media",
        "index",
        "original",
        "stream",
        "playlist",
        "master",
        "audio",
        "thumbnail",
        "thumb",
        "preview",
        "avatar",
        "videoplayback",
    ];
    if stem_low.len() >= 10 && !GENERIC.contains(&stem_low.as_str()) {
        tokens.push(format!("stem:{stem_low}"));
    }
    if trimmed.len() >= 12 {
        let host = parsed.host_str().unwrap_or("").to_ascii_lowercase();
        tokens.push(format!("path:{host}:{trimmed}"));
    }
    tokens
}

pub fn quick_manifest_url_lookup(root: &Path, candidate_urls: &[String]) -> HashSet<String> {
    let mut hits = HashSet::new();
    if !root.is_dir() || candidate_urls.is_empty() {
        return hits;
    }
    let dirs = discover_manifest_dirs(root, 5);
    let wanted_urls: HashSet<&str> = candidate_urls.iter().map(|s| s.as_str()).collect();
    let matched_list: Vec<Vec<String>> = dirs
        .par_iter()
        .map(|d| {
            let mut local_hits = Vec::new();
            let Ok(bytes) = fs::read(d.join(MANIFEST_FILENAME)) else {
                return local_hits;
            };
            let Ok(val) = serde_json::from_slice::<Value>(&bytes) else {
                return local_hits;
            };
            let Some(items) = val.get("items").and_then(|v| v.as_object()) else {
                return local_hits;
            };
            for entry in items.values() {
                if let Some(orig) = entry.get("original_url").and_then(|x| x.as_str()) {
                    if wanted_urls.contains(orig) {
                        local_hits.push(orig.to_string());
                    }
                }
            }
            local_hits
        })
        .collect();
    for v in matched_list {
        hits.extend(v);
    }
    let _ = url_stem_token;
    hits
}
