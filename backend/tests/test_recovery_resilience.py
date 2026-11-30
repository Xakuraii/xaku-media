"""Milestone 3 tests: stuck-download detection, 429/Retry-After, Range resume, and resilience."""

from __future__ import annotations

import http.server
import socket
import socketserver
import threading
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from xakumedia.core.config import default_config
from xakumedia.db import MediaRepository
from xakumedia.downloader.manager import DownloadManager
from xakumedia.downloader.stream import download_stream
from xakumedia.exceptions.base import DownloadError, RateLimitError
from xakumedia.models.media import MediaFormatInfo, MediaItem, MediaType
from xakumedia.models.queue import ProgressUpdate, TaskStatus


class _ResilienceServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_item(url: str, item_id: str = "res-1") -> MediaItem:
    return MediaItem(
        id=item_id,
        source_url=url,
        original_url=url,
        media_type=MediaType.IMAGE,
        title="Resilience Media",
        provider="direct",
        provider_media_id=item_id,
        extension="bin",
        available_formats=[
            MediaFormatInfo(
                format_id="direct",
                container="bin",
                url=url,
                requires_merge=False,
            )
        ],
    )


def _start_handler(handler_cls: type[http.server.BaseHTTPRequestHandler]):
    srv = _ResilienceServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_http_429_retry_after_and_state_telemetry(tmp_path: Path) -> None:
    payload = b"OK_PAYLOAD_BYTES" * 100
    state = {"hits": 0}
    seen_statuses: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            state["hits"] += 1
            if state["hits"] <= 2:
                body = b"Too Many Requests"
                self.send_response(429)
                self.send_header("Retry-After", "0.15")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:
            return

    srv, base_url = _start_handler(Handler)
    try:
        dl_root = tmp_path / "downloads"
        dl_root.mkdir(parents=True, exist_ok=True)
        repo = MediaRepository(tmp_path / "rl.db")
        mgr = DownloadManager(max_concurrent=1, repository=repo)
        url = f"{base_url}/rate.bin"
        dest = dl_root / "rate.bin"
        item = _make_item(url, "rl-1")

        def capture(name: str, data: dict) -> None:
            if name == "progress" and "status" in data:
                seen_statuses.append(str(data["status"]))

        with (
            patch.object(default_config, "download_dir", dl_root),
            patch(
                "xakumedia.downloader.stream.validate_url_security",
                side_effect=lambda u, *a, **kw: u,
            ),
            patch("xakumedia.downloader.manager._broadcast", side_effect=capture),
        ):
            task = mgr.start_download(media_item=item, destination_path=dest)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                loaded = repo.get_download_task(task.id)
                if loaded and loaded.status == TaskStatus.COMPLETED:
                    break
                time.sleep(0.05)
            mgr.shutdown(wait=True)

        final = repo.get_download_task(task.id)
        assert final is not None
        assert final.status == TaskStatus.COMPLETED
        assert final.retry_count == 2
        assert state["hits"] == 3
        assert dest.read_bytes() == payload
        assert "retry_scheduled" in seen_statuses
        assert "verifying" in seen_statuses
        assert "finalizing" in seen_statuses
    finally:
        srv.shutdown()
        srv.server_close()


