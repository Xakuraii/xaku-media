"""Tests for the PyO3 native Rust extension (_xaku_native), Python parity, and fallback."""

from __future__ import annotations

import http.server
import socket
import socketserver
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from xakumedia._native import (
    get_native_module,
    is_native_available,
    native_version,
    reset_native_cache,
)
from xakumedia.core.config import default_config
from xakumedia.db.connection import (
    close_cached_connections,
    get_db_connection,
    get_db_read_session,
    get_db_session,
)
from xakumedia.downloader.library import (
    enqueue_record_download,
    flush_manifest_writes,
    load_manifest,
    record_downloads_batch,
    record_skipped,
    scan_download_library,
)
from xakumedia.downloader.rust_worker import NativeRustTransferClient
from xakumedia.exceptions.base import (
    DownloadCancelledError,
    RateLimitError,
    SSRFBlockedError,
)
from xakumedia.models.media import MediaItem, MediaType
from xakumedia.providers.dash import parse_dash_mpd


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _start_server(handler_cls: type[http.server.BaseHTTPRequestHandler]):
    srv = _Server(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_native_module_loads_and_respects_disable_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_native_cache()
    try:
        assert is_native_available() is True
        assert native_version() is not None
        monkeypatch.setenv("XAKUMEDIA_DISABLE_NATIVE", "1")
        assert get_native_module() is None
        assert is_native_available() is False
    finally:
        monkeypatch.delenv("XAKUMEDIA_DISABLE_NATIVE", raising=False)
        reset_native_cache()


def test_native_transfer_client_batch_range_429_and_cancel(tmp_path: Path) -> None:
    payload = bytes((i % 241) for i in range(512 * 1024))
    half = len(payload) // 2
    state = {"drop_hits": 0, "rl_hits": 0}
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            if self.path == "/429":
                body = b"rate limit"
                self.send_response(429)
                self.send_header("Retry-After", "1.5")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/adaptive":
                with lock:
                    state["rl_hits"] += 1
                    hit = state["rl_hits"]
                if hit == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "0.2")
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"no")
                    return
                body = b"ok-adaptive"
                self.send_response(200)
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
                        self.wfile.write(b"s" * 4096)
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass
                return

            if self.path == "/drop":
                with lock:
                    state["drop_hits"] += 1
                    hit = state["drop_hits"]
                if hit == 1:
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
                assert self.headers.get("Range") == f"bytes={half}-"
                rem = payload[half:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {half}-{len(payload) - 1}/{len(payload)}")
                self.send_header("Content-Length", str(len(rem)))
                self.end_headers()
                self.wfile.write(rem)
                return

            body = f"item:{self.path}".encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            return

    srv, base_url = _start_server(Handler)
    client = NativeRustTransferClient(max_concurrent=4, max_per_host=2)
    dl_root = tmp_path / "dl"
    dl_root.mkdir(parents=True, exist_ok=True)
    try:
        assert client.is_available() is True
        assert client.ping() is True

        with pytest.raises(SSRFBlockedError):
            client.download_stream(
                url="http://127.0.0.1/blocked.bin",
                destination_path=dl_root / "blocked.bin",
                task_id="nat-ssrf",
                allowed_root=dl_root,
            )

        with patch(
            "xakumedia.downloader.rust_worker.validate_url_security",
            side_effect=lambda u, *a, **kw: u,
        ):
            with pytest.raises(RateLimitError) as rl_exc:
                client.download_stream(
                    url=f"{base_url}/429",
                    destination_path=dl_root / "rl.bin",
                    task_id="nat-429",
                    allowed_root=dl_root,
                    preserve_partial_on_error=True,
                )
            assert rl_exc.value.retry_after_seconds == pytest.approx(1.5, abs=0.1)

            cancel_ev = threading.Event()
            threading.Timer(0.15, cancel_ev.set).start()
            with pytest.raises(DownloadCancelledError):
                client.download_stream(
                    url=f"{base_url}/slow",
                    destination_path=dl_root / "cancel.bin",
                    task_id="nat-cancel",
                    cancel_event=cancel_ev,
                    allowed_root=dl_root,
                )
            assert not (dl_root / "cancel.bin.part").exists()

            # Coarse-grained batch: Range resume + in-Rust retry after 429 + normal files
            batch_reqs = [
                {
                    "task_id": "b-drop",
                    "url": f"{base_url}/drop",
                    "destination_path": str(dl_root / "drop.bin"),
                    "temp_path": str(dl_root / "drop.bin.part"),
                    "headers": {},
                    "cookies": {},
                    "timeout_seconds": 10.0,
                    "chunk_size": 131072,
                    "preserve_partial_on_error": True,
                    "allow_private": True,
                    "alternate_ua": None,
                    "max_retries": 2,
                },
                {
                    "task_id": "b-adapt",
                    "url": f"{base_url}/adaptive",
                    "destination_path": str(dl_root / "adapt.txt"),
                    "temp_path": str(dl_root / "adapt.txt.part"),
                    "headers": {},
                    "cookies": {},
                    "timeout_seconds": 10.0,
                    "chunk_size": 65536,
                    "preserve_partial_on_error": True,
                    "allow_private": True,
                    "alternate_ua": None,
                    "max_retries": 3,
                    "retry_backoff_secs": 0.2,
                },
                *[
                    {
                        "task_id": f"b-ok-{i}",
                        "url": f"{base_url}/ok_{i}",
                        "destination_path": str(dl_root / f"ok_{i}.txt"),
                        "temp_path": str(dl_root / f"ok_{i}.txt.part"),
                        "headers": {},
                        "cookies": {},
                        "timeout_seconds": 10.0,
                        "chunk_size": 65536,
                        "preserve_partial_on_error": False,
                        "allow_private": True,
                        "alternate_ua": None,
                        "max_retries": 1,
                    }
                    for i in range(6)
                ],
            ]
            outcomes = client.run_batch(batch_reqs)
            assert len(outcomes) == 8
            for tid, ev in outcomes.items():
                assert ev["event"] == "completed", f"{tid} unexpected outcome: {ev}"
            assert (dl_root / "drop.bin").read_bytes() == payload
            assert (dl_root / "adapt.txt").read_bytes() == b"ok-adaptive"
    finally:
        client.shutdown()
        srv.shutdown()
        srv.server_close()


def test_library_scan_and_batch_manifest_parity_rust_vs_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "dl"
    img_dir = root / "instagram" / "alice" / "Images"
    vid_dir = root / "youtube" / "bob" / "Videos"
    img_dir.mkdir(parents=True)
    vid_dir.mkdir(parents=True)

    pairs: list[tuple[MediaItem, Path]] = []
    for i in range(5):
        fp = img_dir / f"000{i + 1}_photo_{i}.jpg"
        fp.write_bytes(b"img" * (i + 1))
        pairs.append(
            (
                MediaItem(
                    id=f"ig-{i}",
                    source_url=f"https://instagram.com/p/abc{i}/",
                    original_url=f"https://cdn.example.com/photo_{i}.jpg",
                    post_url=f"https://instagram.com/p/abc{i}/",
                    media_type=MediaType.IMAGE,
                    title=f"Photo {i}",
                    author="alice",
                    provider="instagram",
                    provider_media_id=f"ig-{i}",
                ),
                fp,
            )
        )

    vp = vid_dir / "0001_clip.mp4"
    vp.write_bytes(b"video-bytes")
    enqueue_record_download(
        MediaItem(
            id="yt-1",
            source_url="https://youtube.com/watch?v=abcdefghijk",
            original_url="https://cdn.example.com/clip.mp4",
            media_type=MediaType.VIDEO,
            title="Clip 1",
            author="bob",
            provider="youtube",
            provider_media_id="abcdefghijk",
        ),
        vp,
    )
    record_downloads_batch(pairs)

    old_dl = default_config.download_dir
    default_config.download_dir = root
    try:
        record_skipped(
            [
                MediaItem(
                    id="ig-skip",
                    source_url="https://instagram.com/p/skip1/",
                    original_url="https://cdn.example.com/skip.jpg",
                    post_url="https://instagram.com/p/skip1/",
                    media_type=MediaType.IMAGE,
                    title="Skipped Photo",
                    author="alice",
                    provider="instagram",
                    provider_media_id="ig-skip",
                )
            ]
        )
    finally:
        default_config.download_dir = old_dl

    # load_manifest automatically flushes enqueue_record_download
    vid_manifest = load_manifest(vid_dir)
    assert len(vid_manifest["items"]) == 1

    reset_native_cache()
    snap_rust = scan_download_library(root, include_items=True)
    snap_rust_counts = scan_download_library(root, include_items=False)

    monkeypatch.setenv("XAKUMEDIA_DISABLE_NATIVE", "1")
    try:
        snap_py = scan_download_library(root, include_items=True)
        snap_py_counts = scan_download_library(root, include_items=False)
    finally:
        monkeypatch.delenv("XAKUMEDIA_DISABLE_NATIVE", raising=False)
        reset_native_cache()
        flush_manifest_writes()

    assert snap_rust["totals"] == snap_py["totals"]
    assert snap_rust_counts["totals"] == snap_py_counts["totals"]
    assert [p["name"] for p in snap_rust["platforms"]] == [
        p["name"] for p in snap_py["platforms"]
    ]
    assert snap_rust["totals"]["downloaded"] == 6
    assert snap_rust["totals"]["skipped"] == 1
    assert snap_rust["totals"]["videos"] == 1
    assert snap_rust["totals"]["images"] == 5


def test_dash_mpd_rust_vs_python_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    mpd = (
        '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT1M12.5S">'
        "<Period>"
        '<AdaptationSet contentType="video" mimeType="video/mp4">'
        '<Representation codecs="avc1.64001f" bandwidth="2500000" width="1280" height="720">'
        "<BaseURL>https://cdn.example.com/v720_h264.mp4</BaseURL>"
        "</Representation>"
        '<Representation codecs="vp09.00.31.08" bandwidth="2200000" width="1280" height="720">'
        "<BaseURL>https://cdn.example.com/v720_vp9.mp4</BaseURL>"
        "</Representation>"
        "</AdaptationSet>"
        '<AdaptationSet contentType="audio" mimeType="audio/mp4">'
        '<Representation codecs="mp4a.40.2" bandwidth="128000">'
        "<BaseURL>https://cdn.example.com/a128.m4a</BaseURL>"
        "</Representation>"
        "</AdaptationSet>"
        "</Period>"
        "</MPD>"
    )

    reset_native_cache()
    rust_fmts, rust_dur = parse_dash_mpd(mpd)

    monkeypatch.setenv("XAKUMEDIA_DISABLE_NATIVE", "1")
    try:
        py_fmts, py_dur = parse_dash_mpd(mpd)
    finally:
        monkeypatch.delenv("XAKUMEDIA_DISABLE_NATIVE", raising=False)
        reset_native_cache()

    assert rust_dur == pytest.approx(py_dur)
    assert [f.model_dump() for f in rust_fmts] == [f.model_dump() for f in py_fmts]
    assert parse_dash_mpd("<broken") == ([], None)


def test_thread_local_sqlite_pool_reuse_and_isolation(tmp_path: Path) -> None:
    db_file = tmp_path / "pool.db"
    conn_init = get_db_connection(db_file)
    conn_init.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT)")
    conn_init.close()

    with get_db_session(db_file) as s1:
        id1 = id(s1)
        s1.execute("INSERT INTO t (val) VALUES ('a')")
        # Nested write transaction uses a SQLite SAVEPOINT on the same connection
        with get_db_session(db_file) as nested:
            assert id(nested) == id1
            nested.execute("INSERT INTO t (val) VALUES ('b')")

    with get_db_session(db_file) as s2:
        assert id(s2) == id1

    with get_db_read_session(db_file) as r1:
        assert id(r1) == id1
        row = r1.execute("SELECT COUNT(*) FROM t").fetchone()
        assert row[0] == 2

    # ":memory:" remains isolated across sessions
    with get_db_session(":memory:") as m1:
        m1.execute("CREATE TABLE m (x INT)")
    with get_db_read_session(":memory:") as m2:
        tables = m2.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='m'"
        ).fetchall()
        assert tables == []

    close_cached_connections()


def test_native_transfer_active_stream_exceeding_request_timeout(tmp_path: Path) -> None:
    """Active streaming transfers longer than timeout_seconds must not abort mid-stream."""

    class TrickleHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "50")
            self.end_headers()
            for _ in range(5):
                time.sleep(0.55)
                self.wfile.write(b"0123456789")
                self.wfile.flush()

        def log_message(self, *args) -> None:
            return

    srv, base_url = _start_server(TrickleHandler)
    client = NativeRustTransferClient(max_concurrent=2, max_per_host=2)
    dl_root = tmp_path / "dl"
    dl_root.mkdir(parents=True, exist_ok=True)
    try:
        with patch(
            "xakumedia.downloader.rust_worker.validate_url_security",
            side_effect=lambda u, *a, **kw: u,
        ):
            out = client.download_stream(
                url=f"{base_url}/trickle.bin",
                destination_path=dl_root / "trickle.bin",
                task_id="nat-trickle-timeout",
                timeout_seconds=1.5,
                allowed_root=dl_root,
            )
        assert out.read_bytes() == b"0123456789" * 5
    finally:
        client.shutdown()
        srv.shutdown()
