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


def test_same_room_burst_selfie_photos_and_videos_do_not_false_positive(tmp_path: Path) -> None:
    """Verify same-person/same-backdrop selfies (same duration/aspect) are NOT flagged."""
    # Photo pair: identical beige classroom backdrop, different foreground outfit/pose
    selfie_photos = []
    for variant in ("pose_a", "pose_b"):
        im = Image.new("RGB", (360, 480), (218, 204, 182))
        d = ImageDraw.Draw(im)
        # Same room walls/desks/window
        d.rectangle([280, 30, 345, 210], fill=(175, 160, 140))
        d.rectangle([0, 320, 360, 480], fill=(195, 178, 152))
        if variant == "pose_a":
            # Left-tilted face + white shirt
            d.ellipse([90, 90, 260, 290], fill=(235, 200, 180))
            d.rectangle([60, 295, 295, 480], fill=(240, 245, 255))
            d.rectangle([60, 50, 120, 310], fill=(60, 40, 30))
        else:
            # Tilted close-up + dark jacket + different angle
            d.ellipse([125, 130, 310, 340], fill=(228, 188, 168))
            d.rectangle([100, 345, 355, 480], fill=(35, 32, 38))
            d.polygon([(70, 80), (240, 40), (340, 190), (290, 360), (95, 260)], fill=(48, 32, 24))
        p = tmp_path / f"{variant}.jpg"
        im.save(p, format="JPEG", quality=88)
        selfie_photos.append({"asset_id": variant, "abs_path": str(p)})

    p_out = analyze_images_batch(selfie_photos)
    p_pool = [
        {
            "asset_id": a["asset_id"],
            "origin": "source",
            "platform": "TikTok",
            "relative_path": f"TikTok/{a['asset_id']}.jpg",
            "abs_path": next(
                x["abs_path"] for x in selfie_photos if x["asset_id"] == a["asset_id"]
            ),
            "filename": f"{a['asset_id']}.jpg",
            "media_type": "image",
            "extension": "jpg",
            "file_size": 50000,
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
        for a in p_out
    ]
    photo_resp = detect_duplicates(p_pool, verify_ssim_on_disk=True)
    assert len(photo_resp["groups"]) == 0

    # Video pair: two different 15s portrait clips with similar palette/room but different content
    ffmpeg = find_ffmpeg()
    assert ffmpeg
    v_a = tmp_path / "selfie_15s_a.mp4"
    v_b = tmp_path / "selfie_15s_b.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=0xD8CCB6:size=288x384:rate=24:duration=15",
            "-f", "lavfi", "-i", "testsrc2=size=180x220:rate=24:duration=15",
            "-filter_complex", "[0:v][1:v]overlay=50:70",
            "-c:v", "libx264", "-preset", "ultrafast", str(v_a),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=0xD8CCB6:size=288x384:rate=24:duration=15",
            "-f", "lavfi", "-i", "mandelbrot=size=200x240:rate=24",
            "-t", "15",
            "-filter_complex", "[0:v][1:v]overlay=40:80:shortest=1",
            "-c:v", "libx264", "-preset", "ultrafast", str(v_b),
        ],
        check=True,
    )

    v_pool = []
    for aid, vp in [("selfie_v1", v_a), ("selfie_v2", v_b)]:
        vr = analyze_single_video(aid, vp, f"hash_{aid}")
        assert vr["ok"]
        v_pool.append(
            {
                "asset_id": aid,
                "origin": "source",
                "platform": "TikTok",
                "relative_path": f"TikTok/{vp.name}",
                "abs_path": str(vp),
                "filename": vp.name,
                "media_type": "video",
                "extension": "mp4",
                "file_size": vp.stat().st_size,
                "width": vr.get("width"),
                "height": vr.get("height"),
                "duration_seconds": vr.get("duration_seconds"),
                "fps": vr.get("fps"),
                "bitrate_bps": vr.get("bitrate_bps"),
                "has_audio": False,
                "exact_blake3": vr["exact_blake3"],
                "video_frames": vr["video_frames"],
                "is_query": True,
            }
        )
    v_resp = detect_duplicates(v_pool, verify_ssim_on_disk=False)
    assert len(v_resp["groups"]) == 0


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


