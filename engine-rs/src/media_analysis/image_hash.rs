use std::fs::File;
use std::io::BufReader;
use std::path::Path;
use std::sync::OnceLock;

use image::imageops::{
    crop_imm, flip_horizontal, resize, rotate180, rotate270, rotate90, FilterType,
};
use image::{DynamicImage, GrayImage, ImageDecoder, ImageReader, Limits};
use rayon::prelude::*;

use super::exact_hash::stream_blake3_file;
use super::{bounded_rayon_pool, ImageAnalysisInput, ImageAnalysisOutput};

struct DctTables {
    dct32: [[f32; 32]; 8],
    dct64: [[f32; 64]; 16],
}

fn dct_tables() -> &'static DctTables {
    static TABLES: OnceLock<DctTables> = OnceLock::new();
    TABLES.get_or_init(|| {
        let mut dct32 = [[0.0f32; 32]; 8];
        for k in 0..8 {
            for n in 0..32 {
                dct32[k][n] =
                    (std::f32::consts::PI * (2.0 * n as f32 + 1.0) * k as f32 / (2.0 * 32.0))
                        .cos();
            }
        }
        let mut dct64 = [[0.0f32; 64]; 16];
        for k in 0..16 {
            for n in 0..64 {
                dct64[k][n] =
                    (std::f32::consts::PI * (2.0 * n as f32 + 1.0) * k as f32 / (2.0 * 64.0))
                        .cos();
            }
        }
        DctTables { dct32, dct64 }
    })
}

fn median_f32(values: &mut [f32]) -> f32 {
    if values.is_empty() {
        return 0.0;
    }
    values.sort_by(|a, b| a.total_cmp(b));
    let mid = values.len() / 2;
    if values.len() % 2 == 1 {
        values[mid]
    } else {
        0.5 * (values[mid - 1] + values[mid])
    }
}

/// 64-bit separable DCT perceptual hash on a pre-resized 32x32 grayscale image.
pub fn compute_phash_64_from_32(small: &GrayImage) -> u64 {
    let tables = dct_tables();
    let raw = small.as_raw();

    // 1D DCT rows -> 32x8 intermediate
    let mut row_dct = [0.0f32; 32 * 8];
    for r in 0..32 {
        let row_slice = &raw[r * 32..(r + 1) * 32];
        for u in 0..8 {
            let mut sum = 0.0f32;
            let basis = &tables.dct32[u];
            for c in 0..32 {
                sum += row_slice[c] as f32 * basis[c];
            }
            row_dct[r * 8 + u] = sum;
        }
    }

    // 1D DCT cols -> 8x8 = 64 coeffs (include [0,0] in matrix, replace DC vs AC median cleanly)
    let mut vals = Vec::with_capacity(64);
    let mut ac_for_med = Vec::with_capacity(63);
    for v in 0..8 {
        let basis = &tables.dct32[v];
        for u in 0..8 {
            let mut sum = 0.0f32;
            for r in 0..32 {
                sum += row_dct[r * 8 + u] * basis[r];
            }
            vals.push(sum);
            if !(u == 0 && v == 0) {
                ac_for_med.push(sum);
            }
        }
    }
    let med = median_f32(&mut ac_for_med);
    let mut bits: u64 = 0;
    for (idx, val) in vals.iter().enumerate() {
        if *val > med {
            bits |= 1u64 << idx;
        }
    }
    bits
}

/// 64-bit separable DCT perceptual hash on an arbitrary grayscale image.
pub fn compute_phash_64(gray: &GrayImage) -> u64 {
    let small = resize(gray, 32, 32, FilterType::Triangle);
    compute_phash_64_from_32(&small)
}

/// 64-bit horizontal gradient difference hash (9x8).
pub fn compute_dhash_64(gray: &GrayImage) -> u64 {
    let small = resize(gray, 9, 8, FilterType::Triangle);
    let raw = small.as_raw();
    let mut bits: u64 = 0;
    let mut bit_idx = 0usize;
    for r in 0..8 {
        let row = &raw[r * 9..(r + 1) * 9];
        for c in 0..8 {
            if row[c] > row[c + 1] {
                bits |= 1u64 << bit_idx;
            }
            bit_idx += 1;
        }
    }
    bits
}

