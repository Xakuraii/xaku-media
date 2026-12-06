"""Scan job engine tests using a deterministic fake provider."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from xakumedia.db.repository import MediaRepository
from xakumedia.exceptions.base import NetworkTimeoutError
from xakumedia.models.media import MediaType
from xakumedia.models.post import ProviderCapabilities, ScanOptions
from xakumedia.models.queue import DownloadTask
from xakumedia.models.url import ClassifiedUrl, UrlCategory
from xakumedia.providers.base import make_media_item, make_post
from xakumedia.scanning import manager as scan_module
from xakumedia.scanning.manager import ScanManager


class FakeProvider:
    name = "fake"
    label = "Fake"

    def classify(self, url: str) -> ClassifiedUrl:
        return ClassifiedUrl(
            raw_url=url,
            normalized_url=url,
            category=UrlCategory.CHANNEL,
            platform="fake",
            domain="example.com",
            is_supported=True,
        )

    def iter_posts(self, url, options, cancel_event, on_page=None, on_warning=None, on_total=None):
        if on_total:
            on_total(5, None)
        if on_page:
            on_page(1)
        for index in range(5):
            if cancel_event.is_set():
                return
            if options.max_posts is not None and index >= options.max_posts:
                return
            post_id = f"post-{index}"
            item = make_media_item(
                provider=self.name,
                source_url=url,
                media_url=f"https://cdn.example.com/{index}.jpg",
                media_type=MediaType.IMAGE,
                post_id="",
                provider_media_id=f"asset-{index}",
                post_url=f"https://example.com/p/{index}",
            )
            yield make_post(
                provider=self.name,
                source_url=url,
                post_key=post_id,
                provider_post_id=post_id,
                author="alice",
                title=f"Post {index}",
                media_items=[item],
                post_url=f"https://example.com/p/{index}",
            )


class BlockingProvider(FakeProvider):
    """Yields one post, then waits for cancellation."""

    def iter_posts(self, url, options, cancel_event, on_page=None, on_warning=None, on_total=None):
        if on_page:
            on_page(1)
        item = make_media_item(
            provider=self.name,
            source_url=url,
            media_url="https://cdn.example.com/0.jpg",
            media_type=MediaType.IMAGE,
            post_id="",
            provider_media_id="asset-0",
        )
        yield make_post(
            provider=self.name,
            source_url="https://example.com",
            post_key="post-0",
            provider_post_id="post-0",
            author="alice",
            title="Post 0",
            media_items=[item],
        )
        deadline = time.monotonic() + 5
        while not cancel_event.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)


def _wait_for(manager: ScanManager, job_id: str, predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snapshot = manager.get(job_id)
        if predicate(snapshot):
            return snapshot
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for job {job_id}: {manager.get(job_id)['status']}")


@pytest.fixture
def fake_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ScanManager, MediaRepository]:
    repo = MediaRepository(tmp_path / "scan.db")
    manager = ScanManager(repository=repo, max_workers=1)
    capabilities = ProviderCapabilities(
        provider="fake",
        label="Fake",
        source_type="profile",
        profile_bulk=True,
        pagination=True,
    )
    monkeypatch.setattr(scan_module, "resolve_provider", lambda url: FakeProvider())
    monkeypatch.setattr(scan_module, "provider_capabilities", lambda url: capabilities)
    monkeypatch.setattr(scan_module, "_broadcast", lambda name, payload: None)
    return manager, repo


def test_scan_completes_and_persists_posts(fake_manager) -> None:
    manager, repo = fake_manager
    job = manager.start("https://example.com/profile", ScanOptions(max_posts=3))

    snapshot = _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")
    assert snapshot["progress"]["posts_discovered"] == 3
    assert snapshot["progress"]["media_discovered"] == 3
    assert snapshot["progress"]["images_discovered"] == 3
    assert snapshot["progress"]["total_posts"] == 5
    assert len(snapshot["posts"]) == 3

    posts = repo.get_scan_posts(job["scan_id"])
    assert len(posts) == 3
    stats = repo.get_library_stats()
    assert stats["media_total"] == 3
    assert stats["posts"] == 3
    assert stats["scans"] == 1


def test_scan_items_fall_back_to_posts(fake_manager) -> None:
    manager, repo = fake_manager
    job = manager.start("https://example.com/profile", ScanOptions(max_posts=2))
    _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")

    items = repo.get_scan_items(job["scan_id"])
    assert len(items) == 2
    assert {item.media_type for item in items} == {MediaType.IMAGE}


def test_rescan_is_idempotent(fake_manager) -> None:
    manager, repo = fake_manager
    first = manager.start("https://example.com/profile")
    _wait_for(manager, first["job_id"], lambda data: data["status"] == "completed")
    second = manager.start("https://example.com/profile")
    _wait_for(manager, second["job_id"], lambda data: data["status"] == "completed")

    stats = repo.get_library_stats()
    assert stats["media_total"] == 5
    assert stats["posts"] == 5
    assert stats["scans"] == 2


def test_cancel_keeps_partial_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = MediaRepository(tmp_path / "cancel.db")
    manager = ScanManager(repository=repo, max_workers=1)
    capabilities = ProviderCapabilities(provider="fake", label="Fake", profile_bulk=True)
    monkeypatch.setattr(scan_module, "resolve_provider", lambda url: BlockingProvider())
    monkeypatch.setattr(scan_module, "provider_capabilities", lambda url: capabilities)
    monkeypatch.setattr(scan_module, "_broadcast", lambda name, payload: None)

    job = manager.start("https://example.com/profile")
    _wait_for(manager, job["job_id"], lambda data: data["progress"]["posts_discovered"] == 1)
    manager.cancel(job["job_id"])

    snapshot = _wait_for(manager, job["job_id"], lambda data: data["status"] == "cancelled")
    assert snapshot["progress"]["posts_discovered"] == 1
    assert len(repo.get_scan_posts(job["scan_id"])) == 1


def test_unknown_job_raises(fake_manager) -> None:
    manager, _ = fake_manager
    with pytest.raises(ValueError):
        manager.get("missing")


def test_classify_failure_returns_failed_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = MediaRepository(tmp_path / "classify.db")
    manager = ScanManager(repository=repo, max_workers=1)

    class BrokenProvider(FakeProvider):
        def classify(self, url: str):
            raise NetworkTimeoutError(
                "Connection timed out while probing URL", details={"url": url}
            )

    monkeypatch.setattr(scan_module, "resolve_provider", lambda url: BrokenProvider())
    monkeypatch.setattr(
        scan_module,
        "provider_capabilities",
        lambda url: ProviderCapabilities(provider="fake", label="Fake"),
    )
    monkeypatch.setattr(scan_module, "_broadcast", lambda name, payload: None)

    snapshot = manager.start("https://example.com/profile")

    assert snapshot["status"] == "failed"
    assert snapshot["error_category"] == "NETWORK_TIMEOUT"
    assert snapshot["error_details"]["url"] == "https://example.com/profile"
    assert snapshot["stop_reason"] == "error"
    history = repo.get_scan_history(limit=5)
    assert len(history) == 1
    assert history[0]["status"] == "failed"


def test_save_media_items_reuses_provider_identity(tmp_path: Path) -> None:
    repo = MediaRepository(tmp_path / "identity.db")
    first = make_media_item(
        provider="direct",
        source_url="https://cdn.example.com/a.jpg",
        media_url="https://cdn.example.com/a.jpg",
        media_type=MediaType.IMAGE,
        post_id="",
        provider_media_id="https://cdn.example.com/a.jpg",
    )
    repo.save_media_items([first])

    # Simulate a legacy row id pointing at the same provider asset.
    repo.save_media_items([first.model_copy(update={"id": "legacy-random-id"})])

    assert repo.get_library_stats()["media_total"] == 1


def test_download_task_uses_canonical_media_id(tmp_path: Path) -> None:
    """A stale in-memory media id must not break the download_tasks FK."""
    repo = MediaRepository(tmp_path / "download-identity.db")
    item = make_media_item(
        provider="direct",
        source_url="https://cdn.example.com/a.jpg",
        media_url="https://cdn.example.com/a.jpg",
        media_type=MediaType.IMAGE,
        post_id="",
        provider_media_id="https://cdn.example.com/a.jpg",
    )
    repo.save_media_items([item])

    stale = item.model_copy(update={"id": "stale-id-from-another-scan"})
    task = DownloadTask(media_item=stale)

    repo.save_download_tasks([task])

    stored = repo.get_download_tasks(limit=5)
    assert len(stored) == 1
    assert stored[0].media_item.id == item.id


def test_snapshot_includes_scan_options(fake_manager) -> None:
    """The UI computes determinate progress from the job's limit snapshot."""
    manager, _ = fake_manager
    job = manager.start(
        "https://example.com/profile",
        ScanOptions(max_posts=2, max_media=4),
    )

    snapshot = manager.get(job["job_id"])
    assert snapshot["options"]["max_posts"] == 2
    assert snapshot["options"]["max_media"] == 4

    _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")