def test_one_frame_still_video_matches_photo_and_trimmed_cut_video_accuracy(
    tmp_path: Path,
) -> None:
    """Verify 1-frame/static videos match duplicate photos & short trimmed video cuts match."""
    ffmpeg = find_ffmpeg()
    assert ffmpeg, "FFmpeg is expected in test environment"

    # 1. Patterned photo + 1.5s static still video made from that exact photo
    photo_p = tmp_path / "portrait.png"
    photo_diff = tmp_path / "other_photo.png"
    _base_photo(seed=31, w=360, h=480).save(photo_p, format="PNG")
    _base_photo(seed=99, w=360, h=480).save(photo_diff, format="PNG")

    still_vid = tmp_path / "portrait_still.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error",
            "-loop", "1", "-i", str(photo_p),
            "-t", "1.5", "-r", "24", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(still_vid),
        ],
        check=True,
    )

    img_outs = {
        o["asset_id"]: o
        for o in analyze_images_batch(
            [
                {"asset_id": "img_match", "abs_path": str(photo_p)},
                {"asset_id": "img_diff", "abs_path": str(photo_diff)},
            ]
        )
    }
    sv_res = analyze_single_video("sv_match", still_vid, "hash_sv_match")
    assert sv_res["ok"]

    def _img_item(aid: str, p: Path, o: dict) -> dict:
        return {
            "asset_id": aid,
            "origin": "source",
            "platform": "Instagram",
            "relative_path": f"Instagram/{p.name}",
            "abs_path": str(p),
            "filename": p.name,
            "media_type": "image",
            "extension": "png",
            "file_size": p.stat().st_size,
            "width": o["width"],
            "height": o["height"],
            "has_audio": False,
            "sharpness_score": o["sharpness_score"],
            "exact_blake3": o["exact_blake3"],
            "decoded_pixel_blake3": o["decoded_pixel_blake3"],
            "phash_64": o["phash_64"],
            "dhash_64": o["dhash_64"],
            "pdq_256": o["pdq_256"],
            "region_hashes": o["region_hashes"],
            "color_hist": o["color_hist"],
            "video_frames": [],
            "is_query": True,
        }

    sv_item = {
        "asset_id": "sv_match",
        "origin": "source",
        "platform": "TikTok",
        "relative_path": f"TikTok/{still_vid.name}",
        "abs_path": str(still_vid),
        "filename": still_vid.name,
        "media_type": "video",
        "extension": "mp4",
        "file_size": still_vid.stat().st_size,
        "width": sv_res.get("width"),
        "height": sv_res.get("height"),
        "duration_seconds": sv_res.get("duration_seconds"),
        "fps": sv_res.get("fps"),
        "bitrate_bps": sv_res.get("bitrate_bps"),
        "has_audio": False,
        "exact_blake3": sv_res["exact_blake3"],
        "video_frames": sv_res["video_frames"],
        "is_query": True,
    }

    cross_resp = detect_duplicates(
        [
            _img_item("img_match", photo_p, img_outs["img_match"]),
            _img_item("img_diff", photo_diff, img_outs["img_diff"]),
            sv_item,
        ],
        verify_ssim_on_disk=True,
    )
    assert len(cross_resp["groups"]) == 1
    c_grp = cross_resp["groups"][0]
    assert c_grp["media_type"] == "mixed"
    assert {m["asset_id"] for m in c_grp["members"]} == {"img_match", "sv_match"}

    # 2. Full 12s clip vs 2.6s cut repost (diff duration, same underlying clip)
    v_full = tmp_path / "v_full_12s.mp4"
    v_cut = tmp_path / "v_cut_2_6s.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "testsrc2=size=320x240:rate=24:duration=12",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", str(v_full),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-ss", "3.0", "-i", str(v_full),
            "-t", "2.6", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", str(v_cut),
        ],
        check=True,
    )

    r_full = analyze_single_video("v_full", v_full, "hash_full")
    r_cut = analyze_single_video("v_cut", v_cut, "hash_cut")
    assert r_full["ok"] and r_cut["ok"]

    trim_resp = detect_duplicates(
        [
            {
                "asset_id": "v_full",
                "origin": "collection",
                "platform": "Collection",
                "relative_path": "Collections/C/videos/v_full.mp4",
                "abs_path": str(v_full),
                "filename": v_full.name,
                "media_type": "video",
                "extension": "mp4",
                "file_size": v_full.stat().st_size,
                "width": r_full.get("width"),
                "height": r_full.get("height"),
                "duration_seconds": r_full.get("duration_seconds"),
                "fps": r_full.get("fps"),
                "bitrate_bps": r_full.get("bitrate_bps"),
                "has_audio": False,
                "exact_blake3": r_full["exact_blake3"],
                "video_frames": r_full["video_frames"],
                "is_query": False,
            },
            {
                "asset_id": "v_cut",
                "origin": "source",
                "platform": "TikTok",
                "relative_path": "TikTok/u/videos/v_cut.mp4",
                "abs_path": str(v_cut),
                "filename": v_cut.name,
                "media_type": "video",
                "extension": "mp4",
                "file_size": v_cut.stat().st_size,
                "width": r_cut.get("width"),
                "height": r_cut.get("height"),
                "duration_seconds": r_cut.get("duration_seconds"),
                "fps": r_cut.get("fps"),
                "bitrate_bps": r_cut.get("bitrate_bps"),
                "has_audio": False,
                "exact_blake3": r_cut["exact_blake3"],
                "video_frames": r_cut["video_frames"],
                "is_query": True,
            },
        ],
        verify_ssim_on_disk=False,
    )
    assert len(trim_resp["groups"]) == 1
    assert {m["asset_id"] for m in trim_resp["groups"][0]["members"]} == {"v_full", "v_cut"}