/// 256-bit PDQ-style DCT perceptual hash (top-left 16x16 AC-centered frequencies of 64x64 luma).
pub fn compute_pdq_256(gray: &GrayImage) -> [u64; 4] {
    let tables = dct_tables();
    let small = resize(gray, 64, 64, FilterType::Triangle);
    let raw = small.as_raw();

    let mut row_dct = [0.0f32; 64 * 16];
    for r in 0..64 {
        let row_slice = &raw[r * 64..(r + 1) * 64];
        for u in 0..16 {
            let basis = &tables.dct64[u];
            let mut sum = 0.0f32;
            for c in 0..64 {
                sum += row_slice[c] as f32 * basis[c];
            }
            row_dct[r * 16 + u] = sum;
        }
    }

    let mut coeffs = [0.0f32; 256];
    let mut ac = Vec::with_capacity(255);
    for v in 0..16 {
        let basis = &tables.dct64[v];
        for u in 0..16 {
            let mut sum = 0.0f32;
            for r in 0..64 {
                sum += row_dct[r * 16 + u] * basis[r];
            }
            let idx = v * 16 + u;
            coeffs[idx] = sum;
            if idx != 0 {
                ac.push(sum);
            }
        }
    }
    let med = median_f32(&mut ac);
    let mut words = [0u64; 4];
    for (idx, val) in coeffs.iter().enumerate() {
        if *val > med {
            words[idx / 64] |= 1u64 << (idx % 64);
        }
    }
    words
}

pub fn pdq_to_hex(words: &[u64; 4]) -> String {
    format!(
        "{:016x}{:016x}{:016x}{:016x}",
        words[0], words[1], words[2], words[3]
    )
}

pub fn hex_to_pdq(hex: &str) -> Option<[u64; 4]> {
    if hex.len() != 64 {
        return None;
    }
    Some([
        u64::from_str_radix(&hex[0..16], 16).ok()?,
        u64::from_str_radix(&hex[16..32], 16).ok()?,
        u64::from_str_radix(&hex[32..48], 16).ok()?,
        u64::from_str_radix(&hex[48..64], 16).ok()?,
    ])
}

pub fn u64_to_hex(v: u64) -> String {
    format!("{v:016x}")
}

pub fn hex_to_u64(hex: &str) -> Option<u64> {
    if hex.len() != 16 {
        return None;
    }
    u64::from_str_radix(hex, 16).ok()
}

/// Laplacian variance sharpness score computed on normalized 256x256 grayscale so resolution upscales do not cheat.
pub fn compute_laplacian_sharpness(gray: &GrayImage) -> f64 {
    let small = resize(gray, 256, 256, FilterType::Triangle);
    let raw = small.as_raw();
    let mut sum = 0.0f64;
    let mut sum_sq = 0.0f64;
    let mut count = 0u64;
    for y in 1..255 {
        for x in 1..255 {
            let center = raw[y * 256 + x] as f64;
            let lap = raw[(y - 1) * 256 + x] as f64
                + raw[(y + 1) * 256 + x] as f64
                + raw[y * 256 + (x - 1)] as f64
                + raw[y * 256 + (x + 1)] as f64
                - 4.0 * center;
            sum += lap;
            sum_sq += lap * lap;
            count += 1;
        }
    }
    if count == 0 {
        return 0.0;
    }
    let mean = sum / count as f64;
    (sum_sq / count as f64 - mean * mean).max(0.0)
}

