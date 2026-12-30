use std::collections::{BTreeSet, HashMap, HashSet};

use rayon::prelude::*;

use super::image_hash::{hex_to_pdq, hex_to_u64};
use super::{normalized_pair_key, AssetFingerprintInput};

const MAX_MIH_BUCKET: usize = 384;

#[derive(Debug, Clone)]
pub struct ParsedVideoFrame {
    pub t: f64,
    pub phash: u64,
    pub dhash: u64,
    pub center_phash: u64,
    pub flip_phash: Option<u64>,
    pub pdq: Option<[u64; 4]>,
    pub luma_12x12: Vec<u8>,
    pub color_16: Vec<u8>,
    pub is_flat: bool,
}

#[derive(Debug, Clone)]
pub struct ParsedAssetSignals {
    pub pdq: Option<[u64; 4]>,
    pub phash: Option<u64>,
    pub dhash: Option<u64>,
    pub crop_center: Option<u64>,
    pub crop_mid: Option<u64>,
    pub crop_aspect_1: Option<u64>,
    pub crop_aspect_2: Option<u64>,
    pub trim_phash: Option<u64>,
    pub flip_h: Option<u64>,
    pub crop_quadrants: [Option<u64>; 4],
    pub rotations: [Option<u64>; 3], // 90, 180, 270
    pub video_frame_hashes: Vec<ParsedVideoFrame>,
    pub is_still_video: bool,
    pub still_rep_idx: Option<usize>,
}

fn is_flat_frame(phash: u64, luma_12x12: &[u8]) -> bool {
    if luma_12x12.len() == 144 {
        let mut sum = 0.0f64;
        let mut sum_sq = 0.0f64;
        for &v in luma_12x12 {
            let f = v as f64;
            sum += f;
            sum_sq += f * f;
        }
        let mean = sum / 144.0;
        let var = (sum_sq / 144.0 - mean * mean).max(0.0);
        // std-dev < 4.5 -> solid black/white/flat fade frame
        return var < 20.25;
    }
    phash == 0 || phash == u64::MAX
}