def test_enhanced_photo_transforms_flip_aspect_crop_border_and_bw_filter(
    tmp_path: Path,
) -> None:
    """Verify mirrored flip, 4:5 vs 9:16 aspect crop, letterbox borders, and B&W/color filters."""
    base = _base_photo(seed=55, w=360, h=640)  # 9:16 portrait original
    orig_p = tmp_path / "orig_9_16.png"
    base.save(orig_p, format="PNG")

    # 1. Horizontally mirrored (front-camera TikTok vs IG selfie)
    flip_p = tmp_path / "mirrored.jpg"
    base.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(flip_p, format="JPEG", quality=82)

    # 2. 4:5 Instagram center crop (360x450) of the 9:16 original
    crop_p = tmp_path / "crop_4_5.jpg"
    base.crop((0, 95, 360, 545)).save(crop_p, format="JPEG", quality=82)

    # 3. Solid black letterbox bars added (top & bottom 70px bars)
    bordered = Image.new("RGB", (360, 780), (6, 6, 6))
    bordered.paste(base, (0, 70))
    border_p = tmp_path / "letterboxed.jpg"
    bordered.save(border_p, format="JPEG", quality=82)

    # 4. Black & white + contrast filter repost
    bw = ImageEnhance.Contrast(base.convert("L").convert("RGB")).enhance(1.30)
    bw_p = tmp_path / "bw_filter.jpg"
    bw.save(bw_p, format="JPEG", quality=82)

    # 5. Completely unrelated portrait photo (must NOT match)
    neg_p = tmp_path / "unrelated_portrait.png"
    _base_photo(seed=142, w=360, h=640).save(neg_p, format="PNG")

    inputs = [
        {"asset_id": "orig", "abs_path": str(orig_p)},
        {"asset_id": "flip", "abs_path": str(flip_p)},
        {"asset_id": "crop", "abs_path": str(crop_p)},
        {"asset_id": "border", "abs_path": str(border_p)},
        {"asset_id": "bw", "abs_path": str(bw_p)},
        {"asset_id": "neg", "abs_path": str(neg_p)},
    ]
    outs = analyze_images_batch(inputs)
    path_by_id = {x["asset_id"]: x["abs_path"] for x in inputs}
    pool = [
        {
            "asset_id": o["asset_id"],
            "origin": "source",
            "platform": "TikTok" if o["asset_id"] != "orig" else "Instagram",
            "relative_path": f"Test/{o['asset_id']}.jpg",
            "abs_path": path_by_id[o["asset_id"]],
            "filename": f"{o['asset_id']}.jpg",
            "media_type": "image",
            "extension": "jpg",
            "file_size": Path(path_by_id[o["asset_id"]]).stat().st_size,
            "width": o["width"],
            "height": o["height"],
            "has_audio": False,
            "sharpness_score": o["sharpness_score"],
            "exact_blake3": o["exact_blake3"],
            "decoded_pixel_blake3": o["decoded_pixel_blake3"],
            "phash_64": o["phash_64"],
            "dhash_64": o["dhash_64"],
            "pdq_256": o["pdq_256"],
            "region_hashes": o["region_hashes"],
            "color_hist": o["color_hist"],
            "video_frames": [],
            "is_query": True,
        }
        for o in outs
        if o["ok"]
    ]
    resp = detect_duplicates(pool, verify_ssim_on_disk=True)
    grouped = {m["asset_id"] for g in resp["groups"] for m in g["members"]}
    assert "neg" not in grouped
    assert {"orig", "flip", "crop", "border", "bw"}.issubset(grouped)


