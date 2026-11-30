"""Milestone 2 tests: SQLite progress updates, auth/DNS caches, disk check, and atomic replace."""

from __future__ import annotations

import errno
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from xakumedia.auth.cookies import get_cookies_dict_from_file
from xakumedia.auth.models import CookieProfileRecord
from xakumedia.db import MediaRepository
from xakumedia.db.connection import get_db_connection, get_db_read_session
from xakumedia.downloader.library import load_manifest, record_download
from xakumedia.downloader.stream import _atomic_replace, download_stream
from xakumedia.exceptions.base import DiskSpaceError
from xakumedia.models.media import MediaItem, MediaType
from xakumedia.models.queue import DownloadTask, TaskStatus
from xakumedia.utils.security import DnsCache, validate_url_security


def _make_item(item_id: str = "item-1", url: str = "https://cdn.example.com/file.bin") -> MediaItem:
    return MediaItem(
        id=item_id,
        source_url="https://example.com/post/1",
        media_type=MediaType.IMAGE,
        title="Test Item",
        original_url=url,
        provider="direct",
        provider_media_id=item_id,
        extension="bin",
    )


def test_update_download_progress_and_missing_fallback(tmp_path: Path) -> None:
    db_path = tmp_path / "m2.db"
    repo = MediaRepository(db_path=db_path)
    item = _make_item("prog-1")
    task = DownloadTask(
        id="task-prog-1",
        media_item=item,
        destination_path=tmp_path / "out.bin",
    )
    repo.save_download_task(task)

    task.status = TaskStatus.DOWNLOADING
    task.bytes_downloaded = 512
    task.total_bytes = 1024
    task.progress_percent = 50.0
    repo.update_download_progress(task)

    loaded = repo.get_download_task("task-prog-1")
    assert loaded is not None
    assert loaded.status == TaskStatus.DOWNLOADING
    assert loaded.bytes_downloaded == 512
    assert loaded.progress_percent == 50.0

    # Fallback path when task row doesn't exist yet
    task2 = DownloadTask(
        id="task-prog-2",
        media_item=_make_item("prog-2"),
        destination_path=tmp_path / "out2.bin",
        status=TaskStatus.DOWNLOADING,
        bytes_downloaded=100,
    )
    repo.update_download_progress(task2)
    loaded2 = repo.get_download_task("task-prog-2")
    assert loaded2 is not None
    assert loaded2.bytes_downloaded == 100


def test_repository_auth_cache_and_invalidation(tmp_path: Path) -> None:
    db_path = tmp_path / "auth.db"
    repo = MediaRepository(db_path=db_path)

    repo.save_domain_headers("example.com", {"Referer": "https://example.com/"})
    h1 = repo.get_domain_headers("https://cdn.example.com/a.jpg")
    assert h1 == {"Referer": "https://example.com/"}

    # Cached dict copy mutation must not poison the cache
    h1["X-Mutated"] = "1"
    assert repo.get_domain_headers("https://cdn.example.com/a.jpg") == {
        "Referer": "https://example.com/"
    }

    # Invalidate on update & delete
    repo.save_domain_headers("example.com", {"Referer": "https://updated.example.com/"})
    assert repo.get_domain_headers("https://cdn.example.com/a.jpg") == {
        "Referer": "https://updated.example.com/"
    }
    assert repo.delete_domain_headers("example.com") is True
    assert repo.get_domain_headers("https://cdn.example.com/a.jpg") == {}

    # Cookie profile cache invalidation
    cookie_file = tmp_path / "example.txt"
    cookie_file.write_text(".example.com\tTRUE\t/\tFALSE\t0\tsid\tabc\n", encoding="utf-8")
    profile = CookieProfileRecord(
        id="prof-1",
        domain="example.com",
        browser_source="manual",
        cookie_file_path=str(cookie_file),
        cookie_count=1,
    )
    repo.save_cookie_profile(profile)
    found = repo.get_cookie_profile_for_domain("https://sub.example.com/img.png")
    assert found is not None
    assert found.id == "prof-1"

    repo.delete_cookie_profile("prof-1", delete_file=False)
    assert repo.get_cookie_profile_for_domain("https://sub.example.com/img.png") is None


def test_cookie_file_cache_invalidates_on_change(tmp_path: Path) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(".example.com\tTRUE\t/\tFALSE\t0\ttoken\tv1\n", encoding="utf-8")
    assert get_cookies_dict_from_file(cookie_file) == {"token": "v1"}

    # Ensure mtime/size changes visibly on Windows filesystems
    cookie_file.write_text(".example.com\tTRUE\t/\tFALSE\t0\ttoken\tv2_longer\n", encoding="utf-8")
    assert get_cookies_dict_from_file(cookie_file) == {"token": "v2_longer"}


def test_dns_cache_isolation_and_ttl() -> None:
    cache = DnsCache(ttl_seconds=0.05)
    calls = 0

    def fake_getaddrinfo(host, port):
        nonlocal calls
        calls += 1
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    with patch("xakumedia.utils.security.socket.getaddrinfo", side_effect=fake_getaddrinfo):
        validate_url_security("https://cdn.example.com/1.jpg", dns_cache=cache)
        validate_url_security("https://cdn.example.com/2.jpg", dns_cache=cache)
        assert calls == 1

        # Without cache, repeated validation still invokes socket.getaddrinfo directly
        validate_url_security("https://cdn.example.com/3.jpg")
        assert calls == 2

        time.sleep(0.07)
        validate_url_security("https://cdn.example.com/4.jpg", dns_cache=cache)
        assert calls == 3


def test_disk_space_guard_raises_before_writing(tmp_path: Path) -> None:
    dest = tmp_path / "downloads" / "big.bin"
    payload = b"x" * 2048

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": str(len(payload))}, content=payload)

    transport = httpx.MockTransport(handler)
    with (
        httpx.Client(transport=transport) as client,
        patch(
            "xakumedia.downloader.stream.validate_url_security",
            return_value="https://example.com/big.bin",
        ),
        patch(
            "xakumedia.downloader.stream.shutil.disk_usage",
            return_value=SimpleNamespace(total=10000, used=9500, free=500),
        ),
        pytest.raises(DiskSpaceError, match="Insufficient disk space"),
    ):
        download_stream(
            url="https://example.com/big.bin",
            destination_path=dest,
            task_id="t-disk",
            allowed_root=tmp_path,
            client=client,
        )

    assert not dest.exists()


def test_atomic_replace_exdev_fallback_and_read_session(tmp_path: Path) -> None:
    src = tmp_path / "a.part"
    dst = tmp_path / "a.bin"
    src.write_bytes(b"hello")

    with patch(
        "xakumedia.downloader.stream.os.replace",
        side_effect=OSError(errno.EXDEV, "cross-dev"),
    ):
        _atomic_replace(src, dst)

    assert dst.read_bytes() == b"hello"
    assert not src.exists()

    # Verify read session works cleanly after WAL initialization
    db_path = tmp_path / "read.db"
    MediaRepository(db_path=db_path)
    conn = get_db_connection(db_path)
    conn.close()
    with get_db_read_session(db_path) as rconn:
        val = rconn.execute("SELECT 1").fetchone()[0]
        assert val == 1

    # Verify manifest cache invalidation on write
    folder = tmp_path / "Images"
    folder.mkdir()
    item = _make_item("man-1")
    f = folder / "001.bin"
    f.write_bytes(b"ok")
    record_download(item, f)
    manifest = load_manifest(folder)
    assert len(manifest["items"]) == 1
