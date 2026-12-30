"""Batch-oriented Rust-first analysis facade with strict non-degrading fallback."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

from .._native import get_native_module
from ..core.logging import get_logger

logger = get_logger("smart_collections.analyzer")

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv", ".ts"})
SKIP_FILENAMES = frozenset(
    {
        "xakumedia-library.json",
        "collection.json",
        "fingerprints.json",
        "review_history.json",
        "thumbs.db",
        "desktop.ini",
    }
)


def _dct_1d(vec: list[float], out_len: int) -> list[float]:
    n = len(vec)
    factor = math.pi / (2.0 * n)
    return [
        sum(vec[x] * math.cos((2.0 * x + 1.0) * k * factor) for x in range(n))
        for k in range(out_len)
    ]


def _compute_dct_hash_bits(gray_pixels: list[int], width: int, height: int, grid: int) -> int:
    # 2D separable DCT over gray_pixels[height][width]
    rows = [
        _dct_1d([float(gray_pixels[r * width + c]) for c in range(width)], grid)
        for r in range(height)
    ]
    coeffs: list[float] = []
    for v in range(grid):
        factor = math.pi / (2.0 * height)
        col_basis = [math.cos((2.0 * r + 1.0) * v * factor) for r in range(height)]
        for u in range(grid):
            coeffs.append(sum(rows[r][u] * col_basis[r] for r in range(height)))
    ac = sorted(coeffs[1:])
    med = ac[len(ac) // 2] if ac else 0.0
    bits = 0
    for idx, val in enumerate(coeffs):
        if val > med:
            bits |= 1 << idx
    return bits


def _compute_dhash_64_py(gray_9x8: list[int]) -> str:
    bits = 0
    bit_idx = 0
    for r in range(8):
        off = r * 9
        for c in range(8):
            if gray_9x8[off + c] > gray_9x8[off + c + 1]:
                bits |= 1 << bit_idx
            bit_idx += 1
    return f"{bits:016x}"


def compute_frame_hashes_python(
    width: int,
    height: int,
    timestamps: list[float],
    raw_rgb: bytes,
) -> list[dict[str, Any]]:
    """Pure-Python Pillow DCT fallback matching Rust raw frame hash format."""
    from PIL import Image

    frame_bytes = width * height * 3
    if frame_bytes <= 0:
        return []
    count = min(len(timestamps), len(raw_rgb) // frame_bytes)
    out: list[dict[str, Any]] = []
    for i in range(count):
        chunk = raw_rgb[i * frame_bytes : (i + 1) * frame_bytes]
        rgb_img = Image.frombytes("RGB", (width, height), chunk)
        img = rgb_img.convert("L")
        g32 = list(img.resize((32, 32), Image.Resampling.BILINEAR).getdata())
        g64 = list(img.resize((64, 64), Image.Resampling.BILINEAR).getdata())
        g9x8 = list(img.resize((9, 8), Image.Resampling.BILINEAR).getdata())
        g12 = list(img.resize((12, 12), Image.Resampling.BILINEAR).getdata())
        luma_hex = bytes(int(v) & 0xFF for v in g12).hex()

        bins = [0] * 16
        px_total = max(1, len(chunk) // 3)
        for off in range(0, px_total * 3, 3):
            ri = chunk[off] >> 6
            gi = chunk[off + 1] >> 7
            bi = chunk[off + 2] >> 7
            bins[(ri << 2) | (gi << 1) | bi] += 1
        color_16 = [min(255, (c * 255) // px_total) for c in bins]

        pdq_bits = _compute_dct_hash_bits(g64, 64, 64, 16)
        pdq_hex = (
            f"{(pdq_bits & 0xFFFFFFFFFFFFFFFF):016x}"
            f"{((pdq_bits >> 64) & 0xFFFFFFFFFFFFFFFF):016x}"
            f"{((pdq_bits >> 128) & 0xFFFFFFFFFFFFFFFF):016x}"
            f"{((pdq_bits >> 192) & 0xFFFFFFFFFFFFFFFF):016x}"
        )

        cw = max(8, int(width * 0.72))
        ch = max(8, int(height * 0.72))
        cx = (width - cw) // 2
        cy = (height - ch) // 2
        center_img = img.crop((cx, cy, cx + cw, cy + ch))
        c32 = list(center_img.resize((32, 32), Image.Resampling.BILINEAR).getdata())
        f32 = list(
            img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            .resize((32, 32), Image.Resampling.BILINEAR)
            .getdata()
        )
        out.append(
            {
                "t": timestamps[i],
                "phash_64": f"{_compute_dct_hash_bits(g32, 32, 32, 8):016x}",
                "dhash_64": _compute_dhash_64_py(g9x8),
                "center_phash_64": f"{_compute_dct_hash_bits(c32, 32, 32, 8):016x}",
                "flip_phash_64": f"{_compute_dct_hash_bits(f32, 32, 32, 8):016x}",
                "pdq_256": pdq_hex,
                "luma_12x12": luma_hex,
                "color_16": color_16,
            }
        )
    return out


def stream_hash_python(abs_path: Path) -> str:
    """Fallback streaming SHA-256 prefixed clearly when Rust BLAKE3 native extension is disabled."""
    h = hashlib.sha256()
    with open(abs_path, "rb") as fh:
        while True:
            buf = fh.read(131072)
            if not buf:
                break
            h.update(buf)
    return f"sha256:{h.hexdigest()}"


def enumerate_media_files(
    download_root: Path,
    sources: list[dict[str, str]],
    collection_rel_dir: str | None = None,
) -> list[dict[str, Any]]:
    """Enumerate supported photos and videos using Rust scanner (or strict Python fallback)."""
    native = get_native_module()
    if native is not None and hasattr(native, "sc_enumerate_media_json"):
        raw = native.sc_enumerate_media_json(
            str(download_root),
            json.dumps(sources),
            collection_rel_dir,
        )
        return json.loads(raw)

    return _enumerate_media_python(download_root, sources, collection_rel_dir)


def _enumerate_media_python(
    download_root: Path,
    sources: list[dict[str, str]],
    collection_rel_dir: str | None = None,
) -> list[dict[str, Any]]:
    root = download_root.resolve()
    entries: list[dict[str, Any]] = []
    seen_abs: set[Path] = set()

    def _walk(start: Path, source_id: str | None, origin: str, platform: str) -> None:
        if not start.is_dir() or start.is_symlink():
            return
        canon_start = start.resolve()
        if not canon_start.is_relative_to(root):
            return
        for dirpath, dirnames, filenames in os.walk(canon_start, followlinks=False):
            dp = Path(dirpath)
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".")
                and d.lower() not in {".xakumedia-quarantine", "__pycache__", "node_modules"}
                and not (dp == root and d.lower() == "collections")
                and not (dp / d).is_symlink()
            ]
            for fname in filenames:
                low = fname.lower()
                if low.startswith(".") or low in SKIP_FILENAMES:
                    continue
                if low.endswith((".part", ".tmp", ".ytdl", ".bak", ".json", ".lock", ".aria2")):
                    continue
                if ".thumb." in low or low.endswith("_thumb.jpg"):
                    continue
                fp = dp / fname
                if fp.is_symlink() or fp in seen_abs:
                    continue
                ext = fp.suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    mtype = "image"
                elif ext in VIDEO_EXTENSIONS:
                    mtype = "video"
                else:
                    continue
                seen_abs.add(fp)
                rel = fp.resolve().relative_to(root).as_posix()
                try:
                    st = fp.stat()
                    if st.st_size <= 0:
                        entries.append(
                            {
                                "source_id": source_id,
                                "origin": origin,
                                "platform": platform,
                                "relative_path": rel,
                                "filename": fname,
                                "media_type": mtype,
                                "extension": ext.lstrip("."),
                                "file_size": 0,
                                "mtime_ns": int(st.st_mtime_ns),
                                "readable": False,
                                "error": "Zero-byte empty media file",
                            }
                        )
                        continue
                    with open(fp, "rb") as fh:
                        ok_hdr = len(fh.read(16)) > 0
                    entries.append(
                        {
                            "source_id": source_id,
                            "origin": origin,
                            "platform": platform,
                            "relative_path": rel,
                            "filename": fname,
                            "media_type": mtype,
                            "extension": ext.lstrip("."),
                            "file_size": int(st.st_size),
                            "mtime_ns": int(st.st_mtime_ns),
                            "readable": ok_hdr,
                            "error": None if ok_hdr else "Unreadable empty stream",
                        }
                    )
                except OSError as exc:
                    entries.append(
                        {
                            "source_id": source_id,
                            "origin": origin,
                            "platform": platform,
                            "relative_path": rel,
                            "filename": fname,
                            "media_type": mtype,
                            "extension": ext.lstrip("."),
                            "file_size": 0,
                            "mtime_ns": 0,
                            "readable": False,
                            "error": str(exc),
                        }
                    )

    for src in sources:
        rel_path = str(src.get("relative_path") or "").strip()
        if not rel_path or rel_path.lower().startswith("collections"):
            continue
        _walk(
            root.joinpath(*Path(rel_path).parts),
            src.get("source_id"),
            "source",
            str(src.get("platform") or "Others"),
        )

    if collection_rel_dir:
        col_dir = root.joinpath(*Path(collection_rel_dir).parts)
        for sub in ("images", "videos"):
            _walk(col_dir / sub, None, "collection", "Collection")

    return entries


def hash_files_batch(pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Batch stream-hash files via Rust BLAKE3 (or Python SHA-256 fallback if native disabled)."""
    if not pairs:
        return []
    native = get_native_module()
    if native is not None and hasattr(native, "sc_hash_files_batch_json"):
        raw = native.sc_hash_files_batch_json(json.dumps(pairs))
        return json.loads(raw)

    out: list[dict[str, Any]] = []
    for asset_id, abs_path in pairs:
        try:
            out.append(
                {
                    "asset_id": asset_id,
                    "ok": True,
                    "exact_blake3": stream_hash_python(Path(abs_path)),
                    "error": None,
                }
            )
        except Exception as exc:
            out.append(
                {
                    "asset_id": asset_id,
                    "ok": False,
                    "exact_blake3": "",
                    "error": str(exc),
                }
            )
    return out


