"""Reproducible benchmark suite for XakuMedia download and scanning pipelines.

Measures:
- Single small/large file, 10/50/100 files, mixed sizes, multi-host, single-host
- Concurrency sweep (1, 2, 4, 8, 16)
- Profile scanning with many posts + scanning while downloads are active
- Interrupted transfers and HTTP 429 rate-limited responses
- SQLite + library manifest + RPC overhead

Only patches ``validate_url_security`` inside the local benchmark process so
loopback test servers can be benchmarked deterministically without external
network variance.
"""

from __future__ import annotations

import argparse
import ctypes
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import time
import tracemalloc
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from xakumedia.core.config import default_config
from xakumedia.db import MediaRepository
from xakumedia.downloader.manager import DownloadManager
from xakumedia.models.media import MediaFormatInfo, MediaItem, MediaType
from xakumedia.models.post import Post, ProviderCapabilities, ScanOptions
from xakumedia.models.queue import TaskStatus
from xakumedia.models.url import ClassifiedUrl, UrlCategory
from xakumedia.scanning.manager import ScanManager


def _get_rss_mb() -> float:
    """Return current process RSS in MB on Windows or POSIX."""
    if os.name == "nt":

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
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
        handle = k32.GetCurrentProcess()
        fn = (
            getattr(k32, "K32GetProcessMemoryInfo", None)
            or ctypes.windll.psapi.GetProcessMemoryInfo
        )
        if fn(handle, ctypes.byref(pmc), pmc.cb):
            return pmc.WorkingSetSize / (1024 * 1024)
    return 0.0


@dataclass
class ServerStats:
    total_requests: int = 0
    total_connections: int = 0
    active_connections: int = 0
    peak_active_connections: int = 0
    bytes_sent: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    per_path_hits: dict[str, int] = field(default_factory=dict)


class BenchThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address,
        RequestHandlerClass,
        *,
        stats: ServerStats,
        config: dict[str, Any],
    ):
        self.stats = stats
        self.bench_config = config
        super().__init__(server_address, RequestHandlerClass)

    def get_request(self):
        conn, addr = super().get_request()
        with self.stats.lock:
            self.stats.total_connections += 1
        return conn, addr


class BenchMediaHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def setup(self) -> None:
        super().setup()
        with self.server.stats.lock:
            self.server.stats.active_connections += 1
            self.server.stats.peak_active_connections = max(
                self.server.stats.peak_active_connections,
                self.server.stats.active_connections,
            )

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            with self.server.stats.lock:
                self.server.stats.active_connections = max(
                    0, self.server.stats.active_connections - 1
                )

    def do_GET(self) -> None:
        cfg = self.server.bench_config
        stats: ServerStats = self.server.stats

        with stats.lock:
            stats.total_requests += 1
            hits = stats.per_path_hits.get(self.path, 0) + 1
            stats.per_path_hits[self.path] = hits

        latency_s = float(cfg.get("latency_s", 0.0))
        if latency_s > 0:
            time.sleep(latency_s)

        # Optional HTTP 429 simulation
        rate_limit_first_n = int(cfg.get("rate_limit_first_n", 0))
        if hits <= rate_limit_first_n:
            body = b"rate limited"
            self.send_response(429)
            self.send_header("Retry-After", str(cfg.get("retry_after", "1")))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Determine payload size from path e.g. /file_123_262144.bin
        size = int(cfg.get("default_size", 256 * 1024))
        parts = self.path.strip("/").split("_")
        if len(parts) >= 3 and parts[-1].endswith(".bin"):
            try:
                size = int(parts[-1][:-4])
            except ValueError:
                pass

        # Range handling
        range_hdr = self.headers.get("Range")
        start = 0
        end = size - 1
        status = 200
        if range_hdr and range_hdr.startswith("bytes="):
            try:
                spec = range_hdr[len("bytes=") :].split(",")[0]
                s_str, e_str = spec.split("-", 1)
                if s_str:
                    start = int(s_str)
                if e_str:
                    end = int(e_str)
                status = 206
            except ValueError:
                status = 200

        if start >= size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        total_to_send = (end - start) + 1
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(total_to_send))
        self.end_headers()

        # Optional mid-stream drop on first attempt
        drop_first_n = int(cfg.get("drop_first_n", 0))
        chunk_unit = b"X" * 65536
        sent = 0
        limit_before_drop = (
            total_to_send // 2 if hits <= drop_first_n else total_to_send
        )

        try:
            while sent < limit_before_drop:
                n = min(len(chunk_unit), limit_before_drop - sent)
                self.wfile.write(chunk_unit[:n])
                sent += n
                with stats.lock:
                    stats.bytes_sent += n
            self.wfile.flush()
            if hits <= drop_first_n:
                self.close_connection = True
                try:
                    self.connection.shutdown(2)
                except OSError:
                    pass
                return
        except OSError:
            return


