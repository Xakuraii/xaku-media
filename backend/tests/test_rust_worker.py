"""Milestone 6 tests: Rust JSON-Lines worker protocol, streaming, Range, 429, and cancel."""

from __future__ import annotations

import http.server
import socket
import socketserver
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from xakumedia.core.config import default_config
from xakumedia.db import MediaRepository
from xakumedia.downloader.manager import DownloadManager
from xakumedia.downloader.rust_worker import RustTransferClient, find_rust_worker_binary
from xakumedia.exceptions.base import (
    DownloadCancelledError,
    DownloadPausedError,
    RateLimitError,
    SSRFBlockedError,
)
from xakumedia.models.media import MediaFormatInfo, MediaItem, MediaType
from xakumedia.models.queue import ProgressUpdate, TaskStatus


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _start_server(handler_cls: type[http.server.BaseHTTPRequestHandler]):
    srv = _Server(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_rust_worker_binary_built_and_pings() -> None:
    binary = find_rust_worker_binary()
    assert binary is not None and binary.is_file()
    client = RustTransferClient(binary_path=binary)
    try:
        assert client.ping(timeout=3.0) is True
    finally:
        client.shutdown()


def test_rust_worker_ssrf_and_range_and_429_and_cancel(tmp_path: Path) -> None:
    binary = find_rust_worker_binary()
    assert binary is not None

    payload = bytes((i % 251) for i in range(1024 * 1024))
    half = len(payload) // 2
    state = {"hits": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            if self.path == "/429":
                body = b"slow down"
                self.send_response(429)
                self.send_header("Retry-After", "2")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/slow":
                self.send_response(200)
                self.send_header("Content-Length", "1048576")
                self.end_headers()
                try:
                    for _ in range(40):
                        self.wfile.write(b"z" * 4096)
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass
                return
            if self.path == "/drop":
                state["hits"] += 1
                rng = self.headers.get("Range")
                if state["hits"] == 1:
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
                assert rng == f"bytes={half}-"
                rem = payload[half:]
                self.send_response(206)
                self.send_header(
                    "Content-Range", f"bytes {half}-{len(payload) - 1}/{len(payload)}"
                )
                self.send_header("Content-Length", str(len(rem)))
                self.end_headers()
                self.wfile.write(rem)
                return

        def log_message(self, *args) -> None:
            return

    srv, base_url = _start_server(Handler)
    client = RustTransferClient(binary_path=binary)
    dl_root = tmp_path / "dl"
    dl_root.mkdir(parents=True, exist_ok=True)
    try:
        # 1. SSRF protection enforced cleanly before Rust dispatch
        with pytest.raises(SSRFBlockedError):
            client.download_stream(
                url="http://127.0.0.1/secret.jpg",
                destination_path=dl_root / "secret.jpg",
                task_id="r-ssrf",
                allowed_root=dl_root,
            )

        with patch(
            "xakumedia.downloader.rust_worker.validate_url_security",
            side_effect=lambda u, *a, **kw: u,
        ):
            # 2. HTTP 429 mapped to RateLimitError with Retry-After
            with pytest.raises(RateLimitError) as rl_exc:
                client.download_stream(
                    url=f"{base_url}/429",
                    destination_path=dl_root / "rl.bin",
                    task_id="r-429",
                    allowed_root=dl_root,
                    preserve_partial_on_error=True,
                )
            assert rl_exc.value.retry_after_seconds == pytest.approx(2.0, abs=0.1)

            # 3. Pause / cancel clean handling during active stream
            cancel_ev = threading.Event()
            threading.Timer(0.15, cancel_ev.set).start()
            with pytest.raises(DownloadCancelledError):
                client.download_stream(
                    url=f"{base_url}/slow",
                    destination_path=dl_root / "cancel.bin",
                    task_id="r-cancel",
                    cancel_event=cancel_ev,
                    allowed_root=dl_root,
                )
            assert not (dl_root / "cancel.bin.part").exists()

            # 4. Partial drop + Range resume via DownloadManager with Rust worker enabled
            repo = MediaRepository(tmp_path / "rust_mgr.db")
            mgr = DownloadManager(
                max_concurrent=2, repository=repo, use_rust_worker=True
            )
            item = MediaItem(
                id="r-drop-1",
                source_url=f"{base_url}/drop",
                original_url=f"{base_url}/drop",
                media_type=MediaType.IMAGE,
                title="Rust Drop",
                extension="bin",
                available_formats=[
                    MediaFormatInfo(
                        format_id="d",
                        container="bin",
                        url=f"{base_url}/drop",
                        requires_merge=False,
                    )
                ],
            )
            dest = dl_root / "drop.bin"
            events: list[ProgressUpdate] = []
            with (
                patch.object(default_config, "download_dir", dl_root),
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

            assert dest.read_bytes() == payload
            assert state["hits"] == 2
            _ = events
            _ = DownloadPausedError
    finally:
        client.shutdown()
        srv.shutdown()
        srv.server_close()
