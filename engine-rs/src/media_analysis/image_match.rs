use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, RwLock};

use image::imageops::{
    crop_imm, flip_horizontal, resize, rotate180, rotate270, rotate90, FilterType,
};
use image::GrayImage;

use super::candidate_index::ParsedAssetSignals;
use super::image_hash::{decode_image_safe, trim_uniform_borders};
use super::{AssetFingerprintInput, MatchEdge};

/// Thread-safe per-scan cache of decoded aspect-preserving <=128px grayscale thumbnails
/// so repeated candidate comparisons never re-decode large JPEGs/PNGs from disk.
pub struct GrayThumbCache {
    inner: RwLock<HashMap<usize, Option<Arc<GrayImage>>>>,
}

impl GrayThumbCache {
    pub fn new() -> Self {
        Self {
            inner: RwLock::new(HashMap::new()),
        }
    }

    pub fn get_or_load(&self, idx: usize, abs_path: Option<&str>) -> Option<Arc<GrayImage>> {
        if let Ok(guard) = self.inner.read() {
            if let Some(entry) = guard.get(&idx) {
                return entry.clone();
            }
        }
        let loaded = abs_path.and_then(|p| {
            let path = Path::new(p);
            if !path.is_file() {
                return None;
            }
            let img = decode_image_safe(path).ok()?.to_luma8();
            let (w, h) = img.dimensions();
            if w == 0 || h == 0 {
                return None;
            }
            let max_side = 128u32;
            let thumb = if w > max_side || h > max_side {
                let scale = max_side as f32 / w.max(h) as f32;
                let nw = ((w as f32 * scale).round() as u32).max(16);
                let nh = ((h as f32 * scale).round() as u32).max(16);
                resize(&img, nw, nh, FilterType::Triangle)
            } else {
                img
            };
            Some(Arc::new(thumb))
        });
        if let Ok(mut guard) = self.inner.write() {
            guard.insert(idx, loaded.clone());
        }
        loaded
    }
}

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

#[derive(Debug, Clone, Copy, Default)]
struct AlignmentMetrics {
    mean_ssim: f64,
    top12_ssim: f64,
    p25_ssim: f64,
    ctr_min: f64,
    sub8_p25: f64,
    sub8_mean: f64,
    struct_ncc: f64,
    ctr_ncc: f64,
    edge_corr: f64,
}