def start_mock_servers(
    count: int, config: dict[str, Any] | None = None
) -> list[tuple[BenchThreadingHTTPServer, threading.Thread, str]]:
    servers = []
    for _ in range(count):
        stats = ServerStats()
        srv = BenchThreadingHTTPServer(
            ("127.0.0.1", 0), BenchMediaHandler, stats=stats, config=dict(config or {})
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        host, port = srv.server_address
        servers.append((srv, t, f"http://{host}:{port}"))
    return servers


def stop_mock_servers(
    servers: list[tuple[BenchThreadingHTTPServer, threading.Thread, str]],
) -> None:
    for srv, _t, _url in servers:
        srv.shutdown()
        srv.server_close()


def make_media_item(
    idx: int, url: str, size: int, author: str = "benchuser"
) -> MediaItem:
    return MediaItem(
        id=f"bench-{idx}-{int(time.time() * 1000)}",
        source_url=url,
        media_type=MediaType.IMAGE,
        title=f"Bench File {idx}",
        author=author,
        original_url=url,
        filesize_bytes=size,
        provider="direct",
        provider_media_id=f"bench-{idx}",
        available_formats=[
            MediaFormatInfo(
                format_id="direct",
                container="jpg",
                filesize_bytes=size,
                is_direct_stream=True,
                url=url,
            )
        ],
    )


def wait_for_downloads(
    manager: DownloadManager, tasks: list[Any], timeout_s: float = 120.0
) -> tuple[int, int, int]:
    """Wait for all tasks in ``tasks`` to reach terminal state. Return (completed, failed, retries)."""
    task_ids = {t.id for t in tasks}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with manager._lock:
            active = any(tid in manager._active_tasks for tid in task_ids)
            pending = any(t.id in task_ids for t, _ in manager._pending_queue)
        if not active and not pending:
            break
        time.sleep(0.02)

    completed = 0
    failed = 0
    retries = 0
    for tid in task_ids:
        t = manager.repository.get_download_task(tid)
        if t:
            retries += t.retry_count
            if t.status == TaskStatus.COMPLETED:
                completed += 1
            else:
                failed += 1
        else:
            failed += 1
    return completed, failed, retries


def run_download_scenario(
    name: str,
    file_specs: list[tuple[int, str, int]],  # (idx, url, size)
    concurrency: int,
    servers: list[tuple[BenchThreadingHTTPServer, threading.Thread, str]],
    work_dir: Path,
    max_retries: int = 3,
    use_rust: bool = False,
) -> dict[str, Any]:
    for srv, _, _ in servers:
        with srv.stats.lock:
            srv.stats.total_requests = 0
            srv.stats.total_connections = 0
            srv.stats.peak_active_connections = srv.stats.active_connections
            srv.stats.bytes_sent = 0

    dl_dir = work_dir / f"dl_{name}_{concurrency}".replace(" ", "_")
    dl_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / f"db_{name}_{concurrency}.db".replace(" ", "_")

    old_dl_dir = default_config.download_dir
    old_retries = default_config.max_retries
    old_timeout = default_config.request_timeout_seconds
    default_config.download_dir = dl_dir
    default_config.max_retries = max_retries
    default_config.request_timeout_seconds = 10.0

    try:
        repo = MediaRepository(db_path)
        manager = DownloadManager(
            max_concurrent=concurrency,
            repository=repo,
            use_rust_worker=use_rust,
        )

        batch_items = []
        total_expected_bytes = 0
        for idx, url, size in file_specs:
            item = make_media_item(idx, url, size)
            dest = dl_dir / f"file_{idx}.jpg"
            batch_items.append({"media_item": item, "destination_path": str(dest)})
            total_expected_bytes += size

        rss_before = _get_rss_mb()
        tracemalloc.reset_peak()
        cpu_before = time.process_time()
        t0 = time.perf_counter()

        tasks = manager.start_batch_download(batch_items, target_dir=dl_dir)
        completed, failed, retries = wait_for_downloads(manager, tasks, timeout_s=120.0)

        elapsed = time.perf_counter() - t0
        cpu_used = time.process_time() - cpu_before
        _cur_py, peak_py = tracemalloc.get_traced_memory()
        rss_after = _get_rss_mb()

        try:
            manager.shutdown(wait=True, timeout=5.0)
        except OSError:
            pass

        total_mb = total_expected_bytes / (1024 * 1024)
        agg_mbps = total_mb / elapsed if elapsed > 0 else 0.0
        avg_file_mbps = agg_mbps / max(1, min(concurrency, len(file_specs)))

        peak_conns = sum(srv.stats.peak_active_connections for srv, _, _ in servers)
        total_conns = sum(srv.stats.total_connections for srv, _, _ in servers)
        total_reqs = sum(srv.stats.total_requests for srv, _, _ in servers)

        return {
            "scenario": name,
            "files": len(file_specs),
            "total_mb": round(total_mb, 2),
            "concurrency": concurrency,
            "elapsed_s": round(elapsed, 4),
            "agg_mb_s": round(agg_mbps, 2),
            "avg_file_mb_s": round(avg_file_mbps, 2),
            "completed": completed,
            "failed": failed,
            "retries": retries,
            "failure_rate": round(failed / max(1, len(file_specs)), 4),
            "cpu_s": round(cpu_used, 3),
            "cpu_pct_approx": round((cpu_used / elapsed) * 100.0, 1)
            if elapsed > 0
            else 0.0,
            "rss_mb": round(max(rss_before, rss_after), 1),
            "py_peak_mb": round(peak_py / (1024 * 1024), 2),
            "peak_active_conns": peak_conns,
            "total_tcp_conns": total_conns,
            "total_http_reqs": total_reqs,
        }
    finally:
        default_config.download_dir = old_dl_dir
        default_config.max_retries = old_retries
        default_config.request_timeout_seconds = old_timeout


class SyntheticProfileProvider:
    name = "synthetic"
    label = "Synthetic Benchmark Provider"

    def __init__(
        self, post_count: int = 200, items_per_post: int = 2, item_delay_s: float = 0.0
    ) -> None:
        self.post_count = post_count
        self.items_per_post = items_per_post
        self.item_delay_s = item_delay_s

    def classify(self, url: str) -> ClassifiedUrl:
        return ClassifiedUrl(
            raw_url=url,
            normalized_url=url,
            category=UrlCategory.CHANNEL,
            platform="synthetic",
            domain="bench.example.com",
            author_hint="bench_creator",
            title_hint="Bench Creator",
            is_supported=True,
        )

    def iter_posts(
        self,
        url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page=None,
        on_warning=None,
        on_total=None,
    ):
        if on_total:
            on_total(self.post_count, self.post_count * self.items_per_post)
        for p_idx in range(1, self.post_count + 1):
            if cancel_event.is_set():
                return
            if self.item_delay_s > 0:
                time.sleep(self.item_delay_s)
            if on_page and p_idx % 20 == 1:
                on_page((p_idx // 20) + 1, (self.post_count // 20) + 1)
            items = []
            for a_idx in range(self.items_per_post):
                m_url = f"https://cdn.example.com/media/{p_idx}_{a_idx}.jpg"
                items.append(
                    MediaItem(
                        id=f"syn-{p_idx}-{a_idx}",
                        source_url=url,
                        media_type=MediaType.IMAGE,
                        title=f"Post {p_idx} Slide {a_idx}",
                        author="bench_creator",
                        original_url=m_url,
                        provider="synthetic",
                        provider_media_id=f"syn-{p_idx}-{a_idx}",
                        attachment_index=a_idx,
                        available_formats=[
                            MediaFormatInfo(
                                format_id="original",
                                container="jpg",
                                is_direct_stream=True,
                                url=m_url,
                            )
                        ],
                    )
                )
            yield Post(
                id=f"post-{p_idx}",
                provider="synthetic",
                provider_post_id=f"syn-post-{p_idx}",
                source_url=url,
                post_url=f"https://bench.example.com/p/{p_idx}",
                author="bench_creator",
                title=f"Synthetic Post {p_idx}",
                media_items=items,
            )


def run_scan_benchmark(
    work_dir: Path, pre_populate_manifests: int = 20
) -> dict[str, Any]:
    """Benchmark ScanManager with 200 posts (400 items) and realistic manifest folders."""
    dl_dir = work_dir / "scan_dl"
    dl_dir.mkdir(parents=True, exist_ok=True)
    # Create realistic folder manifests in download_dir to test annotate_items() impact
    for folder_idx in range(pre_populate_manifests):
        fdir = dl_dir / "Instagram" / f"creator_{folder_idx}" / "Images"
        fdir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "version": 1,
            "items": {
                f"instagram:image:{folder_idx}_{k}": {
                    "identity": f"instagram:image:{folder_idx}_{k}",
                    "status": "downloaded",
                    "media_type": "image",
                    "provider": "instagram",
                    "provider_media_id": f"{folder_idx}_{k}",
                    "original_url": f"https://cdn.example.com/old/{folder_idx}_{k}.jpg",
                }
                for k in range(50)
            },
        }
        (fdir / "xakumedia-library.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )

    db_path = work_dir / "scan_bench.db"
    old_dl_dir = default_config.download_dir
    default_config.download_dir = dl_dir

    try:
        repo = MediaRepository(db_path)
        scan_mgr = ScanManager(repository=repo, max_workers=3)
        provider = SyntheticProfileProvider(
            post_count=200, items_per_post=2, item_delay_s=0.0
        )
        caps = ProviderCapabilities(
            provider="synthetic",
            label="Synthetic",
            source_type="profile",
            profile_bulk=True,
        )

        first_post_at: float | None = None
        notifications: list[str] = []

        def capture_broadcast(name: str, payload: dict[str, Any]) -> None:
            nonlocal first_post_at
            notifications.append(name)
            if name == "post" and first_post_at is None:
                first_post_at = time.perf_counter()

        with (
            patch("xakumedia.scanning.manager.resolve_provider", return_value=provider),
            patch(
                "xakumedia.scanning.manager.provider_capabilities", return_value=caps
            ),
            patch(
                "xakumedia.scanning.manager.resolve_source_url", side_effect=lambda u: u
            ),
            patch(
                "xakumedia.scanning.manager._broadcast", side_effect=capture_broadcast
            ),
        ):
            t0 = time.perf_counter()
            cpu0 = time.process_time()
            snap = scan_mgr.start("https://bench.example.com/creator")
            job_id = snap["job_id"]
            while True:
                cur = scan_mgr.get(job_id)
                if cur["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.01)
            elapsed = time.perf_counter() - t0
            cpu_used = time.process_time() - cpu0

        ttfr = (first_post_at - t0) if first_post_at else elapsed
        return {
            "scenario": f"scan_200_posts_400_items_{pre_populate_manifests}_manifests",
            "posts": cur["progress"]["posts_discovered"],
            "media": cur["progress"]["media_discovered"],
            "time_to_first_result_s": round(ttfr, 4),
            "total_scan_duration_s": round(elapsed, 4),
            "cpu_s": round(cpu_used, 3),
            "rss_mb": round(_get_rss_mb(), 1),
            "status": cur["status"],
        }
    finally:
        default_config.download_dir = old_dl_dir


def run_concurrent_scan_and_download(
    work_dir: Path,
    servers: list[tuple[BenchThreadingHTTPServer, threading.Thread, str]],
) -> dict[str, Any]:
    """Run a 150-post scan simultaneously with 40 active downloads sharing SQLite."""
    dl_dir = work_dir / "concurrent_dl"
    dl_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / "concurrent.db"

    old_dl_dir = default_config.download_dir
    default_config.download_dir = dl_dir
    try:
        repo = MediaRepository(db_path)
        dl_mgr = DownloadManager(max_concurrent=4, repository=repo)
        scan_mgr = ScanManager(repository=repo, max_workers=3)
        provider = SyntheticProfileProvider(
            post_count=150, items_per_post=2, item_delay_s=0.005
        )
        caps = ProviderCapabilities(
            provider="synthetic",
            label="Synthetic",
            source_type="profile",
            profile_bulk=True,
        )

        base_url = servers[0][2]
        batch_items = [
            {
                "media_item": make_media_item(
                    i, f"{base_url}/file_{i}_{262144}.bin", 262144
                ),
                "destination_path": str(dl_dir / f"c_{i}.jpg"),
            }
            for i in range(40)
        ]

        t0 = time.perf_counter()
        with (
            patch("xakumedia.scanning.manager.resolve_provider", return_value=provider),
            patch(
                "xakumedia.scanning.manager.provider_capabilities", return_value=caps
            ),
            patch(
                "xakumedia.scanning.manager.resolve_source_url", side_effect=lambda u: u
            ),
        ):
            tasks = dl_mgr.start_batch_download(batch_items, target_dir=dl_dir)
            snap = scan_mgr.start("https://bench.example.com/creator_concurrent")
            job_id = snap["job_id"]

            completed, failed, _retries = wait_for_downloads(
                dl_mgr, tasks, timeout_s=120.0
            )
            while True:
                cur = scan_mgr.get(job_id)
                if cur["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.01)

        elapsed = time.perf_counter() - t0
        dl_mgr._executor.shutdown(wait=True)
        if dl_mgr._stream_http_client:
            dl_mgr._stream_http_client.close()
        return {
            "scenario": "concurrent_scan_150p_plus_40_downloads",
            "elapsed_s": round(elapsed, 4),
            "downloads_completed": completed,
            "downloads_failed": failed,
            "scan_posts": cur["progress"]["posts_discovered"],
            "scan_status": cur["status"],
        }
    finally:
        default_config.download_dir = old_dl_dir


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--rust", action="store_true", help="Benchmark hybrid Rust transfer worker")
    args = parser.parse_args()
    use_rust = bool(args.rust)
    tracemalloc.start()

    work_dir = Path(tempfile.mkdtemp(prefix="xakumedia_bench_"))
    print(f"[bench] Working directory: {work_dir} (engine={'rust' if use_rust else 'python'})")
    results: dict[str, Any] = {
        "engine": "rust" if use_rust else "python",
        "downloads": [],
        "scans": [],
        "resilience": [],
    }

    # Disable real broadcasts to stdout during benchmark so stdout stays readable,
    # and allow loopback URLs for local HTTP benchmark servers.
    with (
        patch(
            "xakumedia.downloader.stream.validate_url_security",
            side_effect=lambda u, *a, **kw: u,
        ),
        patch(
            "xakumedia.downloader.rust_worker.validate_url_security",
            side_effect=lambda u, *a, **kw: u,
        ),
        patch(
            "xakumedia.scanning.manager.validate_url_security",
            side_effect=lambda u, *a, **kw: u,
        ),
        patch("xakumedia.downloader.manager._broadcast"),
        patch("xakumedia.scanning.manager._broadcast"),
    ):
        # 1. Fast local throughput servers (4 hosts)
        fast_servers = start_mock_servers(4, {"latency_s": 0.0})
        try:
            u0 = fast_servers[0][2]
            results["downloads"].append(
                run_download_scenario(
                    "single_small_128KB",
                    [(0, f"{u0}/file_0_{131072}.bin", 131072)],
                    4,
                    fast_servers,
                    work_dir,
                    use_rust=use_rust,
                )
            )
            results["downloads"].append(
                run_download_scenario(
                    "single_large_32MB",
                    [(0, f"{u0}/file_0_{33554432}.bin", 33554432)],
                    4,
                    fast_servers,
                    work_dir,
                    use_rust=use_rust,
                )
            )
            results["downloads"].append(
                run_download_scenario(
                    "10_files_256KB",
                    [(i, f"{u0}/file_{i}_{262144}.bin", 262144) for i in range(10)],
                    4,
                    fast_servers,
                    work_dir,
                    use_rust=use_rust,
                )
            )
            results["downloads"].append(
                run_download_scenario(
                    "50_files_256KB",
                    [(i, f"{u0}/file_{i}_{262144}.bin", 262144) for i in range(50)],
                    4,
                    fast_servers,
                    work_dir,
                    use_rust=use_rust,
                )
            )
            results["downloads"].append(
                run_download_scenario(
                    "100_files_256KB",
                    [(i, f"{u0}/file_{i}_{262144}.bin", 262144) for i in range(100)],
                    4,
                    fast_servers,
                    work_dir,
                    use_rust=use_rust,
                )
            )
            mixed_specs = [
                (
                    i,
                    f"{u0}/file_{i}_{131072 if i % 5 != 0 else 4194304}.bin",
                    131072 if i % 5 != 0 else 4194304,
                )
                for i in range(20)
            ]
            results["downloads"].append(
                run_download_scenario(
                    "mixed_20_files", mixed_specs, 4, fast_servers, work_dir, use_rust=use_rust
                )
            )
            multi_host_specs = [
                (i, f"{fast_servers[i % 4][2]}/file_{i}_{262144}.bin", 262144)
                for i in range(40)
            ]
            results["downloads"].append(
                run_download_scenario(
                    "multi_host_4x10_256KB",
                    multi_host_specs,
                    4,
                    fast_servers,
                    work_dir,
                    use_rust=use_rust,
                )
            )
        finally:
            stop_mock_servers(fast_servers)

        # 2. Latency-realistic single-host concurrency sweep (1, 2, 4, 8, 16)
        lat_servers = start_mock_servers(1, {"latency_s": 0.02})
        try:
            u0 = lat_servers[0][2]
            specs_40 = [(i, f"{u0}/file_{i}_{262144}.bin", 262144) for i in range(40)]
            for c in (1, 2, 4, 8, 16):
                results["downloads"].append(
                    run_download_scenario(
                        f"single_host_40x256KB_20ms_c{c}",
                        specs_40,
                        c,
                        lat_servers,
                        work_dir,
                        use_rust=use_rust,
                    )
                )
        finally:
            stop_mock_servers(lat_servers)

        # 3. Interrupted transfer test (drops at 50% on hit 1, supports Range on hit 2)
        drop_servers = start_mock_servers(1, {"drop_first_n": 1})
        try:
            u0 = drop_servers[0][2]
            results["resilience"].append(
                run_download_scenario(
                    "interrupted_transfer_4MB",
                    [(0, f"{u0}/drop_0_{4194304}.bin", 4194304)],
                    2,
                    drop_servers,
                    work_dir,
                    max_retries=3,
                    use_rust=use_rust,
                )
            )
        finally:
            stop_mock_servers(drop_servers)

        # 4. Rate-limited (429 Retry-After: 1) test
        rl_servers = start_mock_servers(
            1, {"rate_limit_first_n": 2, "retry_after": "1"}
        )
        try:
            u0 = rl_servers[0][2]
            results["resilience"].append(
                run_download_scenario(
                    "rate_limited_429",
                    [(0, f"{u0}/rl_0_{131072}.bin", 131072)],
                    2,
                    rl_servers,
                    work_dir,
                    max_retries=3,
                    use_rust=use_rust,
                )
            )
        finally:
            stop_mock_servers(rl_servers)

        # 5. Scanning benchmarks (with 20 manifests on disk + concurrent scan/download)
        results["scans"].append(run_scan_benchmark(work_dir, pre_populate_manifests=20))
        conc_servers = start_mock_servers(1, {"latency_s": 0.01})
        try:
            results["scans"].append(
                run_concurrent_scan_and_download(work_dir, conc_servers)
            )
        finally:
            stop_mock_servers(conc_servers)

    shutil.rmtree(work_dir, ignore_errors=True)

    print("\n=== BENCHMARK RESULTS ===")
    print(json.dumps(results, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
