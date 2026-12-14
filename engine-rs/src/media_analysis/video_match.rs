use std::collections::HashMap;

use super::candidate_index::ParsedAssetSignals;
use super::image_match::hamming_u64;
use super::{AssetFingerprintInput, MatchEdge};

#[inline]
fn frame_similarity(a: (f64, u64, u64, u64), b: (f64, u64, u64, u64)) -> f64 {
    let p_sim = 1.0 - (hamming_u64(a.1, b.1) as f64 / 64.0);
    let d_sim = 1.0 - (hamming_u64(a.2, b.2) as f64 / 64.0);
    let c_sim = 1.0 - (hamming_u64(a.3, b.3) as f64 / 64.0);
    // Center crop pHash helps keep watermarked/subtitled reposts accurately matched
    let base = 0.50 * p_sim + 0.50 * d_sim;
    let center_boost = 0.65 * c_sim + 0.35 * d_sim;
    base.max(center_boost)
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

    // Collect candidate matching frame pairs above strong visual frame threshold
    // and bin by temporal offset (bucket size = 1.5s) to preserve sequence order.
    let mut offset_bins: HashMap<i64, Vec<(usize, usize, f64)>> = HashMap::new();
    for (ia, &va) in fa.iter().enumerate() {
        for (ib, &vb) in fb.iter().enumerate() {
            let sim = frame_similarity(va, vb);
            if sim >= 0.85 {
                let dt_bucket = ((va.0 - vb.0) / 1.5).round() as i64;
                // Spread into neighboring bucket to handle border rounding across differing FPS
                offset_bins.entry(dt_bucket).or_default().push((ia, ib, sim));
            }
        }
    }

    if offset_bins.is_empty() {
        return None;
    }

    // Evaluate top consistent temporal alignment diagonal (allowing +/-1 bucket drift)
    let mut best_count = 0usize;
    let mut best_sim_sum = 0.0f64;
    let mut best_matches: Vec<(usize, usize, f64)> = Vec::new();

    for &bucket in offset_bins.keys() {
        let mut combined: Vec<(usize, usize, f64)> = Vec::new();
        for delta in -1..=1 {
            if let Some(v) = offset_bins.get(&(bucket + delta)) {
                combined.extend(v.iter().copied());
            }
        }
        // Keep strictly increasing monotonic correspondence without duplicating frame indices
        combined.sort_by(|x, y| x.0.cmp(&y.0).then(x.1.cmp(&y.1)));
        let mut used_a = vec![false; fa.len()];
        let mut used_b = vec![false; fb.len()];
        let mut monotonic: Vec<(usize, usize, f64)> = Vec::new();
        let mut last_b: Option<usize> = None;

        for (ia, ib, sim) in combined {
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
            monotonic.push((ia, ib, sim));
        }

        if monotonic.len() > best_count {
            best_count = monotonic.len();
            best_sim_sum = monotonic.iter().map(|m| m.2).sum();
            best_matches = monotonic;
        }
    }

    let dur_a = a.duration_seconds.unwrap_or_else(|| {
        fa.last().map(|x| x.0 + 1.0).unwrap_or(0.0)
    });
    let dur_b = b.duration_seconds.unwrap_or_else(|| {
        fb.last().map(|x| x.0 + 1.0).unwrap_or(0.0)
    });
    let min_dur = dur_a.min(dur_b).max(0.1);
    let max_dur = dur_a.max(dur_b).max(0.1);

    let mean_sim = if best_count > 0 {
        best_sim_sum / best_count as f64
    } else {
        0.0
    };

    // Estimate average sampling interval to avoid undercounting overlap on boundary frames
    let step_a = if fa.len() > 1 {
        (fa.last().unwrap().0 - fa.first().unwrap().0) / (fa.len() - 1) as f64
    } else {
        1.0
    };
    let step_b = if fb.len() > 1 {
        (fb.last().unwrap().0 - fb.first().unwrap().0) / (fb.len() - 1) as f64
    } else {
        1.0
    };

    let t_a_start = fa[best_matches.first()?.0].0;
    let t_a_end = fa[best_matches.last()?.0].0;
    let t_b_start = fb[best_matches.first()?.1].0;
    let t_b_end = fb[best_matches.last()?.1].0;

    let span_a = (t_a_end - t_a_start + step_a).min(dur_a);
    let span_b = (t_b_end - t_b_start + step_b).min(dur_b);
    let overlap_seconds = ((span_a + span_b) * 0.5).clamp(0.0, min_dur);

    let cov_a = (overlap_seconds / dur_a.max(0.1)).clamp(0.0, 1.0);
    let cov_b = (overlap_seconds / dur_b.max(0.1)).clamp(0.0, 1.0);
    let min_cov = cov_a.min(cov_b);
    let max_cov = cov_a.max(cov_b);

    // Reject single-frame intro/outro coincidences unless video is extremely short (< 3s)
    let required_frames = if min_dur < 3.5 { 2 } else { 3 };
    if best_count < required_frames || mean_sim < 0.86 {
        return None;
    }

    // Distinguish full duplicate (`visual`) from trimmed/clip `partial_overlap`
    let length_ratio = min_dur / max_dur;
    let is_full_visual = min_cov >= 0.72 && length_ratio >= 0.72;

    if !is_full_visual && overlap_seconds < 1.8 && max_cov < 0.45 {
        return None;
    }

    let match_kind = if is_full_visual {
        "visual".to_string()
    } else {
        "partial_overlap".to_string()
    };

    let reason = if is_full_visual {
        format!(
            "Matched {} aligned frames ({:.0}% frame sim, {:.1}s / {:.1}s overlap)",
            best_count,
            mean_sim * 100.0,
            overlap_seconds,
            max_dur
        )
    } else {
        format!(
            "Partial video overlap: {:.1}s shared ({:.0}% of shorter clip, {:.0}% of longer video; {} aligned frames)",
            overlap_seconds,
            max_cov * 100.0,
            min_cov * 100.0,
            best_count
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