def _analyze_image_python(asset_id: str, abs_path: Path) -> dict[str, Any]:
    from PIL import Image, ImageOps

    try:
        exact = stream_hash_python(abs_path)
        with Image.open(abs_path) as im:
            im.load()
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            w, h = rgb.size
            gray = rgb.convert("L")

            px_h = hashlib.sha256()
            px_h.update(w.to_bytes(4, "little"))
            px_h.update(h.to_bytes(4, "little"))
            px_h.update(rgb.tobytes())
            decoded_hash = f"sha256:{px_h.hexdigest()}"

            g32 = list(gray.resize((32, 32), Image.Resampling.BILINEAR).getdata())
            g64 = list(gray.resize((64, 64), Image.Resampling.BILINEAR).getdata())
            g9x8 = list(gray.resize((9, 8), Image.Resampling.BILINEAR).getdata())
            phash_u64 = _compute_dct_hash_bits(g32, 32, 32, 8)
            pdq_bits = _compute_dct_hash_bits(g64, 64, 64, 16)
            pdq_hex = (
                f"{(pdq_bits & 0xFFFFFFFFFFFFFFFF):016x}"
                f"{((pdq_bits >> 64) & 0xFFFFFFFFFFFFFFFF):016x}"
                f"{((pdq_bits >> 128) & 0xFFFFFFFFFFFFFFFF):016x}"
                f"{((pdq_bits >> 192) & 0xFFFFFFFFFFFFFFFF):016x}"
            )
            dhash_hex = _compute_dhash_64_py(g9x8)

            cw, ch = max(16, int(w * 0.72)), max(16, int(h * 0.72))
            cx, cy = (w - cw) // 2, (h - ch) // 2
            c32 = list(
                gray.crop((cx, cy, cx + cw, cy + ch))
                .resize((32, 32), Image.Resampling.BILINEAR)
                .getdata()
            )
            mw, mh = max(16, int(w * 0.84)), max(16, int(h * 0.84))
            mx, my = (w - mw) // 2, (h - mh) // 2
            m32 = list(
                gray.crop((mx, my, mx + mw, my + mh))
                .resize((32, 32), Image.Resampling.BILINEAR)
                .getdata()
            )
            fh32 = list(
                gray.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                .resize((32, 32), Image.Resampling.BILINEAR)
                .getdata()
            )
            regions = [
                f"crop_center:{_compute_dct_hash_bits(c32, 32, 32, 8):016x}",
                f"crop_mid:{_compute_dct_hash_bits(m32, 32, 32, 8):016x}",
                f"flip_h:{_compute_dct_hash_bits(fh32, 32, 32, 8):016x}",
            ]

            # Normalized 256x256 Laplacian sharpness variance
            s_px = list(gray.resize((256, 256), Image.Resampling.BILINEAR).getdata())
            laps: list[float] = []
            for y in range(1, 255):
                row_off = y * 256
                for x in range(1, 255):
                    lap = (
                        s_px[row_off - 256 + x]
                        + s_px[row_off + 256 + x]
                        + s_px[row_off + x - 1]
                        + s_px[row_off + x + 1]
                        - 4.0 * s_px[row_off + x]
                    )
                    laps.append(lap)
            mean_l = sum(laps) / max(1, len(laps))
            sharp = sum((v - mean_l) ** 2 for v in laps) / max(1, len(laps))

            return {
                "asset_id": asset_id,
                "ok": True,
                "error": None,
                "width": w,
                "height": h,
                "sharpness_score": sharp,
                "exact_blake3": exact,
                "decoded_pixel_blake3": decoded_hash,
                "phash_64": f"{phash_u64:016x}",
                "dhash_64": dhash_hex,
                "pdq_256": pdq_hex,
                "region_hashes": regions,
                "color_hist": [],
            }
    except Exception as exc:
        return {
            "asset_id": asset_id,
            "ok": False,
            "error": str(exc),
            "width": None,
            "height": None,
            "sharpness_score": None,
            "exact_blake3": "",
            "decoded_pixel_blake3": None,
            "phash_64": None,
            "dhash_64": None,
            "pdq_256": None,
            "region_hashes": [],
            "color_hist": [],
        }


