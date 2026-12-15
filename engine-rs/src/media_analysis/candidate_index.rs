use std::collections::{BTreeSet, HashMap, HashSet};

use super::image_hash::{hex_to_pdq, hex_to_u64};
use super::{normalized_pair_key, AssetFingerprintInput};

#[derive(Debug, Clone)]
pub struct ParsedVideoFrame {
    pub t: f64,
    pub phash: u64,
    pub dhash: u64,
    pub center_phash: u64,
    pub pdq: Option<[u64; 4]>,
    pub luma_12x12: Vec<u8>,
    pub color_16: Vec<u8>,
}

#[derive(Debug, Clone)]
pub struct ParsedAssetSignals {
    pub pdq: Option<[u64; 4]>,
    pub phash: Option<u64>,
    pub dhash: Option<u64>,
    pub crop_center: Option<u64>,
    pub crop_quadrants: [Option<u64>; 4],
    pub rotations: [Option<u64>; 3], // 90, 180, 270
    pub video_frame_hashes: Vec<ParsedVideoFrame>,
    pub is_still_video: bool,
}

/// Detect single-frame or static slideshow videos (e.g. a photo rendered as an .mp4)
/// so they can be cross-matched against duplicate photos safely.
pub fn is_static_still_video(frames: &[ParsedVideoFrame]) -> bool {
    if frames.is_empty() {
        return false;
    }
    if frames.len() == 1 {
        return true;
    }
    if frames.len() > 24 {
        return false;
    }
    let f0 = &frames[0];
    frames[1..].iter().all(|fk| {
        let c_dist = (f0.center_phash ^ fk.center_phash).count_ones();
        let pdq_ok = match (f0.pdq.as_ref(), fk.pdq.as_ref()) {
            (Some(a), Some(b)) => {
                let d: u32 = a.iter().zip(b.iter()).map(|(x, y)| (x ^ y).count_ones()).sum();
                d <= 18
            }
            _ => (f0.phash ^ fk.phash).count_ones() <= 8,
        };
        c_dist <= 6 && pdq_ok
    })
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
    let mut crop_quadrants = [None; 4];
    let mut rotations = [None; 3];

    for entry in &asset.region_hashes {
        if let Some((tag, hex)) = entry.split_once(':') {
            let parsed = hex_to_u64(hex);
            match tag {
                "crop_center" => crop_center = parsed,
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
            video_frame_hashes.push(ParsedVideoFrame {
                t: vf.t,
                phash: p,
                dhash: d,
                center_phash: cp,
                pdq: if vf.pdq_256.len() == 64 {
                    hex_to_pdq(&vf.pdq_256)
                } else {
                    None
                },
                luma_12x12: decode_hex_bytes(&vf.luma_12x12),
                color_16: vf.color_16.clone(),
            });
        }
    }

    let is_still_video = asset.media_type == "video" && is_static_still_video(&video_frame_hashes);

    ParsedAssetSignals {
        pdq,
        phash,
        dhash,
        crop_center,
        crop_quadrants,
        rotations,
        video_frame_hashes,
        is_still_video,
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

fn push_map(map: &mut HashMap<u32, Vec<usize>>, key: u32, idx: usize) {
    map.entry(key).or_default().push(idx);
}

fn query_band_with_1bit_neighbors(map: &HashMap<u32, Vec<usize>>, key: u32, out: &mut Vec<usize>) {
    if let Some(list) = map.get(&key) {
        out.extend(list.iter().copied());
    }
    for bit in 0..16u32 {
        let neighbor = key ^ (1u32 << bit);
        if let Some(list) = map.get(&neighbor) {
            out.extend(list.iter().copied());
        }
    }
}

/// Generate candidate duplicate index pairs `(a_idx, b_idx)` (with `a_idx < b_idx`)
/// without exhaustive O(N^2) comparison. Respects incremental query flags and suppressed pairs.
pub fn generate_candidate_pairs(
    assets: &[AssetFingerprintInput],
    signals: &[ParsedAssetSignals],
    suppressed_pairs: &HashSet<String>,
) -> Vec<(usize, usize)> {
    let n = assets.len();
    if n < 2 {
        return Vec::new();
    }

    let mut exact_map: HashMap<&str, Vec<usize>> = HashMap::with_capacity(n);
    let mut pixel_map: HashMap<&str, Vec<usize>> = HashMap::with_capacity(n);

    // Image MIH tables
    let mut pdq_mih: HashMap<u32, Vec<usize>> = HashMap::new();
    let mut phash_mih: HashMap<u32, Vec<usize>> = HashMap::new();
    let mut dhash_mih: HashMap<u32, Vec<usize>> = HashMap::new();
    // Shared lookup mapping both base phash and center/quadrant/rotated hashes into phash/crop space
    let mut region_mih: HashMap<u32, Vec<usize>> = HashMap::new();

    // Video frame MIH tables (maps 16-bit band keys from video frame phash / center_phash -> asset index)
    let mut video_frame_mih: HashMap<u32, Vec<usize>> = HashMap::new();
    let mut video_center_mih: HashMap<u32, Vec<usize>> = HashMap::new();
    let mut video_pdq_mih: HashMap<u32, Vec<usize>> = HashMap::new();

    for (idx, (asset, sig)) in assets.iter().zip(signals.iter()).enumerate() {
        if !asset.exact_blake3.is_empty() {
            exact_map
                .entry(asset.exact_blake3.as_str())
                .or_default()
                .push(idx);
        }
        if asset.media_type == "image" {
            if let Some(px) = asset.decoded_pixel_blake3.as_deref() {
                if !px.is_empty() {
                    pixel_map.entry(px).or_default().push(idx);
                }
            }
            if let Some(pdq) = sig.pdq.as_ref() {
                for key in bands_pdq(pdq) {
                    push_map(&mut pdq_mih, key, idx);
                }
            }
            if let Some(ph) = sig.phash {
                for key in bands_u64(ph) {
                    push_map(&mut phash_mih, key, idx);
                    push_map(&mut region_mih, key, idx);
                }
            }
            if let Some(dh) = sig.dhash {
                for key in bands_u64(dh) {
                    push_map(&mut dhash_mih, key, idx);
                }
            }
            if let Some(cc) = sig.crop_center {
                for key in bands_u64(cc) {
                    push_map(&mut region_mih, key, idx);
                }
            }
            for qh in sig.crop_quadrants.iter().flatten() {
                for key in bands_u64(*qh) {
                    push_map(&mut region_mih, key, idx);
                }
            }
            for rh in sig.rotations.iter().flatten() {
                for key in bands_u64(*rh) {
                    push_map(&mut region_mih, key, idx);
                }
            }
        } else if asset.media_type == "video" {
            let mut local_keys = HashSet::new();
            let mut local_ckeys = HashSet::new();
            let mut local_pkeys = HashSet::new();
            for vf in &sig.video_frame_hashes {
                for key in bands_u64(vf.phash) {
                    if local_keys.insert(key) {
                        push_map(&mut video_frame_mih, key, idx);
                    }
                }
                for key in bands_u64(vf.center_phash) {
                    if local_ckeys.insert(key) {
                        push_map(&mut video_center_mih, key, idx);
                    }
                }
                if let Some(ref pdq) = vf.pdq {
                    for key in bands_pdq(pdq) {
                        if local_pkeys.insert(key) {
                            push_map(&mut video_pdq_mih, key, idx);
                        }
                    }
                }
            }
        }
    }

    let mut pairs: BTreeSet<(usize, usize)> = BTreeSet::new();
    let mut candidate_buf: Vec<usize> = Vec::with_capacity(64);
    let mut video_hits: HashMap<usize, usize> = HashMap::new();

    for i in 0..n {
        if !assets[i].is_query {
            continue;
        }
        let a = &assets[i];
        let sig = &signals[i];
        candidate_buf.clear();

        if !a.exact_blake3.is_empty() {
            if let Some(list) = exact_map.get(a.exact_blake3.as_str()) {
                candidate_buf.extend(list.iter().copied());
            }
        }

        if a.media_type == "image" {
            if let Some(px) = a.decoded_pixel_blake3.as_deref() {
                if let Some(list) = pixel_map.get(px) {
                    candidate_buf.extend(list.iter().copied());
                }
            }
            if let Some(pdq) = sig.pdq.as_ref() {
                for key in bands_pdq(pdq) {
                    // 1-bit probe across 16 bands guarantees 100% recall up to PDQ distance 31
                    query_band_with_1bit_neighbors(&pdq_mih, key, &mut candidate_buf);
                }
            }
            if let Some(ph) = sig.phash {
                for key in bands_u64(ph) {
                    query_band_with_1bit_neighbors(&phash_mih, key, &mut candidate_buf);
                    if let Some(list) = region_mih.get(&key) {
                        candidate_buf.extend(list.iter().copied());
                    }
                }
            }
            if let Some(dh) = sig.dhash {
                for key in bands_u64(dh) {
                    query_band_with_1bit_neighbors(&dhash_mih, key, &mut candidate_buf);
                }
            }
            if let Some(cc) = sig.crop_center {
                for key in bands_u64(cc) {
                    if let Some(list) = region_mih.get(&key) {
                        candidate_buf.extend(list.iter().copied());
                    }
                }
            }
            for qh in sig.crop_quadrants.iter().flatten() {
                for key in bands_u64(*qh) {
                    if let Some(list) = region_mih.get(&key) {
                        candidate_buf.extend(list.iter().copied());
                    }
                }
            }
            for rh in sig.rotations.iter().flatten() {
                for key in bands_u64(*rh) {
                    if let Some(list) = region_mih.get(&key) {
                        candidate_buf.extend(list.iter().copied());
                    }
                }
            }
            // Cross-media probe: image <-> 1-frame/static still video
            if let Some(pdq) = sig.pdq.as_ref() {
                for key in bands_pdq(pdq) {
                    if let Some(list) = video_pdq_mih.get(&key) {
                        for &j in list {
                            if signals[j].is_still_video {
                                candidate_buf.push(j);
                            }
                        }
                    }
                }
            }
            if let Some(ph) = sig.phash {
                for key in bands_u64(ph) {
                    let mut tmp = Vec::new();
                    query_band_with_1bit_neighbors(&video_frame_mih, key, &mut tmp);
                    for j in tmp {
                        if signals[j].is_still_video {
                            candidate_buf.push(j);
                        }
                    }
                }
            }
        } else if a.media_type == "video" {
            video_hits.clear();
            for vf in &sig.video_frame_hashes {
                for key in bands_u64(vf.phash) {
                    query_band_with_1bit_neighbors(&video_frame_mih, key, &mut candidate_buf);
                }
                for key in bands_u64(vf.center_phash) {
                    query_band_with_1bit_neighbors(&video_center_mih, key, &mut candidate_buf);
                }
                if let Some(ref pdq) = vf.pdq {
                    for key in bands_pdq(pdq) {
                        if let Some(list) = video_pdq_mih.get(&key) {
                            candidate_buf.extend(list.iter().copied());
                        }
                    }
                }
            }
            // Count video band hits to avoid absurd bucket explosions if a flat black frame appears
            for &j in &candidate_buf {
                if j != i && assets[j].media_type == "video" {
                    *video_hits.entry(j).or_insert(0) += 1;
                }
            }
            // Cross-media probe when this video is 1-frame/static still: probe image MIH tables
            let mut cross_img_hits: Vec<usize> = Vec::new();
            if sig.is_still_video {
                if let Some(vf0) = sig.video_frame_hashes.first() {
                    if let Some(ref pdq) = vf0.pdq {
                        for key in bands_pdq(pdq) {
                            query_band_with_1bit_neighbors(&pdq_mih, key, &mut cross_img_hits);
                        }
                    }
                    for key in bands_u64(vf0.phash) {
                        query_band_with_1bit_neighbors(&phash_mih, key, &mut cross_img_hits);
                    }
                }
            }
            // Also keep exact matches unconditionally
            let exact_vec: Vec<usize> = if !a.exact_blake3.is_empty() {
                exact_map
                    .get(a.exact_blake3.as_str())
                    .cloned()
                    .unwrap_or_default()
            } else {
                Vec::new()
            };
            candidate_buf.clear();
            candidate_buf.extend(exact_vec);
            for (j, hits) in &video_hits {
                if *hits >= 1 {
                    candidate_buf.push(*j);
                }
            }
            candidate_buf.extend(cross_img_hits);
        }

        candidate_buf.sort_unstable();
        candidate_buf.dedup();

        for &j in &candidate_buf {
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
            pairs.insert(pair);
        }
    }

    pairs.into_iter().collect()
}