/// Compute multi-signal structural alignment over 64x64 grayscale:
/// - `mean_ssim`: 16-block windowed SSIM average
/// - `top12_ssim`: mean of top 12 of 16 blocks (resilient to 25% captions/watermarks/stickers)
/// - `p25_ssim`: 25th-percentile block SSIM
/// - `ctr_min`: worst SSIM across the 4 interior 16x16 blocks (`[16..48, 16..48]`)
/// - `sub8_p25` / `sub8_mean`: fine-grained 8x8 block SSIM inside the central 50% subject zone
///   (distinguishes genuine duplicates with edge watermarks from burst-shot pose changes)
/// - `struct_ncc` / `ctr_ncc`: zero-mean normalized cross-correlation (exposure/filter invariant)
/// - `edge_corr`: Sobel gradient magnitude cosine similarity
fn compute_alignment_metrics_64(a: &GrayImage, b: &GrayImage) -> AlignmentMetrics {
    let ga = resize(a, 64, 64, FilterType::Triangle);
    let gb = resize(b, 64, 64, FilterType::Triangle);
    let ra = ga.as_raw();
    let rb = gb.as_raw();
    let c1 = (0.01f64 * 255.0).powi(2);
    let c2 = (0.03f64 * 255.0).powi(2);
    let n = 256.0;

    let mut scores = [0.0f64; 16];
    let mut ctr_scores = [0.0f64; 4];
    let mut s_idx = 0usize;
    let mut c_idx = 0usize;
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
            scores[s_idx] = ssim;
            s_idx += 1;
            if (1..=2).contains(&bx) && (1..=2).contains(&by) {
                ctr_scores[c_idx] = ssim;
                c_idx += 1;
            }
        }
    }

    scores.sort_by(|x, y| x.total_cmp(y));
    let mean_ssim = scores.iter().sum::<f64>() / 16.0;
    let top12_ssim = scores[4..16].iter().sum::<f64>() / 12.0;
    let p25_ssim = scores[3];
    let ctr_min = ctr_scores.into_iter().fold(f64::INFINITY, f64::min);

    // Fine 8x8 blocks inside central 50% subject zone [16..48, 16..48]
    let mut sub8 = [0.0f64; 16];
    let mut sub_idx = 0usize;
    let mut c_ma = 0.0f64;
    let mut c_mb = 0.0f64;
    for sy in 0..4usize {
        for sx in 0..4usize {
            let mut mean_a = 0.0;
            let mut mean_b = 0.0;
            for dy in 0..8usize {
                let row = (16 + sy * 8 + dy) * 64 + (16 + sx * 8);
                for dx in 0..8usize {
                    let va = ra[row + dx] as f64;
                    let vb = rb[row + dx] as f64;
                    mean_a += va;
                    mean_b += vb;
                    c_ma += va;
                    c_mb += vb;
                }
            }
            mean_a /= 64.0;
            mean_b /= 64.0;
            let mut var_a = 0.0;
            let mut var_b = 0.0;
            let mut cov_ab = 0.0;
            for dy in 0..8usize {
                let row = (16 + sy * 8 + dy) * 64 + (16 + sx * 8);
                for dx in 0..8usize {
                    let da = ra[row + dx] as f64 - mean_a;
                    let db = rb[row + dx] as f64 - mean_b;
                    var_a += da * da;
                    var_b += db * db;
                    cov_ab += da * db;
                }
            }
            var_a /= 63.0;
            var_b /= 63.0;
            cov_ab /= 63.0;
            let num = (2.0 * mean_a * mean_b + c1) * (2.0 * cov_ab + c2);
            let den = (mean_a * mean_a + mean_b * mean_b + c1) * (var_a + var_b + c2);
            sub8[sub_idx] = if den <= 1e-9 {
                1.0
            } else {
                (num / den).clamp(-1.0, 1.0)
            };
            sub_idx += 1;
        }
    }
    sub8.sort_by(|x, y| x.total_cmp(y));
    let sub8_p25 = sub8[3];
    let sub8_mean = sub8.iter().sum::<f64>() / 16.0;

    c_ma /= 1024.0;
    c_mb /= 1024.0;
    let mut c_num = 0.0f64;
    let mut c_da2 = 0.0f64;
    let mut c_db2 = 0.0f64;
    for y in 16..48usize {
        let row = y * 64;
        for x in 16..48usize {
            let da = ra[row + x] as f64 - c_ma;
            let db = rb[row + x] as f64 - c_mb;
            c_num += da * db;
            c_da2 += da * da;
            c_db2 += db * db;
        }
    }
    let c_den = (c_da2 * c_db2).sqrt();
    let ctr_ncc = if c_den <= 1e-6 {
        sub8_mean
    } else {
        (c_num / c_den).clamp(-1.0, 1.0)
    };

    // Global zero-mean normalized cross-correlation (contrast & exposure invariant)
    let mut g_ma = 0.0f64;
    let mut g_mb = 0.0f64;
    for i in 0..4096 {
        g_ma += ra[i] as f64;
        g_mb += rb[i] as f64;
    }
    g_ma /= 4096.0;
    g_mb /= 4096.0;
    let mut g_num = 0.0f64;
    let mut g_da2 = 0.0f64;
    let mut g_db2 = 0.0f64;
    for i in 0..4096 {
        let da = ra[i] as f64 - g_ma;
        let db = rb[i] as f64 - g_mb;
        g_num += da * db;
        g_da2 += da * da;
        g_db2 += db * db;
    }
    let g_den = (g_da2 * g_db2).sqrt();
    let struct_ncc = if g_den <= 1e-6 {
        mean_ssim
    } else {
        (g_num / g_den).clamp(-1.0, 1.0)
    };

    // Sobel edge-gradient magnitude cosine similarity across 62x62 interior
    let mut e_dot = 0.0f64;
    let mut e_a2 = 0.0f64;
    let mut e_b2 = 0.0f64;
    for y in 1..63usize {
        let rm1 = (y - 1) * 64;
        let r0 = y * 64;
        let rp1 = (y + 1) * 64;
        for x in 1..63usize {
            let gxa = -(ra[rm1 + x - 1] as f64)
                + (ra[rm1 + x + 1] as f64)
                - 2.0 * (ra[r0 + x - 1] as f64)
                + 2.0 * (ra[r0 + x + 1] as f64)
                - (ra[rp1 + x - 1] as f64)
                + (ra[rp1 + x + 1] as f64);
            let gya = -(ra[rm1 + x - 1] as f64)
                - 2.0 * (ra[rm1 + x] as f64)
                - (ra[rm1 + x + 1] as f64)
                + (ra[rp1 + x - 1] as f64)
                + 2.0 * (ra[rp1 + x] as f64)
                + (ra[rp1 + x + 1] as f64);

            let gxb = -(rb[rm1 + x - 1] as f64)
                + (rb[rm1 + x + 1] as f64)
                - 2.0 * (rb[r0 + x - 1] as f64)
                + 2.0 * (rb[r0 + x + 1] as f64)
                - (rb[rp1 + x - 1] as f64)
                + (rb[rp1 + x + 1] as f64);
            let gyb = -(rb[rm1 + x - 1] as f64)
                - 2.0 * (rb[rm1 + x] as f64)
                - (rb[rm1 + x + 1] as f64)
                + (rb[rp1 + x - 1] as f64)
                + 2.0 * (rb[rp1 + x] as f64)
                + (rb[rp1 + x + 1] as f64);

            let ma = (gxa * gxa + gya * gya).sqrt();
            let mb = (gxb * gxb + gyb * gyb).sqrt();
            e_dot += ma * mb;
            e_a2 += ma * ma;
            e_b2 += mb * mb;
        }
    }
    let e_den = (e_a2 * e_b2).sqrt();
    let edge_corr = if e_den <= 1e-6 {
        0.0
    } else {
        (e_dot / e_den).clamp(0.0, 1.0)
    };

    AlignmentMetrics {
        mean_ssim,
        top12_ssim,
        p25_ssim,
        ctr_min,
        sub8_p25,
        sub8_mean,
        struct_ncc,
        ctr_ncc,
        edge_corr,
    }
}