def test_midstream_drop_resumes_via_range_without_redownloading(tmp_path: Path) -> None:
    payload = bytes((i % 251) for i in range(2 * 1024 * 1024))
    half = len(payload) // 2
    requests_log: list[str | None] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            range_hdr = self.headers.get("Range")
            requests_log.append(range_hdr)
            if len(requests_log) == 1:
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload[:half])
                self.wfile.flush()
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
            assert range_hdr == f"bytes={half}-"
            rem = payload[half:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {half}-{len(payload) - 1}/{len(payload)}")
            self.send_header("Content-Length", str(len(rem)))
            self.end_headers()
            self.wfile.write(rem)

        def log_message(self, *args) -> None:
            return

    srv, base_url = _start_handler(Handler)
    try:
        dl_root = tmp_path / "downloads"
        dl_root.mkdir(parents=True, exist_ok=True)
        repo = MediaRepository(tmp_path / "range.db")
        mgr = DownloadManager(max_concurrent=1, repository=repo)
        url = f"{base_url}/drop.bin"
        dest = dl_root / "drop.bin"
        item = _make_item(url, "drop-1")

        with (
            patch.object(default_config, "download_dir", dl_root),
            patch(
                "xakumedia.downloader.stream.validate_url_security",
                side_effect=lambda u, *a, **kw: u,
            ),
            patch("xakumedia.downloader.manager._broadcast"),
        ):
            task = mgr.start_download(media_item=item, destination_path=dest)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                loaded = repo.get_download_task(task.id)
                if loaded and loaded.status == TaskStatus.COMPLETED:
                    break
                time.sleep(0.05)
            mgr.shutdown(wait=True)

        assert requests_log == [None, f"bytes={half}-"]
        assert dest.read_bytes() == payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_range_200_does_not_append_and_mismatched_206_rejected(tmp_path: Path) -> None:
    # 1. Server returns 200 OK instead of 206 -> must overwrite rather than append
    dest = tmp_path / "dl" / "no_range.bin"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".bin.part")
    part.write_bytes(b"STALE_PART_")
    server_body = b"FULL_FRESH_CONTENT"

    transport_200 = httpx.MockTransport(
        lambda req: httpx.Response(
            200, headers={"content-length": str(len(server_body))}, content=server_body
        )
    )
    with (
        httpx.Client(transport=transport_200) as client,
        patch(
            "xakumedia.downloader.stream.validate_url_security",
            return_value="https://example.com/no_range.bin",
        ),
    ):
        download_stream(
            url="https://example.com/no_range.bin",
            destination_path=dest,
            task_id="t-200",
            allowed_root=tmp_path,
            client=client,
        )
    assert dest.read_bytes() == server_body

    # 2. Server returns 206 with mismatched Content-Range start offset -> must reject
    dest2 = tmp_path / "dl" / "bad_206.bin"
    part2 = dest2.with_suffix(".bin.part")
    part2.write_bytes(b"1234567890")
    transport_bad_206 = httpx.MockTransport(
        lambda req: httpx.Response(
            206,
            headers={
                "content-range": "bytes 999-1008/2000",
                "content-length": "10",
            },
            content=b"0123456789",
        )
    )
    with (
        httpx.Client(transport=transport_bad_206) as client,
        patch(
            "xakumedia.downloader.stream.validate_url_security",
            return_value="https://example.com/bad_206.bin",
        ),
        pytest.raises(DownloadError, match="unexpected Content-Range offset"),
    ):
        download_stream(
            url="https://example.com/bad_206.bin",
            destination_path=dest2,
            task_id="t-bad206",
            allowed_root=tmp_path,
            client=client,
        )
    assert not dest2.exists()


def test_truncated_response_never_finalizes_destination(tmp_path: Path) -> None:
    dest = tmp_path / "dl" / "trunc.bin"
    dest.parent.mkdir(parents=True, exist_ok=True)
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            headers={"content-length": "100"},
            content=b"only_20_bytes_here!!",
        )
    )
    with (
        httpx.Client(transport=transport) as client,
        patch(
            "xakumedia.downloader.stream.validate_url_security",
            return_value="https://example.com/trunc.bin",
        ),
        pytest.raises(DownloadError, match="Incomplete transfer"),
    ):
        download_stream(
            url="https://example.com/trunc.bin",
            destination_path=dest,
            task_id="t-trunc",
            allowed_root=tmp_path,
            client=client,
            preserve_partial_on_error=True,
        )
    assert not dest.exists()
    assert dest.with_suffix(".bin.part").read_bytes() == b"only_20_bytes_here!!"


