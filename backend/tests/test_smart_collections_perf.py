"""Section 33 measured initial, incremental, and 20k/100k scale benchmarks."""

from __future__ import annotations

import os
import random
import time
from pathlib import Path

from PIL import Image, ImageDraw

from xakumedia.db.repository import MediaRepository
from xakumedia.smart_collections.analyzer import detect_duplicates
from xakumedia.smart_collections.manager import SmartCollectionsManager
from xakumedia.smart_collections.repository import SmartCollectionsRepository


def _rss_mb() -> float:
    """Measure current process RSS memory cleanly on Windows without external deps."""
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        handle = k32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return pmc.WorkingSetSize / (1024 * 1024)
    except Exception:
        pass
    return 0.0


def _generate_fast_photos(folder: Path, count: int, start_seed: int = 0) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        seed = start_seed + i
        rng = random.Random(seed * 7919 + 31)
        bg = (rng.randint(15, 240), rng.randint(15, 240), rng.randint(15, 240))
        img = Image.new("RGB", (256, 256), bg)
        draw = ImageDraw.Draw(img)
        draw.polygon(
            [(0, rng.randint(30, 220)), (256, rng.randint(30, 220)), (256, 256), (0, 256)],
            fill=(rng.randint(15, 240), rng.randint(15, 240), rng.randint(15, 240)),
        )
        for _ in range(8):
            c = (rng.randint(10, 250), rng.randint(10, 250), rng.randint(10, 250))
            x1, y1 = rng.randint(0, 200), rng.randint(0, 200)
            x2, y2 = x1 + rng.randint(24, 90), y1 + rng.randint(24, 90)
            draw.rectangle([x1, y1, x2, y2], fill=c)
        img.save(folder / f"img_{seed:05d}.jpg", format="JPEG", quality=82)


def test_initial_and_incremental_scan_benchmarks(tmp_path: Path) -> None:
    """Measure initial scan on 100 photos and incremental scans (+0, +10, +100)."""
    dl_dir = tmp_path / "DL"
    src_dir = dl_dir / "Instagram" / "bench_user" / "images"
    _generate_fast_photos(src_dir, 100, start_seed=1)

    db_path = tmp_path / "bench.db"
    MediaRepository(db_path=db_path)
    mgr = SmartCollectionsManager(
        repository=SmartCollectionsRepository(db_path=db_path),
        download_dir=dl_dir,
    )
    col = mgr.create_collection(
        name="Bench Creator",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "Instagram",
                "source_name": "bench_user",
                "relative_path": "Instagram/bench_user",
            }
        ],
    )

    rss_before = _rss_mb()
    t0 = time.perf_counter()
    s_init = mgr.start_scan(col["id"], background=False)
    dt_init = time.perf_counter() - t0
    rss_after = _rss_mb()
    assert s_init["status"] == "completed"
    assert s_init["newly_analyzed"] == 100

    # Incremental unchanged scan (0 new files): reuses source + collection fingerprints (>= 100)
    t1 = time.perf_counter()
    s_inc0 = mgr.start_scan(col["id"], background=False)
    dt_inc0 = time.perf_counter() - t1
    assert s_inc0["reused_fingerprints"] >= 100
    assert s_inc0["newly_analyzed"] == 0

    # Incremental +10 new photos
    _generate_fast_photos(src_dir, 10, start_seed=1000)
    t2 = time.perf_counter()
    s_inc10 = mgr.start_scan(col["id"], background=False)
    dt_inc10 = time.perf_counter() - t2
    assert s_inc10["newly_analyzed"] == 10
    assert s_inc10["reused_fingerprints"] >= 100

    # Incremental +100 new photos
    _generate_fast_photos(src_dir, 100, start_seed=2000)
    t3 = time.perf_counter()
    s_inc100 = mgr.start_scan(col["id"], background=False)
    dt_inc100 = time.perf_counter() - t3
    assert s_inc100["newly_analyzed"] == 100

    print(
        f"\n[PERF_SCAN] Init100={dt_init:.2f}s (RSS {rss_before:.1f}->{rss_after:.1f} MB) | "
        f"Inc0={dt_inc0:.3f}s | Inc+10={dt_inc10:.3f}s | Inc+100={dt_inc100:.2f}s"
    )
    assert dt_init < 20.0
    assert dt_inc0 < 2.0


def test_mih_large_index_scaling_20k_and_100k_fingerprints() -> None:
    """Benchmark Rust MIH indexing + duplicate matching at 20,000 and 100,000 fingerprints."""

    def _make_synthetic_pool(total: int, incoming: int) -> list[dict[str, object]]:
        pool: list[dict[str, object]] = []
        for idx in range(total):
            v = (idx * 0x9E3779B97F4A7C15 + 0xABCDEF1234567890) & 0xFFFFFFFFFFFFFFFF
            p_hex = f"{v:016x}"
            pdq_hex = (
                f"{v:016x}{(v ^ 0x123456789ABCDEF0):016x}"
                f"{(v ^ 0xF0E1D2C3B4A59687):016x}{((v >> 7) ^ idx):016x}"
            )
            is_q = idx >= (total - incoming)
            # Plant 2 known cross-platform duplicates inside incoming batch matching indexed items
            if idx == total - 1:
                p_hex = f"{(0x9E3779B97F4A7C15 + 0xABCDEF1234567890) & 0xFFFFFFFFFFFFFFFF:016x}"
                exact = "exact_match_0001"
            elif idx == 1:
                exact = "exact_match_0001"
            else:
                exact = f"b3_{idx:08x}"
            pool.append(
                {
                    "asset_id": f"a_{idx}",
                    "origin": "source" if is_q else "collection",
                    "platform": "TikTok" if is_q else "Collection",
                    "relative_path": f"p/{idx}.jpg",
                    "abs_path": None,
                    "filename": f"{idx}.jpg",
                    "media_type": "image",
                    "extension": "jpg",
                    "file_size": 100_000 + (idx % 5000),
                    "width": 1080,
                    "height": 1080,
                    "has_audio": False,
                    "sharpness_score": 120.0,
                    "exact_blake3": exact,
                    "decoded_pixel_blake3": f"px_{exact}",
                    "phash_64": p_hex,
                    "dhash_64": p_hex,
                    "pdq_256": pdq_hex,
                    "region_hashes": [],
                    "color_hist": [0.25, 0.25, 0.25, 0.25],
                    "video_frames": [],
                    "is_query": is_q,
                }
            )
        return pool

    rss0 = _rss_mb()
    pool_20k = _make_synthetic_pool(20_000, incoming=100)
    t20 = time.perf_counter()
    res_20 = detect_duplicates(pool_20k, verify_ssim_on_disk=False)
    dt_20 = time.perf_counter() - t20
    assert len(res_20["groups"]) >= 1
    del pool_20k

    pool_100k = _make_synthetic_pool(100_000, incoming=100)
    t100 = time.perf_counter()
    res_100 = detect_duplicates(pool_100k, verify_ssim_on_disk=False)
    dt_100 = time.perf_counter() - t100
    rss1 = _rss_mb()
    assert len(res_100["groups"]) >= 1

    print(
        f"\n[PERF_MIH] CPU_THREADS={os.cpu_count()} | "
        f"MIH_20k+100={dt_20:.3f}s (cands={res_20['candidate_pairs_evaluated']}) | "
        f"MIH_100k+100={dt_100:.3f}s (cands={res_100['candidate_pairs_evaluated']}) | "
        f"RSS={rss0:.1f}->{rss1:.1f} MB"
    )
    assert dt_20 < 5.0
    assert dt_100 < 15.0