fn better_metrics(a: AlignmentMetrics, b: AlignmentMetrics) -> AlignmentMetrics {
    let score = |m: AlignmentMetrics| -> f64 {
        let base = m.mean_ssim.max(m.top12_ssim * 0.96).max(m.struct_ncc * 0.94);
        // Penalize candidate transforms whose central subject zone disagrees (burst poses)
        if m.ctr_min < 0.72 || m.sub8_p25 < 0.66 {
            base * 0.75
        } else {
            base
        }
    };
    if score(b) > score(a) {
        b
    } else {
        a
    }
}

/// Crop the taller/wider image to match the other's aspect ratio at 3 positions
/// (center, top/left, bottom/right) so 4:5 vs 9:16 or 1:1 vs 4:5 reposts align cleanly.
fn best_aspect_aligned_metrics(ga: &GrayImage, gb: &GrayImage) -> AlignmentMetrics {
    let (wa, ha) = ga.dimensions();
    let (wb, hb) = gb.dimensions();
    if wa < 16 || ha < 16 || wb < 16 || hb < 16 {
        return compute_alignment_metrics_64(ga, gb);
    }
    let ar_a = wa as f64 / ha as f64;
    let ar_b = wb as f64 / hb as f64;
    let ratio = (ar_a / ar_b).max(ar_b / ar_a);
    let mut best = AlignmentMetrics::default();
    if ratio <= 1.07 {
        return best;
    }

    if ar_a < ar_b {
        // A is taller than B -> crop A vertically to match B's aspect ratio
        let target_h = ((wa as f64 / ar_b).round() as u32).clamp(16, ha);
        let slack = ha.saturating_sub(target_h);
        for y0 in [slack / 2, 0, slack] {
            let ca = crop_imm(ga, 0, y0, wa, target_h).to_image();
            best = better_metrics(best, compute_alignment_metrics_64(&ca, gb));
        }
    } else {
        // A is wider than B -> crop A horizontally OR crop B vertically
        let target_w = ((ha as f64 * ar_b).round() as u32).clamp(16, wa);
        let slack_x = wa.saturating_sub(target_w);
        for x0 in [slack_x / 2, 0, slack_x] {
            let ca = crop_imm(ga, x0, 0, target_w, ha).to_image();
            best = better_metrics(best, compute_alignment_metrics_64(&ca, gb));
        }
    }
    best
}