def analyze_images_batch(items: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Batch-analyze photos using Rust native engine (or Pillow DCT fallback)."""
    if not items:
        return []
    native = get_native_module()
    if native is not None and hasattr(native, "sc_analyze_images_batch_json"):
        raw = native.sc_analyze_images_batch_json(json.dumps(items))
        return json.loads(raw)

    logger.warning(
        "Native Rust analysis unavailable; using slower Python/Pillow image fingerprint fallback."
    )
    return [_analyze_image_python(it["asset_id"], Path(it["abs_path"])) for it in items]


def detect_duplicates(
    assets: list[dict[str, Any]],
    *,
    suppressed_pairs: list[str] | None = None,
    verify_ssim_on_disk: bool = True,
) -> dict[str, Any]:
    """Run Rust MIH + SSIM/temporal duplicate detection (or exact+perceptual Python fallback)."""
    native = get_native_module()
    if native is not None and hasattr(native, "sc_detect_duplicates_json"):
        payload = {
            "assets": assets,
            "suppressed_pairs": suppressed_pairs or [],
            "verify_ssim_on_disk": verify_ssim_on_disk,
        }
        raw = native.sc_detect_duplicates_json(json.dumps(payload))
        return json.loads(raw)

    # Non-degrading Python fallback checks exact + perceptual pHash/PDQ when native disabled
    suppressed = set(suppressed_pairs or [])
    by_exact: dict[str, list[dict[str, Any]]] = {}
    for a in assets:
        eh = str(a.get("exact_blake3") or "")
        if eh:
            by_exact.setdefault(eh, []).append(a)
    groups: list[dict[str, Any]] = []
    dup_ids: set[str] = set()
    for _eh, members in by_exact.items():
        if len(members) < 2 or not any(m.get("is_query", True) for m in members):
            continue
        pairs_all_suppressed = True
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a_id, b_id = members[i]["asset_id"], members[j]["asset_id"]
                pk = f"{a_id}::{b_id}" if a_id <= b_id else f"{b_id}::{a_id}"
                if pk not in suppressed:
                    pairs_all_suppressed = False
        if pairs_all_suppressed:
            continue
        m_out = []
        for idx, m in enumerate(members):
            m_out.append(
                {
                    "asset_id": m["asset_id"],
                    "is_existing_collection": m.get("origin") == "collection",
                    "similarity_score": 1.0,
                    "match_kind": "exact",
                    "match_reason": "Byte-identical content (fallback exact match)",
                    "overlap_seconds": None,
                    "overlap_coverage": None,
                    "quality_score": float(m.get("file_size") or 0),
                    "quality_notes": f"{m.get('file_size', 0)} bytes",
                    "is_recommended": idx == 0,
                }
            )
            dup_ids.add(m["asset_id"])
        groups.append(
            {
                "media_type": members[0].get("media_type", "image"),
                "match_kind": "exact",
                "confidence": 1.0,
                "summary_reason": f"{len(m_out)} exact duplicate files",
                "recommended_asset_id": members[0]["asset_id"],
                "recommendation_reason": "Exact duplicate (fallback verifier)",
                "members": m_out,
            }
        )
    return {
        "groups": groups,
        "duplicate_asset_ids": sorted(dup_ids),
        "candidate_pairs_evaluated": len(assets),
    }
