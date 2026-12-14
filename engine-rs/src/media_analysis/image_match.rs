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

/// Structural Similarity (SSIM) over aligned 32x32 grayscale blocks.
fn compute_ssim_32x32(a: &GrayImage, b: &GrayImage) -> f64 {
    let ga = resize(a, 32, 32, FilterType::Triangle);
    let gb = resize(b, 32, 32, FilterType::Triangle);
    let ra = ga.as_raw();
    let rb = gb.as_raw();
    let n = (32 * 32) as f64;

    let mut mean_a = 0.0;
    let mut mean_b = 0.0;
    for i in 0..1024 {
        mean_a += ra[i] as f64;
        mean_b += rb[i] as f64;
    }
    mean_a /= n;
    mean_b /= n;

    let mut var_a = 0.0;
    let mut var_b = 0.0;
    let mut cov_ab = 0.0;
    for i in 0..1024 {
        let da = ra[i] as f64 - mean_a;
        let db = rb[i] as f64 - mean_b;
        var_a += da * da;
        var_b += db * db;
        cov_ab += da * db;
    }
    var_a /= n - 1.0;
    var_b /= n - 1.0;
    cov_ab /= n - 1.0;

    let c1 = (0.01f64 * 255.0).powi(2);
    let c2 = (0.03f64 * 255.0).powi(2);
    let num = (2.0 * mean_a * mean_b + c1) * (2.0 * cov_ab + c2);
    let den = (mean_a * mean_a + mean_b * mean_b + c1) * (var_a + var_b + c2);
    if den <= 1e-9 {
        1.0
    } else {
        (num / den).clamp(-1.0, 1.0)
    }
}

/// Verify structural alignment on disk across global, center-crop (72% vs full / 72% vs 72%),
/// and 90/180/270 rotations when perceptual hash mode suggests crop or rotation.
fn verify_disk_ssim(
    a_path: Option<&str>,
    b_path: Option<&str>,
    rot_hint: Option<u16>,
    is_crop_hint: bool,
) -> Option<f64> {
    let pa = Path::new(a_path?);
    let pb = Path::new(b_path?);
    let ga = decode_image_safe(pa).ok()?.to_luma8();
    let gb = decode_image_safe(pb).ok()?.to_luma8();

    let mut best = match rot_hint {
        Some(90) => compute_ssim_32x32(&ga, &rotate90(&gb))
            .max(compute_ssim_32x32(&ga, &rotate270(&gb))),
        Some(180) => compute_ssim_32x32(&ga, &rotate180(&gb)),
        Some(270) => compute_ssim_32x32(&ga, &rotate270(&gb))
            .max(compute_ssim_32x32(&ga, &rotate90(&gb))),
        _ => compute_ssim_32x32(&ga, &gb),
    };

    if is_crop_hint || best < 0.70 {
        // Test center 72% crops against whole & against each other (removes borders/captions/watermarks)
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
        best = best
            .max(compute_ssim_32x32(&ca, &gb))
            .max(compute_ssim_32x32(&ga, &cb))
            .max(compute_ssim_32x32(&ca, &cb));
    }

    Some(best)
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
    let is_global_cand = pdq_sim >= 0.85 || (phash_sim >= 0.86 && dhash_sim >= 0.82);
    let is_crop_cand = crop_best >= 0.88 && color_sim >= 0.48;
    let is_rot_cand = rot_best >= 0.88 && color_sim >= 0.55;

    if !(is_global_cand || is_crop_cand || is_rot_cand) {
        return None;
    }

    // Perform aligned structural SSIM verification when source images exist on disk
    let ssim_opt = if verify_ssim_on_disk {
        verify_disk_ssim(
            a.abs_path.as_deref(),
            b.abs_path.as_deref(),
            if rot_best > global_composite && rot_best >= 0.88 {
                rot_deg
            } else {
                None
            },
            is_crop_cand && !is_global_cand,
        )
    } else {
        None
    };

    if let Some(ssim) = ssim_opt {
        // Guard against false positives (different photos of same person / similar background):
        // True modified duplicates keep strong SSIM unless aggressively inverted; weak SSIM with weak PDQ rejects.
        if ssim < 0.45 && pdq_sim < 0.90 && crop_best < 0.92 {
            return None;
        }
        if ssim < 0.32 {
            return None;
        }
    }

    let best_score = if let Some(ssim) = ssim_opt {
        (0.55 * global_composite.max(crop_best).max(rot_best) + 0.35 * ssim + 0.10 * color_sim)
            .clamp(0.0, 0.999)
    } else {
        (0.85 * global_composite.max(crop_best).max(rot_best) + 0.15 * color_sim).clamp(0.0, 0.995)
    };

    // High confidence threshold calibrated to the ~95% visual similarity policy while preserving crop/watermark recall
    let passed = if let Some(ssim) = ssim_opt {
        (is_global_cand && (ssim >= 0.62 || pdq_sim >= 0.88))
            || (is_crop_cand && ssim >= 0.60)
            || (is_rot_cand && ssim >= 0.62)
    } else {
        best_score >= 0.85
    };

    if !passed {
        return None;
    }

    let reason = if rot_best >= 0.88 && rot_best > global_composite + 0.04 {
        format!(
            "Rotated {}° visual match (rot {:.0}%{})",
            rot_deg.unwrap_or(90),
            rot_best * 100.0,
            ssim_opt
                .map(|s| format!(", SSIM {:.2}", s))
                .unwrap_or_default()
        )
    } else if is_crop_cand && crop_best > global_composite + 0.04 {
        format!(
            "Crop/watermark/caption resilient match (region {:.0}%{})",
            crop_best * 100.0,
            ssim_opt
                .map(|s| format!(", SSIM {:.2}", s))
                .unwrap_or_default()
        )
    } else {
        format!(
            "Perceptual match (PDQ {:.0}%, pHash {:.0}%{})",
            pdq_sim * 100.0,
            phash_sim * 100.0,
            ssim_opt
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
