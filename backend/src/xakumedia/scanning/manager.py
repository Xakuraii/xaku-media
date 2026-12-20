"""Background scan-job engine for progressive, cancellable discovery.

Each job resolves a provider, creates a scan row immediately, then streams the
provider's posts into the UI and the database as they are discovered. Users can
stop at any time and keep everything found so far.
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..db import default_repository
from ..exceptions.base import XakuMediaError
from ..models.media import MediaType
from ..models.post import (
    Post,
    ProviderCapabilities,
    ScanOptions,
    ScanProgress,
    ScanStatus,
)
from ..models.url import ClassifiedUrl, UrlCategory
from ..providers.base import canonical_rate_limit_key, host_of
from ..providers.registry import provider_capabilities, resolve_provider
from ..server.loop import send_notification
from ..server.protocol import JsonRpcNotification
from ..utils.links import ensure_scheme, resolve_source_url
from ..utils.security import validate_url_security
from .favorite_cache import (
    extract_post_cache_keys,
    extract_section_for_post,
    is_ephemeral_story_expired,
)

logger = get_logger("scanning.manager")

MAX_RETAINED_JOBS = 40
PROGRESS_INTERVAL_SECONDS = 0.15


def _broadcast(name: str, payload: dict[str, Any]) -> None:
    """Send dual-format JSON-RPC notifications (colon and underscore syntax)."""
    for method_name in (f"scan:{name}", f"scan_{name}"):
        try:
            send_notification(JsonRpcNotification(method=method_name, params=payload))
        except Exception:
            pass


@dataclass
class ScanJob:
    """Mutable in-memory state for one discovery job."""

    job_id: str
    url: str
    scan_id: str | None = None
    provider: str | None = None
    status: ScanStatus = ScanStatus.QUEUED
    capabilities: ProviderCapabilities | None = None
    classified: dict[str, Any] | None = None
    options: ScanOptions | None = None
    progress: ScanProgress = field(default_factory=ScanProgress)
    posts: list[Post] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    error_category: str | None = None
    error_details: dict[str, Any] = field(default_factory=dict)
    stop_reason: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def snapshot(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "scan_id": self.scan_id,
            "url": self.url,
            "provider": self.provider,
            "status": str(self.status),
            "capabilities": self.capabilities.model_dump() if self.capabilities else None,
            "classified_url": self.classified,
            "options": self.options.model_dump() if self.options else None,
            "progress": self.progress.model_dump(),
            "posts": [post.model_dump(mode="json") for post in self.posts],
            "warnings": list(self.warnings),
            "error": self.error,
            "error_category": self.error_category,
            "error_details": dict(self.error_details),
            "stop_reason": self.stop_reason,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


class ScanManager:
    """Owns scan jobs, worker threads, cancellation, and persistence."""

    def __init__(
        self,
        repository: Any = None,
        max_workers: int | None = None,
        max_per_host: int = 1,
    ) -> None:
        self.repository = repository or default_repository
        workers = max(1, min(8, max_workers or default_config.max_concurrent_scans))
        self._max_per_host = max(1, int(max_per_host))
        self._executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="xaku-scan"
        )
        self._lock = threading.Lock()
        self._host_semaphores: dict[str, threading.Semaphore] = {}
        self._jobs: dict[str, ScanJob] = {}
        self._order: list[str] = []
        self._shutting_down = False

    def _host_semaphore(self, url: str) -> threading.Semaphore:
        host = canonical_rate_limit_key(url)
        with self._lock:
            sem = self._host_semaphores.get(host)
            if sem is None:
                sem = threading.Semaphore(self._max_per_host)
                self._host_semaphores[host] = sem
            return sem

    def shutdown(self, wait: bool = True) -> None:
        """Cancel active scan jobs and shut down the scan worker pool."""
        with self._lock:
            self._shutting_down = True
            jobs = list(self._jobs.values())
        for job in jobs:
            if job.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
                job.cancel_event.set()
                job.stop_reason = "shutdown"
        self._executor.shutdown(wait=wait)

    # ------------------------------------------------------------------ jobs
    def start(self, url: str, options: ScanOptions | None = None) -> dict[str, Any]:
        """Validate a source, create a scan row, and start discovery in the background."""
        if self._shutting_down:
            raise RuntimeError("Scan manager is shutting down.")
        if not url or not isinstance(url, str):
            raise ValueError("A source URL is required.")
        safe_url = validate_url_security(ensure_scheme(url))
        safe_url = resolve_source_url(safe_url)
        scan_options = options or ScanOptions()

        provider = resolve_provider(safe_url)
        capabilities = provider_capabilities(safe_url)

        classify_error: XakuMediaError | None = None
        try:
            classified = provider.classify(safe_url)
        except XakuMediaError as exc:
            classify_error = exc
            classified = self._fallback_classification(safe_url, provider.name)
        except Exception as exc:  # defensive: never let classification crash start_scan
            classify_error = XakuMediaError(str(exc))
            classified = self._fallback_classification(safe_url, provider.name)

        job = ScanJob(
            job_id=str(uuid.uuid4()),
            url=safe_url,
            provider=provider.name,
            capabilities=capabilities,
            classified=classified.model_dump(mode="json"),
            options=scan_options,
            status=ScanStatus.FAILED if classify_error else ScanStatus.QUEUED,
            error=classify_error.message if classify_error else None,
            error_category=classify_error.code if classify_error else None,
            error_details=dict(classify_error.details) if classify_error else {},
            stop_reason="error" if classify_error else None,
            finished_at=datetime.now(UTC) if classify_error else None,
        )
        job.scan_id = self.repository.create_scan(
            classified,
            provider=provider.name,
            status="failed" if classify_error else "running",
        )

        with self._lock:
            self._jobs[job.job_id] = job
            self._order.append(job.job_id)
            self._trim_locked()

        _broadcast(
            "started",
            {
                "job_id": job.job_id,
                "scan_id": job.scan_id,
                "url": job.url,
                "provider": job.provider,
                "capabilities": capabilities.model_dump(),
                "classified_url": job.classified,
            },
        )

        if classify_error is not None:
            try:
                self.repository.finalize_scan(
                    job.scan_id,
                    "failed",
                    stop_reason="error",
                    error=job.error,
                )
            except Exception as exc:
                logger.warning(f"Could not finalize failed scan {job.scan_id}: {exc}")
            self._broadcast_job_finished(job)
            return job.snapshot()

        self._executor.submit(self._run, job, provider, scan_options)
        return job.snapshot()

    @staticmethod
    def _fallback_classification(url: str, provider_name: str) -> ClassifiedUrl:
        """Minimal classification used when provider.classify fails up front."""
        return ClassifiedUrl(
            raw_url=url,
            normalized_url=url,
            category=UrlCategory.UNKNOWN,
            platform=provider_name,
            domain=host_of(url),
            is_supported=True,
        )

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Request cancellation; partial results are kept."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Unknown scan job: {job_id}")
        if job.status in (ScanStatus.COMPLETED, ScanStatus.CANCELLED, ScanStatus.FAILED):
            return job.snapshot()
        job.cancel_event.set()
        job.stop_reason = "cancelled"
        return job.snapshot()

    def _refresh_jobs_library_status(self, jobs: list[ScanJob]) -> None:
        """Re-annotate cached job items against live folder manifests."""
        if not jobs:
            return
        try:
            from ..downloader.library import (
                LibraryLookupContext,
                annotate_items,
                flush_manifest_writes,
            )

            flush_manifest_writes()
            ctx = LibraryLookupContext()
            for job in jobs:
                items = [item for post in job.posts for item in post.media_items]
                if items:
                    if hasattr(self.repository, "apply_source_album_rules"):
                        self.repository.apply_source_album_rules(items)
                    annotate_items(items, context=ctx)
        except Exception as exc:
            logger.debug(f"Could not refresh scan job library statuses: {exc}")

    def get(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Unknown scan job: {job_id}")
        self._refresh_jobs_library_status([job])
        return job.snapshot()

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._order[-limit:]))
            jobs = [self._jobs[jid] for jid in ids if jid in self._jobs]
        self._refresh_jobs_library_status(jobs)
        return [job.snapshot() for job in jobs]

    def delete_job(
        self,
        job_id: str | None = None,
        scan_id: str | None = None,
        repository: Any = None,
    ) -> dict[str, Any]:
        """Remove a scan job from Scan Media workspace and purge its scan results."""
        removed_ids: list[str] = []
        resolved_scan_id = scan_id
        with self._lock:
            targets: list[ScanJob] = []
            if job_id and job_id in self._jobs:
                targets.append(self._jobs[job_id])
            if scan_id:
                for candidate in self._jobs.values():
                    if candidate.scan_id == scan_id and candidate not in targets:
                        targets.append(candidate)
            for job in targets:
                if job.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
                    job.cancel_event.set()
                    job.stop_reason = "deleted"
                if resolved_scan_id is None and job.scan_id:
                    resolved_scan_id = job.scan_id
                self._jobs.pop(job.job_id, None)
                if job.job_id in self._order:
                    self._order.remove(job.job_id)
                removed_ids.append(job.job_id)

        repo = repository or self.repository
        repo_deleted = False
        if resolved_scan_id:
            repo_deleted = repo.delete_workspace_scan(resolved_scan_id)

        return {
            "deleted": bool(removed_ids or repo_deleted),
            "job_id": job_id,
            "scan_id": resolved_scan_id,
            "removed_job_ids": removed_ids,
        }

    def drop_jobs_for_scan_id(self, scan_id: str | None = None) -> int:
        """Evict in-memory job snapshots matching ``scan_id`` (or all finished when None)."""
        removed = 0
        with self._lock:
            if scan_id:
                targets = [j.job_id for j in self._jobs.values() if j.scan_id == scan_id]
            else:
                targets = [
                    j.job_id
                    for j in self._jobs.values()
                    if j.status not in (ScanStatus.QUEUED, ScanStatus.RUNNING)
                ]
            for jid in targets:
                job = self._jobs.pop(jid, None)
                if job and job.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
                    job.cancel_event.set()
                if jid in self._order:
                    self._order.remove(jid)
                removed += 1
        return removed

    # ------------------------------------------------------------------ worker
    def _run(self, job: ScanJob, provider: Any, options: ScanOptions) -> None:
        sem = self._host_semaphore(job.url)
        while not sem.acquire(timeout=0.1):
            if job.cancel_event.is_set() or self._shutting_down:
                job.status = ScanStatus.CANCELLED
                job.stop_reason = job.stop_reason or "cancelled"
                job.finished_at = datetime.now(UTC)
                try:
                    self.repository.finalize_scan(
                        job.scan_id,
                        str(ScanStatus.CANCELLED),
                        stop_reason=job.stop_reason,
                    )
                except Exception:
                    pass
                self._broadcast_job_finished(job)
                return
        try:
            self._run_acquired(job, provider, options)
        finally:
            sem.release()

    def _run_acquired(self, job: ScanJob, provider: Any, options: ScanOptions) -> None:
        job.status = ScanStatus.RUNNING
        job.started_at = datetime.now(UTC)
        last_progress = 0.0
        seen_posts: set[str] = set()
        seen_media: set[str] = set()
        order = 0
        max_media = options.max_media
        pending_persist: list[tuple[Post, int]] = []
        last_persist = time.monotonic()
        final_status = ScanStatus.FAILED

        def flush_persist(force: bool = False) -> None:
            """Write queued posts in batches instead of one transaction each."""
            nonlocal last_persist
            if not pending_persist:
                return
            now = time.monotonic()
            if not force and len(pending_persist) < 25 and (now - last_persist) < 1.0:
                return
            batch = list(pending_persist)
            pending_persist.clear()
            try:
                self.repository.save_scan_posts(job.scan_id, batch)
            except Exception as exc:
                # One bad row must not discard every post in the batch: retry
                # each post alone so the healthy majority still persists.
                logger.warning(
                    f"Scan batch failed for {job.scan_id} ({len(batch)} posts): "
                    f"{exc}; retrying individually"
                )
                failed = 0
                for entry in batch:
                    try:
                        self.repository.save_scan_posts(job.scan_id, [entry])
                    except Exception as inner:
                        failed += 1
                        if failed <= 3:
                            logger.warning(
                                f"Could not persist post {entry[0].id} for {job.scan_id}: {inner}"
                            )
                if failed:
                    logger.warning(
                        f"Scan {job.scan_id}: dropped {failed}/{len(batch)} posts after retry"
                    )
            last_persist = now

        def emit_progress(force: bool = False) -> None:
            nonlocal last_progress
            now = time.monotonic()
            if not force and (now - last_progress) < PROGRESS_INTERVAL_SECONDS:
                return
            last_progress = now
            _broadcast(
                "progress",
                {
                    "job_id": job.job_id,
                    "scan_id": job.scan_id,
                    "status": str(job.status),
                    "progress": job.progress.model_dump(),
                },
            )

        def on_page(page: int, total_pages: int | None = None) -> None:
            job.progress.pages_fetched = max(job.progress.pages_fetched, page)
            if total_pages is not None and total_pages > 0 and page <= total_pages:
                job.progress.total_pages = total_pages
            else:
                job.progress.total_pages = None
            emit_progress()

        def on_total(
            total_posts: int | None = None,
            total_media: int | None = None,
            *,
            percent: float | None = None,
            stage: str | None = None,
        ) -> None:
            if total_posts is not None and total_posts > 0:
                job.progress.total_posts = max(
                    job.progress.total_posts or 0, total_posts
                )
            if total_media is not None and total_media > 0:
                job.progress.total_media = max(
                    job.progress.total_media or 0, total_media
                )
            if stage is not None:
                job.progress.stage_label = stage or None
            if percent is not None:
                clamped = max(0, min(99, int(round(percent))))
                job.progress.percent = max(job.progress.percent or 0, clamped)
            has_known_work = bool(
                job.progress.total_posts
                or job.progress.total_media
                or job.progress.percent is not None
            )
            job.progress.phase = "hydrating" if has_known_work else "discovering"
            emit_progress()

        def on_warning(message: str) -> None:
            if message not in job.warnings:
                job.warnings.append(message)
                _broadcast(
                    "warning",
                    {"job_id": job.job_id, "scan_id": job.scan_id, "message": message},
                )

        try:
            from ..downloader.library import (
                LibraryLookupContext,
                annotate_items,
                collect_manifest_settled_for_source,
            )

            library_ctx = LibraryLookupContext()
            fav_ctx = None
            use_early_stop = bool(options.only_new or options.use_favorite_cache)
            record_cache = hasattr(self.repository, "save_favorite_cache_results")
            settled_to_cache: dict[str, tuple[str, list[str]]] = {}
            pending_to_cache: dict[str, tuple[str, Post]] = {}
            remove_pending_keys: list[str] = []
            seen_live_pending_keys: set[str] = set()
            if use_early_stop and hasattr(self.repository, "get_favorite_cache_state"):
                try:
                    manifest_identities, manifest_post_keys = (
                        collect_manifest_settled_for_source(job.url, context=library_ctx)
                    )
                    try:
                        fav_ctx = self.repository.get_favorite_cache_state(
                            job.url,
                            manifest_identities=manifest_identities,
                            manifest_post_keys=manifest_post_keys,
                        )
                    except TypeError:
                        # Fallback for mocked/test repositories accepting only (source_url).
                        fav_ctx = self.repository.get_favorite_cache_state(job.url)
                        for mkey in manifest_post_keys:
                            fav_ctx.settled_keys.add(mkey)
                    options._favorite_cache_ctx = fav_ctx
                except Exception as exc:
                    logger.warning(f"Could not load scan cache for {job.url}: {exc}")
                    fav_ctx = None

            def emit_post(post_obj: Post) -> None:
                nonlocal order
                job.posts.append(post_obj)
                job.progress.posts_discovered += 1
                job.progress.media_discovered += len(post_obj.media_items)
                job.progress.images_discovered += sum(
                    1 for item in post_obj.media_items if item.media_type == MediaType.IMAGE
                )
                job.progress.videos_discovered += sum(
                    1 for item in post_obj.media_items if item.media_type == MediaType.VIDEO
                )

                try:
                    pending_persist.append((post_obj, order))
                    flush_persist()
                except Exception as exc:  # persistence must not abort discovery
                    logger.warning(f"Could not persist post {post_obj.id}: {exc}")
                order += 1

                _broadcast(
                    "post",
                    {
                        "job_id": job.job_id,
                        "scan_id": job.scan_id,
                        "post": post_obj.model_dump(mode="json"),
                        "progress": job.progress.model_dump(),
                    },
                )
                emit_progress()

            emit_progress(force=True)
            for post in provider.iter_posts(
                job.url,
                options,
                job.cancel_event,
                on_page=on_page,
                on_warning=on_warning,
                on_total=on_total,
            ):
                if job.cancel_event.is_set():
                    job.stop_reason = "cancelled"
                    break
                if post.id in seen_posts:
                    continue
                seen_posts.add(post.id)

                new_items = [
                    item
                    for item in post.media_items
                    if item.id not in seen_media
                    and (options.include_images or item.media_type != MediaType.IMAGE)
                    and (options.include_videos or item.media_type != MediaType.VIDEO)
                ]
                duplicates = sum(1 for item in post.media_items if item.id in seen_media)
                if not new_items:
                    job.progress.duplicates_skipped += duplicates or 1
                    continue
                job.progress.duplicates_skipped += duplicates
                for item in new_items:
                    seen_media.add(item.id)

                if hasattr(self.repository, "apply_source_album_rules"):
                    self.repository.apply_source_album_rules(new_items)
                annotate_items(new_items, context=library_ctx)
                post_pkey = ""
                post_section = ""
                if record_cache:
                    post_pkey, post_aliases = extract_post_cache_keys(post)
                    post_section = extract_section_for_post(post)
                    if all(
                        item.library_status in ("downloaded", "skipped")
                        for item in new_items
                    ):
                        settled_to_cache[post_pkey] = (post_section, post_aliases)
                        if fav_ctx is not None:
                            fav_ctx.settled_keys.update(post_aliases)
                        remove_pending_keys.append(post_pkey)

                if options.only_new:
                    unhandled_items = [
                        item
                        for item in new_items
                        if item.library_status not in ("downloaded", "skipped")
                    ]
                    filtered_out = len(new_items) - len(unhandled_items)
                    if filtered_out > 0:
                        job.progress.duplicates_skipped += filtered_out
                    new_items = unhandled_items
                    if not new_items:
                        emit_progress()
                        continue

                post.media_items = new_items
                if record_cache and post_pkey and post_pkey not in settled_to_cache:
                    unhandled_for_cache = [
                        item
                        for item in new_items
                        if item.library_status not in ("downloaded", "skipped")
                    ]
                    if unhandled_for_cache:
                        cached_copy = post.model_copy(deep=True)
                        cached_copy.media_items = unhandled_for_cache
                        pending_to_cache[post_pkey] = (post_section, cached_copy)
                        seen_live_pending_keys.add(post_pkey)

                emit_post(post)

                if max_media is not None and job.progress.media_discovered >= max_media:
                    job.progress.limit_applied = True
                    job.stop_reason = "media_limit"
                    break
                if (
                    options.max_posts is not None
                    and job.progress.posts_discovered >= options.max_posts
                ):
                    job.progress.limit_applied = True
                    job.stop_reason = "post_limit"
                    break

            # Surface cached unhandled ('pending') posts from earlier Favorite scans
            # even when early-stop halted above them, and promote newly settled ones.
            if (
                record_cache
                and not job.cancel_event.is_set()
                and not job.progress.limit_applied
            ):
                if fav_ctx is not None:
                    for pkey, (cached_post, first_seen_at) in fav_ctx.pending_entries.items():
                        if pkey in seen_live_pending_keys or pkey in settled_to_cache:
                            continue
                        if is_ephemeral_story_expired(cached_post, first_seen_at):
                            remove_pending_keys.append(pkey)
                            continue
                        if cached_post.id in seen_posts:
                            continue
                        rechecked_items = [
                            item
                            for item in cached_post.media_items
                            if item.id not in seen_media
                            and (options.include_images or item.media_type != MediaType.IMAGE)
                            and (options.include_videos or item.media_type != MediaType.VIDEO)
                        ]
                        if not rechecked_items:
                            continue
                        annotate_items(rechecked_items, context=library_ctx)
                        p_section = extract_section_for_post(cached_post)
                        _, p_aliases = extract_post_cache_keys(cached_post)
                        if all(
                            item.library_status in ("downloaded", "skipped")
                            for item in rechecked_items
                        ):
                            settled_to_cache[pkey] = (p_section, p_aliases)
                            remove_pending_keys.append(pkey)
                            continue

                        unhandled_cached = [
                            item
                            for item in rechecked_items
                            if item.library_status not in ("downloaded", "skipped")
                        ]
                        if not unhandled_cached:
                            settled_to_cache[pkey] = (p_section, p_aliases)
                            remove_pending_keys.append(pkey)
                            continue
                        for item in unhandled_cached:
                            seen_media.add(item.id)
                        seen_posts.add(cached_post.id)
                        cached_post.media_items = unhandled_cached
                        pending_to_cache[pkey] = (p_section, cached_post.model_copy(deep=True))
                        emit_post(cached_post)

                if (
                    settled_to_cache
                    or pending_to_cache
                    or remove_pending_keys
                    or fav_ctx is not None
                ):
                    try:
                        self.repository.save_favorite_cache_results(
                            job.url,
                            job.provider or "",
                            settled_entries=[
                                (pk, sec, aliases)
                                for pk, (sec, aliases) in settled_to_cache.items()
                            ],
                            pending_entries=[
                                (pk, sec, p_obj)
                                for pk, (sec, p_obj) in pending_to_cache.items()
                            ],
                            remove_pending_keys=remove_pending_keys,
                            mark_initialized=True,
                        )
                    except Exception as exc:
                        logger.warning(f"Could not save scan cache for {job.url}: {exc}")

            # Persist before the job is marked complete so readers never see a
            # completed scan whose posts are still queued in memory.
            flush_persist(force=True)
        except Exception as exc:
            logger.warning(f"Scan job {job.job_id} failed: {exc}")
            final_status = ScanStatus.FAILED
            job.error = getattr(exc, "message", str(exc))
            job.error_category = (
                exc.code if isinstance(exc, XakuMediaError) else type(exc).__name__
            )
            details = dict(exc.details) if isinstance(exc, XakuMediaError) else {}
            if "has_cookies" not in details and job.capabilities is not None:
                details["has_cookies"] = bool(job.capabilities.has_cookies)
            job.error_details = details
            job.stop_reason = "error"
        else:
            final_status = (
                ScanStatus.CANCELLED if job.cancel_event.is_set() else ScanStatus.COMPLETED
            )
            if job.cancel_event.is_set():
                job.stop_reason = job.stop_reason or "cancelled"
            else:
                job.stop_reason = job.stop_reason or "completed"
                job.progress.percent = 100
        finally:
            flush_persist(force=True)
            job.finished_at = datetime.now(UTC)
            try:
                self.repository.finalize_scan(
                    job.scan_id,
                    str(final_status),
                    posts_count=job.progress.posts_discovered,
                    images_count=job.progress.images_discovered,
                    videos_count=job.progress.videos_discovered,
                    pages_fetched=job.progress.pages_fetched,
                    stop_reason=job.stop_reason,
                    error=job.error,
                )
            except Exception as exc:
                logger.warning(f"Could not finalize scan {job.scan_id}: {exc}")

            # Publish the terminal status only after the database row is
            # finalized, so a reader that sees "completed" can load every post.
            job.status = final_status
            self._broadcast_job_finished(job)

    def _broadcast_job_finished(self, job: ScanJob) -> None:
        event = {
            ScanStatus.COMPLETED: "completed",
            ScanStatus.CANCELLED: "cancelled",
            ScanStatus.FAILED: "failed",
        }.get(job.status, "completed")
        _broadcast(
            event,
            {
                "job_id": job.job_id,
                "scan_id": job.scan_id,
                "status": str(job.status),
                "progress": job.progress.model_dump(),
                "warnings": job.warnings,
                "error": job.error,
                "error_category": job.error_category,
                "error_details": dict(job.error_details),
                "stop_reason": job.stop_reason,
            },
        )

    def _trim_locked(self) -> None:
        """Drop the oldest finished jobs once the retention cap is exceeded."""
        terminal = (ScanStatus.COMPLETED, ScanStatus.CANCELLED, ScanStatus.FAILED)
        while len(self._order) > MAX_RETAINED_JOBS:
            evict_idx: int | None = None
            for idx, jid in enumerate(self._order):
                job = self._jobs.get(jid)
                if job is None or job.status in terminal:
                    evict_idx = idx
                    break
            if evict_idx is None:
                break
            oldest = self._order.pop(evict_idx)
            self._jobs.pop(oldest, None)


default_scan_manager = ScanManager()

__all__ = ["ScanManager", "ScanJob", "default_scan_manager"]