/// Compact 24-bin coarse quantized RGB color histogram (2x2x2x3 -> 8*3? Use 2x2x2 + luminance = 16+8 = 24 bins).
pub fn compute_color_histogram(rgb: &image::RgbImage) -> Vec<f32> {
    // 24 bins: 16 quantized color cells (4 hue/chroma-like or 2x2x4 coarse RGB? No: R*4, G*2, B*2 = 16 bins) + 8 luma bins
    let small = resize(rgb, 64, 64, FilterType::Triangle);
    let raw = small.as_raw();
    let mut bins = vec![0.0f32; 24];
    let total = (raw.len() / 3).max(1) as f32;
    for px in raw.chunks_exact(3) {
        let r = px[0] as usize;
        let g = px[1] as usize;
        let b = px[2] as usize;
        let ri = r >> 6; // 0..3 -> compress to 2 bits? 4*2*2 = 16 bins
        let gi = g >> 7; // 0..1
        let bi = b >> 7; // 0..1
        bins[(ri << 2) | (gi << 1) | bi] += 1.0;
        let luma = (299 * r + 587 * g + 114 * b) / 1000;
        bins[16 + (luma >> 5).min(7)] += 1.0;
    }
    for b in bins.iter_mut() {
        *b /= total;
    }
    bins
}

