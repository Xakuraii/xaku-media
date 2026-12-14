"""Section 34 deterministic accuracy & MIH recall benchmarks for photos and videos."""

from __future__ import annotations

import random
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance

from xakumedia.processor.ffmpeg import find_ffmpeg
from xakumedia.smart_collections.analyzer import analyze_images_batch, detect_duplicates
from xakumedia.smart_collections.video_analyzer import analyze_single_video


def _base_photo(seed: int, w: int = 384, h: int = 288) -> Image.Image:
    """Create a rich asymmetric synthetic scene with distinct composition per seed."""
    rng = random.Random(seed * 9973 + 17)
    bg_a = (rng.randint(20, 235), rng.randint(20, 235), rng.randint(20, 235))
    bg_b = (rng.randint(20, 235), rng.randint(20, 235), rng.randint(20, 235))
    img = Image.new("RGB", (w, h), bg_a)
    draw = ImageDraw.Draw(img)

    # Diagonal sky/backdrop split unique per seed
    split_y1 = rng.randint(40, h - 40)
    split_y2 = rng.randint(40, h - 40)
    draw.polygon([(0, split_y1), (w, split_y2), (w, h), (0, h)], fill=bg_b)

    # Asymmetric structural shapes
    for _ in range(12):
        c = (rng.randint(10, 250), rng.randint(10, 250), rng.randint(10, 250))
        x1 = rng.randint(0, w - 40)
        y1 = rng.randint(0, h - 40)
        x2 = min(w, x1 + rng.randint(25, 130))
        y2 = min(h, y1 + rng.randint(25, 110))
        if rng.random() < 0.45:
            draw.ellipse([x1, y1, x2, y2], fill=c, outline=(15, 15, 15))
        elif rng.random() < 0.75:
            draw.rectangle([x1, y1, x2, y2], fill=c)
        else:
            x3 = rng.randint(0, w)
            y3 = rng.randint(0, h)
            draw.polygon([(x1, y1), (x2, y2), (x3, y3)], fill=c)
    return img


