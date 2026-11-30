"""Unit tests for DownloadManager.retry_download and retry_all_failed."""

import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from xakumedia.db.repository import MediaRepository
from xakumedia.downloader.manager import DownloadManager
from xakumedia.models.media import MediaFormatInfo, MediaItem, MediaType
from xakumedia.models.queue import DownloadTask, TaskStatus


def _item(item_id: str, url: str | None = None) -> MediaItem:
    media_url = url or f"https://cdn.example.com/media/{item_id}.jpg"
    return MediaItem(
        id=item_id,
        source_url=f"https://example.com/{item_id}",
        original_url=media_url,
        media_type=MediaType.IMAGE,
        title=f"Item {item_id}",
        author="tester",
        available_formats=[
            MediaFormatInfo(
                format_id="orig",
                container="jpg",
                url=media_url,
            )
        ],
    )


def _repo(tmp_path: Path) -> MediaRepository:
    return MediaRepository(db_path=tmp_path / "retry_test.db")


def test_retry_all_requeues_failed_skips_completed_and_active_and_avoids_duplicates(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    out_dir = tmp_path / "downloads"
    out_dir.mkdir(parents=True, exist_ok=True)

    failed_1 = DownloadTask(
        id="t-fail-1",
        media_item=_item("m1"),
        status=TaskStatus.FAILED,
        selected_format=_item("m1").available_formats[0],
        destination_path=out_dir / "m1.jpg",
        temp_path=out_dir / "m1.jpg.part",
        error_message="Network timeout",
        last_error="Network timeout",
        retry_count=2,
    )
    failed_2 = DownloadTask(
        id="t-fail-2",
        media_item=_item("m2"),
        status=TaskStatus.FAILED,
        selected_format=_item("m2").available_formats[0],
        destination_path=out_dir / "m2.jpg",
        temp_path=out_dir / "m2.jpg.part",
        error_message="HTTP 503",
        last_error="HTTP 503",
        retry_count=3,
    )
    completed = DownloadTask(
        id="t-done",
        media_item=_item("m3"),
        status=TaskStatus.COMPLETED,
        selected_format=_item("m3").available_formats[0],
        destination_path=out_dir / "m3.jpg",
        progress_percent=100.0,
    )
    cancelled = DownloadTask(
        id="t-cancel",
        media_item=_item("m4"),
        status=TaskStatus.CANCELLED,
        selected_format=_item("m4").available_formats[0],
        destination_path=out_dir / "m4.jpg",
    )
    # Failed duplicate targeting the exact same (media_item.id, format_id) as an already-active task
    active_dup_item = _item("m5")
    active_task = DownloadTask(
        id="t-active-5",
        media_item=active_dup_item,
        status=TaskStatus.DOWNLOADING,
        selected_format=active_dup_item.available_formats[0],
        destination_path=out_dir / "m5.jpg",
    )
    failed_dup = DownloadTask(
        id="t-fail-dup-5",
        media_item=active_dup_item,
        status=TaskStatus.FAILED,
        selected_format=active_dup_item.available_formats[0],
        destination_path=out_dir / "m5_old.jpg",
        error_message="Connection reset",
    )

    repo.save_download_tasks([failed_1, failed_2, completed, cancelled, active_task, failed_dup])

    manager = DownloadManager(max_concurrent=2, repository=repo, use_rust_worker=False)
    try:
        with manager._lock:
            manager._active_tasks[active_task.id] = active_task

        def fake_transfer(**kwargs: Any) -> Path:
            dest = Path(kwargs["destination_path"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"ok-bytes")
            return dest

        with patch.object(manager, "_transfer_stream", side_effect=fake_transfer):
            with patch("xakumedia.downloader.manager.record_download"):
                result = manager.retry_all_failed()

                assert result["retried_count"] == 2
                assert set(result["task_ids"]) == {"t-fail-1", "t-fail-2"}
                assert result["skipped_count"] >= 1  # t-fail-dup-5 skipped due to active signature

                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    t1 = repo.get_download_task("t-fail-1")
                    t2 = repo.get_download_task("t-fail-2")
                    if (
                        t1
                        and t2
                        and t1.status == TaskStatus.COMPLETED
                        and t2.status == TaskStatus.COMPLETED
                    ):
                        break
                    time.sleep(0.05)

                assert repo.get_download_task("t-fail-1").status == TaskStatus.COMPLETED
                assert repo.get_download_task("t-fail-2").status == TaskStatus.COMPLETED
                assert repo.get_download_task("t-done").status == TaskStatus.COMPLETED
                assert repo.get_download_task("t-cancel").status == TaskStatus.CANCELLED
                assert repo.get_download_task("t-fail-dup-5").status == TaskStatus.FAILED
    finally:
        manager._active_tasks.pop("t-active-5", None)
        manager.shutdown(wait=True, timeout=2.0)


def test_retry_revalidates_part_files_and_avoids_overwriting_existing_files(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    out_dir = tmp_path / "downloads"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Case 1: valid partial bytes preserved
    valid_dest = out_dir / "valid.jpg"
    valid_part = out_dir / "valid.jpg.part"
    valid_part.write_bytes(b"12345678")
    t_valid = DownloadTask(
        id="t-valid-part",
        media_item=_item("mv"),
        status=TaskStatus.FAILED,
        selected_format=_item("mv").available_formats[0],
        destination_path=valid_dest,
        temp_path=valid_part,
        total_bytes=16,
        bytes_downloaded=8,
        error_message="Socket stall",
    )

    # Case 2: HTTP 416 / corrupted overflow partial dropped without overwriting existing file
    existing_dest = out_dir / "existing.jpg"
    existing_dest.write_bytes(b"precious-user-file")
    bad_part = out_dir / "existing.jpg.part"
    bad_part.write_bytes(b"corrupted-partial-blob")
    t_corrupt = DownloadTask(
        id="t-corrupt-part",
        media_item=_item("mc"),
        status=TaskStatus.FAILED,
        selected_format=_item("mc").available_formats[0],
        destination_path=existing_dest,
        temp_path=bad_part,
        total_bytes=10,
        bytes_downloaded=22,
        error_message="HTTP 416 Range Not Satisfiable",
    )

    repo.save_download_tasks([t_valid, t_corrupt])
    manager = DownloadManager(max_concurrent=1, repository=repo, use_rust_worker=False)
    try:
        url1 = manager._prepare_task_for_retry(t_valid)
        assert url1.endswith("mv.jpg")
        assert valid_part.exists()
        assert t_valid.bytes_downloaded == 8
        assert t_valid.error_message is None
        assert t_valid.status == TaskStatus.QUEUED

        url2 = manager._prepare_task_for_retry(t_corrupt)
        assert url2.endswith("mc.jpg")
        # Existing user file untouched, destination moved to non-colliding sibling
        assert existing_dest.read_bytes() == b"precious-user-file"
        assert t_corrupt.destination_path != existing_dest
        assert t_corrupt.bytes_downloaded == 0
        assert not bad_part.exists()
        assert t_corrupt.error_message is None
    finally:
        manager.shutdown(wait=False)