/// Trim solid letterbox/pillarbox bars or 4-sided smooth-gradient Story frames (including
/// small `@username` border text) when margins occupy >= 4% and >= 40% content remains.
pub fn trim_uniform_borders(gray: &GrayImage) -> Option<GrayImage> {
    let (w, h) = gray.dimensions();
    if w < 32 || h < 32 {
        return None;
    }
    let raw = gray.as_raw();
    let max_trim_y = (h as f32 * 0.28) as u32;
    let max_trim_x = (w as f32 * 0.28) as u32;

    // Pass 1: Strict flat letterbox/pillarbox bars (top+bottom or left+right with similar flat color)
    let flat_row_avg = |y: u32| -> Option<u8> {
        let row = &raw[(y * w) as usize..((y + 1) * w) as usize];
        let mut min_v = 255u8;
        let mut max_v = 0u8;
        let mut sum = 0u32;
        let mut cnt = 0u32;
        let step = (w as usize / 32).max(1);
        let mut x = 0usize;
        while x < w as usize {
            let v = row[x];
            min_v = min_v.min(v);
            max_v = max_v.max(v);
            if max_v - min_v > 14 {
                return None;
            }
            sum += v as u32;
            cnt += 1;
            x += step;
        }
        Some((sum / cnt.max(1)) as u8)
    };
    let flat_col_avg = |x: u32, y0: u32, y1: u32| -> Option<u8> {
        let span = y1.saturating_sub(y0);
        let step = (span as usize / 32).max(1) as u32;
        let mut min_v = 255u8;
        let mut max_v = 0u8;
        let mut sum = 0u32;
        let mut cnt = 0u32;
        let mut y = y0;
        while y < y1 {
            let v = raw[(y * w + x) as usize];
            min_v = min_v.min(v);
            max_v = max_v.max(v);
            if max_v - min_v > 14 {
                return None;
            }
            sum += v as u32;
            cnt += 1;
            y += step;
        }
        Some((sum / cnt.max(1)) as u8)
    };

    let mut top = 0u32;
    while top < max_trim_y && flat_row_avg(top).is_some() {
        top += 1;
    }
    let mut bottom = h;
    while bottom > h.saturating_sub(max_trim_y)
        && bottom > top + 16
        && flat_row_avg(bottom - 1).is_some()
    {
        bottom -= 1;
    }
    let tb_pair = if top * 25 >= h && (h - bottom) * 25 >= h {
        match (flat_row_avg(0), flat_row_avg(h - 1)) {
            (Some(a), Some(b)) if a.abs_diff(b) <= 24 => true,
            _ => false,
        }
    } else {
        false
    };
    if !tb_pair {
        top = 0;
        bottom = h;
    }

    let mut left = 0u32;
    while left < max_trim_x && flat_col_avg(left, top, bottom).is_some() {
        left += 1;
    }
    let mut right = w;
    while right > w.saturating_sub(max_trim_x)
        && right > left + 16
        && flat_col_avg(right - 1, top, bottom).is_some()
    {
        right -= 1;
    }
    let lr_pair = if left * 25 >= w && (w - right) * 25 >= w {
        match (
            flat_col_avg(0, top, bottom),
            flat_col_avg(w - 1, top, bottom),
        ) {
            (Some(a), Some(b)) if a.abs_diff(b) <= 24 => true,
            _ => false,
        }
    } else {
        false
    };
    if !lr_pair {
        left = 0;
        right = w;
    }

    if tb_pair || lr_pair {
        let new_w = right.saturating_sub(left);
        let new_h = bottom.saturating_sub(top);
        if new_w * 5 >= w * 2 && new_h * 5 >= h * 2 {
            return Some(crop_imm(gray, left, top, new_w, new_h).to_image());
        }
    }

    // Pass 2: 4-sided smooth-gradient Story frame (requires >= 4% margins on ALL 4 sides)
    let is_smooth_row = |y: u32| -> bool {
        let row = &raw[(y * w) as usize..((y + 1) * w) as usize];
        let step = (w as usize / 64).max(1);
        let mut total = 0usize;
        let mut ok = 0usize;
        let mut x = 0usize;
        while x + step < w as usize {
            if row[x].abs_diff(row[x + step]) <= 5 {
                ok += 1;
            }
            total += 1;
            x += step;
        }
        total > 0 && ok * 100 >= total * 88
    };
    let is_smooth_col = |x: u32, y0: u32, y1: u32| -> bool {
        let span = y1.saturating_sub(y0) as usize;
        if span < 8 {
            return false;
        }
        let step = (span / 64).max(1);
        let mut total = 0usize;
        let mut ok = 0usize;
        let mut y = y0 as usize;
        while y + step < y1 as usize {
            let v1 = raw[y * w as usize + x as usize];
            let v2 = raw[(y + step) * w as usize + x as usize];
            if v1.abs_diff(v2) <= 5 {
                ok += 1;
            }
            total += 1;
            y += step;
        }
        total > 0 && ok * 100 >= total * 88
    };

    let mut s_top = 0u32;
    while s_top < max_trim_y && is_smooth_row(s_top) {
        s_top += 1;
    }
    let mut s_bottom = h;
    while s_bottom > h.saturating_sub(max_trim_y)
        && s_bottom > s_top + 16
        && is_smooth_row(s_bottom - 1)
    {
        s_bottom -= 1;
    }
    let mut s_left = 0u32;
    while s_left < max_trim_x && is_smooth_col(s_left, s_top, s_bottom) {
        s_left += 1;
    }
    let mut s_right = w;
    while s_right > w.saturating_sub(max_trim_x)
        && s_right > s_left + 16
        && is_smooth_col(s_right - 1, s_top, s_bottom)
    {
        s_right -= 1;
    }

    let four_sides = s_top * 25 >= h
        && (h - s_bottom) * 25 >= h
        && s_left * 25 >= w
        && (w - s_right) * 25 >= w;
    if !four_sides {
        return None;
    }

    let new_w = s_right.saturating_sub(s_left);
    let new_h = s_bottom.saturating_sub(s_top);
    if new_w * 5 < w * 2 || new_h * 5 < h * 2 {
        return None;
    }

    Some(crop_imm(gray, s_left, s_top, new_w, new_h).to_image())
}