def test_failed_scan_batch_is_retried_per_post(fake_manager, monkeypatch) -> None:
    """A rejected batch must not discard every post it contained."""
    manager, repo = fake_manager
    original = repo.save_scan_posts
    batch_sizes: list[int] = []

    def flaky(scan_id: str, posts: list) -> int:
        batch_sizes.append(len(posts))
        if len(posts) > 1:
            raise RuntimeError("simulated batch failure")
        return original(scan_id, posts)

    monkeypatch.setattr(repo, "save_scan_posts", flaky)

    job = manager.start("https://example.com/profile")
    _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")

    assert len(repo.get_scan_posts(job["scan_id"])) == 5
    assert any(size == 1 for size in batch_sizes)


def test_list_jobs_reannotates_completed_and_skipped_items(
    fake_manager, tmp_path, monkeypatch
) -> None:
    """Tab switching reloads list_jobs with fresh downloaded and skipped statuses."""
    from xakumedia.core.config import default_config
    from xakumedia.downloader.library import record_download, record_skipped, unskip_items

    monkeypatch.setattr(default_config, "download_dir", tmp_path)
    manager, _ = fake_manager
    job = manager.start("https://example.com/profile")
    _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")

    initial_jobs = manager.list_jobs()
    first_item = initial_jobs[0]["posts"][0]["media_items"][0]
    second_item = initial_jobs[0]["posts"][1]["media_items"][0]

    from xakumedia.models.media import MediaItem

    m1 = MediaItem.model_validate(first_item)
    m2 = MediaItem.model_validate(second_item)
    record_download(m1, tmp_path / "Example" / "creator" / "Images" / "test_1.jpg")
    record_skipped([m2])

    refreshed = manager.list_jobs()
    assert refreshed[0]["posts"][0]["media_items"][0]["library_status"] == "downloaded"
    assert refreshed[0]["posts"][1]["media_items"][0]["library_status"] == "skipped"

    unskip_items([m2])
    after_unskip = manager.list_jobs()
    assert after_unskip[0]["posts"][1]["media_items"][0]["library_status"] is None


