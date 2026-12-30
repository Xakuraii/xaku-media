use std::collections::{BTreeSet, HashMap, HashSet};

use super::quality::{score_asset_quality, select_recommended_member};
use super::{
    AssetFingerprintInput, DuplicateGroupOut, DuplicateMemberOut, MatchEdge,
};

fn build_clusters_for_edges<'a>(
    assets: &[AssetFingerprintInput],
    edges: &[&'a MatchEdge],
    partial_mode: bool,
) -> Vec<(usize, Vec<usize>, HashMap<(usize, usize), &'a MatchEdge>)> {
    if edges.is_empty() {
        return Vec::new();
    }

    let mut adj: HashMap<usize, Vec<usize>> = HashMap::new();
    let mut edge_lookup: HashMap<(usize, usize), &'a MatchEdge> = HashMap::new();

    for e in edges {
        adj.entry(e.a_idx).or_default().push(e.b_idx);
        adj.entry(e.b_idx).or_default().push(e.a_idx);
        let key = if e.a_idx < e.b_idx {
            (e.a_idx, e.b_idx)
        } else {
            (e.b_idx, e.a_idx)
        };
        edge_lookup.entry(key).or_insert(e);
    }

    // Order anchors by (existing collection status first, highest degree, highest quality/size)
    let mut nodes: Vec<usize> = adj.keys().copied().collect();
    nodes.sort_by(|&x, &y| {
        let ex_x = assets[x].origin == "collection";
        let ex_y = assets[y].origin == "collection";
        let deg_x = adj.get(&x).map(|v| v.len()).unwrap_or(0);
        let deg_y = adj.get(&y).map(|v| v.len()).unwrap_or(0);
        ex_y.cmp(&ex_x)
            .then_with(|| deg_y.cmp(&deg_x))
            .then_with(|| assets[y].file_size.cmp(&assets[x].file_size))
    });

    let mut assigned: HashSet<usize> = HashSet::new();
    let mut clusters = Vec::new();

    for &anchor in &nodes {
        if assigned.contains(&anchor) {
            continue;
        }
        let mut neighbors = adj.get(&anchor).cloned().unwrap_or_default();
        neighbors.sort_by(|&x, &y| {
            let k1 = if anchor < x { (anchor, x) } else { (x, anchor) };
            let k2 = if anchor < y { (anchor, y) } else { (y, anchor) };
            let s1 = edge_lookup.get(&k1).map(|e| e.similarity_score).unwrap_or(0.0);
            let s2 = edge_lookup.get(&k2).map(|e| e.similarity_score).unwrap_or(0.0);
            s2.total_cmp(&s1)
        });

        let mut group = vec![anchor];
        assigned.insert(anchor);

        for cand in neighbors {
            if assigned.contains(&cand) {
                continue;
            }
            if partial_mode {
                // Keep clips attached directly to the longer/shared anchor clip
                group.push(cand);
                assigned.insert(cand);
                continue;
            }
            // Consistency check prevents blind transitive chaining A-B-C when A!~C
            let mut exact_link = false;
            let mut verified_links = 0usize;
            for &member in &group {
                let k = if member < cand {
                    (member, cand)
                } else {
                    (cand, member)
                };
                if let Some(edge) = edge_lookup.get(&k) {
                    verified_links += 1;
                    if edge.match_kind == "exact" {
                        exact_link = true;
                    }
                }
            }
            let ratio = verified_links as f64 / group.len() as f64;
            let anchor_key = if anchor < cand {
                (anchor, cand)
            } else {
                (cand, anchor)
            };
            let anchor_edge_sim = edge_lookup
                .get(&anchor_key)
                .map(|e| e.similarity_score)
                .unwrap_or(0.0);
            // Candidate is already directly verified against `anchor` (depth-1 star edge,
            // never a transitive hop). High-confidence direct matches to `anchor` (>= 0.90)
            // always join `anchor`'s album so multi-transform siblings (e.g. flip + crop + B&W
            // + letterbox of the same original) stay unified without enabling A-B-C chaining.
            let min_ratio = if group.len() <= 3 { 0.50 } else { 0.60 };
            if exact_link || anchor_edge_sim >= 0.90 || ratio >= min_ratio {
                group.push(cand);
                assigned.insert(cand);
            }
        }

        if group.len() >= 2 {
            clusters.push((anchor, group, edge_lookup.clone()));
        } else {
            assigned.remove(&anchor);
        }
    }

    clusters
}