#[inline]
fn center_luma_ncc_12x12(a: &[u8], b: &[u8]) -> f64 {
    if a.len() != 144 || b.len() != 144 {
        return 0.0;
    }
    let mut ma = 0.0f64;
    let mut mb = 0.0f64;
    for y in 2..10 {
        let off = y * 12;
        for x in 2..10 {
            ma += a[off + x] as f64;
            mb += b[off + x] as f64;
        }
    }
    ma /= 64.0;
    mb /= 64.0;
    let mut num = 0.0f64;
    let mut da2 = 0.0f64;
    let mut db2 = 0.0f64;
    for y in 2..10 {
        let off = y * 12;
        for x in 2..10 {
            let da = a[off + x] as f64 - ma;
            let db = b[off + x] as f64 - mb;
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

/// Detect single-frame or dominant-still picture videos (e.g. a photo rendered as an .mp4
/// with music, fade-in/out, lyrics overlay, or subtle Ken Burns zoom) of ANY duration.
/// Returns the representative non-flat frame index when >= 70% of non-flat frames cluster
/// around one static picture.
pub fn detect_still_video_representative(frames: &[ParsedVideoFrame]) -> Option<usize> {
    if frames.is_empty() {
        return None;
    }
    let non_flat: Vec<usize> = frames
        .iter()
        .enumerate()
        .filter(|(_, f)| !f.is_flat)
        .map(|(i, _)| i)
        .collect();
    if non_flat.is_empty() {
        return if frames.len() == 1 { Some(0) } else { None };
    }
    if non_flat.len() == 1 {
        return Some(non_flat[0]);
    }

    // Evaluate up to 7 evenly spaced candidate medoid anchors across non-flat frames
    let sample_count = non_flat.len().min(7);
    let mut best_anchor = non_flat[non_flat.len() / 2];
    let mut best_hits = 0usize;

    for s in 0..sample_count {
        let pos = if sample_count == 1 {
            0
        } else {
            s * (non_flat.len() - 1) / (sample_count - 1)
        };
        let anchor_idx = non_flat[pos];
        let fa = &frames[anchor_idx];
        let mut hits = 0usize;
        for &k in &non_flat {
            if k == anchor_idx {
                hits += 1;
                continue;
            }
            let fk = &frames[k];
            let c_dist = (fa.center_phash ^ fk.center_phash).count_ones();
            let p_dist = (fa.phash ^ fk.phash).count_ones();
            let d_dist = (fa.dhash ^ fk.dhash).count_ones();
            let same_still = match (fa.pdq.as_ref(), fk.pdq.as_ref()) {
                (Some(a), Some(b)) => {
                    let pdq_d: u32 = a
                        .iter()
                        .zip(b.iter())
                        .map(|(x, y)| (x ^ y).count_ones())
                        .sum();
                    let ncc_ok = fa.luma_12x12.len() == 144
                        && fk.luma_12x12.len() == 144
                        && center_luma_ncc_12x12(&fa.luma_12x12, &fk.luma_12x12) >= 0.88;
                    (c_dist <= 7 && pdq_d <= 28) || (c_dist <= 9 && ncc_ok && pdq_d <= 36)
                }
                _ => c_dist <= 3 && p_dist <= 3 && d_dist <= 4,
            };
            if same_still {
                hits += 1;
            }
        }
        if hits > best_hits {
            best_hits = hits;
            best_anchor = anchor_idx;
        }
    }

    if best_hits * 10 >= non_flat.len() * 7 {
        Some(best_anchor)
    } else {
        None
    }
}

fn decode_hex_bytes(hex: &str) -> Vec<u8> {
    if hex.len() != 288 {
        return Vec::new();
    }
    let mut out = Vec::with_capacity(144);
    for i in (0..288).step_by(2) {
        if let Ok(b) = u8::from_str_radix(&hex[i..i + 2], 16) {
            out.push(b);
        } else {
            return Vec::new();
        }
    }
    out
}

pub fn parse_asset_signals(asset: &AssetFingerprintInput) -> ParsedAssetSignals {
    let pdq = asset.pdq_256.as_deref().and_then(hex_to_pdq);
    let phash = asset.phash_64.as_deref().and_then(hex_to_u64);
    let dhash = asset.dhash_64.as_deref().and_then(hex_to_u64);

    let mut crop_center = None;
    let mut crop_mid = None;
    let mut crop_aspect_1 = None;
    let mut crop_aspect_2 = None;
    let mut trim_phash = None;
    let mut flip_h = None;
    let mut crop_quadrants = [None; 4];
    let mut rotations = [None; 3];

    for entry in &asset.region_hashes {
        if let Some((tag, hex)) = entry.split_once(':') {
            let parsed = hex_to_u64(hex);
            match tag {
                "crop_center" => crop_center = parsed,
                "crop_mid" => crop_mid = parsed,
                "crop_a1" => crop_aspect_1 = parsed,
                "crop_a2" => crop_aspect_2 = parsed,
                "trim" => trim_phash = parsed,
                "flip_h" => flip_h = parsed,
                "crop_tl" => crop_quadrants[0] = parsed,
                "crop_tr" => crop_quadrants[1] = parsed,
                "crop_bl" => crop_quadrants[2] = parsed,
                "crop_br" => crop_quadrants[3] = parsed,
                "rot90" => rotations[0] = parsed,
                "rot180" => rotations[1] = parsed,
                "rot270" => rotations[2] = parsed,
                _ => {}
            }
        }
    }

    let mut video_frame_hashes = Vec::with_capacity(asset.video_frames.len());
    for vf in &asset.video_frames {
        if let (Some(p), Some(d), Some(cp)) = (
            hex_to_u64(&vf.phash_64),
            hex_to_u64(&vf.dhash_64),
            hex_to_u64(&vf.center_phash_64),
        ) {
            let luma = decode_hex_bytes(&vf.luma_12x12);
            let flat = is_flat_frame(p, &luma);
            video_frame_hashes.push(ParsedVideoFrame {
                t: vf.t,
                phash: p,
                dhash: d,
                center_phash: cp,
                flip_phash: if vf.flip_phash_64.len() == 16 {
                    hex_to_u64(&vf.flip_phash_64)
                } else {
                    None
                },
                pdq: if vf.pdq_256.len() == 64 {
                    hex_to_pdq(&vf.pdq_256)
                } else {
                    None
                },
                luma_12x12: luma,
                color_16: vf.color_16.clone(),
                is_flat: flat,
            });
        }
    }

    let still_rep_idx = if asset.media_type == "video" {
        detect_still_video_representative(&video_frame_hashes)
    } else {
        None
    };

    ParsedAssetSignals {
        pdq,
        phash,
        dhash,
        crop_center,
        crop_mid,
        crop_aspect_1,
        crop_aspect_2,
        trim_phash,
        flip_h,
        crop_quadrants,
        rotations,
        video_frame_hashes,
        is_still_video: still_rep_idx.is_some(),
        still_rep_idx,
    }
}

/// Split a 64-bit integer into four 16-bit MIH bands labeled `(band_idx << 16) | chunk`.
#[inline]
fn bands_u64(v: u64) -> [u32; 4] {
    [
        ((v & 0xFFFF) as u32),
        (1 << 16) | (((v >> 16) & 0xFFFF) as u32),
        (2 << 16) | (((v >> 32) & 0xFFFF) as u32),
        (3 << 16) | (((v >> 48) & 0xFFFF) as u32),
    ]
}

/// Split 256-bit PDQ into 16 non-overlapping 16-bit MIH bands `(band_idx << 16) | chunk`.
#[inline]
fn bands_pdq(words: &[u64; 4]) -> [u32; 16] {
    let mut out = [0u32; 16];
    for (wi, &w) in words.iter().enumerate() {
        for sub in 0..4 {
            let b_idx = (wi * 4 + sub) as u32;
            let chunk = ((w >> (sub * 16)) & 0xFFFF) as u32;
            out[b_idx as usize] = (b_idx << 16) | chunk;
        }
    }
    out
}

#[inline]
fn push_map(map: &mut HashMap<u32, Vec<usize>>, key: u32, idx: usize) {
    map.entry(key).or_default().push(idx);
}

#[inline]
fn query_band_exact_guarded(map: &HashMap<u32, Vec<usize>>, key: u32, out: &mut Vec<usize>) {
    if let Some(list) = map.get(&key) {
        if list.len() <= MAX_MIH_BUCKET {
            out.extend(list.iter().copied());
        }
    }
}

#[inline]
fn query_band_with_1bit_neighbors(
    map: &HashMap<u32, Vec<usize>>,
    key: u32,
    out: &mut Vec<usize>,
) {
    query_band_exact_guarded(map, key, out);
    for bit in 0..16u32 {
        let neighbor = key ^ (1u32 << bit);
        query_band_exact_guarded(map, neighbor, out);
    }
}

struct MihTables<'a> {
    exact_map: HashMap<&'a str, Vec<usize>>,
    pixel_map: HashMap<&'a str, Vec<usize>>,
    pdq_mih: HashMap<u32, Vec<usize>>,
    phash_mih: HashMap<u32, Vec<usize>>,
    dhash_mih: HashMap<u32, Vec<usize>>,
    region_mih: HashMap<u32, Vec<usize>>,
    video_frame_mih: HashMap<u32, Vec<usize>>,
    video_center_mih: HashMap<u32, Vec<usize>>,
    video_pdq_mih: HashMap<u32, Vec<usize>>,
}

fn probe_single_asset(
    i: usize,
    assets: &[AssetFingerprintInput],
    signals: &[ParsedAssetSignals],
    tables: &MihTables<'_>,
    suppressed_pairs: &HashSet<String>,
    candidate_buf: &mut Vec<usize>,
    video_hits: &mut HashMap<usize, usize>,
    cross_buf: &mut Vec<usize>,
    out_pairs: &mut Vec<(usize, usize)>,
) {
    let a = &assets[i];
    let sig = &signals[i];
    candidate_buf.clear();

    if !a.exact_blake3.is_empty() {
        if let Some(list) = tables.exact_map.get(a.exact_blake3.as_str()) {
            candidate_buf.extend(list.iter().copied());
        }
    }

    if a.media_type == "image" {
        if let Some(px) = a.decoded_pixel_blake3.as_deref() {
            if let Some(list) = tables.pixel_map.get(px) {
                candidate_buf.extend(list.iter().copied());
            }
        }
        if let Some(pdq) = sig.pdq.as_ref() {
            for key in bands_pdq(pdq) {
                query_band_with_1bit_neighbors(&tables.pdq_mih, key, candidate_buf);
            }
        }
        if let Some(ph) = sig.phash {
            for key in bands_u64(ph) {
                query_band_with_1bit_neighbors(&tables.phash_mih, key, candidate_buf);
                query_band_with_1bit_neighbors(&tables.region_mih, key, candidate_buf);
            }
        }
        if let Some(dh) = sig.dhash {
            for key in bands_u64(dh) {
                query_band_with_1bit_neighbors(&tables.dhash_mih, key, candidate_buf);
            }
        }
        for region_hash in [
            sig.crop_center,
            sig.crop_mid,
            sig.crop_aspect_1,
            sig.crop_aspect_2,
            sig.trim_phash,
            sig.flip_h,
        ]
        .into_iter()
        .flatten()
        {
            for key in bands_u64(region_hash) {
                query_band_with_1bit_neighbors(&tables.region_mih, key, candidate_buf);
            }
        }
        for qh in sig.crop_quadrants.iter().flatten() {
            for key in bands_u64(*qh) {
                query_band_with_1bit_neighbors(&tables.region_mih, key, candidate_buf);
            }
        }
        for rh in sig.rotations.iter().flatten() {
            for key in bands_u64(*rh) {
                query_band_with_1bit_neighbors(&tables.region_mih, key, candidate_buf);
            }
        }

        // Cross-media probe: image <-> still/photo video (including cropped/bordered/flipped)
        cross_buf.clear();
        if let Some(pdq) = sig.pdq.as_ref() {
            for key in bands_pdq(pdq) {
                query_band_exact_guarded(&tables.video_pdq_mih, key, cross_buf);
            }
        }
        for h in [sig.phash, sig.crop_center, sig.crop_mid, sig.trim_phash, sig.flip_h]
            .into_iter()
            .flatten()
        {
            for key in bands_u64(h) {
                query_band_with_1bit_neighbors(&tables.video_frame_mih, key, cross_buf);
                query_band_with_1bit_neighbors(&tables.video_center_mih, key, cross_buf);
            }
        }
        for &j in cross_buf.iter() {
            if signals[j].is_still_video {
                candidate_buf.push(j);
            }
        }
    } else if a.media_type == "video" {
        video_hits.clear();
        for vf in &sig.video_frame_hashes {
            if vf.is_flat {
                continue;
            }
            for key in bands_u64(vf.phash) {
                query_band_with_1bit_neighbors(&tables.video_frame_mih, key, candidate_buf);
            }
            for key in bands_u64(vf.center_phash) {
                query_band_with_1bit_neighbors(&tables.video_center_mih, key, candidate_buf);
            }
            if let Some(fp) = vf.flip_phash {
                for key in bands_u64(fp) {
                    query_band_with_1bit_neighbors(&tables.video_frame_mih, key, candidate_buf);
                }
            }
            if let Some(ref pdq) = vf.pdq {
                for key in bands_pdq(pdq) {
                    query_band_exact_guarded(&tables.video_pdq_mih, key, candidate_buf);
                }
            }
        }
        for &j in candidate_buf.iter() {
            if j != i && assets[j].media_type == "video" {
                *video_hits.entry(j).or_insert(0) += 1;
            }
        }

        // Cross-media probe when this video is a still/photo video
        cross_buf.clear();
        if let Some(rep_idx) = sig.still_rep_idx {
            if let Some(vf0) = sig.video_frame_hashes.get(rep_idx) {
                if let Some(ref pdq) = vf0.pdq {
                    for key in bands_pdq(pdq) {
                        query_band_with_1bit_neighbors(&tables.pdq_mih, key, cross_buf);
                    }
                }
                for key in bands_u64(vf0.phash) {
                    query_band_with_1bit_neighbors(&tables.phash_mih, key, cross_buf);
                    query_band_with_1bit_neighbors(&tables.region_mih, key, cross_buf);
                }
                for key in bands_u64(vf0.center_phash) {
                    query_band_with_1bit_neighbors(&tables.region_mih, key, cross_buf);
                    query_band_with_1bit_neighbors(&tables.phash_mih, key, cross_buf);
                }
                if let Some(fp) = vf0.flip_phash {
                    for key in bands_u64(fp) {
                        query_band_with_1bit_neighbors(&tables.phash_mih, key, cross_buf);
                        query_band_with_1bit_neighbors(&tables.region_mih, key, cross_buf);
                    }
                }
            }
        }

        candidate_buf.clear();
        if !a.exact_blake3.is_empty() {
            if let Some(list) = tables.exact_map.get(a.exact_blake3.as_str()) {
                candidate_buf.extend(list.iter().copied());
            }
        }
        for (&j, &hits) in video_hits.iter() {
            if hits >= 1 {
                candidate_buf.push(j);
            }
        }
        candidate_buf.extend(cross_buf.iter().copied());
    }

    candidate_buf.sort_unstable();
    candidate_buf.dedup();

    for &j in candidate_buf.iter() {
        if j == i {
            continue;
        }
        let same_type = assets[i].media_type == assets[j].media_type;
        let still_video_vs_image = (assets[i].media_type == "image" && signals[j].is_still_video)
            || (signals[i].is_still_video && assets[j].media_type == "image");
        if !same_type && !still_video_vs_image {
            continue;
        }
        let pair = if i < j { (i, j) } else { (j, i) };
        let key = normalized_pair_key(&assets[pair.0].asset_id, &assets[pair.1].asset_id);
        if suppressed_pairs.contains(&key) {
            continue;
        }
        out_pairs.push(pair);
    }
}

/// Generate candidate duplicate index pairs `(a_idx, b_idx)` (with `a_idx < b_idx`)
/// without exhaustive O(N^2) comparison. Respects incremental query flags and suppressed pairs.
pub fn generate_candidate_pairs(
    assets: &[AssetFingerprintInput],
    signals: &[ParsedAssetSignals],
    suppressed_pairs: &HashSet<String>,
    pool: &rayon::ThreadPool,
) -> Vec<(usize, usize)> {
    let n = assets.len();
    if n < 2 {
        return Vec::new();
    }

    let mut tables = MihTables {
        exact_map: HashMap::with_capacity(n),
        pixel_map: HashMap::with_capacity(n),
        pdq_mih: HashMap::new(),
        phash_mih: HashMap::new(),
        dhash_mih: HashMap::new(),
        region_mih: HashMap::new(),
        video_frame_mih: HashMap::new(),
        video_center_mih: HashMap::new(),
        video_pdq_mih: HashMap::new(),
    };

    for (idx, (asset, sig)) in assets.iter().zip(signals.iter()).enumerate() {
        if !asset.exact_blake3.is_empty() {
            tables
                .exact_map
                .entry(asset.exact_blake3.as_str())
                .or_default()
                .push(idx);
        }
        if asset.media_type == "image" {
            if let Some(px) = asset.decoded_pixel_blake3.as_deref() {
                if !px.is_empty() {
                    tables.pixel_map.entry(px).or_default().push(idx);
                }
            }
            if let Some(pdq) = sig.pdq.as_ref() {
                for key in bands_pdq(pdq) {
                    push_map(&mut tables.pdq_mih, key, idx);
                }
            }
            if let Some(ph) = sig.phash {
                for key in bands_u64(ph) {
                    push_map(&mut tables.phash_mih, key, idx);
                    push_map(&mut tables.region_mih, key, idx);
                }
            }
            if let Some(dh) = sig.dhash {
                for key in bands_u64(dh) {
                    push_map(&mut tables.dhash_mih, key, idx);
                }
            }
            for region_hash in [
                sig.crop_center,
                sig.crop_mid,
                sig.crop_aspect_1,
                sig.crop_aspect_2,
                sig.trim_phash,
                sig.flip_h,
            ]
            .into_iter()
            .flatten()
            {
                for key in bands_u64(region_hash) {
                    push_map(&mut tables.region_mih, key, idx);
                }
            }
            for qh in sig.crop_quadrants.iter().flatten() {
                for key in bands_u64(*qh) {
                    push_map(&mut tables.region_mih, key, idx);
                }
            }
            for rh in sig.rotations.iter().flatten() {
                for key in bands_u64(*rh) {
                    push_map(&mut tables.region_mih, key, idx);
                }
            }
        } else if asset.media_type == "video" {
            let mut local_keys = HashSet::new();
            let mut local_ckeys = HashSet::new();
            let mut local_pkeys = HashSet::new();
            for vf in &sig.video_frame_hashes {
                if vf.is_flat {
                    continue;
                }
                for key in bands_u64(vf.phash) {
                    if local_keys.insert(key) {
                        push_map(&mut tables.video_frame_mih, key, idx);
                    }
                }
                if let Some(fp) = vf.flip_phash {
                    for key in bands_u64(fp) {
                        if local_keys.insert(key) {
                            push_map(&mut tables.video_frame_mih, key, idx);
                        }
                    }
                }
                for key in bands_u64(vf.center_phash) {
                    if local_ckeys.insert(key) {
                        push_map(&mut tables.video_center_mih, key, idx);
                    }
                }
                if let Some(ref pdq) = vf.pdq {
                    for key in bands_pdq(pdq) {
                        if local_pkeys.insert(key) {
                            push_map(&mut tables.video_pdq_mih, key, idx);
                        }
                    }
                }
            }
        }
    }

    let query_indices: Vec<usize> = (0..n).filter(|&i| assets[i].is_query).collect();
    if query_indices.is_empty() {
        return Vec::new();
    }

    if query_indices.len() < 64 {
        let mut pairs: BTreeSet<(usize, usize)> = BTreeSet::new();
        let mut candidate_buf = Vec::with_capacity(64);
        let mut video_hits = HashMap::new();
        let mut cross_buf = Vec::with_capacity(32);
        let mut local_pairs = Vec::new();
        for i in query_indices {
            local_pairs.clear();
            probe_single_asset(
                i,
                assets,
                signals,
                &tables,
                suppressed_pairs,
                &mut candidate_buf,
                &mut video_hits,
                &mut cross_buf,
                &mut local_pairs,
            );
            pairs.extend(local_pairs.iter().copied());
        }
        return pairs.into_iter().collect();
    }

    // Parallel MIH probing across Rayon worker pool for large scans & Rescan All
    let chunk_results: Vec<Vec<(usize, usize)>> = pool.install(|| {
        query_indices
            .par_chunks(64)
            .map(|chunk| {
                let mut candidate_buf = Vec::with_capacity(64);
                let mut video_hits = HashMap::new();
                let mut cross_buf = Vec::with_capacity(32);
                let mut local_pairs = Vec::new();
                for &i in chunk {
                    probe_single_asset(
                        i,
                        assets,
                        signals,
                        &tables,
                        suppressed_pairs,
                        &mut candidate_buf,
                        &mut video_hits,
                        &mut cross_buf,
                        &mut local_pairs,
                    );
                }
                local_pairs.sort_unstable();
                local_pairs.dedup();
                local_pairs
            })
            .collect()
    });

    let mut all_pairs: Vec<(usize, usize)> = chunk_results.into_iter().flatten().collect();
    all_pairs.sort_unstable();
    all_pairs.dedup();
    all_pairs
}
