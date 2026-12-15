use std::path::Path;

use image::imageops::{crop_imm, resize, rotate180, rotate270, rotate90, FilterType};
use image::GrayImage;

use super::candidate_index::ParsedAssetSignals;
use super::image_hash::decode_image_safe;
use super::{AssetFingerprintInput, MatchEdge};

#[inline]
pub fn hamming_u64(a: u64, b: u64) -> u32 {
    (a ^ b).count_ones()
}

#[inline]
pub fn hamming_pdq(a: &[u64; 4], b: &[u64; 4]) -> u32 {
    (a[0] ^ b[0]).count_ones()
        + (a[1] ^ b[1]).count_ones()
        + (a[2] ^ b[2]).count_ones()
        + (a[3] ^ b[3]).count_ones()
}

pub fn histogram_intersection(a: &[f32], b: &[f32]) -> f64 {
    if a.is_empty() || a.len() != b.len() {
        return 0.5;
    }
    let mut inter = 0.0f64;
    for (x, y) in a.iter().zip(b.iter()) {
        inter += (*x).min(*y) as f64;
    }
    inter.clamp(0.0, 1.0)
}

/// Compute 16-block (4x4 grid of 16x16 tiles over 64x64 grayscale) local SSIM:
/// returns `(mean_ssim, p25_ssim)` so localized watermarks/captions cannot defeat global
/// structure, while different scenes/poses sharing a background drop across blocks.
fn compute_windowed_ssim_64(a: &GrayImage, b: &GrayImage) -> (f64, f64) {
    let ga = resize(a, 64, 64, FilterType::Triangle);
    let gb = resize(b, 64, 64, FilterType::Triangle);
    let ra = ga.as_raw();
    let rb = gb.as_raw();
    let c1 = (0.01f64 * 255.0).powi(2);
    let c2 = (0.03f64 * 255.0).powi(2);
    let n = 256.0;

    let mut scores = Vec::with_capacity(16);
    for by in 0..4usize {
        for bx in 0..4usize {
            let mut mean_a = 0.0;
            let mut mean_b = 0.0;
            for dy in 0..16usize {
                let row = (by * 16 + dy) * 64 + (bx * 16);
                for dx in 0..16usize {
                    mean_a += ra[row + dx] as f64;
                    mean_b += rb[row + dx] as f64;
                }
            }
            mean_a /= n;
            mean_b /= n;

            let mut var_a = 0.0;
            let mut var_b = 0.0;
            let mut cov_ab = 0.0;
            for dy in 0..16usize {
                let row = (by * 16 + dy) * 64 + (bx * 16);
                for dx in 0..16usize {
                    let da = ra[row + dx] as f64 - mean_a;
                    let db = rb[row + dx] as f64 - mean_b;
                    var_a += da * da;
                    var_b += db * db;
                    cov_ab += da * db;
                }
            }
            var_a /= n - 1.0;
            var_b /= n - 1.0;
            cov_ab /= n - 1.0;

            let num = (2.0 * mean_a * mean_b + c1) * (2.0 * cov_ab + c2);
            let den = (mean_a * mean_a + mean_b * mean_b + c1) * (var_a + var_b + c2);
            let ssim = if den <= 1e-9 {
                1.0
            } else {
                (num / den).clamp(-1.0, 1.0)
            };
            scores.push(ssim);
        }
    }

    scores.sort_by(|x, y| x.total_cmp(y));
    let mean_ssim = scores.iter().sum::<f64>() / scores.len() as f64;
    let p25_ssim = scores[3];
    (mean_ssim, p25_ssim)
}

#[derive(Debug, Clone, Copy)]
struct DiskSsimStats {
    global_mean: f64,
    global_p25: f64,
    center_mean: f64,
    rot_mean: f64,
}