#[derive(Debug, Clone, Copy)]
struct DiskAlignmentStats {
    global: AlignmentMetrics,
    crop_best: AlignmentMetrics,
    flip_best: AlignmentMetrics,
    rot_best: AlignmentMetrics,
}

/// Verify structural alignment on disk across global, border-trimmed, aspect-aligned,
/// center-cropped, horizontally flipped, and rotated transforms using the cached thumbnails.
fn verify_disk_alignment(
    a_idx: usize,
    b_idx: usize,
    a_path: Option<&str>,
    b_path: Option<&str>,
    rot_hint: Option<u16>,
    is_flip_hint: bool,
    is_crop_hint: bool,
    cache: &GrayThumbCache,
) -> Option<DiskAlignmentStats> {
    let ga = cache.get_or_load(a_idx, a_path)?;
    let gb = cache.get_or_load(b_idx, b_path)?;

    let global = compute_alignment_metrics_64(&ga, &gb);

    // Rotation check
    let rot_best = match rot_hint {
        Some(90) => better_metrics(
            compute_alignment_metrics_64(&ga, &rotate90(gb.as_ref())),
            compute_alignment_metrics_64(&ga, &rotate270(gb.as_ref())),
        ),
        Some(180) => compute_alignment_metrics_64(&ga, &rotate180(gb.as_ref())),
        Some(270) => better_metrics(
            compute_alignment_metrics_64(&ga, &rotate270(gb.as_ref())),
            compute_alignment_metrics_64(&ga, &rotate90(gb.as_ref())),
        ),
        _ => AlignmentMetrics::default(),
    };

    // Horizontal flip (mirror) check
    let flip_best = if is_flip_hint || global.mean_ssim < 0.78 {
        let fgb = flip_horizontal(gb.as_ref());
        let mut fb = compute_alignment_metrics_64(&ga, &fgb);
        fb = better_metrics(fb, best_aspect_aligned_metrics(&ga, &fgb));
        fb
    } else {
        AlignmentMetrics::default()
    };

    // Crop, aspect-ratio, and uniform-border trim check
    let mut crop_best = global;
    if is_crop_hint || global.mean_ssim < 0.80 {
        // 1. Aspect-ratio alignment (e.g. 4:5 IG vs 9:16 TikTok/FB)
        crop_best = better_metrics(crop_best, best_aspect_aligned_metrics(&ga, &gb));

        // 2. Uniform border trimming (letterbox/pillarbox bars)
        let ta = trim_uniform_borders(&ga);
        let tb = trim_uniform_borders(&gb);
        if let Some(ref ta_img) = ta {
            crop_best = better_metrics(crop_best, compute_alignment_metrics_64(ta_img, &gb));
            crop_best = better_metrics(crop_best, best_aspect_aligned_metrics(ta_img, &gb));
        }
        if let Some(ref tb_img) = tb {
            crop_best = better_metrics(crop_best, compute_alignment_metrics_64(&ga, tb_img));
            crop_best = better_metrics(crop_best, best_aspect_aligned_metrics(&ga, tb_img));
        }
        if let (Some(ref ta_img), Some(ref tb_img)) = (ta.as_ref(), tb.as_ref()) {
            crop_best = better_metrics(crop_best, compute_alignment_metrics_64(ta_img, tb_img));
        }

        // 3. Center 72% & 84% crops (captions/watermarks/frames)
        let (wa, ha) = ga.dimensions();
        let (wb, hb) = gb.dimensions();
        for frac in [0.72f32, 0.84f32] {
            let ca = crop_imm(
                ga.as_ref(),
                ((wa as f32 * (1.0 - frac) * 0.5) as u32).min(wa.saturating_sub(8)),
                ((ha as f32 * (1.0 - frac) * 0.5) as u32).min(ha.saturating_sub(8)),
                ((wa as f32 * frac) as u32).max(8).min(wa),
                ((ha as f32 * frac) as u32).max(8).min(ha),
            )
            .to_image();
            let cb = crop_imm(
                gb.as_ref(),
                ((wb as f32 * (1.0 - frac) * 0.5) as u32).min(wb.saturating_sub(8)),
                ((hb as f32 * (1.0 - frac) * 0.5) as u32).min(hb.saturating_sub(8)),
                ((wb as f32 * frac) as u32).max(8).min(wb),
                ((hb as f32 * frac) as u32).max(8).min(hb),
            )
            .to_image();
            crop_best = better_metrics(crop_best, compute_alignment_metrics_64(&ca, &gb));
            crop_best = better_metrics(crop_best, compute_alignment_metrics_64(&ga, &cb));
            crop_best = better_metrics(crop_best, compute_alignment_metrics_64(&ca, &cb));
        }
    }

    Some(DiskAlignmentStats {
        global,
        crop_best,
        flip_best,
        rot_best,
    })
}