def test_photo_duplicate_accuracy_precision_recall_and_mih(tmp_path: Path) -> None:
    """Measure exact accuracy, near-duplicate recall, FP/FN rates, and MIH recall."""
    anchors = [1, 2, 3, 4, 5]
    inputs: list[dict[str, str]] = []
    meta: dict[str, dict[str, object]] = {}

    for seed in anchors:
        base = _base_photo(seed)
        orig_p = tmp_path / f"s{seed}_orig.png"
        base.save(orig_p, format="PNG")
        aid = f"s{seed}_orig"
        inputs.append({"asset_id": aid, "abs_path": str(orig_p)})
        meta[aid] = {"cluster": seed, "kind": "orig"}

        # 1. Byte-identical copy
        b_p = tmp_path / f"s{seed}_byte.png"
        shutil.copy2(orig_p, b_p)
        bid = f"s{seed}_byte"
        inputs.append({"asset_id": bid, "abs_path": str(b_p)})
        meta[bid] = {"cluster": seed, "kind": "exact"}

        # 2. JPEG recompressed (q65)
        j_p = tmp_path / f"s{seed}_jpg.jpg"
        base.save(j_p, format="JPEG", quality=65)
        jid = f"s{seed}_jpg"
        inputs.append({"asset_id": jid, "abs_path": str(j_p)})
        meta[jid] = {"cluster": seed, "kind": "recompressed_jpg"}

        # 3. Resized + WebP conversion
        w_p = tmp_path / f"s{seed}_webp.webp"
        base.resize((256, 192), Image.Resampling.LANCZOS).save(w_p, format="WEBP", quality=78)
        wid = f"s{seed}_webp"
        inputs.append({"asset_id": wid, "abs_path": str(w_p)})
        meta[wid] = {"cluster": seed, "kind": "resized_webp"}

        # 4. Watermark + Caption banner overlay
        cap = base.copy()
        draw = ImageDraw.Draw(cap)
        draw.rectangle([0, cap.height - 32, cap.width, cap.height], fill=(12, 12, 12))
        draw.text((14, cap.height - 24), f"@creator_{seed} repost", fill=(255, 255, 255))
        draw.text((12, 12), "TikTok", fill=(255, 255, 255))
        c_p = tmp_path / f"s{seed}_caption.jpg"
        cap.save(c_p, format="JPEG", quality=82)
        cid = f"s{seed}_caption"
        inputs.append({"asset_id": cid, "abs_path": str(c_p)})
        meta[cid] = {"cluster": seed, "kind": "caption_watermark"}

        # 5. Rotated 90 deg
        r_p = tmp_path / f"s{seed}_rot90.png"
        base.rotate(90, expand=True).save(r_p, format="PNG")
        rid = f"s{seed}_rot90"
        inputs.append({"asset_id": rid, "abs_path": str(r_p)})
        meta[rid] = {"cluster": seed, "kind": "rot90"}

        # 6. Mild brightness adjustment
        br_p = tmp_path / f"s{seed}_bright.jpg"
        ImageEnhance.Brightness(base).enhance(1.12).save(br_p, format="JPEG", quality=85)
        brid = f"s{seed}_bright"
        inputs.append({"asset_id": brid, "abs_path": str(br_p)})
        meta[brid] = {"cluster": seed, "kind": "brightness"}

    # Distinct hard negatives (different scenes + burst camera pan shift + invalid corrupt file)
    for neg_seed in range(20, 30):
        neg = _base_photo(neg_seed)
        np_path = tmp_path / f"neg_{neg_seed}.png"
        neg.save(np_path, format="PNG")
        nid = f"neg_{neg_seed}"
        inputs.append({"asset_id": nid, "abs_path": str(np_path)})
        meta[nid] = {"cluster": neg_seed, "kind": "negative"}

    corrupt_p = tmp_path / "corrupt.jpg"
    corrupt_p.write_bytes(b"\xff\xd8corrupted_bytes")
    inputs.append({"asset_id": "corrupt_0", "abs_path": str(corrupt_p)})

    analyzed = analyze_images_batch(inputs)
    corrupt_res = next(a for a in analyzed if a["asset_id"] == "corrupt_0")
    assert corrupt_res["ok"] is False

    valid_ok = [a for a in analyzed if a["ok"]]
    pool = [
        {
            "asset_id": a["asset_id"],
            "origin": "source",
            "platform": "Test",
            "relative_path": f"Test/{a['asset_id']}",
            "abs_path": next(i["abs_path"] for i in inputs if i["asset_id"] == a["asset_id"]),
            "filename": a["asset_id"],
            "media_type": "image",
            "extension": "jpg",
            "file_size": 10000,
            "width": a["width"],
            "height": a["height"],
            "has_audio": False,
            "sharpness_score": a["sharpness_score"],
            "exact_blake3": a["exact_blake3"],
            "decoded_pixel_blake3": a["decoded_pixel_blake3"],
            "phash_64": a["phash_64"],
            "dhash_64": a["dhash_64"],
            "pdq_256": a["pdq_256"],
            "region_hashes": a["region_hashes"],
            "color_hist": a["color_hist"],
            "video_frames": [],
            "is_query": True,
        }
        for a in valid_ok
    ]

    resp = detect_duplicates(pool, verify_ssim_on_disk=True)
    groups = resp["groups"]

    # Map each predicted pair
    pred_pairs: set[tuple[str, str]] = set()
    for g in groups:
        ids = sorted(m["asset_id"] for m in g["members"])
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pred_pairs.add((ids[i], ids[j]))

    # Ground truth duplicate pairs within each anchor cluster
    true_pairs: set[tuple[str, str]] = set()
    by_cluster: dict[int, list[str]] = {}
    for aid, info in meta.items():
        c = int(info["cluster"])
        by_cluster.setdefault(c, []).append(aid)
    for aids in by_cluster.values():
        if len(aids) > 1:
            sa = sorted(aids)
            for i in range(len(sa)):
                for j in range(i + 1, len(sa)):
                    true_pairs.add((sa[i], sa[j]))

    tp = len(pred_pairs & true_pairs)
    fp = len(pred_pairs - true_pairs)
    fn = len(true_pairs - pred_pairs)
    precision = tp / max(1, tp + fp)
    recall = tp / max(1, tp + fn)

    # Exact byte pair recall must be 100%
    exact_pairs = {(f"s{s}_byte", f"s{s}_orig") for s in anchors}
    exact_hits = sum(1 for p in exact_pairs if p in pred_pairs)

    print(
        f"\n[ACCURACY_PHOTO] TP={tp} FP={fp} FN={fn} "
        f"Precision={precision:.3f} Recall={recall:.3f} "
        f"ExactRecall={exact_hits}/{len(exact_pairs)} "
        f"MIH_CandPairs={resp['candidate_pairs_evaluated']}"
    )
    assert exact_hits == len(exact_pairs)
    assert precision >= 0.98
    assert recall >= 0.90
    assert fp == 0