def test_same_pic_diff_audio_long_still_video_mirror_and_speed_shift(
    tmp_path: Path,
) -> None:
    """Detect same-picture videos with different audio/length, mirrored video, and 1.25x speed."""
    ffmpeg = find_ffmpeg()
    assert ffmpeg, "FFmpeg is expected in test environment"

    # Part A: Same picture rendered as 4s video (440Hz audio) vs 20s video (880Hz audio + fade-in)
    pic_p = tmp_path / "cover_pic.png"
    _base_photo(seed=73, w=320, h=420).save(pic_p, format="PNG")

    v_pic_a = tmp_path / "pic_song_a_4s.mp4"
    v_pic_b = tmp_path / "pic_song_b_20s_fade.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error",
            "-loop", "1", "-i", str(pic_p),
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
            "-t", "4", "-r", "24", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(v_pic_a),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error",
            "-loop", "1", "-i", str(pic_p),
            "-f", "lavfi", "-i", "sine=frequency=880:duration=20",
            "-vf", "fade=t=in:st=0:d=0.6",
            "-t", "20", "-r", "24", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(v_pic_b),
        ],
        check=True,
    )

    ra = analyze_single_video("pic_vid_a", v_pic_a, "hash_pva")
    rb = analyze_single_video("pic_vid_b", v_pic_b, "hash_pvb")
    assert ra["ok"] and rb["ok"]

    def _vid_entry(aid: str, vp: Path, r: dict) -> dict:
        return {
            "asset_id": aid,
            "origin": "source",
            "platform": "TikTok",
            "relative_path": f"TikTok/{vp.name}",
            "abs_path": str(vp),
            "filename": vp.name,
            "media_type": "video",
            "extension": "mp4",
            "file_size": vp.stat().st_size,
            "width": r.get("width"),
            "height": r.get("height"),
            "duration_seconds": r.get("duration_seconds"),
            "fps": r.get("fps"),
            "bitrate_bps": r.get("bitrate_bps"),
            "has_audio": bool(r.get("has_audio")),
            "exact_blake3": r["exact_blake3"],
            "video_frames": r["video_frames"],
            "is_query": True,
        }

    pic_vid_resp = detect_duplicates(
        [_vid_entry("pic_vid_a", v_pic_a, ra), _vid_entry("pic_vid_b", v_pic_b, rb)],
        verify_ssim_on_disk=False,
    )
    assert len(pic_vid_resp["groups"]) == 1
    assert pic_vid_resp["groups"][0]["match_kind"] == "visual"
    assert {m["asset_id"] for m in pic_vid_resp["groups"][0]["members"]} == {
        "pic_vid_a",
        "pic_vid_b",
    }

    # Part B: Motion video vs horizontally mirrored copy AND 1.25x sped-up copy
    v_mot = tmp_path / "motion_orig.mp4"
    v_flip = tmp_path / "motion_flipped.mp4"
    v_fast = tmp_path / "motion_1_25x.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "testsrc2=size=320x240:rate=24:duration=12",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", str(v_mot),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-i", str(v_mot),
            "-vf", "hflip",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25", str(v_flip),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-i", str(v_mot),
            "-vf", "setpts=0.8*PTS",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25", str(v_fast),
        ],
        check=True,
    )

    rm = analyze_single_video("v_mot", v_mot, "hash_vmot")
    rf = analyze_single_video("v_flip", v_flip, "hash_vflip")
    rs = analyze_single_video("v_fast", v_fast, "hash_vfast")
    assert rm["ok"] and rf["ok"] and rs["ok"]

    mot_resp = detect_duplicates(
        [
            _vid_entry("v_mot", v_mot, rm),
            _vid_entry("v_flip", v_flip, rf),
            _vid_entry("v_fast", v_fast, rs),
        ],
        verify_ssim_on_disk=False,
    )
    mot_grouped = {m["asset_id"] for g in mot_resp["groups"] for m in g["members"]}
    assert {"v_mot", "v_flip", "v_fast"}.issubset(mot_grouped)

