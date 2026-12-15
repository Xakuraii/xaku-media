use std::collections::HashMap;

use super::candidate_index::{ParsedAssetSignals, ParsedVideoFrame};
use super::image_match::{hamming_pdq, hamming_u64, load_luma_12x12_from_disk};
use super::{AssetFingerprintInput, MatchEdge};

#[inline]
fn patch_ssim_12x12(a: &[u8], b: &[u8], x0: usize, y0: usize, size: usize) -> f64 {
    let n = (size * size) as f64;
    let mut mean_a = 0.0;
    let mut mean_b = 0.0;
    for dy in 0..size {
        let off = (y0 + dy) * 12 + x0;
        for dx in 0..size {
            mean_a += a[off + dx] as f64;
            mean_b += b[off + dx] as f64;
        }
    }
    mean_a /= n;
    mean_b /= n;

    let mut var_a = 0.0;
    let mut var_b = 0.0;
    let mut cov_ab = 0.0;
    for dy in 0..size {
        let off = (y0 + dy) * 12 + x0;
        for dx in 0..size {
            let da = a[off + dx] as f64 - mean_a;
            let db = b[off + dx] as f64 - mean_b;
            var_a += da * da;
            var_b += db * db;
            cov_ab += da * db;
        }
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

fn color_16_similarity(a: &[u8], b: &[u8]) -> f64 {
    if a.len() != 16 || b.len() != 16 {
        return 0.75;
    }
    let mut l1 = 0u32;
    let mut total = 0u32;
    for (&x, &y) in a.iter().zip(b.iter()) {
        l1 += x.abs_diff(y) as u32;
        total += (x as u32) + (y as u32);
    }
    if total == 0 {
        return 1.0;
    }
    (1.0 - (l1 as f64 / total as f64)).clamp(0.0, 1.0)
}

/// Returns `(combined_score, ssim_opt)` if two sampled frames match reliably across
/// perceptual hashes, local spatial structure, and coarse color distribution.
fn verify_frame_match(a: &ParsedVideoFrame, b: &ParsedVideoFrame) -> Option<(f64, Option<f64>)> {
    let p_sim = 1.0 - (hamming_u64(a.phash, b.phash) as f64 / 64.0);
    let d_sim = 1.0 - (hamming_u64(a.dhash, b.dhash) as f64 / 64.0);
    let c_sim = 1.0 - (hamming_u64(a.center_phash, b.center_phash) as f64 / 64.0);

    // v2 multi-signal structural check when PDQ-256 + 12x12 luma patches are present
    if let (Some(pa), Some(pb)) = (a.pdq.as_ref(), b.pdq.as_ref()) {
        if a.luma_12x12.len() == 144 && b.luma_12x12.len() == 144 {
            let pdq_sim = 1.0 - (hamming_pdq(pa, pb) as f64 / 256.0);
            if pdq_sim < 0.72 && !(c_sim >= 0.86 && d_sim >= 0.84) {
                return None;
            }
            let s_tl = patch_ssim_12x12(&a.luma_12x12, &b.luma_12x12, 0, 0, 8);
            let s_tr = patch_ssim_12x12(&a.luma_12x12, &b.luma_12x12, 4, 0, 8);
            let s_bl = patch_ssim_12x12(&a.luma_12x12, &b.luma_12x12, 0, 4, 8);
            let s_br = patch_ssim_12x12(&a.luma_12x12, &b.luma_12x12, 4, 4, 8);
            let s_ctr = patch_ssim_12x12(&a.luma_12x12, &b.luma_12x12, 2, 2, 8);

            let mut patches = [s_tl, s_tr, s_bl, s_br];
            patches.sort_by(|x, y| x.total_cmp(y));
            // Drop worst corner patch (resilient to 1 watermark/logo corner)
            let mean_patch_ssim = (patches[1] + patches[2] + patches[3]) / 3.0;
            let color_sim = color_16_similarity(&a.color_16, &b.color_16);

            let structure_ok = mean_patch_ssim >= 0.82 && s_ctr >= 0.76;
            let color_ok = color_sim >= 0.60 || (pdq_sim >= 0.88 && mean_patch_ssim >= 0.86);
            if !(structure_ok && color_ok) {
                return None;
            }
            let structural_score = (0.5 * mean_patch_ssim + 0.5 * s_ctr).clamp(0.0, 1.0);
            let hash_score = pdq_sim.max(0.5 * c_sim + 0.5 * d_sim);
            let combined = 0.50 * structural_score + 0.35 * hash_score + 0.15 * color_sim;
            return Some((combined.clamp(0.0, 0.999), Some(structural_score)));
        }
    }

    // Legacy v1 metadata-only fallback (no 12x12 spatial patches) uses strict hash agreement
    if p_sim >= 0.90 && d_sim >= 0.88 {
        Some((0.5 * p_sim + 0.5 * d_sim, None))
    } else if c_sim >= 0.92 && d_sim >= 0.88 {
        Some((0.6 * c_sim + 0.4 * d_sim, None))
    } else {
        None
    }
}

/// Compare two videos temporally using offset-aligned frame sequence matching.
/// Distinguishes `exact`, full `visual` duplicates, and `partial_overlap` clips/edits.
pub fn verify_video_pair(
    a_idx: usize,
    b_idx: usize,
    a: &AssetFingerprintInput,
    b: &AssetFingerprintInput,
    sa: &ParsedAssetSignals,
    sb: &ParsedAssetSignals,
) -> Option<MatchEdge> {
    if !a.exact_blake3.is_empty() && a.exact_blake3 == b.exact_blake3 {
        let dur = a.duration_seconds.or(b.duration_seconds);
        return Some(MatchEdge {
            a_idx,
            b_idx,
            a_id: a.asset_id.clone(),
            b_id: b.asset_id.clone(),
            match_kind: "exact".to_string(),
            similarity_score: 1.0,
            match_reason: "Byte-identical video file (BLAKE3)".to_string(),
            overlap_seconds: dur,
            overlap_coverage: Some(1.0),
        });
    }

    let fa = &sa.video_frame_hashes;
    let fb = &sb.video_frame_hashes;
    if fa.is_empty() || fb.is_empty() {
        return None;
    }

    // Bin strictly verified matching frames by temporal offset (1.5s bucket)
    let mut offset_bins: HashMap<i64, Vec<(usize, usize, f64, Option<f64>)>> = HashMap::new();
    for (ia, va) in fa.iter().enumerate() {
        for (ib, vb) in fb.iter().enumerate() {
            if let Some((sim, ssim_opt)) = verify_frame_match(va, vb) {
                let dt_bucket = ((va.t - vb.t) / 1.5).round() as i64;
                offset_bins
                    .entry(dt_bucket)
                    .or_default()
                    .push((ia, ib, sim, ssim_opt));
            }
        }
    }

    if offset_bins.is_empty() {
        return None;
    }

    let mut best_count = 0usize;
    let mut best_sim_sum = 0.0f64;
    let mut best_ssim_sum = 0.0f64;
    let mut best_ssim_cnt = 0usize;
    let mut best_matches: Vec<(usize, usize, f64, Option<f64>)> = Vec::new();

    for &bucket in offset_bins.keys() {
        let mut combined: Vec<(usize, usize, f64, Option<f64>)> = Vec::new();
        for delta in -1..=1 {
            if let Some(v) = offset_bins.get(&(bucket + delta)) {
                combined.extend(v.iter().copied());
            }
        }
        combined.sort_by(|x, y| x.0.cmp(&y.0).then(x.1.cmp(&y.1)));
        let mut used_a = vec![false; fa.len()];
        let mut used_b = vec![false; fb.len()];
        let mut monotonic: Vec<(usize, usize, f64, Option<f64>)> = Vec::new();
        let mut last_b: Option<usize> = None;

        for (ia, ib, sim, ssim_opt) in combined {
            if used_a[ia] || used_b[ib] {
                continue;
            }
            if let Some(lb) = last_b {
                if ib <= lb {
                    continue;
                }
            }
            used_a[ia] = true;
            used_b[ib] = true;
            last_b = Some(ib);
            monotonic.push((ia, ib, sim, ssim_opt));
        }

        if monotonic.len() > best_count {
            best_count = monotonic.len();
            best_sim_sum = monotonic.iter().map(|m| m.2).sum();
            best_ssim_sum = monotonic.iter().filter_map(|m| m.3).sum();
            best_ssim_cnt = monotonic.iter().filter(|m| m.3.is_some()).count();
            best_matches = monotonic;
        }
    }

    let dur_a = a
        .duration_seconds
        .unwrap_or_else(|| fa.last().map(|x| x.t + 1.0).unwrap_or(0.0));
    let dur_b = b
        .duration_seconds
        .unwrap_or_else(|| fb.last().map(|x| x.t + 1.0).unwrap_or(0.0));
    let min_dur = dur_a.min(dur_b).max(0.1);
    let max_dur = dur_a.max(dur_b).max(0.1);

    let mean_sim = if best_count > 0 {
        best_sim_sum / best_count as f64
    } else {
        0.0
    };
    let mean_ssim = if best_ssim_cnt > 0 {
        Some(best_ssim_sum / best_ssim_cnt as f64)
    } else {
        None
    };

    let step_a = if fa.len() > 1 {
        (fa.last().unwrap().t - fa.first().unwrap().t) / (fa.len() - 1) as f64
    } else {
        1.0
    };
    let step_b = if fb.len() > 1 {
        (fb.last().unwrap().t - fb.first().unwrap().t) / (fb.len() - 1) as f64
    } else {
        1.0
    };

    let t_a_start = fa[best_matches.first()?.0].t;
    let t_a_end = fa[best_matches.last()?.0].t;
    let t_b_start = fb[best_matches.first()?.1].t;
    let t_b_end = fb[best_matches.last()?.1].t;

    let span_a = (t_a_end - t_a_start + step_a).min(dur_a);
    let span_b = (t_b_end - t_b_start + step_b).min(dur_b);
    let overlap_seconds = ((span_a + span_b) * 0.5).clamp(0.0, min_dur);

    let cov_a = (overlap_seconds / dur_a.max(0.1)).clamp(0.0, 1.0);
    let cov_b = (overlap_seconds / dur_b.max(0.1)).clamp(0.0, 1.0);
    let min_cov = cov_a.min(cov_b);
    let max_cov = cov_a.max(cov_b);

    // Verify frame density against the coarser sampling step so cut-duration videos
    // (where FFmpeg used a finer sample step on the shorter clip) are not unfairly penalized.
    let coarser_step = step_a.max(step_b).max(0.25);
    let expected_in_span = (overlap_seconds / coarser_step).max(1.0);
    let density = (best_count as f64 / expected_in_span).clamp(0.0, 1.0);

    let required_frames = if min_dur < 4.0 { 2 } else { 4 };
    if best_count < required_frames || mean_sim < 0.85 || density < 0.60 {
        return None;
    }

    let length_ratio = min_dur / max_dur;
    let is_full_visual = min_cov >= 0.72 && length_ratio >= 0.72;

    if !is_full_visual {
        // Detect trimmed / cut-second reposts where most of the shorter clip aligns cleanly
        // inside a longer video while rejecting brief coincidental overlaps in long videos.
        let trimmed_clip_match = overlap_seconds >= 1.8
            && max_cov >= 0.68
            && mean_ssim.unwrap_or(0.86) >= 0.86
            && best_count >= 3;
        let strong_long_clip = overlap_seconds >= 5.0
            && mean_ssim.unwrap_or(0.0) >= 0.88
            && best_count >= 6;
        if !trimmed_clip_match && (overlap_seconds < 2.5 || (max_cov < 0.45 && !strong_long_clip))
        {
            return None;
        }
    }

    let match_kind = if is_full_visual {
        "visual".to_string()
    } else {
        "partial_overlap".to_string()
    };

    let ssim_tag = mean_ssim
        .map(|s| format!(", SSIM {:.2}", s))
        .unwrap_or_default();

    let reason = if is_full_visual {
        format!(
            "Matched {} aligned frames ({:.0}% visual{}, {:.1}s / {:.1}s)",
            best_count,
            mean_sim * 100.0,
            ssim_tag,
            overlap_seconds,
            max_dur
        )
    } else {
        format!(
            "Partial video overlap: {:.1}s shared ({:.0}% of shorter clip, {:.0}% of longer video; {} frames{})",
            overlap_seconds,
            max_cov * 100.0,
            min_cov * 100.0,
            best_count,
            ssim_tag
        )
    };

    Some(MatchEdge {
        a_idx,
        b_idx,
        a_id: a.asset_id.clone(),
        b_id: b.asset_id.clone(),
        match_kind,
        similarity_score: (mean_sim * 1000.0).round() / 1000.0,
        match_reason: reason,
        overlap_seconds: Some((overlap_seconds * 100.0).round() / 100.0),
        overlap_coverage: Some((max_cov * 1000.0).round() / 1000.0),
    })
}

/// Cross-media duplicate check between a 1-frame / static still video and a photo.
pub fn verify_still_video_vs_photo(
    a_idx: usize,
    b_idx: usize,
    a: &AssetFingerprintInput,
    b: &AssetFingerprintInput,
    sa: &ParsedAssetSignals,
    sb: &ParsedAssetSignals,
    verify_ssim_on_disk: bool,
) -> Option<MatchEdge> {
    let (img, img_sig, vid_sig) = if a.media_type == "image" && sb.is_still_video {
        (a, sa, sb)
    } else if b.media_type == "image" && sa.is_still_video {
        (b, sb, sa)
    } else {
        return None;
    };

    let vf = vid_sig
        .video_frame_hashes
        .get(vid_sig.video_frame_hashes.len() / 2)?;

    let pdq_sim = match (img_sig.pdq.as_ref(), vf.pdq.as_ref()) {
        (Some(pa), Some(pb)) => 1.0 - (hamming_pdq(pa, pb) as f64 / 256.0),
        _ => 0.0,
    };
    let phash_sim = img_sig
        .phash
        .map(|pa| 1.0 - (hamming_u64(pa, vf.phash) as f64 / 64.0))
        .unwrap_or(0.0);
    let dhash_sim = img_sig
        .dhash
        .map(|da| 1.0 - (hamming_u64(da, vf.dhash) as f64 / 64.0))
        .unwrap_or(0.0);
    let center_sim = img_sig
        .crop_center
        .map(|ca| 1.0 - (hamming_u64(ca, vf.center_phash) as f64 / 64.0))
        .unwrap_or(0.0);

    let hash_cand = pdq_sim >= 0.80
        || (phash_sim >= 0.86 && dhash_sim >= 0.82)
        || (center_sim >= 0.88 && dhash_sim >= 0.82);
    if !hash_cand {
        return None;
    }

    let mut ssim_opt: Option<f64> = None;
    if verify_ssim_on_disk && vf.luma_12x12.len() == 144 {
        if let Some(img_path) = img.abs_path.as_deref() {
            if let Some(img_luma) = load_luma_12x12_from_disk(img_path) {
                let s_tl = patch_ssim_12x12(&img_luma, &vf.luma_12x12, 0, 0, 8);
                let s_tr = patch_ssim_12x12(&img_luma, &vf.luma_12x12, 4, 0, 8);
                let s_bl = patch_ssim_12x12(&img_luma, &vf.luma_12x12, 0, 4, 8);
                let s_br = patch_ssim_12x12(&img_luma, &vf.luma_12x12, 4, 4, 8);
                let s_ctr = patch_ssim_12x12(&img_luma, &vf.luma_12x12, 2, 2, 8);
                let mut corners = [s_tl, s_tr, s_bl, s_br];
                corners.sort_by(|x, y| x.total_cmp(y));
                let mean_patch = (corners[1] + corners[2] + corners[3]) / 3.0;
                if mean_patch < 0.80 || s_ctr < 0.75 {
                    return None;
                }
                ssim_opt = Some((0.5 * mean_patch + 0.5 * s_ctr).clamp(0.0, 1.0));
            }
        }
    }

    if ssim_opt.is_none() && !(pdq_sim >= 0.88 || (phash_sim >= 0.90 && dhash_sim >= 0.88)) {
        return None;
    }

    let hash_score = pdq_sim.max(0.5 * phash_sim + 0.5 * dhash_sim);
    let score = if let Some(s) = ssim_opt {
        (0.55 * s + 0.45 * hash_score).clamp(0.0, 0.999)
    } else {
        hash_score.clamp(0.0, 0.995)
    };
    let ssim_tag = ssim_opt
        .map(|s| format!(", SSIM {:.2}", s))
        .unwrap_or_default();

    Some(MatchEdge {
        a_idx,
        b_idx,
        a_id: a.asset_id.clone(),
        b_id: b.asset_id.clone(),
        match_kind: "visual".to_string(),
        similarity_score: (score * 1000.0).round() / 1000.0,
        match_reason: format!(
            "Still/1-frame video matches photo ({:.0}% visual{})",
            score * 100.0,
            ssim_tag
        ),
        overlap_seconds: None,
        overlap_coverage: None,
    })
}