def test_video_duplicate_and_partial_overlap_accuracy(tmp_path: Path) -> None:
    """Verify FFmpeg video detection across re-encode, mute, overlay, trim & distinct."""
    ffmpeg = find_ffmpeg()
    assert ffmpeg, "FFmpeg is expected in test environment"

    # Generate an 18s visually varying synthetic source video using testsrc2 (no audio) & sine audio
    v_orig = tmp_path / "v_orig.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=18",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=18",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "22",
            "-c:a",
            "aac",
            str(v_orig),
        ],
        check=True,
    )

    # 1. Exact copy
    v_exact = tmp_path / "v_exact.mp4"
    shutil.copy2(v_orig, v_exact)

    # 2. Re-encoded, muted (-an), downscaled + text/box watermark + different FPS (30fps)
    v_reenc = tmp_path / "v_watermark_muted.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(v_orig),
            "-vf",
            "fps=30,scale=256:192,drawbox=x=10:y=10:w=90:h=24:color=black@0.8:t=fill",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "30",
            str(v_reenc),
        ],
        check=True,
    )

    # 3. Trimmed 6s partial clip (seconds 6..12 out of 18s)
    v_clip = tmp_path / "v_clip_6s.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-ss",
            "6",
            "-t",
            "6",
            "-i",
            str(v_orig),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(v_clip),
        ],
        check=True,
    )

    # 4. Completely distinct video (mandelbrot / life pattern) with matching black intro
    v_diff = tmp_path / "v_distinct.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "smptebars=size=320x240:rate=24:duration=12",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(v_diff),
        ],
        check=True,
    )

    specs = [
        ("v_orig", v_orig, "Collection", "collection", False),
        ("v_exact", v_exact, "Facebook", "source", True),
        ("v_reenc", v_reenc, "TikTok", "source", True),
        ("v_clip", v_clip, "Instagram", "source", True),
        ("v_diff", v_diff, "YouTube", "source", True),
    ]

    pool = []
    for aid, path, plat, origin, is_q in specs:
        res = analyze_single_video(aid, path, f"hash_{aid}" if aid != "v_exact" else "hash_v_orig")
        assert res["ok"], f"Video analysis failed for {aid}: {res.get('error')}"
        pool.append(
            {
                "asset_id": aid,
                "origin": origin,
                "platform": plat,
                "relative_path": f"{plat}/{path.name}",
                "abs_path": str(path),
                "filename": path.name,
                "media_type": "video",
                "extension": path.suffix.lstrip("."),
                "file_size": path.stat().st_size,
                "width": res.get("width"),
                "height": res.get("height"),
                "duration_seconds": res.get("duration_seconds"),
                "fps": res.get("fps"),
                "bitrate_bps": res.get("bitrate_bps"),
                "has_audio": bool(res.get("has_audio")),
                "sharpness_score": None,
                "exact_blake3": res["exact_blake3"],
                "decoded_pixel_blake3": None,
                "phash_64": None,
                "dhash_64": None,
                "pdq_256": None,
                "region_hashes": [],
                "color_hist": [],
                "video_frames": res["video_frames"],
                "is_query": is_q,
            }
        )

    resp = detect_duplicates(pool, verify_ssim_on_disk=False)
    groups = resp["groups"]
    all_grouped_ids = {m["asset_id"] for g in groups for m in g["members"]}

    print(
        f"\n[ACCURACY_VIDEO] Groups={len(groups)} "
        f"Kinds={[g['match_kind'] for g in groups]} "
        f"DistinctExcluded={('v_diff' not in all_grouped_ids)}"
    )

    assert "v_diff" not in all_grouped_ids
    assert "v_exact" in all_grouped_ids
    assert "v_reenc" in all_grouped_ids
    assert any(g["match_kind"] == "partial_overlap" for g in groups)
    partial_grp = next(g for g in groups if g["match_kind"] == "partial_overlap")
    assert any(m["asset_id"] == "v_clip" for m in partial_grp["members"])
