use std::collections::HashMap;

use super::candidate_index::{ParsedAssetSignals, ParsedVideoFrame};
use super::image_match::{hamming_pdq, hamming_u64, load_luma_12x12_variants, GrayThumbCache};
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

#[inline]
fn patch_ncc_12x12(a: &[u8], b: &[u8], x0: usize, y0: usize, size: usize) -> f64 {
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

    let mut num = 0.0;
    let mut da2 = 0.0;
    let mut db2 = 0.0;
    for dy in 0..size {
        let off = (y0 + dy) * 12 + x0;
        for dx in 0..size {
            let da = a[off + dx] as f64 - mean_a;
            let db = b[off + dx] as f64 - mean_b;
            num += da * db;
            da2 += da * da;
            db2 += db * db;
        }
    }
    let den = (da2 * db2).sqrt();
    if den <= 1e-6 {
        0.0
    } else {
        (num / den).clamp(-1.0, 1.0)
    }
}

fn flip_luma_12x12(src: &[u8]) -> [u8; 144] {
    let mut dst = [0u8; 144];
    for y in 0..12 {
        let row = y * 12;
        for x in 0..12 {
            dst[row + x] = src[row + (11 - x)];
        }
    }
    dst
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

#[derive(Debug, Clone, Copy)]
struct PatchStats {
    top3_ssim: f64,
    top2_ssim: f64,
    center_ssim: f64,
    top3_ncc: f64,
    center_ncc: f64,
}

fn evaluate_luma_patches(a: &[u8], b: &[u8]) -> PatchStats {
    let s_tl = patch_ssim_12x12(a, b, 0, 0, 8);
    let s_tr = patch_ssim_12x12(a, b, 4, 0, 8);
    let s_bl = patch_ssim_12x12(a, b, 0, 4, 8);
    let s_br = patch_ssim_12x12(a, b, 4, 4, 8);
    let center_ssim = patch_ssim_12x12(a, b, 2, 2, 8);

    let mut sp = [s_tl, s_tr, s_bl, s_br];
    sp.sort_by(|x, y| x.total_cmp(y));
    let top3_ssim = (sp[1] + sp[2] + sp[3]) / 3.0;
    let top2_ssim = (sp[2] + sp[3]) / 2.0;

    let n_tl = patch_ncc_12x12(a, b, 0, 0, 8);
    let n_tr = patch_ncc_12x12(a, b, 4, 0, 8);
    let n_bl = patch_ncc_12x12(a, b, 0, 4, 8);
    let n_br = patch_ncc_12x12(a, b, 4, 4, 8);
    let center_ncc = patch_ncc_12x12(a, b, 2, 2, 8);

    let mut np = [n_tl, n_tr, n_bl, n_br];
    np.sort_by(|x, y| x.total_cmp(y));
    let top3_ncc = (np[1] + np[2] + np[3]) / 3.0;

    PatchStats {
        top3_ssim,
        top2_ssim,
        center_ssim,
        top3_ncc,
        center_ncc,
    }
}

#[derive(Debug, Clone, Copy)]
struct FrameMatchHit {
    ia: usize,
    ib: usize,
    sim: f64,
    struct_opt: Option<f64>,
    pdq_sim: f64,
    color_sim: f64,
}

#[derive(Debug, Clone, Copy)]
struct FrameVerifyResult {
    sim: f64,
    struct_opt: Option<f64>,
    pdq_sim: f64,
    color_sim: f64,
    was_flipped: bool,
}

/// Returns detailed match scores if two non-flat frames match reliably across perceptual
/// hashes, local spatial structure, color/contrast invariance, overlays, or mirroring.
fn verify_frame_match(a: &ParsedVideoFrame, b: &ParsedVideoFrame) -> Option<FrameVerifyResult> {
    if a.is_flat || b.is_flat {
        return None;
    }

    let p_sim = 1.0 - (hamming_u64(a.phash, b.phash) as f64 / 64.0);
    let d_sim = 1.0 - (hamming_u64(a.dhash, b.dhash) as f64 / 64.0);
    let c_sim = 1.0 - (hamming_u64(a.center_phash, b.center_phash) as f64 / 64.0);
    let mut flip_sim = 0.0f64;
    if let Some(fb) = b.flip_phash {
        flip_sim = flip_sim.max(1.0 - (hamming_u64(a.phash, fb) as f64 / 64.0));
    }
    if let Some(fa) = a.flip_phash {
        flip_sim = flip_sim.max(1.0 - (hamming_u64(fa, b.phash) as f64 / 64.0));
    }

    let has_luma = a.luma_12x12.len() == 144 && b.luma_12x12.len() == 144;
    let pdq_sim = match (a.pdq.as_ref(), b.pdq.as_ref()) {
        (Some(pa), Some(pb)) => Some(1.0 - (hamming_pdq(pa, pb) as f64 / 256.0)),
        _ => None,
    };

    // 1. Check normal orientation with multi-signal structural verification
    let normal_cand = pdq_sim.map(|s| s >= 0.72).unwrap_or(false)
        || (p_sim >= 0.84 && d_sim >= 0.80)
        || (c_sim >= 0.85 && (d_sim >= 0.78 || p_sim >= 0.80));

    if has_luma && normal_cand {
        let ps = evaluate_luma_patches(&a.luma_12x12, &b.luma_12x12);
        let color_sim = color_16_similarity(&a.color_16, &b.color_16);
        let pdq_v = pdq_sim.unwrap_or(p_sim);

        // Rule A: Standard clean / watermarked match
        let standard_ok = ps.top3_ssim >= 0.81
            && ps.center_ssim >= 0.75
            && (color_sim >= 0.56 || ps.top3_ncc >= 0.87 || (pdq_v >= 0.88 && ps.top3_ssim >= 0.85));

        // Rule B: Thick top or bottom caption/banner bar (affects 2 corners, center stays intact)
        let caption_bar_ok =
            ps.top2_ssim >= 0.87 && ps.center_ssim >= 0.82 && c_sim >= 0.86 && color_sim >= 0.50;

        // Rule C: Color-graded / filter / brightness-shifted repost
        let graded_ok =
            ps.top3_ncc >= 0.88 && ps.center_ncc >= 0.84 && (pdq_v >= 0.80 || c_sim >= 0.86);

        if standard_ok || caption_bar_ok || graded_ok {
            let structural = if standard_ok {
                (0.5 * ps.top3_ssim + 0.5 * ps.center_ssim).clamp(0.0, 1.0)
            } else if caption_bar_ok {
                (0.45 * ps.top2_ssim + 0.55 * ps.center_ssim).clamp(0.0, 1.0)
            } else {
                (0.5 * ps.top3_ncc + 0.5 * ps.center_ncc).clamp(0.0, 1.0)
            };
            let hash_score = pdq_v.max(0.5 * c_sim + 0.5 * d_sim).max(p_sim);
            let combined = 0.52 * structural + 0.36 * hash_score + 0.12 * color_sim;
            return Some(FrameVerifyResult {
                sim: combined.clamp(0.0, 0.999),
                struct_opt: Some(structural),
                pdq_sim: pdq_v,
                color_sim,
                was_flipped: false,
            });
        }
    }

    // 2. Check horizontally mirrored / flipped video frame
    if has_luma && flip_sim >= 0.85 {
        let b_flipped = flip_luma_12x12(&b.luma_12x12);
        let ps = evaluate_luma_patches(&a.luma_12x12, &b_flipped);
        let color_sim = color_16_similarity(&a.color_16, &b.color_16);
        let flip_ok = (ps.top3_ssim >= 0.82 && ps.center_ssim >= 0.77 && color_sim >= 0.55)
            || (ps.top3_ncc >= 0.89 && ps.center_ncc >= 0.85 && flip_sim >= 0.88);
        if flip_ok {
            let structural = (0.5 * ps.top3_ssim.max(ps.top3_ncc)
                + 0.5 * ps.center_ssim.max(ps.center_ncc))
            .clamp(0.0, 1.0);
            let combined = 0.52 * structural + 0.36 * flip_sim + 0.12 * color_sim;
            return Some(FrameVerifyResult {
                sim: combined.clamp(0.0, 0.999),
                struct_opt: Some(structural),
                pdq_sim: flip_sim,
                color_sim,
                was_flipped: true,
            });
        }
    }

    // 3. Legacy v1 metadata-only fallback (no 12x12 spatial patches)
    if !has_luma {
        if p_sim >= 0.90 && d_sim >= 0.88 {
            return Some(FrameVerifyResult {
                sim: 0.5 * p_sim + 0.5 * d_sim,
                struct_opt: None,
                pdq_sim: p_sim,
                color_sim: 0.75,
                was_flipped: false,
            });
        }
        if c_sim >= 0.92 && d_sim >= 0.88 {
            return Some(FrameVerifyResult {
                sim: 0.6 * c_sim + 0.4 * d_sim,
                struct_opt: None,
                pdq_sim: c_sim,
                color_sim: 0.75,
                was_flipped: false,
            });
        }
    }

    None
}

/// Find the longest playback-rate-consistent monotonic sequence of frame matches
/// supporting speed-altered reposts (0.68x - 1.48x) without allowing chaotic jumps.
fn longest_rate_consistent_chain(
    matches: &[FrameMatchHit],
    fa: &[ParsedVideoFrame],
    fb: &[ParsedVideoFrame],
) -> Vec<FrameMatchHit> {
    let m = matches.len();
    if m < 2 {
        return matches.to_vec();
    }
    let mut dp = vec![1usize; m];
    let mut prev = vec![usize::MAX; m];
    let mut score_sum: Vec<f64> = matches.iter().map(|x| x.sim).collect();

    let mut best_end = 0usize;
    for i in 0..m {
        let hit = matches[i];
        let ta = fa[hit.ia].t;
        let tb = fb[hit.ib].t;
        for j in 0..i {
            let p = matches[j];
            if p.ia >= hit.ia || p.ib >= hit.ib {
                continue;
            }
            let dta = ta - fa[p.ia].t;
            let dtb = tb - fb[p.ib].t;
            if dta <= 0.05 || dtb <= 0.05 || dta > 8.0 || dtb > 8.0 {
                continue;
            }
            let rate = dta / dtb;
            if !(0.68..=1.48).contains(&rate) {
                continue;
            }
            let cand_len = dp[j] + 1;
            let cand_score = score_sum[j] + hit.sim;
            if cand_len > dp[i] || (cand_len == dp[i] && cand_score > score_sum[i]) {
                dp[i] = cand_len;
                score_sum[i] = cand_score;
                prev[i] = j;
            }
        }
        if dp[i] > dp[best_end]
            || (dp[i] == dp[best_end] && score_sum[i] > score_sum[best_end])
        {
            best_end = i;
        }
    }

    let mut chain = Vec::with_capacity(dp[best_end]);
    let mut cur = best_end;
    while cur != usize::MAX {
        chain.push(matches[cur]);
        cur = prev[cur];
    }
    chain.reverse();
    chain
}

/// Compare two videos temporally using offset-aligned + speed-tolerant frame sequence matching,
/// plus dedicated same-picture-different-audio matching for static/photo videos.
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

    // Dedicated rule: two static/photo videos showing the SAME picture with different
    // audio tracks, lyrics overlays, or durations are full visual duplicates!
    if let (Some(rep_a), Some(rep_b)) = (sa.still_rep_idx, sb.still_rep_idx) {
        if let (Some(va), Some(vb)) = (fa.get(rep_a), fb.get(rep_b)) {
            if let Some(res) = verify_frame_match(va, vb) {
                if res.pdq_sim >= 0.72 || res.color_sim >= 0.72 {
                    let min_dur = a
                        .duration_seconds
                        .unwrap_or(0.0)
                        .min(b.duration_seconds.unwrap_or(0.0));
                    let ssim_tag = res
                        .struct_opt
                        .map(|s| format!(", struct {:.2}", s))
                        .unwrap_or_default();
                    let flip_tag = if res.was_flipped { ", mirrored" } else { "" };
                    return Some(MatchEdge {
                        a_idx,
                        b_idx,
                        a_id: a.asset_id.clone(),
                        b_id: b.asset_id.clone(),
                        match_kind: "visual".to_string(),
                        similarity_score: (res.sim * 1000.0).round() / 1000.0,
                        match_reason: format!(
                            "Same picture video (different audio/duration/overlay; {:.0}% visual{}{})",
                            res.sim * 100.0,
                            flip_tag,
                            ssim_tag
                        ),
                        overlap_seconds: if min_dur > 0.0 { Some(min_dur) } else { None },
                        overlap_coverage: Some(1.0),
                    });
                }
            }
        }
    }

    // Collect verified frame matches separated by normal vs mirrored orientation
    let mut normal_matches: Vec<FrameMatchHit> = Vec::new();
    let mut flipped_matches: Vec<FrameMatchHit> = Vec::new();

    for (ia, va) in fa.iter().enumerate() {
        if va.is_flat {
            continue;
        }
        for (ib, vb) in fb.iter().enumerate() {
            if vb.is_flat {
                continue;
            }
            if let Some(res) = verify_frame_match(va, vb) {
                let hit = FrameMatchHit {
                    ia,
                    ib,
                    sim: res.sim,
                    struct_opt: res.struct_opt,
                    pdq_sim: res.pdq_sim,
                    color_sim: res.color_sim,
                };
                if res.was_flipped {
                    flipped_matches.push(hit);
                } else {
                    normal_matches.push(hit);
                }
            }
        }
    }

    if normal_matches.is_empty() && flipped_matches.is_empty() {
        return None;
    }

    let find_best_alignment =
        |raw: &[FrameMatchHit]| -> (Vec<FrameMatchHit>, bool) {
            if raw.is_empty() {
                return (Vec::new(), false);
            }
            // 1. Constant-offset temporal binning (1.5s buckets, checking -1..=+1 neighbors)
            let mut offset_bins: HashMap<i64, Vec<FrameMatchHit>> = HashMap::new();
            for &entry in raw {
                let dt_bucket = ((fa[entry.ia].t - fb[entry.ib].t) / 1.5).round() as i64;
                offset_bins.entry(dt_bucket).or_default().push(entry);
            }

            let mut best_const: Vec<FrameMatchHit> = Vec::new();
            for &bucket in offset_bins.keys() {
                let mut combined: Vec<FrameMatchHit> = Vec::new();
                for delta in -1..=1 {
                    if let Some(v) = offset_bins.get(&(bucket + delta)) {
                        combined.extend(v.iter().copied());
                    }
                }
                combined.sort_by(|x, y| x.ia.cmp(&y.ia).then(x.ib.cmp(&y.ib)));
                let mut used_a = vec![false; fa.len()];
                let mut used_b = vec![false; fb.len()];
                let mut monotonic: Vec<FrameMatchHit> = Vec::new();
                let mut last_b: Option<usize> = None;

                for h in combined {
                    if used_a[h.ia] || used_b[h.ib] {
                        continue;
                    }
                    if let Some(lb) = last_b {
                        if h.ib <= lb {
                            continue;
                        }
                    }
                    used_a[h.ia] = true;
                    used_b[h.ib] = true;
                    last_b = Some(h.ib);
                    monotonic.push(h);
                }
                if monotonic.len() > best_const.len() {
                    best_const = monotonic;
                }
            }

            // 2. Speed-tolerant monotonic DP (catches 0.75x - 1.35x sped-up / slowed-down edits)
            let mut sorted_raw = raw.to_vec();
            sorted_raw.sort_by(|x, y| x.ia.cmp(&y.ia).then(x.ib.cmp(&y.ib)));
            if sorted_raw.len() > 240 {
                sorted_raw.sort_by(|x, y| y.sim.total_cmp(&x.sim));
                sorted_raw.truncate(240);
                sorted_raw.sort_by(|x, y| x.ia.cmp(&y.ia).then(x.ib.cmp(&y.ib)));
            }
            let dp_chain = longest_rate_consistent_chain(&sorted_raw, fa, fb);

            if dp_chain.len() >= best_const.len() + 2 {
                (dp_chain, true)
            } else {
                (best_const, false)
            }
        };

    let (norm_align, norm_speed_shifted) = find_best_alignment(&normal_matches);
    let (flip_align, flip_speed_shifted) = find_best_alignment(&flipped_matches);

    let (best_matches, is_flipped, is_speed_shifted) = if flip_align.len() > norm_align.len() {
        (flip_align, true, flip_speed_shifted)
    } else {
        (norm_align, false, norm_speed_shifted)
    };

    let best_count = best_matches.len();
    if best_count == 0 {
        return None;
    }

    let dur_a = a
        .duration_seconds
        .unwrap_or_else(|| fa.last().map(|x| x.t + 1.0).unwrap_or(0.0));
    let dur_b = b
        .duration_seconds
        .unwrap_or_else(|| fb.last().map(|x| x.t + 1.0).unwrap_or(0.0));
    let min_dur = dur_a.min(dur_b).max(0.1);
    let max_dur = dur_a.max(dur_b).max(0.1);

    let best_sim_sum: f64 = best_matches.iter().map(|m| m.sim).sum();
    let best_pdq_sum: f64 = best_matches.iter().map(|m| m.pdq_sim).sum();
    let best_color_sum: f64 = best_matches.iter().map(|m| m.color_sim).sum();
    let best_ssim_sum: f64 = best_matches.iter().filter_map(|m| m.struct_opt).sum();
    let best_ssim_cnt = best_matches.iter().filter(|m| m.struct_opt.is_some()).count();

    let mean_sim = best_sim_sum / best_count as f64;
    let mean_pdq = best_pdq_sum / best_count as f64;
    let mean_color = best_color_sum / best_count as f64;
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

    let t_a_start = fa[best_matches.first()?.ia].t;
    let t_a_end = fa[best_matches.last()?.ia].t;
    let t_b_start = fb[best_matches.first()?.ib].t;
    let t_b_end = fb[best_matches.last()?.ib].t;

    let span_a = (t_a_end - t_a_start + step_a).min(dur_a);
    let span_b = (t_b_end - t_b_start + step_b).min(dur_b);
    let overlap_seconds = ((span_a + span_b) * 0.5).clamp(0.0, min_dur);

    let cov_a = (span_a / dur_a.max(0.1)).clamp(0.0, 1.0);
    let cov_b = (span_b / dur_b.max(0.1)).clamp(0.0, 1.0);
    let min_cov = cov_a.min(cov_b);
    let max_cov = cov_a.max(cov_b);

    let coarser_step = step_a.max(step_b).max(0.25);
    let expected_in_span = (overlap_seconds / coarser_step).max(1.0);
    let density = (best_count as f64 / expected_in_span).clamp(0.0, 1.0);

    let actual_rate = if (t_b_end - t_b_start) > 0.5 {
        (t_a_end - t_a_start) / (t_b_end - t_b_start)
    } else {
        1.0
    };
    let mut max_linear_err = 0.0f64;
    for h in &best_matches {
        let pred_a = t_a_start + actual_rate * (fb[h.ib].t - t_b_start);
        max_linear_err = max_linear_err.max((fa[h.ia].t - pred_a).abs());
    }

    let rate_shifted = (actual_rate - 1.0).abs() >= 0.06
        && (0.68..=1.48).contains(&actual_rate)
        && (is_speed_shifted || max_linear_err <= 0.75);

    let required_frames = if min_dur < 4.0 { 2 } else { 4 };
    if best_count < required_frames || mean_sim < 0.84 {
        return None;
    }

    // Speed-altered videos must exhibit tight constant-speed linearity + strong PDQ/color
    // fidelity across at least 30% density so coincidental shots from different takes reject.
    let speed_chain_ok = rate_shifted
        && best_count >= 5
        && mean_sim >= 0.89
        && mean_pdq >= 0.85
        && mean_color >= 0.70
        && mean_ssim.unwrap_or(0.0) >= 0.88
        && max_linear_err <= 0.90
        && density >= 0.29;
    if !speed_chain_ok && density < 0.55 {
        return None;
    }

    let length_ratio = min_dur / max_dur;
    let is_full_visual =
        min_cov >= 0.70 && (length_ratio >= 0.70 || (speed_chain_ok && length_ratio >= 0.62));

    if !is_full_visual {
        let trimmed_clip_match = overlap_seconds >= 1.6
            && max_cov >= 0.65
            && mean_ssim.unwrap_or(0.85) >= 0.85
            && best_count >= 3;
        let strong_long_clip =
            overlap_seconds >= 4.5 && mean_ssim.unwrap_or(0.0) >= 0.87 && best_count >= 5;
        if !trimmed_clip_match && (overlap_seconds < 2.2 || (max_cov < 0.42 && !strong_long_clip))
        {
            return None;
        }
    }

    let match_kind = if is_full_visual {
        "visual".to_string()
    } else {
        "partial_overlap".to_string()
    };

    let mut modifiers = Vec::new();
    if is_flipped {
        modifiers.push("mirrored");
    }
    if speed_chain_ok {
        modifiers.push("speed-adjusted");
    }
    let mod_tag = if modifiers.is_empty() {
        String::new()
    } else {
        format!(" [{}]", modifiers.join(", "))
    };
    let ssim_tag = mean_ssim
        .map(|s| format!(", struct {:.2}", s))
        .unwrap_or_default();

    let reason = if is_full_visual {
        format!(
            "Matched {} aligned frames{} ({:.0}% visual{}, {:.1}s / {:.1}s)",
            best_count,
            mod_tag,
            mean_sim * 100.0,
            ssim_tag,
            overlap_seconds,
            max_dur
        )
    } else {
        format!(
            "Partial video overlap{}: {:.1}s shared ({:.0}% of shorter clip, {:.0}% of longer video; {} frames{})",
            mod_tag,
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

/// Cross-media duplicate check between a 1-frame / dominant-still photo video (with music,
/// fade-in/out, lyrics, mirror flip, or framing) and a photo.
#[allow(clippy::too_many_arguments)]
pub fn verify_still_video_vs_photo(
    a_idx: usize,
    b_idx: usize,
    a: &AssetFingerprintInput,
    b: &AssetFingerprintInput,
    sa: &ParsedAssetSignals,
    sb: &ParsedAssetSignals,
    verify_ssim_on_disk: bool,
    cache: &GrayThumbCache,
) -> Option<MatchEdge> {
    let (img_idx, img, img_sig, vid_sig) = if a.media_type == "image" && sb.is_still_video {
        (a_idx, a, sa, sb)
    } else if b.media_type == "image" && sa.is_still_video {
        (b_idx, b, sb, sa)
    } else {
        return None;
    };

    let rep_idx = vid_sig.still_rep_idx?;
    let vf = vid_sig.video_frame_hashes.get(rep_idx)?;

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

    let mut region_sim = 0.0f64;
    for h in [img_sig.phash, img_sig.crop_center, img_sig.crop_mid, img_sig.trim_phash]
        .into_iter()
        .flatten()
    {
        region_sim = region_sim
            .max(1.0 - (hamming_u64(h, vf.center_phash) as f64 / 64.0))
            .max(1.0 - (hamming_u64(h, vf.phash) as f64 / 64.0));
    }

    let mut flip_sim = 0.0f64;
    if let (Some(fh), Some(vfp)) = (img_sig.flip_h, Some(vf.phash)) {
        flip_sim = flip_sim.max(1.0 - (hamming_u64(fh, vfp) as f64 / 64.0));
    }
    if let (Some(ph), Some(vfp)) = (img_sig.phash, vf.flip_phash) {
        flip_sim = flip_sim.max(1.0 - (hamming_u64(ph, vfp) as f64 / 64.0));
    }

    // Require PDQ visual structure alignment or high-similarity flipped/cropped alignment so
    // burst photos differing in pose/hood don't attach to a still-video duplicate album.
    let hash_cand = pdq_sim >= 0.70
        || flip_sim >= 0.88
        || (region_sim >= 0.90 && phash_sim >= 0.88 && dhash_sim >= 0.82);
    if !hash_cand {
        return None;
    }

    let mut ssim_opt: Option<f64> = None;
    let mut was_flipped = false;
    if verify_ssim_on_disk && vf.luma_12x12.len() == 144 {
        if let Some(img_path) = img.abs_path.as_deref() {
            if let Some(variants) = load_luma_12x12_variants(img_idx, img_path, cache) {
                let vf_flipped = flip_luma_12x12(&vf.luma_12x12);
                let mut best_struct = 0.0f64;
                for v_luma in &variants {
                    let ps = evaluate_luma_patches(v_luma, &vf.luma_12x12);
                    let min_corner_ok = pdq_sim >= 0.70
                        || (patch_ssim_12x12(v_luma, &vf.luma_12x12, 0, 0, 8) >= 0.78
                            && patch_ssim_12x12(v_luma, &vf.luma_12x12, 4, 0, 8) >= 0.78
                            && patch_ssim_12x12(v_luma, &vf.luma_12x12, 0, 4, 8) >= 0.78
                            && patch_ssim_12x12(v_luma, &vf.luma_12x12, 4, 4, 8) >= 0.78);
                    let s = (0.5 * ps.top3_ssim.max(ps.top3_ncc * 0.96)
                        + 0.5 * ps.center_ssim.max(ps.center_ncc * 0.96))
                    .clamp(0.0, 1.0);
                    if min_corner_ok
                        && ((ps.top3_ssim >= 0.79 && ps.center_ssim >= 0.74)
                            || (ps.top3_ncc >= 0.87 && ps.center_ncc >= 0.83))
                        && s > best_struct
                    {
                        best_struct = s;
                        was_flipped = false;
                    }

                    if flip_sim >= 0.85 {
                        let ps_f = evaluate_luma_patches(v_luma, &vf_flipped);
                        let sf = (0.5 * ps_f.top3_ssim.max(ps_f.top3_ncc * 0.96)
                            + 0.5 * ps_f.center_ssim.max(ps_f.center_ncc * 0.96))
                        .clamp(0.0, 1.0);
                        if ((ps_f.top3_ssim >= 0.80 && ps_f.center_ssim >= 0.75)
                            || (ps_f.top3_ncc >= 0.88 && ps_f.center_ncc >= 0.84))
                            && sf > best_struct
                        {
                            best_struct = sf;
                            was_flipped = true;
                        }
                    }
                }
                if best_struct <= 0.0 {
                    return None;
                }
                ssim_opt = Some(best_struct);
            }
        }
    }

    if ssim_opt.is_none()
        && !(pdq_sim >= 0.88 || (phash_sim >= 0.90 && dhash_sim >= 0.88) || region_sim >= 0.91)
    {
        return None;
    }

    let hash_score = pdq_sim
        .max(0.5 * phash_sim + 0.5 * dhash_sim)
        .max(region_sim)
        .max(flip_sim);
    let score = if let Some(s) = ssim_opt {
        (0.55 * s + 0.45 * hash_score).clamp(0.0, 0.999)
    } else {
        hash_score.clamp(0.0, 0.995)
    };
    let ssim_tag = ssim_opt
        .map(|s| format!(", struct {:.2}", s))
        .unwrap_or_default();
    let flip_tag = if was_flipped { ", mirrored" } else { "" };

    Some(MatchEdge {
        a_idx,
        b_idx,
        a_id: a.asset_id.clone(),
        b_id: b.asset_id.clone(),
        match_kind: "visual".to_string(),
        similarity_score: (score * 1000.0).round() / 1000.0,
        match_reason: format!(
            "Photo matches still/music video ({:.0}% visual{}{})",
            score * 100.0,
            flip_tag,
            ssim_tag
        ),
        overlap_seconds: None,
        overlap_coverage: None,
    })
}