/// Decode an image file (cached via `GrayThumbCache`) into a 12x12 grayscale luma vector
/// plus optional uniform-border-trimmed and aspect-cropped variants for still-video matching.
pub fn load_luma_12x12_variants(
    idx: usize,
    abs_path: &str,
    cache: &GrayThumbCache,
) -> Option<Vec<Vec<u8>>> {
    let gray = cache.get_or_load(idx, Some(abs_path))?;
    let mut variants = Vec::with_capacity(3);
    variants.push(resize(gray.as_ref(), 12, 12, FilterType::Triangle).into_raw());
    if let Some(trimmed) = trim_uniform_borders(&gray) {
        variants.push(resize(&trimmed, 12, 12, FilterType::Triangle).into_raw());
    }
    let (w, h) = gray.dimensions();
    if w >= 24 && h >= 24 {
        let cw = ((w as f32 * 0.76) as u32).max(12);
        let ch = ((h as f32 * 0.76) as u32).max(12);
        let c = crop_imm(gray.as_ref(), (w - cw) / 2, (h - ch) / 2, cw, ch).to_image();
        variants.push(resize(&c, 12, 12, FilterType::Triangle).into_raw());
    }
    Some(variants)
}

/// Evaluate one image pair and return `Some(MatchEdge)` if verified as duplicate.
#[allow(clippy::too_many_arguments)]
pub fn verify_image_pair(
    a_idx: usize,
    b_idx: usize,
    a: &AssetFingerprintInput,
    b: &AssetFingerprintInput,
    sa: &ParsedAssetSignals,
    sb: &ParsedAssetSignals,
    verify_ssim_on_disk: bool,
    cache: &GrayThumbCache,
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

    if let (Some(pa), Some(pb)) = (
        a.decoded_pixel_blake3.as_deref(),
        b.decoded_pixel_blake3.as_deref(),
    ) {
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

    // Check center-72%, mid-84%, aspect crops, border-trimmed, and 68% quadrant crop matches
    let mut crop_best = 0.0f64;
    let a_regions = [
        sa.crop_center,
        sa.crop_mid,
        sa.crop_aspect_1,
        sa.crop_aspect_2,
        sa.trim_phash,
    ];
    let b_regions = [
        sb.crop_center,
        sb.crop_mid,
        sb.crop_aspect_1,
        sb.crop_aspect_2,
        sb.trim_phash,
    ];

    if let Some(pa) = sa.phash {
        for rb in b_regions.iter().flatten() {
            crop_best = crop_best.max(1.0 - (hamming_u64(pa, *rb) as f64 / 64.0));
        }
        for qb in sb.crop_quadrants.iter().flatten() {
            crop_best = crop_best.max(1.0 - (hamming_u64(pa, *qb) as f64 / 64.0));
        }
    }
    if let Some(pb) = sb.phash {
        for ra in a_regions.iter().flatten() {
            crop_best = crop_best.max(1.0 - (hamming_u64(*ra, pb) as f64 / 64.0));
        }
        for qa in sa.crop_quadrants.iter().flatten() {
            crop_best = crop_best.max(1.0 - (hamming_u64(*qa, pb) as f64 / 64.0));
        }
    }
    for ra in a_regions.iter().flatten() {
        for rb in b_regions.iter().flatten() {
            crop_best = crop_best.max(1.0 - (hamming_u64(*ra, *rb) as f64 / 64.0));
        }
    }

    // Check horizontal flip (mirror) match
    let mut flip_best = 0.0f64;
    if let (Some(pa), Some(fb)) = (sa.phash, sb.flip_h) {
        flip_best = flip_best.max(1.0 - (hamming_u64(pa, fb) as f64 / 64.0));
    }
    if let (Some(fa), Some(pb)) = (sa.flip_h, sb.phash) {
        flip_best = flip_best.max(1.0 - (hamming_u64(fa, pb) as f64 / 64.0));
    }

    // Check dihedral rotations (90 / 180 / 270)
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
    let is_global_cand = pdq_sim >= 0.84 || (phash_sim >= 0.86 && dhash_sim >= 0.82);
    let is_crop_cand = crop_best >= 0.86 && (color_sim >= 0.35 || crop_best >= 0.90);
    let is_flip_cand = flip_best >= 0.87;
    let is_rot_cand = rot_best >= 0.88 && (color_sim >= 0.45 || rot_best >= 0.92);

    if !(is_global_cand || is_crop_cand || is_flip_cand || is_rot_cand) {
        return None;
    }

    let align_stats = if verify_ssim_on_disk {
        verify_disk_alignment(
            a_idx,
            b_idx,
            a.abs_path.as_deref(),
            b.abs_path.as_deref(),
            if is_rot_cand && rot_best > global_composite {
                rot_deg
            } else {
                None
            },
            is_flip_cand,
            is_crop_cand,
            cache,
        )
    } else {
        None
    };

    let mut matched_mode = "perceptual";
    let mut best_structural = 0.0f64;

    let passed = if let Some(s) = align_stats {
        let g = s.global;
        let c = s.crop_best;
        let f = s.flip_best;
        let r = s.rot_best;

        let center_intact = |m: AlignmentMetrics| -> bool {
            m.ctr_min >= 0.73 && m.sub8_p25 >= 0.68 && m.sub8_mean >= 0.78
        };

        let global_ok = is_global_cand
            && center_intact(g)
            && ((g.mean_ssim >= 0.75 && (g.p25_ssim >= 0.48 || g.top12_ssim >= 0.82))
                || (g.top12_ssim >= 0.84 && g.edge_corr >= 0.74 && global_composite >= 0.81));

        // Color filter / B&W / brightness / exposure graded duplicate
        let graded_ok = is_global_cand
            && center_intact(g)
            && g.struct_ncc >= 0.88
            && g.ctr_ncc >= 0.90
            && g.edge_corr >= 0.78
            && (pdq_sim >= 0.84 || phash_sim >= 0.86);

        let crop_ok = is_crop_cand
            && center_intact(c)
            && ((c.mean_ssim >= 0.78 && c.edge_corr >= 0.68)
                || (c.struct_ncc >= 0.88 && c.ctr_ncc >= 0.90 && c.edge_corr >= 0.76));

        let flip_ok = is_flip_cand
            && center_intact(f)
            && ((f.mean_ssim >= 0.78 && f.edge_corr >= 0.68)
                || (f.struct_ncc >= 0.88 && f.ctr_ncc >= 0.90 && f.edge_corr >= 0.76));

        let rot_ok = is_rot_cand && center_intact(r) && r.mean_ssim >= 0.80 && r.edge_corr >= 0.70;

        if rot_ok && r.mean_ssim >= g.mean_ssim + 0.05 {
            matched_mode = "rotated";
            best_structural = r.mean_ssim;
            true
        } else if flip_ok && f.mean_ssim.max(f.struct_ncc) >= g.mean_ssim.max(g.struct_ncc) + 0.05 {
            matched_mode = "flipped";
            best_structural = f.mean_ssim.max(f.struct_ncc);
            true
        } else if global_ok {
            matched_mode = if g.top12_ssim > g.mean_ssim + 0.07 {
                "watermarked"
            } else {
                "perceptual"
            };
            best_structural = g.mean_ssim.max(g.top12_ssim * 0.96);
            true
        } else if graded_ok {
            matched_mode = "graded";
            best_structural = g.struct_ncc;
            true
        } else if crop_ok {
            matched_mode = "cropped";
            best_structural = c.mean_ssim.max(c.top12_ssim * 0.96).max(c.struct_ncc * 0.95);
            true
        } else {
            false
        }
    } else {
        // Metadata-only fallback when files are unavailable on disk
        if is_rot_cand && rot_best >= 0.92 {
            matched_mode = "rotated";
            true
        } else if is_flip_cand && flip_best >= 0.92 {
            matched_mode = "flipped";
            true
        } else {
            pdq_sim >= 0.91 || (phash_sim >= 0.93 && dhash_sim >= 0.90 && color_sim >= 0.70)
        }
    };

    if !passed {
        return None;
    }

    let hash_peak = global_composite.max(crop_best).max(flip_best).max(rot_best);
    let best_score = if best_structural > 0.0 {
        (0.50 * hash_peak + 0.42 * best_structural + 0.08 * color_sim).clamp(0.0, 0.999)
    } else {
        (0.85 * hash_peak + 0.15 * color_sim).clamp(0.0, 0.995)
    };

    let struct_tag = if best_structural > 0.0 {
        format!(", struct {:.2}", best_structural)
    } else {
        String::new()
    };

    let reason = match matched_mode {
        "rotated" => format!(
            "Rotated {}° visual match (rot {:.0}%{})",
            rot_deg.unwrap_or(90),
            rot_best * 100.0,
            struct_tag
        ),
        "flipped" => format!(
            "Mirrored/flipped visual match (flip {:.0}%{})",
            flip_best * 100.0,
            struct_tag
        ),
        "graded" => format!(
            "Color-graded / filter / B&W visual match (PDQ {:.0}%{})",
            pdq_sim * 100.0,
            struct_tag
        ),
        "cropped" => format!(
            "Cropped / bordered / aspect-ratio match (region {:.0}%{})",
            crop_best * 100.0,
            struct_tag
        ),
        "watermarked" => format!(
            "Watermark / caption / overlay resilient match (PDQ {:.0}%{})",
            pdq_sim * 100.0,
            struct_tag
        ),
        _ => format!(
            "Perceptual match (PDQ {:.0}%, pHash {:.0}%{})",
            pdq_sim * 100.0,
            phash_sim * 100.0,
            struct_tag
        ),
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
