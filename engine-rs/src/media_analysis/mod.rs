//! High-performance local media indexing, fingerprinting, candidate indexing,
//! visual/temporal duplicate verification, grouping, and advisory quality scoring.

pub mod candidate_index;
pub mod exact_hash;
pub mod grouping;
pub mod image_hash;
pub mod image_match;
pub mod quality;
pub mod scanner;
pub mod video_match;

use serde::{Deserialize, Serialize};

pub const SC_ALGO_VERSION: u32 = 3;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SourceDirSpec {
    pub source_id: String,
    pub platform: String,
    pub relative_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScannedMediaEntry {
    pub source_id: Option<String>,
    pub origin: String,
    pub platform: String,
    pub relative_path: String,
    pub filename: String,
    pub media_type: String,
    pub extension: String,
    pub file_size: u64,
    pub mtime_ns: i64,
    pub readable: bool,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct VideoFrameFingerprint {
    pub t: f64,
    pub phash_64: String,
    pub dhash_64: String,
    pub center_phash_64: String,
    #[serde(default)]
    pub flip_phash_64: String,
    #[serde(default)]
    pub pdq_256: String,
    #[serde(default)]
    pub luma_12x12: String,
    #[serde(default)]
    pub color_16: Vec<u8>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ImageAnalysisInput {
    pub asset_id: String,
    pub abs_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ImageAnalysisOutput {
    pub asset_id: String,
    pub ok: bool,
    pub error: Option<String>,
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub sharpness_score: Option<f64>,
    pub exact_blake3: String,
    pub decoded_pixel_blake3: Option<String>,
    pub phash_64: Option<String>,
    pub dhash_64: Option<String>,
    pub pdq_256: Option<String>,
    pub region_hashes: Vec<String>,
    pub color_hist: Vec<f32>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HashFileResult {
    pub asset_id: String,
    pub ok: bool,
    pub exact_blake3: String,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AssetFingerprintInput {
    pub asset_id: String,
    pub origin: String,
    pub platform: String,
    pub relative_path: String,
    pub abs_path: Option<String>,
    pub filename: String,
    pub media_type: String,
    pub extension: String,
    pub file_size: u64,
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub duration_seconds: Option<f64>,
    pub fps: Option<f64>,
    pub bitrate_bps: Option<u64>,
    pub has_audio: bool,
    pub sharpness_score: Option<f64>,
    pub exact_blake3: String,
    pub decoded_pixel_blake3: Option<String>,
    pub phash_64: Option<String>,
    pub dhash_64: Option<String>,
    pub pdq_256: Option<String>,
    #[serde(default)]
    pub region_hashes: Vec<String>,
    #[serde(default)]
    pub color_hist: Vec<f32>,
    #[serde(default)]
    pub video_frames: Vec<VideoFrameFingerprint>,
    /// Whether this asset is newly added/re-analyzed and needs comparison against the pool.
    #[serde(default = "default_true")]
    pub is_query: bool,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MatchEdge {
    pub a_idx: usize,
    pub b_idx: usize,
    pub a_id: String,
    pub b_id: String,
    pub match_kind: String, // "exact" | "visual" | "partial_overlap"
    pub similarity_score: f64,
    pub match_reason: String,
    pub overlap_seconds: Option<f64>,
    pub overlap_coverage: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DuplicateMemberOut {
    pub asset_id: String,
    pub is_existing_collection: bool,
    pub similarity_score: f64,
    pub match_kind: String,
    pub match_reason: String,
    pub overlap_seconds: Option<f64>,
    pub overlap_coverage: Option<f64>,
    pub quality_score: f64,
    pub quality_notes: String,
    pub is_recommended: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DuplicateGroupOut {
    pub media_type: String,
    pub match_kind: String,
    pub confidence: f64,
    pub summary_reason: String,
    pub recommended_asset_id: Option<String>,
    pub recommendation_reason: String,
    pub members: Vec<DuplicateMemberOut>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DuplicateDetectionRequest {
    pub assets: Vec<AssetFingerprintInput>,
    #[serde(default)]
    pub suppressed_pairs: Vec<String>,
    #[serde(default)]
    pub verify_ssim_on_disk: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DuplicateDetectionResponse {
    pub groups: Vec<DuplicateGroupOut>,
    pub duplicate_asset_ids: Vec<String>,
    pub candidate_pairs_evaluated: usize,
}

/// Choose a conservative Rayon thread pool cap that avoids oversubscribing Python/Electron/FFmpeg.
pub fn bounded_rayon_pool() -> Result<rayon::ThreadPool, String> {
    let hw = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4);
    let workers = (hw.saturating_sub(2)).clamp(2, 6);
    rayon::ThreadPoolBuilder::new()
        .num_threads(workers)
        .build()
        .map_err(|e| format!("Failed to build Rayon worker pool: {e}"))
}

pub fn normalized_pair_key(a: &str, b: &str) -> String {
    if a <= b {
        format!("{a}::{b}")
    } else {
        format!("{b}::{a}")
    }
}

/// Run indexed candidate generation, bounded-Rayon parallel perceptual/temporal verification,
/// and consistency-checked duplicate grouping across incoming and existing collection assets.
pub fn detect_duplicates(req: DuplicateDetectionRequest) -> Result<DuplicateDetectionResponse, String> {
    use std::collections::HashSet;
    use rayon::prelude::*;

    if req.assets.len() < 2 {
        return Ok(DuplicateDetectionResponse {
            groups: Vec::new(),
            duplicate_asset_ids: Vec::new(),
            candidate_pairs_evaluated: 0,
        });
    }

    let suppressed: HashSet<String> = req.suppressed_pairs.into_iter().collect();
    let pool = bounded_rayon_pool()?;

    let signals: Vec<candidate_index::ParsedAssetSignals> = pool.install(|| {
        req.assets
            .par_iter()
            .map(candidate_index::parse_asset_signals)
            .collect()
    });

    let candidates =
        candidate_index::generate_candidate_pairs(&req.assets, &signals, &suppressed, &pool);
    let candidate_pairs_evaluated = candidates.len();
    let thumb_cache = image_match::GrayThumbCache::new();

    let edges: Vec<MatchEdge> = pool.install(|| {
        candidates
            .into_par_iter()
            .filter_map(|(a_idx, b_idx)| {
                let a = &req.assets[a_idx];
                let b = &req.assets[b_idx];
                let sa = &signals[a_idx];
                let sb = &signals[b_idx];
                if a.media_type == "image" && b.media_type == "image" {
                    image_match::verify_image_pair(
                        a_idx,
                        b_idx,
                        a,
                        b,
                        sa,
                        sb,
                        req.verify_ssim_on_disk,
                        &thumb_cache,
                    )
                } else if a.media_type == "video" && b.media_type == "video" {
                    video_match::verify_video_pair(a_idx, b_idx, a, b, sa, sb)
                } else {
                    video_match::verify_still_video_vs_photo(
                        a_idx,
                        b_idx,
                        a,
                        b,
                        sa,
                        sb,
                        req.verify_ssim_on_disk,
                        &thumb_cache,
                    )
                }
            })
            .collect()
    });

    let groups = grouping::build_duplicate_groups(&req.assets, &edges);
    let mut dup_ids: HashSet<String> = HashSet::new();
    for g in &groups {
        for m in &g.members {
            dup_ids.insert(m.asset_id.clone());
        }
    }

    Ok(DuplicateDetectionResponse {
        groups,
        duplicate_asset_ids: dup_ids.into_iter().collect(),
        candidate_pairs_evaluated,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{ImageBuffer, Rgb};
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(name: &str) -> std::path::PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let p = std::env::temp_dir().join(format!("xaku_sc_test_{name}_{nanos}"));
        fs::create_dir_all(&p).unwrap();
        p
    }

    fn make_patterned_rgb(w: u32, h: u32, seed: u32) -> ImageBuffer<Rgb<u8>, Vec<u8>> {
        ImageBuffer::from_fn(w, h, |x, y| {
            let fx = (x as f32 / w as f32) * 6.0;
            let fy = (y as f32 / h as f32) * 6.0;
            let r = (((fx + seed as f32 * 0.7).sin() * 0.5 + 0.5) * 230.0) as u8;
            let g = (((fy * 1.3 + fx * 0.4).cos() * 0.5 + 0.5) * 230.0) as u8;
            let b = ((((x ^ y) + seed * 17) % 240) as u8).saturating_add(10);
            Rgb([r, g, b])
        })
    }

    fn output_to_input(
        out: ImageAnalysisOutput,
        id: &str,
        origin: &str,
        platform: &str,
        abs: &str,
        ext: &str,
        size: u64,
        is_query: bool,
    ) -> AssetFingerprintInput {
        AssetFingerprintInput {
            asset_id: id.to_string(),
            origin: origin.to_string(),
            platform: platform.to_string(),
            relative_path: abs.to_string(),
            abs_path: Some(abs.to_string()),
            filename: format!("{id}.{ext}"),
            media_type: "image".to_string(),
            extension: ext.to_string(),
            file_size: size,
            width: out.width,
            height: out.height,
            duration_seconds: None,
            fps: None,
            bitrate_bps: None,
            has_audio: false,
            sharpness_score: out.sharpness_score,
            exact_blake3: out.exact_blake3,
            decoded_pixel_blake3: out.decoded_pixel_blake3,
            phash_64: out.phash_64,
            dhash_64: out.dhash_64,
            pdq_256: out.pdq_256,
            region_hashes: out.region_hashes,
            color_hist: out.color_hist,
            video_frames: Vec::new(),
            is_query,
        }
    }

    #[test]
    fn scanner_excludes_collections_root_and_detects_images_and_recompressed_dups() {
        let root = temp_dir("img_dup");
        let fb = root.join("Facebook").join("creator");
        let ig = root.join("Instagram").join("creator");
        let cols = root.join("Collections").join("RealName").join("images");
        fs::create_dir_all(&fb).unwrap();
        fs::create_dir_all(&ig).unwrap();
        fs::create_dir_all(&cols).unwrap();

        let img_a = make_patterned_rgb(320, 240, 3);
        let p_fb_orig = fb.join("photo_orig.png");
        img_a.save(&p_fb_orig).unwrap();

        // Resized & JPEG recompressed cross-platform copy
        let img_resized = image::imageops::resize(&img_a, 240, 180, image::imageops::FilterType::CatmullRom);
        let p_ig_jpg = ig.join("photo_repost.jpg");
        img_resized.save(&p_ig_jpg).unwrap();

        // Distinct unrelated image
        let img_b = make_patterned_rgb(320, 240, 99);
        let p_distinct = ig.join("distinct.png");
        img_b.save(&p_distinct).unwrap();

        // Put a dummy file inside Collections root — must NEVER be scanned as source!
        img_a.save(cols.join("Col_img_0001.png")).unwrap();

        let scanned = scanner::enumerate_media_files(
            root.to_str().unwrap(),
            &[
                SourceDirSpec {
                    source_id: "s1".to_string(),
                    platform: "Facebook".to_string(),
                    relative_path: "Facebook/creator".to_string(),
                },
                SourceDirSpec {
                    source_id: "s2".to_string(),
                    platform: "Instagram".to_string(),
                    relative_path: "Instagram/creator".to_string(),
                },
                SourceDirSpec {
                    source_id: "bad".to_string(),
                    platform: "Collections".to_string(),
                    relative_path: "Collections/RealName".to_string(),
                },
            ],
            None,
        )
        .unwrap();
        assert_eq!(scanned.len(), 3);

        let a_fb = image_hash::analyze_single_image("a1".into(), p_fb_orig.to_string_lossy().into());
        let a_ig = image_hash::analyze_single_image("a2".into(), p_ig_jpg.to_string_lossy().into());
        let a_un = image_hash::analyze_single_image("a3".into(), p_distinct.to_string_lossy().into());

        let resp = detect_duplicates(DuplicateDetectionRequest {
            assets: vec![
                output_to_input(a_fb, "a1", "source", "Facebook", &p_fb_orig.to_string_lossy(), "png", fs::metadata(&p_fb_orig).unwrap().len(), true),
                output_to_input(a_ig, "a2", "source", "Instagram", &p_ig_jpg.to_string_lossy(), "jpg", fs::metadata(&p_ig_jpg).unwrap().len(), true),
                output_to_input(a_un, "a3", "source", "Instagram", &p_distinct.to_string_lossy(), "png", fs::metadata(&p_distinct).unwrap().len(), true),
            ],
            suppressed_pairs: vec![],
            verify_ssim_on_disk: true,
        })
        .unwrap();

        assert_eq!(resp.groups.len(), 1);
        assert_eq!(resp.groups[0].members.len(), 2);
        assert_eq!(resp.groups[0].recommended_asset_id.as_deref(), Some("a1"));
        assert!(!resp.duplicate_asset_ids.contains(&"a3".to_string()));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn incremental_query_flag_prevents_old_existing_vs_existing_recheck() {
        let p_root = temp_dir("inc_flag");
        let img = make_patterned_rgb(200, 200, 7);
        let p1 = p_root.join("c1.png");
        let p2 = p_root.join("c2.png");
        img.save(&p1).unwrap();
        img.save(&p2).unwrap();

        let o1 = image_hash::analyze_single_image("c1".into(), p1.to_string_lossy().into());
        let o2 = image_hash::analyze_single_image("c2".into(), p2.to_string_lossy().into());

        let resp = detect_duplicates(DuplicateDetectionRequest {
            assets: vec![
                output_to_input(o1, "c1", "collection", "Collection", &p1.to_string_lossy(), "png", 1000, false),
                output_to_input(o2, "c2", "collection", "Collection", &p2.to_string_lossy(), "png", 1000, false),
            ],
            suppressed_pairs: vec![],
            verify_ssim_on_disk: false,
        })
        .unwrap();
        assert_eq!(resp.groups.len(), 0);
        assert_eq!(resp.candidate_pairs_evaluated, 0);

        let _ = fs::remove_dir_all(&p_root);
    }

    #[test]
    fn video_partial_overlap_is_distinguished_from_full_visual_duplicate() {
        // Construct two videos sharing 6 consecutive 1-second frames out of 20s vs 6s clip
        let mut full_frames = Vec::new();
        let mut clip_frames = Vec::new();
        for sec in 0..20 {
            let p_u64 = 0x1000_0000_0000_0001u64.wrapping_mul((sec + 1) as u64);
            let fp = VideoFrameFingerprint {
                t: sec as f64,
                phash_64: image_hash::u64_to_hex(p_u64),
                dhash_64: image_hash::u64_to_hex(p_u64 ^ 0x0F0F_0F0F_0F0F_0F0F),
                center_phash_64: image_hash::u64_to_hex(p_u64),
                flip_phash_64: String::new(),
                pdq_256: String::new(),
                luma_12x12: String::new(),
                color_16: Vec::new(),
            };
            full_frames.push(fp.clone());
            if (5..=10).contains(&sec) {
                clip_frames.push(VideoFrameFingerprint {
                    t: (sec - 5) as f64,
                    ..fp
                });
            }
        }

        let v_full = AssetFingerprintInput {
            asset_id: "vf".into(),
            origin: "collection".into(),
            platform: "YouTube".into(),
            relative_path: "YouTube/full.mp4".into(),
            abs_path: None,
            filename: "full.mp4".into(),
            media_type: "video".into(),
            extension: "mp4".into(),
            file_size: 50_000_000,
            width: Some(1920),
            height: Some(1080),
            duration_seconds: Some(20.0),
            fps: Some(30.0),
            bitrate_bps: Some(8_000_000),
            has_audio: true,
            sharpness_score: None,
            exact_blake3: "fullhash".into(),
            decoded_pixel_blake3: None,
            phash_64: None,
            dhash_64: None,
            pdq_256: None,
            region_hashes: vec![],
            color_hist: vec![],
            video_frames: full_frames,
            is_query: false,
        };
        let v_clip = AssetFingerprintInput {
            asset_id: "vc".into(),
            origin: "source".into(),
            platform: "TikTok".into(),
            relative_path: "TikTok/clip.mp4".into(),
            abs_path: None,
            filename: "clip.mp4".into(),
            media_type: "video".into(),
            extension: "mp4".into(),
            file_size: 12_000_000,
            width: Some(1080),
            height: Some(1920),
            duration_seconds: Some(6.0),
            fps: Some(30.0),
            bitrate_bps: Some(3_000_000),
            has_audio: true,
            sharpness_score: None,
            exact_blake3: "cliphash".into(),
            decoded_pixel_blake3: None,
            phash_64: None,
            dhash_64: None,
            pdq_256: None,
            region_hashes: vec![],
            color_hist: vec![],
            video_frames: clip_frames,
            is_query: true,
        };

        let resp = detect_duplicates(DuplicateDetectionRequest {
            assets: vec![v_full, v_clip],
            suppressed_pairs: vec![],
            verify_ssim_on_disk: false,
        })
        .unwrap();

        assert_eq!(resp.groups.len(), 1);
        assert_eq!(resp.groups[0].match_kind, "partial_overlap");
        assert_eq!(resp.groups[0].recommended_asset_id.as_deref(), Some("vf"));
    }
}