fn compute_region_and_rotation_hashes(gray: &GrayImage) -> Vec<String> {
    let (w, h) = gray.dimensions();
    let mut out = Vec::with_capacity(11);

    // 1. Center 72% crop (handles borders, captions, TikTok/IG watermarks)
    let cw = ((w as f32 * 0.72) as u32).clamp(16, w);
    let ch = ((h as f32 * 0.72) as u32).clamp(16, h);
    let cx = (w - cw) / 2;
    let cy = (h - ch) / 2;
    let center_img = crop_imm(gray, cx, cy, cw, ch).to_image();
    out.push(format!("crop_center:{}", u64_to_hex(compute_phash_64(&center_img))));

    // 2. Mild 84% center crop (handles thin frames and 4:5 vs 9:16 slight crops)
    let mw = ((w as f32 * 0.84) as u32).clamp(16, w);
    let mh = ((h as f32 * 0.84) as u32).clamp(16, h);
    let mx = (w - mw) / 2;
    let my = (h - mh) / 2;
    let mid_img = crop_imm(gray, mx, my, mw, mh).to_image();
    out.push(format!("crop_mid:{}", u64_to_hex(compute_phash_64(&mid_img))));

    // 3-6. Four overlapping 68% corner crops (handles asymmetrical cropping & banner overlays)
    let qw = ((w as f32 * 0.68) as u32).clamp(16, w);
    let qh = ((h as f32 * 0.68) as u32).clamp(16, h);
    let tl = crop_imm(gray, 0, 0, qw, qh).to_image();
    let tr = crop_imm(gray, w.saturating_sub(qw), 0, qw, qh).to_image();
    let bl = crop_imm(gray, 0, h.saturating_sub(qh), qw, qh).to_image();
    let br = crop_imm(gray, w.saturating_sub(qw), h.saturating_sub(qh), qw, qh).to_image();
    out.push(format!("crop_tl:{}", u64_to_hex(compute_phash_64(&tl))));
    out.push(format!("crop_tr:{}", u64_to_hex(compute_phash_64(&tr))));
    out.push(format!("crop_bl:{}", u64_to_hex(compute_phash_64(&bl))));
    out.push(format!("crop_br:{}", u64_to_hex(compute_phash_64(&br))));

    // 7-10. Dihedral rotations (90, 180, 270 deg) + horizontal flip directly on 32x32 luma
    // (avoids double-downsampling blur so flip_h(img) matches phash(flip(img)) within ~0-2 bits)
    let base32 = resize(gray, 32, 32, FilterType::Triangle);
    let r90 = rotate90(&base32);
    let r180 = rotate180(&base32);
    let r270 = rotate270(&base32);
    let fh = flip_horizontal(&base32);
    out.push(format!("rot90:{}", u64_to_hex(compute_phash_64_from_32(&r90))));
    out.push(format!("rot180:{}", u64_to_hex(compute_phash_64_from_32(&r180))));
    out.push(format!("rot270:{}", u64_to_hex(compute_phash_64_from_32(&r270))));
    out.push(format!("flip_h:{}", u64_to_hex(compute_phash_64_from_32(&fh))));

    // 11. Aspect-ratio crops (catches 9:16 TikTok/Reels <-> 4:5 or 1:1 IG crops & 16:9 <-> 1:1)
    let ar = w as f32 / h.max(1) as f32;
    if ar < 0.72 && h >= 32 {
        // Tall portrait: full-width 4:5 and 1:1 center crops
        let h_45 = ((w as f32 * 1.25).round() as u32).clamp(16, h);
        if h_45 < h {
            let c45 = crop_imm(gray, 0, (h - h_45) / 2, w, h_45).to_image();
            out.push(format!("crop_a1:{}", u64_to_hex(compute_phash_64(&c45))));
        }
        let h_11 = w.clamp(16, h);
        if h_11 < h {
            let c11 = crop_imm(gray, 0, (h - h_11) / 2, w, h_11).to_image();
            out.push(format!("crop_a2:{}", u64_to_hex(compute_phash_64(&c11))));
        }
    } else if ar > 1.38 && w >= 32 {
        // Wide landscape: full-height 4:3 and 1:1 center crops
        let w_43 = ((h as f32 * 1.333).round() as u32).clamp(16, w);
        if w_43 < w {
            let c43 = crop_imm(gray, (w - w_43) / 2, 0, w_43, h).to_image();
            out.push(format!("crop_a1:{}", u64_to_hex(compute_phash_64(&c43))));
        }
        let w_11 = h.clamp(16, w);
        if w_11 < w {
            let c11 = crop_imm(gray, (w - w_11) / 2, 0, w_11, h).to_image();
            out.push(format!("crop_a2:{}", u64_to_hex(compute_phash_64(&c11))));
        }
    }

    // 12. Auto-trimmed border hash when solid letterbox/pillarbox bars are detected
    if let Some(trimmed) = trim_uniform_borders(gray) {
        out.push(format!("trim:{}", u64_to_hex(compute_phash_64(&trimmed))));
    }

    out
}