/// Group verified pairwise duplicate edges into unified review albums.
pub fn build_duplicate_groups(
    assets: &[AssetFingerprintInput],
    edges: &[MatchEdge],
) -> Vec<DuplicateGroupOut> {
    if edges.is_empty() {
        return Vec::new();
    }

    let equiv_edges: Vec<&MatchEdge> = edges
        .iter()
        .filter(|e| e.match_kind != "partial_overlap")
        .collect();
    let partial_edges: Vec<&MatchEdge> = edges
        .iter()
        .filter(|e| e.match_kind == "partial_overlap")
        .collect();

    let mut raw_clusters = build_clusters_for_edges(assets, &equiv_edges, false);
    let mut partial_clusters = build_clusters_for_edges(assets, &partial_edges, true);
    raw_clusters.append(&mut partial_clusters);

    let mut groups_out = Vec::with_capacity(raw_clusters.len());
    let mut emitted_member_sets: HashSet<BTreeSet<usize>> = HashSet::new();

    for (anchor, mut member_indices, edge_lookup) in raw_clusters {
        let mset: BTreeSet<usize> = member_indices.iter().copied().collect();
        if !emitted_member_sets.insert(mset) {
            continue;
        }

        // Order members cleanly: existing collection first, then descending quality score
        let group_snapshot = member_indices.clone();
        member_indices.sort_by(|&a, &b| {
            let ex_a = assets[a].origin == "collection";
            let ex_b = assets[b].origin == "collection";
            let qa = score_asset_quality(&assets[a], assets, &group_snapshot).0;
            let qb = score_asset_quality(&assets[b], assets, &group_snapshot).0;
            ex_b.cmp(&ex_a).then_with(|| qb.total_cmp(&qa))
        });

        let mut has_exact = false;
        let mut has_visual = false;
        let mut has_partial = false;
        let mut sim_sum = 0.0f64;
        let mut sim_count = 0usize;

        let mut members_out = Vec::with_capacity(member_indices.len());
        for &idx in &member_indices {
            let asset = &assets[idx];
            // Pick best matching edge linking `idx` into this group (prefer anchor edge)
            let anchor_key = if idx < anchor { (idx, anchor) } else { (anchor, idx) };
            let chosen_edge = if idx != anchor {
                edge_lookup.get(&anchor_key).copied().or_else(|| {
                    member_indices.iter().filter(|&&o| o != idx).find_map(|&o| {
                        let k = if idx < o { (idx, o) } else { (o, idx) };
                        edge_lookup.get(&k).copied()
                    })
                })
            } else {
                member_indices.iter().filter(|&&o| o != idx).find_map(|&o| {
                    let k = if idx < o { (idx, o) } else { (o, idx) };
                    edge_lookup.get(&k).copied()
                })
            };

            let (mk, sim, reason, ov_sec, ov_cov) = if let Some(edge) = chosen_edge {
                (
                    edge.match_kind.clone(),
                    edge.similarity_score,
                    edge.match_reason.clone(),
                    edge.overlap_seconds,
                    edge.overlap_coverage,
                )
            } else {
                ("visual".to_string(), 0.90, "Reference version".to_string(), None, None)
            };

            match mk.as_str() {
                "exact" => has_exact = true,
                "partial_overlap" => has_partial = true,
                _ => has_visual = true,
            }
            sim_sum += sim;
            sim_count += 1;

            let (qscore, qnotes) = score_asset_quality(asset, assets, &member_indices);
            members_out.push(DuplicateMemberOut {
                asset_id: asset.asset_id.clone(),
                is_existing_collection: asset.origin == "collection",
                similarity_score: sim,
                match_kind: mk,
                match_reason: reason,
                overlap_seconds: ov_sec,
                overlap_coverage: ov_cov,
                quality_score: qscore,
                quality_notes: qnotes,
                is_recommended: false,
            });
        }

        let (rec_id, rec_reason) = select_recommended_member(&members_out, &member_indices, assets);
        if let Some(ref rid) = rec_id {
            for m in &mut members_out {
                if &m.asset_id == rid {
                    m.is_recommended = true;
                }
            }
        }

        let group_match_kind = if has_partial && !has_exact && !has_visual {
            "partial_overlap".to_string()
        } else if has_exact && !has_visual && !has_partial {
            "exact".to_string()
        } else if has_partial {
            "partial_overlap".to_string()
        } else {
            "visual".to_string()
        };

        let confidence = if sim_count > 0 {
            ((sim_sum / sim_count as f64) * 1000.0).round() / 1000.0
        } else {
            0.0
        };

        let has_img = member_indices
            .iter()
            .any(|&idx| assets[idx].media_type == "image");
        let has_vid = member_indices
            .iter()
            .any(|&idx| assets[idx].media_type == "video");
        let media_type = if has_img && has_vid {
            "mixed".to_string()
        } else {
            assets[member_indices[0]].media_type.clone()
        };
        let has_existing = members_out.iter().any(|m| m.is_existing_collection);
        let platforms: BTreeSet<&str> = member_indices
            .iter()
            .filter(|&&idx| assets[idx].origin != "collection")
            .map(|&idx| assets[idx].platform.as_str())
            .collect();
        let plat_label = platforms.into_iter().collect::<Vec<_>>().join(" + ");

        let media_label = if media_type == "mixed" {
            "photo + 1-frame video"
        } else {
            media_type.as_str()
        };

        let summary_reason = match group_match_kind.as_str() {
            "exact" => format!(
                "{} exact duplicate {}{}",
                members_out.len(),
                media_label,
                if has_existing { " (matches existing Collection)" } else if !plat_label.is_empty() { " across sources" } else { "" }
            ),
            "partial_overlap" => format!(
                "{} overlapping video edits/clips{}",
                members_out.len(),
                if has_existing { " (matches Collection)" } else { "" }
            ),
            _ => format!(
                "{} visually similar {} ({})",
                members_out.len(),
                media_label,
                if has_existing && !plat_label.is_empty() {
                    format!("Collection + {plat_label}")
                } else if !plat_label.is_empty() {
                    plat_label
                } else {
                    "same folder".to_string()
                }
            ),
        };

        groups_out.push(DuplicateGroupOut {
            media_type,
            match_kind: group_match_kind,
            confidence,
            summary_reason,
            recommended_asset_id: rec_id,
            recommendation_reason: rec_reason,
            members: members_out,
        });
    }

    groups_out
}
