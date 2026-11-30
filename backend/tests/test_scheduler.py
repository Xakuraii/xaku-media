"""Tests for Milestone 1 scheduler, per-host limits, backpressure, priority, and RPC concurrency."""

import io
import json
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from xakumedia.db import MediaRepository
from xakumedia.downloader.manager import DownloadManager
from xakumedia.exceptions import DownloadError, DownloadPausedError
from xakumedia.models.media import MediaFormatInfo, MediaItem, MediaType
from xakumedia.server.dispatcher import RpcDispatcher
from xakumedia.server.loop import run_stdio_server


def _item(item_id: str, host: str = "cdn-a.example.com") -> MediaItem:
    url = f"https://{host}/media/{item_id}.jpg"
    return MediaItem(
        id=item_id,
        source_url=url,
        media_type=MediaType.IMAGE,
        title=f"Item {item_id}",
        author="tester",
        original_url=url,
        available_formats=[
            MediaFormatInfo(
                format_id="direct",
                container="jpg",
                is_direct_stream=True,
                url=url,
            )
        ],
    )


def test_per_host_concurrency_and_no_head_of_line_blocking(tmp_path: Path) -> None:
    """Host B items must run immediately even when Host A saturates per-host limit."""
    repo = MediaRepository(tmp_path / "per_host.db")
    manager = DownloadManager(max_concurrent=4, max_per_host=2, repository=repo)

    active_hosts: list[str] = []
    max_seen_a = 0
    started_b = threading.Event()
    release = threading.Event()
    lock = threading.Lock()

    def fake_stream(*, url: str, destination_path: Path, **_kwargs) -> Path:
        nonlocal max_seen_a
        host = "host-a" if "host-a" in url else "host-b"
        with lock:
            active_hosts.append(host)
            max_seen_a = max(max_seen_a, active_hosts.count("host-a"))
            if host == "host-b":
                started_b.set()
        release.wait(timeout=3.0)
        with lock:
            active_hosts.remove(host)
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        destination_path.write_bytes(b"ok")
        return destination_path

    items = [
        {
            "media_item": _item(f"a-{i}", "host-a.example.com"),
            "destination_path": str(tmp_path / f"a{i}.jpg"),
        }
        for i in range(4)
    ] + [
        {
            "media_item": _item(f"b-{i}", "host-b.example.com"),
            "destination_path": str(tmp_path / f"b{i}.jpg"),
        }
        for i in range(2)
    ]

    try:
        with patch("xakumedia.downloader.manager.download_stream", side_effect=fake_stream):
            manager.start_batch_download(items, target_dir=tmp_path)
            assert started_b.wait(timeout=1.5), "Host B was head-of-line blocked by Host A"
            state = manager.get_queue_state()
            assert state["max_per_host"] == 2
            assert state["active_by_host"].get("host-a.example.com", 0) <= 2
            assert state["active_by_host"].get("host-b.example.com", 0) <= 2
            assert state["active_count"] == 4
            assert max_seen_a <= 2
            release.set()

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                s = manager.get_queue_state()
                if s["active_count"] == 0 and s["pending_count"] == 0:
                    break
                time.sleep(0.02)
    finally:
        release.set()
        manager.shutdown(wait=True, timeout=2.0)


def test_bounded_queue_backpressure(tmp_path: Path) -> None:
    """Queue must reject tasks cleanly when max_queue_size would be exceeded."""
    repo = MediaRepository(tmp_path / "backpressure.db")
    manager = DownloadManager(max_concurrent=1, max_per_host=1, max_queue_size=3, repository=repo)

    with patch.object(manager._executor, "submit"):
        batch = [
            {"media_item": _item(f"q-{i}"), "destination_path": str(tmp_path / f"q{i}.jpg")}
            for i in range(3)
        ]
        tasks = manager.start_batch_download(batch, target_dir=tmp_path)
        assert len(tasks) == 3

        with pytest.raises(DownloadError, match="capacity exceeded"):
            manager.start_download(_item("overflow"), destination_path=tmp_path / "overflow.jpg")

    manager.shutdown(wait=True, timeout=1.0)