pub fn decode_image_safe(path: &Path) -> Result<DynamicImage, String> {
    let file = File::open(path).map_err(|e| format!("Open failed '{}': {e}", path.display()))?;
    let reader = BufReader::new(file);
    let mut img_reader = ImageReader::new(reader)
        .with_guessed_format()
        .map_err(|e| format!("Format detection failed '{}': {e}", path.display()))?;
    let mut limits = Limits::default();
    limits.max_image_width = Some(16384);
    limits.max_image_height = Some(16384);
    limits.max_alloc = Some(256 * 1024 * 1024);
    img_reader.limits(limits);
    let mut decoder = img_reader
        .into_decoder()
        .map_err(|e| format!("Image decoder init failed '{}': {e}", path.display()))?;
    let orientation = decoder.orientation().ok();
    let mut dyn_img = DynamicImage::from_decoder(decoder)
        .map_err(|e| format!("Image decode failed '{}': {e}", path.display()))?;
    if let Some(ori) = orientation {
        dyn_img.apply_orientation(ori);
    }
    Ok(dyn_img)
}

pub fn analyze_single_image(asset_id: String, abs_path: String) -> ImageAnalysisOutput {
    let path = Path::new(&abs_path);
    let exact_blake3 = match stream_blake3_file(path) {
        Ok(h) => h,
        Err(err) => {
            return ImageAnalysisOutput {
                asset_id,
                ok: false,
                error: Some(err),
                width: None,
                height: None,
                sharpness_score: None,
                exact_blake3: String::new(),
                decoded_pixel_blake3: None,
                phash_64: None,
                dhash_64: None,
                pdq_256: None,
                region_hashes: Vec::new(),
                color_hist: Vec::new(),
            };
        }
    };

    let dyn_img = match decode_image_safe(path) {
        Ok(img) => img,
        Err(err) => {
            return ImageAnalysisOutput {
                asset_id,
                ok: false,
                error: Some(err),
                width: None,
                height: None,
                sharpness_score: None,
                exact_blake3,
                decoded_pixel_blake3: None,
                phash_64: None,
                dhash_64: None,
                pdq_256: None,
                region_hashes: Vec::new(),
                color_hist: Vec::new(),
            };
        }
    };

    let rgb = dyn_img.to_rgb8();
    let (w, h) = rgb.dimensions();
    let gray = dyn_img.to_luma8();

    // Canonical decoded pixel digest (independent of metadata/EXIF/container)
    let mut px_hasher = blake3::Hasher::new();
    px_hasher.update(&w.to_le_bytes());
    px_hasher.update(&h.to_le_bytes());
    px_hasher.update(rgb.as_raw());
    let decoded_pixel_blake3 = px_hasher.finalize().to_hex().to_string();

    let phash_64 = u64_to_hex(compute_phash_64(&gray));
    let dhash_64 = u64_to_hex(compute_dhash_64(&gray));
    let pdq_256 = pdq_to_hex(&compute_pdq_256(&gray));
    let sharpness = compute_laplacian_sharpness(&gray);
    let color_hist = compute_color_histogram(&rgb);
    let region_hashes = compute_region_and_rotation_hashes(&gray);

    ImageAnalysisOutput {
        asset_id,
        ok: true,
        error: None,
        width: Some(w),
        height: Some(h),
        sharpness_score: Some(sharpness),
        exact_blake3,
        decoded_pixel_blake3: Some(decoded_pixel_blake3),
        phash_64: Some(phash_64),
        dhash_64: Some(dhash_64),
        pdq_256: Some(pdq_256),
        region_hashes,
        color_hist,
    }
}