def test_watchdog_flags_stalled_without_flagging_slow_trickle(tmp_path: Path) -> None:
    repo = MediaRepository(tmp_path / "stall.db")
    mgr = DownloadManager(max_concurrent=2, repository=repo, stall_threshold_seconds=0.5)
    events: list[tuple[str, str]] = []
    unblock_stall = threading.Event()

    def scripted_stream(url: str, destination_path: Path, **kwargs) -> Path:
        cb = kwargs["progress_callback"]
        cancel_ev = kwargs["cancel_event"]
        if "slow" in url:
            # Trickle bytes every 0.1s for 0.8s (> stall threshold 0.5s) -> must NOT stall
            for idx in range(1, 9):
                cb(
                    ProgressUpdate(
                        task_id=kwargs["task_id"],
                        status=TaskStatus.DOWNLOADING,
                        bytes_downloaded=idx * 100,
                        total_bytes=800,
                        progress_percent=idx * 12.5,
                        speed_bytes_sec=1000.0,
                        current_operation="Downloading (slow)...",
                    )
                )
                time.sleep(0.08)
            destination_path.parent.mkdir(parents=True, exist_ok=True)
            destination_path.write_bytes(b"slow-ok")
            return destination_path

        # Hung stream: emit DOWNLOADING once, then stop sending bytes until watchdog triggers
        cb(
            ProgressUpdate(
                task_id=kwargs["task_id"],
                status=TaskStatus.DOWNLOADING,
                bytes_downloaded=50,
                total_bytes=500,
                progress_percent=10.0,
                speed_bytes_sec=500.0,
                current_operation="Downloading (hung)...",
            )
        )
        while not unblock_stall.is_set() and not cancel_ev.is_set():
            time.sleep(0.05)
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        destination_path.write_bytes(b"recovered")
        return destination_path

    def record_broadcast(name: str, data: dict) -> None:
        if name == "progress":
            events.append((str(data.get("task_id")), str(data.get("status"))))

    with (
        patch("xakumedia.downloader.manager.download_stream", side_effect=scripted_stream),
        patch("xakumedia.downloader.manager._broadcast", side_effect=record_broadcast),
    ):
        slow_task = mgr.start_download(
            media_item=_make_item("https://slow.example.com/slow.bin", "slow-1"),
            destination_path=tmp_path / "dl" / "slow.bin",
        )
        hung_task = mgr.start_download(
            media_item=_make_item("https://hung.example.com/hung.bin", "hung-1"),
            destination_path=tmp_path / "dl" / "hung.bin",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (hung_task.id, "stalled") in events and repo.get_download_task(
                slow_task.id
            ).status == TaskStatus.COMPLETED:
                break
            time.sleep(0.05)
        unblock_stall.set()
        mgr.shutdown(wait=True)

    slow_statuses = [st for tid, st in events if tid == slow_task.id]
    hung_statuses = [st for tid, st in events if tid == hung_task.id]
    assert "stalled" not in slow_statuses
    assert "stalled" in hung_statuses


def test_cancel_aborts_long_retry_after_immediately(tmp_path: Path) -> None:
    repo = MediaRepository(tmp_path / "cancel_rl.db")
    mgr = DownloadManager(max_concurrent=1, repository=repo)

    def rate_limited_stream(url: str, destination_path: Path, **kwargs) -> Path:
        raise RateLimitError(
            "429",
            retry_after_seconds=20.0,
            details={"status_code": 429, "retry_after_seconds": 20.0, "transient": True},
        )

    t0 = time.monotonic()
    with (
        patch("xakumedia.downloader.manager.download_stream", side_effect=rate_limited_stream),
        patch("xakumedia.downloader.manager._broadcast"),
    ):
        task = mgr.start_download(
            media_item=_make_item("https://rl.example.com/v.mp4", "cancel-rl"),
            destination_path=tmp_path / "dl" / "cancel_rl.mp4",
        )
        time.sleep(0.25)
        mgr.cancel_download(task.id)
        mgr.shutdown(wait=True, timeout=2.0)

    elapsed = time.monotonic() - t0
    assert elapsed < 2.0
    final = repo.get_download_task(task.id)
    assert final is not None
    assert final.status == TaskStatus.CANCELLED