def test_on_page_clears_stale_total_pages_when_stage_omits_total(fake_manager, monkeypatch) -> None:
    """Subsequent indeterminate stages must clear an earlier stage's total_pages denominator."""
    import threading

    manager, _ = fake_manager
    gate = threading.Event()
    job_holder: dict[str, dict] = {}

    class MultiStageProvider(FakeProvider):
        def iter_posts(
            self, url, options, cancel_event, on_page=None, on_warning=None, on_total=None
        ):
            gate.wait(2.0)
            job_id = job_holder["job"]["job_id"]
            if on_page:
                on_page(2, 5)
                snap_with_total = manager.get(job_id)
                assert snap_with_total["progress"]["pages_fetched"] == 2
                assert snap_with_total["progress"]["total_pages"] == 5

                on_page(21)
                snap_indeterminate = manager.get(job_id)
                assert snap_indeterminate["progress"]["pages_fetched"] == 21
                assert snap_indeterminate["progress"]["total_pages"] is None
            yield from ()

    monkeypatch.setattr(scan_module, "resolve_provider", lambda _url: MultiStageProvider())
    job = manager.start("https://example.com/profile")
    job_holder["job"] = job
    gate.set()
    _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")


def test_stage_progress_tracker_monotonic_until_completion(fake_manager, monkeypatch) -> None:
    """Multi-stage providers stay indeterminate until work activates, then climb to 100%."""
    import threading

    from xakumedia.providers.base import StageProgressTracker

    manager, _ = fake_manager
    gate = threading.Event()
    job_holder: dict[str, dict] = {}

    class TrackedProvider(FakeProvider):
        def iter_posts(
            self, url, options, cancel_event, on_page=None, on_warning=None, on_total=None
        ):
            gate.wait(2.0)
            job_id = job_holder["job"]["job_id"]
            tracker = StageProgressTracker([("reels", 40.0), ("photos", 60.0)], on_total)
            tracker.enter("reels")
            # Initial probe before discovering any items stays indeterminate
            assert manager.get(job_id)["progress"]["percent"] is None

            tracker.advance("reels", 0.5)
            snap1 = manager.get(job_id)["progress"]
            assert snap1["percent"] == 20
            assert snap1["stage_label"] == "reels"
            assert snap1["phase"] == "hydrating"

            tracker.complete("reels")
            tracker.enter("photos")
            tracker.advance("photos", 0.5)
            snap2 = manager.get(job_id)["progress"]
            assert snap2["percent"] >= snap1["percent"]
            assert snap2["stage_label"] == "photos"
            assert snap2["percent"] < 100
            yield from ()

    monkeypatch.setattr(scan_module, "resolve_provider", lambda _url: TrackedProvider())
    job = manager.start("https://example.com/profile")
    job_holder["job"] = job
    gate.set()
    finished = _wait_for(manager, job["job_id"], lambda data: data["status"] == "completed")
    assert finished["progress"]["percent"] == 100


def test_scan_manager_trim_evicts_finished_jobs_even_when_oldest_running(fake_manager) -> None:
    """Retained finished scan jobs must evict cleanly past cap even if index 0 is running."""
    from xakumedia.models.post import ScanStatus
    from xakumedia.scanning.manager import MAX_RETAINED_JOBS, ScanJob

    manager, _ = fake_manager
    with manager._lock:
        running = ScanJob(
            job_id="active-oldest",
            url="https://example.com/live",
            status=ScanStatus.RUNNING,
        )
        manager._jobs[running.job_id] = running
        manager._order.append(running.job_id)

        for idx in range(MAX_RETAINED_JOBS + 5):
            done_job = ScanJob(
                job_id=f"done-{idx}",
                url=f"https://example.com/{idx}",
                status=ScanStatus.COMPLETED,
            )
            manager._jobs[done_job.job_id] = done_job
            manager._order.append(done_job.job_id)

        manager._trim_locked()
        assert len(manager._order) == MAX_RETAINED_JOBS
        assert "active-oldest" in manager._jobs
        assert "done-0" not in manager._jobs