pub fn analyze_images_batch(
    inputs: Vec<ImageAnalysisInput>,
) -> Result<Vec<ImageAnalysisOutput>, String> {
    let pool = bounded_rayon_pool()?;
    let results = pool.install(|| {
        inputs
            .into_par_iter()
            .map(|inp| analyze_single_image(inp.asset_id, inp.abs_path))
            .collect()
    });
    Ok(results)
}

/// Convert raw packed RGB24 frames extracted by FFmpeg (`width * height * 3` bytes each)
/// into compact perceptual frame fingerprints without intermediate PNG/JPEG disk I/O.
pub fn hash_video_frames_raw_bytes(
    width: u32,
    height: u32,
    timestamps: &[f64],
    raw_rgb: &[u8],
) -> Result<Vec<super::VideoFrameFingerprint>, String> {
    let frame_bytes = (width as usize)
        .checked_mul(height as usize)
        .and_then(|n| n.checked_mul(3))
        .ok_or_else(|| "Invalid frame dimensions".to_string())?;
    if frame_bytes == 0 {
        return Ok(Vec::new());
    }
    let frame_count = (raw_rgb.len() / frame_bytes).min(timestamps.len());
    let mut out = Vec::with_capacity(frame_count);

    for idx in 0..frame_count {
        let slice = &raw_rgb[idx * frame_bytes..(idx + 1) * frame_bytes];
        let mut luma_vec = Vec::with_capacity((width * height) as usize);
        for px in slice.chunks_exact(3) {
            let y = ((299u32 * px[0] as u32 + 587u32 * px[1] as u32 + 114u32 * px[2] as u32)
                / 1000) as u8;
            luma_vec.push(y);
        }
        let gray = GrayImage::from_raw(width, height, luma_vec)
            .ok_or_else(|| "Failed building GrayImage from FFmpeg buffer".to_string())?;
        let cw = ((width as f32 * 0.72) as u32).clamp(8, width);
        let ch = ((height as f32 * 0.72) as u32).clamp(8, height);
        let cx = (width - cw) / 2;
        let cy = (height - ch) / 2;
        let center_gray = crop_imm(&gray, cx, cy, cw, ch).to_image();

        // Compact 12x12 luminance patch grid (144 bytes -> 288 hex chars) for fast SSIM check
        let thumb_12 = resize(&gray, 12, 12, FilterType::Triangle);
        let mut luma_hex = String::with_capacity(288);
        for &b in thumb_12.as_raw() {
            use std::fmt::Write;
            let _ = write!(&mut luma_hex, "{b:02x}");
        }

        // Compact 16-bin coarse RGB color histogram quantized to u8 (sum ~ 255)
        let mut bins_u32 = [0u32; 16];
        let px_total = (slice.len() / 3).max(1) as u32;
        for px in slice.chunks_exact(3) {
            let ri = (px[0] >> 6) as usize;
            let gi = (px[1] >> 7) as usize;
            let bi = (px[2] >> 7) as usize;
            bins_u32[(ri << 2) | (gi << 1) | bi] += 1;
        }
        let color_16: Vec<u8> = bins_u32
            .iter()
            .map(|&c| ((c * 255) / px_total).min(255) as u8)
            .collect();

        let flip_gray = flip_horizontal(&gray);

        out.push(super::VideoFrameFingerprint {
            t: timestamps[idx],
            phash_64: u64_to_hex(compute_phash_64(&gray)),
            dhash_64: u64_to_hex(compute_dhash_64(&gray)),
            center_phash_64: u64_to_hex(compute_phash_64(&center_gray)),
            flip_phash_64: u64_to_hex(compute_phash_64(&flip_gray)),
            pdq_256: pdq_to_hex(&compute_pdq_256(&gray)),
            luma_12x12: luma_hex,
            color_16,
        });
    }
    Ok(out)
}
