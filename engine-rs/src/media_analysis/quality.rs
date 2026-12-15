use super::{AssetFingerprintInput, DuplicateMemberOut};

/// Compute an advisory normalized quality score `[0, 100]` and human-readable explanation.
/// Takes resolution, actual sharpness (to avoid favoring blurry upscales), file integrity,
/// format preservation, video duration completeness, bitrate density, and audio into account.
pub fn score_asset_quality(
    asset: &AssetFingerprintInput,
    all_assets: &[AssetFingerprintInput],
    group_indices: &[usize],
) -> (f64, String) {
    let mut notes: Vec<String> = Vec::new();
    let w = asset.width.unwrap_or(0) as f64;
    let h = asset.height.unwrap_or(0) as f64;
    let pixels = w * h;

    if asset.media_type == "image" {
        let max_group_sharpness = group_indices
            .iter()
            .filter_map(|&idx| all_assets[idx].sharpness_score)
            .fold(0.0f64, f64::max);
        let min_group_pixels = group_indices
            .iter()
            .filter_map(|&idx| match (all_assets[idx].width, all_assets[idx].height) {
                (Some(pw), Some(ph)) if pw > 0 && ph > 0 => Some((pw as f64) * (ph as f64)),
                _ => None,
            })
            .fold(f64::MAX, f64::min);

        let sharp = asset.sharpness_score.unwrap_or(0.0);
        // Resolution score normalized roughly on [0, 50], capped by sharpness check
        let mut res_pts = if pixels > 0.0 {
            (pixels.sqrt() / 2200.0 * 45.0).clamp(5.0, 48.0)
        } else {
            0.0
        };

        // Upscale guard: if resolution is >2.2x smallest sibling's area AND sharpness lags significantly behind sharpest sibling
        let mut is_likely_upscaled = false;
        if min_group_pixels < f64::MAX
            && pixels > min_group_pixels * 2.2
            && max_group_sharpness > 30.0
            && sharp < max_group_sharpness * 0.55
        {
            res_pts *= 0.65;
            is_likely_upscaled = true;
            notes.push("Larger pixel size appears softer/upscaled".to_string());
        }

        let sharp_pts = (sharp.sqrt() / 25.0 * 32.0).clamp(0.0, 34.0);
        let ext_lower = asset.extension.to_ascii_lowercase();
        let format_pts = match ext_lower.as_str() {
            "png" | "tiff" | "tif" | "bmp" => {
                notes.push(format!("Lossless format ({})", ext_lower.to_ascii_uppercase()));
                10.0
            }
            "webp" => 8.0,
            "jpg" | "jpeg" => 5.0,
            _ => 4.0,
        };
        let size_pts = ((asset.file_size as f64 / (1024.0 * 1024.0)).sqrt() * 5.0).clamp(0.0, 8.0);
        let total = (res_pts + sharp_pts + format_pts + size_pts).clamp(0.0, 100.0);

        if w > 0.0 && h > 0.0 {
            notes.insert(0, format!("{}×{}", w as u32, h as u32));
        }
        if sharp > 0.0 && !is_likely_upscaled {
            notes.push(format!("sharpness {:.0}", sharp));
        }

        return ((total * 10.0).round() / 10.0, notes.join(" · "));
    }

    // Video quality scoring
    let dur = asset.duration_seconds.unwrap_or(0.0);
    let max_group_dur = group_indices
        .iter()
        .filter_map(|&idx| all_assets[idx].duration_seconds)
        .fold(0.0f64, f64::max);

    let completeness_pts = if max_group_dur > 0.5 && dur > 0.0 {
        (dur / max_group_dur).clamp(0.0, 1.0) * 32.0
    } else {
        16.0
    };
    let res_pts = if pixels > 0.0 {
        ((pixels / (1920.0 * 1080.0)).sqrt() * 28.0).clamp(4.0, 32.0)
    } else {
        0.0
    };
    let bitrate_pts = match asset.bitrate_bps {
        Some(bps) if bps > 0 => ((bps as f64 / 5_000_000.0).sqrt() * 18.0).clamp(2.0, 22.0),
        _ => ((asset.file_size as f64 / (10.0 * 1024.0 * 1024.0)).sqrt() * 14.0).clamp(1.0, 18.0),
    };
    let fps_pts = asset
        .fps
        .map(|f| (f / 60.0 * 8.0).clamp(1.0, 8.0))
        .unwrap_or(4.0);
    let audio_pts = if asset.has_audio { 6.0 } else { 0.0 };

    if w > 0.0 && h > 0.0 {
        notes.push(format!("{}×{}", w as u32, h as u32));
    }
    if dur > 0.0 {
        notes.push(format!("{:.1}s", dur));
    }
    if let Some(bps) = asset.bitrate_bps {
        notes.push(format!("{:.1} Mbps", bps as f64 / 1_000_000.0));
    }
    if asset.has_audio {
        notes.push("with audio".to_string());
    } else {
        notes.push("no audio".to_string());
    }

    let total = (completeness_pts + res_pts + bitrate_pts + fps_pts + audio_pts).clamp(0.0, 100.0);
    ((total * 10.0).round() / 10.0, notes.join(" · "))
}

pub fn select_recommended_member(
    members: &[DuplicateMemberOut],
    member_indices: &[usize],
    assets: &[AssetFingerprintInput],
) -> (Option<String>, String) {
    if members.is_empty() {
        return (None, "No valid candidates".to_string());
    }

    let mut ranked: Vec<(usize, &DuplicateMemberOut, &AssetFingerprintInput)> = members
        .iter()
        .zip(member_indices.iter())
        .map(|(m, &idx)| (idx, m, &assets[idx]))
        .collect();

    ranked.sort_by(|a, b| {
        b.1.quality_score
            .total_cmp(&a.1.quality_score)
            .then_with(|| b.1.is_existing_collection.cmp(&a.1.is_existing_collection))
            .then_with(|| b.2.file_size.cmp(&a.2.file_size))
    });

    let top = &ranked[0];
    let second = ranked.get(1);

    let score_gap = second
        .map(|s| top.1.quality_score - s.1.quality_score)
        .unwrap_or(100.0);

    if score_gap < 1.5 && top.1.match_kind == "exact" {
        if let Some(existing) = ranked.iter().find(|r| r.1.is_existing_collection) {
            return (
                Some(existing.1.asset_id.clone()),
                "Exact duplicate — keep existing Collection file to avoid unnecessary writes"
                    .to_string(),
            );
        }
        return (
            Some(top.1.asset_id.clone()),
            "Exact byte-identical copies — keep either version".to_string(),
        );
    }

    if score_gap < 1.5 {
        return (
            Some(top.1.asset_id.clone()),
            format!(
                "Comparable technical quality (tied within {:.1} pts); review side-by-side",
                score_gap
            ),
        );
    }

    let prefix = if top.1.is_existing_collection {
        "Keep existing Collection version"
    } else {
        "Recommended best version"
    };
    (
        Some(top.1.asset_id.clone()),
        format!("{prefix}: {}", top.1.quality_notes),
    )
}