def test_priority_download_preempts_batch_queue(tmp_path: Path) -> None:
    """Higher-priority single downloads jump ahead of priority-0 batch items."""
    repo = MediaRepository(tmp_path / "priority.db")
    manager = DownloadManager(max_concurrent=1, max_per_host=1, repository=repo)

    order: list[str] = []
    first_started = threading.Event()
    release_first = threading.Event()

    def fake_stream(*, destination_path: Path, **_kwargs) -> Path:
        name = destination_path.stem
        order.append(name)
        if name == "b0":
            first_started.set()
            release_first.wait(timeout=3.0)
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        destination_path.write_bytes(b"ok")
        return destination_path

    try:
        with patch("xakumedia.downloader.manager.download_stream", side_effect=fake_stream):
            manager.start_batch_download(
                [
                    {"media_item": _item("b0"), "destination_path": str(tmp_path / "b0.jpg")},
                    {"media_item": _item("b1"), "destination_path": str(tmp_path / "b1.jpg")},
                    {"media_item": _item("b2"), "destination_path": str(tmp_path / "b2.jpg")},
                ],
                target_dir=tmp_path,
            )
            assert first_started.wait(timeout=1.5)

            manager.start_download(
                _item("urgent"),
                destination_path=tmp_path / "urgent.jpg",
                priority=1,
            )
            release_first.set()

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                s = manager.get_queue_state()
                if s["active_count"] == 0 and s["pending_count"] == 0:
                    break
                time.sleep(0.02)

        assert order[0] == "b0"
        assert order[1] == "urgent"
    finally:
        release_first.set()
        manager.shutdown(wait=True, timeout=2.0)


def test_graceful_shutdown_pauses_active_and_preserves_pending(tmp_path: Path) -> None:
    """Graceful shutdown signals pause to active tasks and clears in-memory queue cleanly."""
    repo = MediaRepository(tmp_path / "shutdown.db")
    manager = DownloadManager(max_concurrent=1, max_per_host=1, repository=repo)

    started = threading.Event()

    def pausable_stream(*, pause_event: threading.Event, **_kwargs) -> Path:
        started.set()
        while not pause_event.is_set():
            time.sleep(0.01)
        raise DownloadPausedError("Paused on shutdown")

    with patch("xakumedia.downloader.manager.download_stream", side_effect=pausable_stream):
        t1 = manager.start_download(_item("s1"), destination_path=tmp_path / "s1.jpg")
        t2 = manager.start_download(_item("s2"), destination_path=tmp_path / "s2.jpg")
        assert started.wait(timeout=1.5)
        manager.shutdown(wait=True, timeout=2.0)

    saved1 = repo.get_download_task(t1.id)
    saved2 = repo.get_download_task(t2.id)
    assert saved1 is not None and saved1.status.value == "paused"
    assert saved2 is not None and saved2.status.value == "queued"


def test_nonblocking_rpc_loop_executes_fast_requests_while_slow_runs() -> None:
    """Slow RPC handler on one thread must not block urgent control RPCs on another."""
    dispatcher = RpcDispatcher()
    slow_entered = threading.Event()
    release_slow = threading.Event()
    response_order: list[str] = []

    def slow_handler(_params: dict) -> dict:
        slow_entered.set()
        release_slow.wait(timeout=3.0)
        return {"done": True}

    dispatcher.register("slow_op", slow_handler)

    # Feed slow_op followed by ping; keep stdin open until ping finishes, then close
    r_pipe, w_pipe = io.StringIO(), io.StringIO()
    del r_pipe, w_pipe

    import os

    read_fd, write_fd = os.pipe()
    stdin_stream = os.fdopen(read_fd, "r", encoding="utf-8")
    stdout_buf = io.StringIO()

    def writer() -> None:
        with os.fdopen(write_fd, "w", encoding="utf-8") as w:
            w.write(json.dumps({"id": "slow", "method": "slow_op"}) + "\n")
            w.flush()
            slow_entered.wait(timeout=2.0)
            w.write(json.dumps({"id": "fast", "method": "ping"}) + "\n")
            w.flush()
            # Wait until ping response is written before releasing slow_op
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if (
                    '"id":"fast"' in stdout_buf.getvalue()
                    or '"id": "fast"' in stdout_buf.getvalue()
                ):
                    break
                time.sleep(0.01)
            release_slow.set()

    writer_thread = threading.Thread(target=writer, daemon=True)
    writer_thread.start()

    with patch("sys.stdin", stdin_stream), patch("sys.stdout", stdout_buf):
        exit_code = run_stdio_server(dispatcher=dispatcher, max_workers=4)

    writer_thread.join(timeout=2.0)
    assert exit_code == 0

    lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    response_order = [entry["id"] for entry in lines]
    assert response_order[0] == "fast", f"Expected fast ping before slow_op, got {response_order}"
    assert set(response_order) == {"fast", "slow"}