/// Verify structural alignment on disk across global, center-72% crop, and 90/180/270 rotations.
fn verify_disk_ssim(
    a_path: Option<&str>,
    b_path: Option<&str>,
    rot_hint: Option<u16>,
    is_crop_hint: bool,
) -> Option<DiskSsimStats> {
    let pa = Path::new(a_path?);
    let pb = Path::new(b_path?);
    let ga = decode_image_safe(pa).ok()?.to_luma8();
    let gb = decode_image_safe(pb).ok()?.to_luma8();

    let (global_mean, global_p25) = compute_windowed_ssim_64(&ga, &gb);

    let rot_mean = match rot_hint {
        Some(90) => compute_windowed_ssim_64(&ga, &rotate90(&gb))
            .0
            .max(compute_windowed_ssim_64(&ga, &rotate270(&gb)).0),
        Some(180) => compute_windowed_ssim_64(&ga, &rotate180(&gb)).0,
        Some(270) => compute_windowed_ssim_64(&ga, &rotate270(&gb))
            .0
            .max(compute_windowed_ssim_64(&ga, &rotate90(&gb)).0),
        _ => global_mean,
    };

    let mut center_mean = global_mean;
    if is_crop_hint || global_mean < 0.78 {
        let (wa, ha) = ga.dimensions();
        let (wb, hb) = gb.dimensions();
        let ca = crop_imm(
            &ga,
            (wa as f32 * 0.14) as u32,
            (ha as f32 * 0.14) as u32,
            ((wa as f32 * 0.72) as u32).max(8),
            ((ha as f32 * 0.72) as u32).max(8),
        )
        .to_image();
        let cb = crop_imm(
            &gb,
            (wb as f32 * 0.14) as u32,
            (hb as f32 * 0.14) as u32,
            ((wb as f32 * 0.72) as u32).max(8),
            ((hb as f32 * 0.72) as u32).max(8),
        )
        .to_image();
        center_mean = center_mean
            .max(compute_windowed_ssim_64(&ca, &gb).0)
            .max(compute_windowed_ssim_64(&ga, &cb).0)
            .max(compute_windowed_ssim_64(&ca, &cb).0);
    }

    Some(DiskSsimStats {
        global_mean,
        global_p25,
        center_mean,
        rot_mean,
    })
}

/// Decode an image file into a 12x12 grayscale luma vector (144 bytes) matching
/// video frame `luma_12x12` layout for cross-media still-video verification.
pub fn load_luma_12x12_from_disk(abs_path: &str) -> Option<Vec<u8>> {
    let p = Path::new(abs_path);
    if !p.is_file() {
        return None;
    }
    let img = decode_image_safe(p).ok()?;
    let small = resize(&img.to_luma8(), 12, 12, FilterType::Triangle);
    Some(small.into_raw())
}

/// Evaluate one image pair and return `Some(MatchEdge)` if verified as duplicate.
pub fn verify_image_pair(
    a_idx: usize,
    b_idx: usize,
    a: &AssetFingerprintInput,
    b: &AssetFingerprintInput,
    sa: &ParsedAssetSignals,
    sb: &ParsedAssetSignals,
    verify_ssim_on_disk: bool,
) -> Option<MatchEdge> {
    if !a.exact_blake3.is_empty() && a.exact_blake3 == b.exact_blake3 {
        return Some(MatchEdge {
            a_idx,
            b_idx,
            a_id: a.asset_id.clone(),
            b_id: b.asset_id.clone(),
            match_kind: "exact".to_string(),
            similarity_score: 1.0,
            match_reason: "Byte-identical file (BLAKE3)".to_string(),
            overlap_seconds: None,
            overlap_coverage: None,
        });
    }

    if let (Some(pa), Some(pb)) = (a.decoded_pixel_blake3.as_deref(), b.decoded_pixel_blake3.as_deref()) {
        if !pa.is_empty() && pa == pb {
            return Some(MatchEdge {
                a_idx,
                b_idx,
                a_id: a.asset_id.clone(),
                b_id: b.asset_id.clone(),
                match_kind: "exact".to_string(),
                similarity_score: 1.0,
                match_reason: "Identical decoded pixels (EXIF/container difference)".to_string(),
                overlap_seconds: None,
                overlap_coverage: None,
            });
        }
    }

    let pdq_sim = match (sa.pdq.as_ref(), sb.pdq.as_ref()) {
        (Some(pa), Some(pb)) => 1.0 - (hamming_pdq(pa, pb) as f64 / 256.0),
        _ => 0.0,
    };
    let phash_sim = match (sa.phash, sb.phash) {
        (Some(pa), Some(pb)) => 1.0 - (hamming_u64(pa, pb) as f64 / 64.0),
        _ => 0.0,
    };
    let dhash_sim = match (sa.dhash, sb.dhash) {
        (Some(da), Some(db)) => 1.0 - (hamming_u64(da, db) as f64 / 64.0),
        _ => 0.0,
    };
    let color_sim = histogram_intersection(&a.color_hist, &b.color_hist);

    // Check center-72% / quadrant crop match
    let mut crop_best = 0.0f64;
    if let (Some(pa), Some(cb)) = (sa.phash, sb.crop_center) {
        crop_best = crop_best.max(1.0 - (hamming_u64(pa, cb) as f64 / 64.0));
    }
    if let (Some(ca), Some(pb)) = (sa.crop_center, sb.phash) {
        crop_best = crop_best.max(1.0 - (hamming_u64(ca, pb) as f64 / 64.0));
    }
    if let (Some(ca), Some(cb)) = (sa.crop_center, sb.crop_center) {
        crop_best = crop_best.max(1.0 - (hamming_u64(ca, cb) as f64 / 64.0));
    }
    for qb in sb.crop_quadrants.iter().flatten() {
        if let Some(pa) = sa.phash {
            crop_best = crop_best.max(1.0 - (hamming_u64(pa, *qb) as f64 / 64.0));
        }
    }
    for qa in sa.crop_quadrants.iter().flatten() {
        if let Some(pb) = sb.phash {
            crop_best = crop_best.max(1.0 - (hamming_u64(*qa, pb) as f64 / 64.0));
        }
    }

    // Check dihedral rotations
    let mut rot_best = 0.0f64;
    let mut rot_deg: Option<u16> = None;
    let degs = [90u16, 180u16, 270u16];
    if let Some(pa) = sa.phash {
        for (idx, rb) in sb.rotations.iter().enumerate() {
            if let Some(rhash) = rb {
                let s = 1.0 - (hamming_u64(pa, *rhash) as f64 / 64.0);
                if s > rot_best {
                    rot_best = s;
                    rot_deg = Some(degs[idx]);
                }
            }
        }
    }
    if let Some(pb) = sb.phash {
        for (idx, ra) in sa.rotations.iter().enumerate() {
            if let Some(rhash) = ra {
                let s = 1.0 - (hamming_u64(*rhash, pb) as f64 / 64.0);
                if s > rot_best {
                    rot_best = s;
                    rot_deg = Some(degs[idx]);
                }
            }
        }
    }

    let global_composite = 0.50 * pdq_sim + 0.30 * phash_sim + 0.20 * dhash_sim;
    let is_global_cand = pdq_sim >= 0.86 || (phash_sim >= 0.88 && dhash_sim >= 0.84);
    let is_crop_cand = crop_best >= 0.89 && color_sim >= 0.52;
    let is_rot_cand = rot_best >= 0.91 && color_sim >= 0.60;

    if !(is_global_cand || is_crop_cand || is_rot_cand) {
        return None;
    }

    // Perform aligned windowed SSIM verification when source images exist on disk
    let ssim_stats = if verify_ssim_on_disk {
        verify_disk_ssim(
            a.abs_path.as_deref(),
            b.abs_path.as_deref(),
            if rot_best > global_composite && rot_best >= 0.91 {
                rot_deg
            } else {
                None
            },
            is_crop_cand && !is_global_cand,
        )
    } else {
        None
    };

    let ssim_best = ssim_stats.map(|s| s.global_mean.max(s.center_mean).max(s.rot_mean));

    // Strict accuracy-first SSIM enforcement (prevents unrelated "random pic" matches)
    let passed = if let Some(s) = ssim_stats {
        let global_ok = is_global_cand
            && s.global_mean >= 0.74
            && (s.global_p25 >= 0.50 || s.center_mean >= 0.78);
        let crop_ok = is_crop_cand && s.center_mean >= 0.78;
        let rot_ok = is_rot_cand && s.rot_mean >= 0.82;
        global_ok || crop_ok || rot_ok
    } else {
        pdq_sim >= 0.91 || (phash_sim >= 0.93 && dhash_sim >= 0.90 && color_sim >= 0.72)
    };

    if !passed {
        return None;
    }

    let best_score = if let Some(ssim) = ssim_best {
        (0.55 * global_composite.max(crop_best).max(rot_best) + 0.35 * ssim + 0.10 * color_sim)
            .clamp(0.0, 0.999)
    } else {
        (0.85 * global_composite.max(crop_best).max(rot_best) + 0.15 * color_sim).clamp(0.0, 0.995)
    };

    let reason = if rot_best >= 0.90 && rot_best > global_composite + 0.04 {
        format!(
            "Rotated {}° visual match (rot {:.0}%{})",
            rot_deg.unwrap_or(90),
            rot_best * 100.0,
            ssim_best
                .map(|s| format!(", SSIM {:.2}", s))
                .unwrap_or_default()
        )
    } else if is_crop_cand && crop_best > global_composite + 0.04 {
        format!(
            "Crop/watermark/caption resilient match (region {:.0}%{})",
            crop_best * 100.0,
            ssim_best
                .map(|s| format!(", SSIM {:.2}", s))
                .unwrap_or_default()
        )
    } else {
        format!(
            "Perceptual match (PDQ {:.0}%, pHash {:.0}%{})",
            pdq_sim * 100.0,
            phash_sim * 100.0,
            ssim_best
                .map(|s| format!(", SSIM {:.2}", s))
                .unwrap_or_default()
        )
    };

    Some(MatchEdge {
        a_idx,
        b_idx,
        a_id: a.asset_id.clone(),
        b_id: b.asset_id.clone(),
        match_kind: "visual".to_string(),
        similarity_score: (best_score * 1000.0).round() / 1000.0,
        match_reason: reason,
        overlap_seconds: None,
        overlap_coverage: None,
    })
}
