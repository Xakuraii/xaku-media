"""Background download queue and worker thread orchestration manager."""

import os
import random
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..auth.headers import is_signed_media_cdn_url
from ..core.config import default_config
from ..core.logging import get_logger
from ..db import default_repository
from ..exceptions import (
    DownloadCancelledError,
    DownloadError,
    DownloadPausedError,
    MediaUnavailableError,
    NetworkTimeoutError,
    PrivateMediaError,
    RateLimitError,
)
from ..models.media import MediaFormatInfo, MediaItem, MediaType
from ..models.post import ScanOptions
from ..models.queue import DownloadTask, ProgressUpdate, TaskStatus
from ..server.loop import send_notification
from ..server.protocol import JsonRpcNotification
from ..utils.naming import (
    compact_sequence_numbers,
    extract_sequence_number,
    format_published_date_utc,
    format_sequential_filename,
    get_next_sequence_number,
    resequence_chronological_files,
)
from ..utils.security import DnsCache
from .layout import destination_directory, user_folder
from .library import (
    apply_renames,
    enqueue_record_download,
    flush_manifest_writes,
    manifest_timestamps_by_filename,
    record_download,
)
from .rust_worker import (
    NativeRustTransferClient,
    RustTransferClient,
    create_rust_transfer_client,
)
from .stream import download_stream

_PYTHON_DOWNLOAD_STREAM = download_stream
_ORIGINAL_RECORD_DOWNLOAD = record_download

logger = get_logger("downloader.manager")


def _broadcast(name: str, payload: dict[str, Any]) -> None:
    """Send dual-format JSON-RPC notifications (colon and underscore syntax)."""
    for method_name in (f"download:{name}", f"download_{name}"):
        try:
            send_notification(JsonRpcNotification(method=method_name, params=payload))
        except Exception:
            pass


def _host_of_url(url: str) -> str:
    """Return normalized lowercase hostname for per-host concurrency scheduling."""
    try:
        host = (urlsplit(url).hostname or "").lower()
        return host or "default"
    except ValueError:
        return "default"


class DownloadManager:
    """Orchestrates background download execution, progress broadcasting, and queue state."""

    def __init__(
        self,
        max_concurrent: int | None = None,
        repository: Any = None,
        throttler: Any = None,
        max_per_host: int | None = None,
        max_queue_size: int | None = None,
        stall_threshold_seconds: float | None = None,
        use_rust_worker: bool | None = None,
    ) -> None:
        self.max_concurrent = max(
            1, min(16, max_concurrent or default_config.max_concurrent_downloads)
        )
        self.max_per_host = max(
            1, min(16, max_per_host or default_config.max_downloads_per_host)
        )
        self.max_queue_size = max(
            1, int(max_queue_size or default_config.max_download_queue_size)
        )
        self.stall_threshold_seconds = max(
            0.5,
            float(
                stall_threshold_seconds
                if stall_threshold_seconds is not None
                else default_config.stall_threshold_seconds
            ),
        )
        self.repository = repository or default_repository
        from .throttler import default_throttler

        self.throttler = throttler or default_throttler
        self._executor = ThreadPoolExecutor(max_workers=24, thread_name_prefix="xaku-worker")
        self._lock = threading.Lock()
        self._sequence_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._pause_events: dict[str, threading.Event] = {}
        self._active_tasks: dict[str, DownloadTask] = {}
        self._active_by_host: dict[str, int] = {}
        # Tracks monotonic timestamps for stall detection: (last_byte_mono, last_bytes)
        self._active_transfer_mono: dict[str, tuple[float, int]] = {}
        self._pending_queue: deque[tuple[DownloadTask, str]] = deque()
        self._task_priority: dict[str, int] = {}
        self._task_hosts: dict[str, str] = {}
        self._shutting_down = False
        self._stream_http_client: httpx.Client | None = None
        self._stream_client_lock = threading.Lock()
        self._dns_cache = DnsCache(ttl_seconds=30.0)
        env_rust = os.environ.get("XAKUMEDIA_USE_RUST_WORKER")
        self._use_rust_worker = bool(
            use_rust_worker
            if use_rust_worker is not None
            else (
                False
                if env_rust == "0"
                else (env_rust == "1" or default_config.use_rust_worker)
            )
        )
        self._rust_client: NativeRustTransferClient | RustTransferClient | None = (
            create_rust_transfer_client(
                max_concurrent=max(self.max_concurrent, 16),
                max_per_host=max(self.max_per_host, 8),
            )
            if self._use_rust_worker
            else None
        )
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: threading.Thread | None = None

    def _stream_client(self) -> httpx.Client:
        """Return the pooled HTTP client shared by every stream download.

        Reusing one connection pool removes a TCP+TLS handshake per file, which
        dominates bulk photo downloads. Headers and cookies stay per request.
        """
        client = self._stream_http_client
        if client is None or client.is_closed:
            with self._stream_client_lock:
                client = self._stream_http_client
                if client is None or client.is_closed:
                    client = httpx.Client(
                        follow_redirects=True,
                        timeout=None,
                        limits=httpx.Limits(
                            max_connections=64,
                            max_keepalive_connections=32,
                            keepalive_expiry=10.0,
                        ),
                    )
                    self._stream_http_client = client
        return client

    def set_speed_limit(self, kbps: int) -> int:
        """Update maximum bandwidth limit in KB/s (0 = unlimited)."""
        limit = self.throttler.set_speed_limit(kbps)
        if isinstance(self._rust_client, NativeRustTransferClient):
            self._rust_client.configure(max_speed_kbps=limit)
        return limit

    def get_speed_limit(self) -> int:
        """Return the current bandwidth limit in KB/s (0 = unlimited)."""
        return self.throttler.get_speed_limit()

    def set_concurrency(self, concurrency: int) -> int:
        """Update maximum concurrent active download workers (clamped between 1 and 16)."""
        clamped = max(1, min(16, concurrency))
        self.max_concurrent = clamped
        if self._rust_client is not None:
            self._rust_client.configure(max_concurrent=max(clamped, 16))
        self._schedule_next()
        logger.info(f"Concurrency set to {self.max_concurrent}")
        return self.max_concurrent

    def set_per_host_concurrency(self, per_host: int) -> int:
        """Update maximum concurrent active downloads per host (clamped between 1 and 16)."""
        clamped = max(1, min(16, per_host))
        self.max_per_host = clamped
        if self._rust_client is not None:
            self._rust_client.configure(max_per_host=max(clamped, 8))
        self._schedule_next()
        logger.info(f"Per-host concurrency set to {self.max_per_host}")
        return self.max_per_host

    def _ensure_queue_capacity_locked(self, incoming_count: int) -> None:
        """Enforce bounded queue backpressure so runaway batches cannot exhaust memory."""
        if self._shutting_down:
            raise DownloadError("Download manager is shutting down; cannot queue new tasks.")
        current = len(self._active_tasks) + len(self._pending_queue)
        if current + incoming_count > self.max_queue_size:
            raise DownloadError(
                f"Download queue capacity exceeded ({current} active/queued, "
                f"limit {self.max_queue_size}). Wait for current downloads to finish."
            )

    def _enqueue_locked(self, task: DownloadTask, url: str, priority: int = 0) -> None:
        """Insert a task into the pending queue respecting priority and FIFO order."""
        host = _host_of_url(url)
        self._task_priority[task.id] = priority
        self._task_hosts[task.id] = host
        if priority > 0:
            # Place ahead of lower-priority tasks while keeping FIFO within same priority
            insert_at = 0
            for idx, (queued_task, _) in enumerate(self._pending_queue):
                if self._task_priority.get(queued_task.id, 0) < priority:
                    break
                insert_at = idx + 1
            self._pending_queue.insert(insert_at, (task, url))
        else:
            self._pending_queue.append((task, url))

    def _enqueue(self, task: DownloadTask, url: str, priority: int = 0) -> None:
        """Add a task to the pending queue and schedule available workers."""
        with self._lock:
            self._ensure_queue_capacity_locked(1)
            self._enqueue_locked(task, url, priority=priority)
        self._schedule_next()

    def _effective_host_limit(self, url: str) -> int:
        """Allow full queue concurrency across static CDN media edges."""
        if is_signed_media_cdn_url(url):
            return max(self.max_per_host, self.max_concurrent)
        return self.max_per_host

    def _schedule_next(self) -> None:
        """Launch waiting tasks respecting global and per-host concurrency limits."""
        if self._shutting_down:
            return
        # Build the shared Python HTTP client only when Python transfers may run.
        if (
            self._rust_client is None
            or not self._rust_client.is_available()
            or download_stream is not _PYTHON_DOWNLOAD_STREAM
        ):
            self._stream_client()
        with self._lock:
            while len(self._active_tasks) < self.max_concurrent and self._pending_queue:
                picked_idx: int | None = None
                picked_host = "default"
                for idx, (candidate_task, candidate_url) in enumerate(self._pending_queue):
                    host = self._task_hosts.get(candidate_task.id) or _host_of_url(candidate_url)
                    host_limit = self._effective_host_limit(candidate_url)
                    if self._active_by_host.get(host, 0) < host_limit:
                        picked_idx = idx
                        picked_host = host
                        break
                if picked_idx is None:
                    # Every queued task belongs to a host currently at its per-host cap.
                    break
                if picked_idx == 0:
                    task, url = self._pending_queue.popleft()
                else:
                    task, url = self._pending_queue[picked_idx]
                    del self._pending_queue[picked_idx]
                self._task_priority.pop(task.id, None)
                self._task_hosts[task.id] = picked_host
                cancel_event = threading.Event()
                pause_event = threading.Event()
                self._cancel_events[task.id] = cancel_event
                self._pause_events[task.id] = pause_event
                self._active_tasks[task.id] = task
                self._active_by_host[picked_host] = self._active_by_host.get(picked_host, 0) + 1
                self._executor.submit(
                    self._run_task, task, url, cancel_event, pause_event
                )

    def _in_flight_sequence_numbers(
        self,
        directory: Path,
        username: str,
        media_type: MediaType,
        *,
        exclude_task_id: str | None = None,
    ) -> list[int]:
        """Return sequence numbers reserved by active or queued tasks in ``directory``."""
        numbers: list[int] = []
        with self._lock:
            tasks = list(self._active_tasks.values()) + [
                task for task, _ in self._pending_queue
            ]
        for task in tasks:
            if exclude_task_id and task.id == exclude_task_id:
                continue
            dest = task.destination_path
            if dest is None or dest.parent != directory:
                continue
            num = extract_sequence_number(dest.name, username, media_type)
            if num is not None:
                numbers.append(num)
        return numbers

    def _prepare_sequence_folder(
        self,
        directory: Path,
        username: str,
        media_type: MediaType,
        *,
        exclude_task_id: str | None = None,
    ) -> dict[str, str]:
        """Renumber this user's files to 1..N (closing gaps, or chronologically when enabled).

        Returns a ``{old_path: new_path}`` mapping when files were renamed.
        """
        with self._sequence_lock:
            if self._in_flight_sequence_numbers(
                directory,
                username,
                media_type,
                exclude_task_id=exclude_task_id,
            ):
                return {}
            if default_config.chronological_date_naming:
                flush_manifest_writes(directory)
                ts_map = manifest_timestamps_by_filename(directory)
                renamed = resequence_chronological_files(
                    directory, username, media_type, ts_map
                )
            else:
                renamed = compact_sequence_numbers(directory, username, media_type)
            if not renamed:
                return {}

            mapping = {str(old): str(new) for old, new in renamed}
            try:
                apply_renames(renamed)
            except Exception as exc:  # manifest bookkeeping is best effort
                logger.warning(f"Could not update library manifest after renumbering: {exc}")
            try:
                self.repository.remap_download_paths(mapping)
            except Exception as exc:  # never block a download on a path remap
                logger.warning(f"Could not remap download paths after renumbering: {exc}")
            return mapping

    def _hydrate_chronological_dates(self, items: list[MediaItem]) -> None:
        """Populate missing post publish timestamps sequentially with a single extractor."""
        if not default_config.chronological_date_naming:
            return
        missing = [
            it
            for it in items
            if self._item_published_timestamp(it) is None
            and (it.post_url or "").lower().find("facebook.com") >= 0
        ]
        if not missing:
            return
        if len(missing) > 5:
            logger.debug(
                "Skipping live Facebook timestamp fetch for bulk batch of %d items "
                "to protect session.",
                len(missing),
            )
            return
        try:
            from ..providers.platforms.facebook import (
                FacebookProvider,
                FacebookSessionHaltedError,
            )

            provider = FacebookProvider()
            extractor = provider._prepare_extractor("https://www.facebook.com/reel/0")
            pause_event = threading.Event()
            for idx, item in enumerate(missing):
                provider.hydrate_media_timestamp(item, extractor=extractor)
                if idx + 1 < len(missing):
                    provider._polite_pause(extractor, pause_event, 1.6, 2.8)
        except FacebookSessionHaltedError:
            raise
        except Exception as exc:
            logger.debug(f"Chronological date hydration skipped: {exc}")

    def _next_available_sequence(
        self,
        directory: Path,
        username: str,
        media_type: MediaType,
    ) -> int:
        """Return the next unused sequence number across disk and queued tasks."""
        disk_next = get_next_sequence_number(directory, username, media_type)
        in_flight = self._in_flight_sequence_numbers(directory, username, media_type)
        if not in_flight:
            return disk_next
        return max(disk_next, max(in_flight) + 1)

    def start_download(
        self,
        media_item: MediaItem,
        selected_format: MediaFormatInfo | None = None,
        destination_path: Path | str | None = None,
        priority: int = 1,
    ) -> DownloadTask:
        """Enqueue and launch a background download task."""
        with self._lock:
            self._ensure_queue_capacity_locked(1)

        # 1. Resolve source stream URL
        url = (
            selected_format.url
            if (selected_format and selected_format.url)
            else media_item.original_url
        )

        # 2. Resolve destination path if not provided
        if destination_path:
            dest = Path(destination_path)
        else:
            username = user_folder(media_item)
            is_image = media_item.media_type == MediaType.IMAGE

            ext = "jpg" if is_image else "mp4"
            if selected_format and selected_format.container:
                ext = selected_format.container.lstrip(".")
            elif media_item.available_formats and media_item.available_formats[0].container:
                ext = media_item.available_formats[0].container.lstrip(".")
            else:
                parsed_ext = Path(url.split("?")[0]).suffix.lstrip(".")
                if parsed_ext and len(parsed_ext) <= 5:
                    ext = parsed_ext

            target_dir = destination_directory(media_item)
            target_dir.mkdir(parents=True, exist_ok=True)
            self._prepare_sequence_folder(target_dir, username, media_item.media_type)
            self._hydrate_chronological_dates([media_item])
            published_date = (
                format_published_date_utc(self._item_published_timestamp(media_item))
                if default_config.chronological_date_naming
                else None
            )
            seq = self._next_available_sequence(target_dir, username, media_item.media_type)
            filename = format_sequential_filename(
                username,
                media_item.media_type,
                seq,
                ext,
                published_date=published_date,
            )
            dest = target_dir / filename

        dest.parent.mkdir(parents=True, exist_ok=True)
        temp_path = dest.with_suffix(dest.suffix + ".part")

        task = DownloadTask(
            id=str(uuid.uuid4()),
            media_item=media_item,
            status=TaskStatus.QUEUED,
            selected_format=selected_format,
            destination_path=dest,
            temp_path=temp_path,
        )

        # Persist task in SQLite
        self.repository.save_download_task(task)

        # Enqueue task and attempt scheduling
        self._enqueue(task, url, priority=priority)
        logger.info(f"Queued download task {task.id} for {dest.name}")
        return task

    @staticmethod
    def _item_published_timestamp(item: MediaItem) -> float | None:
        raw = item.metadata_extra.get("published_timestamp") if item.metadata_extra else None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
        return None

    def start_batch_download(
        self,
        items: list[dict[str, Any] | tuple[Any, ...]],
        target_dir: Path | str | None = None,
        priority: int = 0,
    ) -> list[DownloadTask]:
        """Enqueue multiple download tasks with sequential naming and slot scheduling."""
        with self._lock:
            self._ensure_queue_capacity_locked(len(items))

        parsed_entries: list[
            tuple[MediaItem, MediaFormatInfo | None, Path | str | None, int]
        ] = []

        for entry in items:
            media_item: MediaItem
            selected_format: MediaFormatInfo | None = None
            dest_override: Path | str | None = None

            if isinstance(entry, dict):
                m_raw = entry.get("media_item")
                if isinstance(m_raw, MediaItem):
                    media_item = m_raw
                else:
                    media_item = MediaItem.model_validate(m_raw)

                f_raw = entry.get("selected_format")
                if isinstance(f_raw, MediaFormatInfo):
                    selected_format = f_raw
                elif f_raw:
                    selected_format = MediaFormatInfo.model_validate(f_raw)

                dest_override = entry.get("destination_path")
            elif isinstance(entry, (tuple, list)):
                m_raw = entry[0]
                media_item = (
                    m_raw if isinstance(m_raw, MediaItem) else MediaItem.model_validate(m_raw)
                )
                if len(entry) > 1 and entry[1] is not None:
                    f_raw = entry[1]
                    selected_format = (
                        f_raw
                        if isinstance(f_raw, MediaFormatInfo)
                        else MediaFormatInfo.model_validate(f_raw)
                    )
                if len(entry) > 2 and entry[2] is not None:
                    dest_override = entry[2]
            else:
                continue

            parsed_entries.append(
                (media_item, selected_format, dest_override, len(parsed_entries))
            )

        if default_config.chronological_date_naming:
            self._hydrate_chronological_dates([m for m, _, _, _ in parsed_entries])

        if any(self._item_published_timestamp(m) is not None for m, _, _, _ in parsed_entries):
            parsed_entries.sort(
                key=lambda tup: (
                    (0, ts, tup[0].attachment_index, -tup[3])
                    if (ts := self._item_published_timestamp(tup[0])) is not None
                    else (1, 0.0, tup[0].attachment_index, tup[3])
                )
            )

        created_tasks: list[DownloadTask] = []
        seq_tracker: dict[tuple[Path, str, MediaType], int] = {}
        pending_items: list[tuple[DownloadTask, str]] = []
        created_dirs: set[Path] = set()
        prepared_dirs: set[tuple[Path, str, MediaType]] = set()

        for media_item, selected_format, dest_override, _idx in parsed_entries:

            url = (
                selected_format.url
                if (selected_format and selected_format.url)
                else media_item.original_url
            )

            if dest_override:
                dest = Path(dest_override)
            else:
                resolved_base = Path(target_dir) if target_dir else None
                username = user_folder(media_item, base_dir=resolved_base)
                is_image = media_item.media_type == MediaType.IMAGE

                ext = "jpg" if is_image else "mp4"
                if selected_format and selected_format.container:
                    ext = selected_format.container.lstrip(".")
                elif media_item.available_formats and media_item.available_formats[0].container:
                    ext = media_item.available_formats[0].container.lstrip(".")
                else:
                    parsed_ext = Path(url.split("?")[0]).suffix.lstrip(".")
                    if parsed_ext and len(parsed_ext) <= 5:
                        ext = parsed_ext

                item_dir = destination_directory(
                    media_item, Path(target_dir) if target_dir else None
                )
                if item_dir not in created_dirs:
                    item_dir.mkdir(parents=True, exist_ok=True)
                    created_dirs.add(item_dir)

                prep_key = (item_dir, username, media_item.media_type)
                if prep_key not in prepared_dirs:
                    self._prepare_sequence_folder(
                        item_dir, username, media_item.media_type
                    )
                    prepared_dirs.add(prep_key)

                key = (item_dir, username, media_item.media_type)
                if key not in seq_tracker:
                    seq = self._next_available_sequence(
                        item_dir, username, media_item.media_type
                    )
                    seq_tracker[key] = seq
                else:
                    seq_tracker[key] += 1
                    seq = seq_tracker[key]

                published_date = (
                    format_published_date_utc(self._item_published_timestamp(media_item))
                    if default_config.chronological_date_naming
                    else None
                )
                filename = format_sequential_filename(
                    username,
                    media_item.media_type,
                    seq,
                    ext,
                    published_date=published_date,
                )
                dest = item_dir / filename

            if dest.parent not in created_dirs:
                dest.parent.mkdir(parents=True, exist_ok=True)
                created_dirs.add(dest.parent)
            temp_path = dest.with_suffix(dest.suffix + ".part")

            task = DownloadTask(
                id=str(uuid.uuid4()),
                media_item=media_item,
                status=TaskStatus.QUEUED,
                selected_format=selected_format,
                destination_path=dest,
                temp_path=temp_path,
            )
            created_tasks.append(task)
            pending_items.append((task, url))

        # Persist all batch tasks in a single high-performance database transaction
        if hasattr(self.repository, "save_download_tasks"):
            self.repository.save_download_tasks(created_tasks)
        else:
            for task in created_tasks:
                self.repository.save_download_task(task)

        with self._lock:
            self._ensure_queue_capacity_locked(len(pending_items))
            for task, url in pending_items:
                self._enqueue_locked(task, url, priority=priority)

        self._schedule_next()
        logger.info(f"Queued batch of {len(created_tasks)} tasks.")
        return created_tasks

    def cancel_download(self, task_id: str) -> bool:
        """Signal cancellation for an active or queued download task."""
        with self._lock:
            event = self._cancel_events.get(task_id)
            if event:
                event.set()
                logger.info(f"Cancellation signaled for active download task {task_id}")
                return True

            for i, (task, _) in enumerate(self._pending_queue):
                if task.id == task_id:
                    del self._pending_queue[i]
                    self._task_priority.pop(task_id, None)
                    self._task_hosts.pop(task_id, None)
                    task.status = TaskStatus.CANCELLED
                    self.repository.save_download_task(task)
                    _broadcast("cancelled", {"task_id": task_id})
                    logger.info(f"Cancelled pending task {task_id}")
                    return True

        task = self.repository.get_download_task(task_id)
        if task and not task.status.is_terminal:
            task.status = TaskStatus.CANCELLED
            self.repository.save_download_task(task)
            _broadcast("cancelled", {"task_id": task_id})
            return True
        return False

    def pause_download(self, task_id: str) -> bool:
        """Signal pause for an active download or mark a queued task paused."""
        with self._lock:
            event = self._pause_events.get(task_id)
            if event:
                event.set()
                logger.info(f"Pause signaled for active download task {task_id}")
                return True

            for i, (task, _) in enumerate(self._pending_queue):
                if task.id == task_id:
                    del self._pending_queue[i]
                    self._task_priority.pop(task_id, None)
                    self._task_hosts.pop(task_id, None)
                    task.status = TaskStatus.PAUSED
                    self.repository.save_download_task(task)
                    _broadcast(
                        "paused",
                        {"task_id": task_id, "task": task.model_dump(mode="json")},
                    )
                    logger.info(f"Paused pending task {task_id}")
                    return True

        task = self.repository.get_download_task(task_id)
        if task and task.status in (TaskStatus.QUEUED, TaskStatus.DOWNLOADING):
            task.status = TaskStatus.PAUSED
            self.repository.save_download_task(task)
            _broadcast(
                "paused",
                {"task_id": task_id, "task": task.model_dump(mode="json")},
            )
            return True

        return False

    def resume_download(self, task_id: str) -> bool:
        """Resume a paused download task."""
        with self._lock:
            if task_id in self._active_tasks or any(
                t.id == task_id for t, _ in self._pending_queue
            ):
                return True

        task = self.repository.get_download_task(task_id)
        if not task or task.status not in (TaskStatus.PAUSED, TaskStatus.QUEUED):
            return False

        task.status = TaskStatus.QUEUED
        self.repository.save_download_task(task)

        url = (
            task.selected_format.url
            if (task.selected_format and task.selected_format.url)
            else task.media_item.original_url
        )
        self._enqueue(task, url, priority=1)
        _broadcast(
            "resumed",
            {"task_id": task_id, "task": task.model_dump(mode="json")},
        )
        logger.info(f"Resumed task {task_id}")
        return True

    def pause_all(self) -> int:
        """Pause all active and pending download tasks."""
        count = 0
        with self._lock:
            for event in self._pause_events.values():
                event.set()
                count += 1

            for task, _ in self._pending_queue:
                self._task_priority.pop(task.id, None)
                self._task_hosts.pop(task.id, None)
                task.status = TaskStatus.PAUSED
                self.repository.save_download_task(task)
                _broadcast(
                    "paused",
                    {"task_id": task.id, "task": task.model_dump(mode="json")},
                )
                count += 1
            self._pending_queue.clear()

        logger.info(f"pause_all signaled for {count} tasks.")
        return count

    def resume_all(self) -> int:
        """Resume all paused download tasks in the database."""
        paused_tasks = self.repository.get_download_tasks(
            status=TaskStatus.PAUSED, limit=200
        )
        resumed_count = 0
        for task in paused_tasks:
            if self.resume_download(task.id):
                resumed_count += 1
        logger.info(f"resume_all re-enqueued {resumed_count} tasks.")
        return resumed_count

    @staticmethod
    def _task_signature(task: DownloadTask) -> tuple[str, str | None]:
        fmt_id = task.selected_format.format_id if task.selected_format else None
        return (task.media_item.id, fmt_id)

    @staticmethod
    def _pick_non_colliding_destination(dest: Path) -> Path:
        if not dest.exists():
            return dest
        stem = dest.stem
        suffix = dest.suffix
        parent = dest.parent
        counter = 1
        while True:
            candidate = parent / f"{stem} ({counter}){suffix}"
            if not candidate.exists():
                return candidate
            counter += 1

    def _prepare_task_for_retry(self, task: DownloadTask) -> str:
        """Revalidate destination & partial files and reset stale error telemetry."""
        url = (
            task.selected_format.url
            if (task.selected_format and task.selected_format.url)
            else task.media_item.original_url
        )
        err_lower = f"{task.error_message or ''} {task.last_error or ''}".lower()

        if task.destination_path is None:
            item_dir = destination_directory(task.media_item, None)
            item_dir.mkdir(parents=True, exist_ok=True)
            username = user_folder(task.media_item)
            is_image = task.media_item.media_type == MediaType.IMAGE
            ext = "jpg" if is_image else "mp4"
            if task.selected_format and task.selected_format.container:
                ext = task.selected_format.container.lstrip(".")
            elif (
                task.media_item.available_formats
                and task.media_item.available_formats[0].container
            ):
                ext = task.media_item.available_formats[0].container.lstrip(".")
            seq = self._next_available_sequence(item_dir, username, task.media_item.media_type)
            task.destination_path = item_dir / format_sequential_filename(
                username, task.media_item.media_type, seq, ext
            )

        dest = Path(task.destination_path)
        orig_temp = (
            Path(task.temp_path)
            if task.temp_path
            else dest.with_suffix(dest.suffix + ".part")
        )
        if dest.exists() and dest.is_file() and dest.stat().st_size > 0:
            if orig_temp.exists() and orig_temp.is_file():
                orig_temp.unlink(missing_ok=True)
            dest = self._pick_non_colliding_destination(dest)
            task.destination_path = dest
            task.temp_path = dest.with_suffix(dest.suffix + ".part")

        temp_path = (
            Path(task.temp_path)
            if task.temp_path
            else dest.with_suffix(dest.suffix + ".part")
        )
        task.temp_path = temp_path
        temp_path.parent.mkdir(parents=True, exist_ok=True)

        drop_partial = any(
            marker in err_lower
            for marker in ("416", "range", "corrupt", "mismatch", "checksum", "truncated")
        )
        valid_partial_bytes = 0
        if temp_path.exists() and temp_path.is_file():
            try:
                part_size = temp_path.stat().st_size
            except OSError:
                part_size = 0
            if (
                drop_partial
                or part_size <= 0
                or (task.total_bytes and task.total_bytes > 0 and part_size > task.total_bytes)
            ):
                temp_path.unlink(missing_ok=True)
                valid_partial_bytes = 0
            else:
                valid_partial_bytes = part_size

        task.bytes_downloaded = valid_partial_bytes
        if task.total_bytes and task.total_bytes > 0 and valid_partial_bytes > 0:
            task.progress_percent = round(
                min(99.9, (valid_partial_bytes / task.total_bytes) * 100.0), 2
            )
        else:
            task.progress_percent = 0.0

        task.status = TaskStatus.QUEUED
        task.error_message = None
        task.last_error = None
        task.current_operation = (
            f"Retrying (resuming from {valid_partial_bytes} bytes)..."
            if valid_partial_bytes > 0
            else "Queued for retry..."
        )
        task.speed_bytes_sec = 0.0
        task.avg_speed_bytes_sec = 0.0
        task.retry_count = 0
        task.last_byte_at = None
        task.completed_at = None
        task.state_entered_at = datetime.now(UTC)
        return url

    def retry_download(self, task_id: str, allow_cancelled: bool = True) -> bool:
        """Re-queue an eligible failed (or optionally cancelled) task safely."""
        with self._lock:
            if task_id in self._active_tasks or any(
                t.id == task_id for t, _ in self._pending_queue
            ):
                return False

        task = self.repository.get_download_task(task_id)
        allowed = (
            (TaskStatus.FAILED, TaskStatus.CANCELLED)
            if allow_cancelled
            else (TaskStatus.FAILED,)
        )
        if not task or task.status not in allowed:
            return False

        url = self._prepare_task_for_retry(task)
        self.repository.save_download_task(task)
        self._enqueue(task, url, priority=1)
        _broadcast(
            "resumed",
            {"task_id": task.id, "task": task.model_dump(mode="json")},
        )
        logger.info(f"Re-queued failed task {task.id}")
        return True

    def retry_all_failed(self, include_cancelled: bool = False) -> dict[str, Any]:
        """Re-queue all eligible failed tasks in bulk without duplicating active work."""
        candidates = list(
            self.repository.get_download_tasks(status=TaskStatus.FAILED, limit=5000)
        )
        if include_cancelled:
            candidates.extend(
                self.repository.get_download_tasks(status=TaskStatus.CANCELLED, limit=5000)
            )

        with self._lock:
            in_flight_ids = set(self._active_tasks.keys()) | {
                t.id for t, _ in self._pending_queue
            }
            in_flight_sigs = {
                self._task_signature(t) for t in self._active_tasks.values()
            } | {self._task_signature(t) for t, _ in self._pending_queue}

        seen_ids: set[str] = set()
        seen_sigs: set[tuple[str, str | None]] = set()
        prepared: list[tuple[DownloadTask, str]] = []
        skipped_count = 0

        for task in candidates:
            if task.status != TaskStatus.FAILED and not (
                include_cancelled and task.status == TaskStatus.CANCELLED
            ):
                skipped_count += 1
                continue
            if task.id in seen_ids or task.id in in_flight_ids:
                skipped_count += 1
                continue
            sig = self._task_signature(task)
            if sig in in_flight_sigs or sig in seen_sigs:
                skipped_count += 1
                continue
            seen_ids.add(task.id)
            seen_sigs.add(sig)
            try:
                url = self._prepare_task_for_retry(task)
                prepared.append((task, url))
            except Exception as exc:
                logger.warning(f"Skipping retry preparation for task {task.id}: {exc}")
                skipped_count += 1

        if not prepared:
            return {
                "retried_count": 0,
                "skipped_count": skipped_count,
                "task_ids": [],
                "tasks": [],
            }

        prepared_tasks = [t for t, _ in prepared]
        with self._lock:
            self._ensure_queue_capacity_locked(len(prepared))

        if hasattr(self.repository, "save_download_tasks"):
            self.repository.save_download_tasks(prepared_tasks)
        else:
            for task in prepared_tasks:
                self.repository.save_download_task(task)

        with self._lock:
            for task, url in prepared:
                self._enqueue_locked(task, url, priority=1)

        for task in prepared_tasks:
            _broadcast(
                "resumed",
                {"task_id": task.id, "task": task.model_dump(mode="json")},
            )
        self._schedule_next()

        logger.info(
            f"retry_all_failed re-enqueued {len(prepared_tasks)} tasks "
            f"({skipped_count} skipped)."
        )
        return {
            "retried_count": len(prepared_tasks),
            "skipped_count": skipped_count,
            "task_ids": [t.id for t in prepared_tasks],
            "tasks": [t.model_dump(mode="json") for t in prepared_tasks],
        }

    def cancel_all(self) -> int:
        """Cancel all active and pending download tasks."""
        count = 0
        with self._lock:
            for event in self._cancel_events.values():
                event.set()
                count += 1

            for task, _ in self._pending_queue:
                self._task_priority.pop(task.id, None)
                self._task_hosts.pop(task.id, None)
                task.status = TaskStatus.CANCELLED
                self.repository.save_download_task(task)
                _broadcast("cancelled", {"task_id": task.id})
                count += 1
            self._pending_queue.clear()

        logger.info(f"cancel_all cancelled {count} tasks.")
        return count

    def clear_completed(self) -> int:
        """Remove completed, failed, and cancelled tasks from database."""
        deleted = self.repository.clear_completed_tasks()
        _broadcast("queue_cleared", {"cleared_count": deleted})
        return deleted

    def get_queue_state(self) -> dict[str, Any]:
        """Get aggregate counts and worker slot metrics for the download queue."""
        with self._lock:
            active_count = len(self._active_tasks)
            pending_count = len(self._pending_queue)
            active_by_host = dict(self._active_by_host)

        return {
            "max_concurrent": self.max_concurrent,
            "max_per_host": self.max_per_host,
            "max_queue_size": self.max_queue_size,
            "active_count": active_count,
            "pending_count": pending_count,
            "active_by_host": active_by_host,
            "counts": self.repository.get_queue_counts(),
        }

    def shutdown(self, wait: bool = True, timeout: float | None = None) -> None:
        """Gracefully pause in-flight downloads, release pool workers, and close HTTP pool."""
        self._watchdog_stop.set()
        with self._lock:
            self._shutting_down = True
            for event in self._pause_events.values():
                event.set()
            # Keep pending tasks persisted as queued in SQLite so TaskRecoveryService
            # can audit and resume them cleanly on the next launch.
            self._pending_queue.clear()
            self._task_priority.clear()
            self._task_hosts.clear()
            self._active_transfer_mono.clear()

        if self._watchdog_thread is not None and self._watchdog_thread.is_alive():
            self._watchdog_thread.join(timeout=1.0)

        if wait and timeout is not None:
            deadline = time.monotonic() + max(0.0, timeout)
            while time.monotonic() < deadline:
                with self._lock:
                    if not self._active_tasks:
                        break
                time.sleep(0.02)
            self._executor.shutdown(wait=False)
        else:
            self._executor.shutdown(wait=wait)

        with self._stream_client_lock:
            if self._stream_http_client is not None:
                try:
                    self._stream_http_client.close()
                except Exception:
                    pass
                self._stream_http_client = None

        if self._rust_client is not None:
            self._rust_client.shutdown()
            self._rust_client = None
        flush_manifest_writes()

    def _transfer_stream(self, **kwargs: Any) -> Path:
        """Route direct HTTP transfer to Rust worker when enabled, falling back to Python."""
        if (
            self._rust_client is not None
            and self._rust_client.is_available()
            and download_stream is _PYTHON_DOWNLOAD_STREAM
        ):
            speed_limit = self.throttler.get_speed_limit()
            if isinstance(self._rust_client, NativeRustTransferClient):
                self._rust_client.configure(max_speed_kbps=speed_limit)
                rust_kwargs = dict(kwargs)
                rust_kwargs.pop("throttler", None)
                rust_kwargs.pop("client", None)
                return self._rust_client.download_stream(**rust_kwargs)
            if speed_limit <= 0:
                rust_kwargs = dict(kwargs)
                rust_kwargs.pop("throttler", None)
                rust_kwargs.pop("client", None)
                return self._rust_client.download_stream(**rust_kwargs)
        return download_stream(**kwargs)

    def get_tasks(
        self, status: TaskStatus | None = None, limit: int = 50
    ) -> list[DownloadTask]:
        """Query download tasks from the database."""
        return self.repository.get_download_tasks(status=status, limit=limit)

    def recover_interrupted_tasks(
        self, auto_resume: bool | None = None
    ) -> dict[str, Any]:
        """Audit and recover uncompleted or crashed download tasks."""
        from .recovery import TaskRecoveryService

        service = TaskRecoveryService(manager=self)
        summary = service.recover_interrupted_tasks(auto_resume=auto_resume)
        return summary.to_dict()

    @staticmethod
    def _format_has_video(fmt: MediaFormatInfo | None) -> bool:
        if not fmt:
            return False
        codec = (fmt.video_codec or "").lower()
        return bool(codec and codec != "none")

    @staticmethod
    def _format_has_audio(fmt: MediaFormatInfo | None) -> bool:
        if not fmt:
            return False
        codec = (fmt.audio_codec or "").lower()
        return bool(codec and codec != "none")

    def _best_audio_format(
        self,
        media_item: MediaItem,
        *,
        target_container: str | None = None,
    ) -> MediaFormatInfo | None:
        """Pick the highest-quality audio-only stream with a direct URL."""
        codec_prefixes = (
            ("flac", 7),
            ("alac", 7),
            ("wav", 6),
            ("opus", 5),
            ("vorbis", 4),
            ("aac", 4),
            ("mp4a", 4),
            ("mp3", 3),
            ("ac3", 2),
            ("eac3", 2),
        )
        candidates = [
            fmt
            for fmt in media_item.available_formats
            if fmt.url
            and self._format_has_audio(fmt)
            and not self._format_has_video(fmt)
        ]
        if not candidates:
            return None

        target = (target_container or "").lower().lstrip(".")

        def _rank(fmt: MediaFormatInfo) -> tuple[int, int, int, int]:
            codec = (fmt.audio_codec or "").lower()
            container = (fmt.container or "").lower().lstrip(".")
            fmt_id = (fmt.format_id or "").lower()
            base_rank = 1
            for prefix, score in codec_prefixes:
                if codec == prefix or codec.startswith(prefix):
                    base_rank = score
                    break
            container_fit = 0
            if target in ("mp4", "mov", "m4v"):
                if codec.startswith(("aac", "mp4a")) or container in ("m4a", "mp4"):
                    container_fit = 2
            elif target == "webm":
                if codec.startswith(("opus", "vorbis")) or container == "webm":
                    container_fit = 2
            not_drc = 0 if "-drc" in fmt_id or fmt_id.endswith("drc") else 1
            return (
                base_rank,
                not_drc,
                container_fit,
                fmt.filesize_bytes or 0,
            )

        candidates.sort(key=_rank, reverse=True)
        return candidates[0]

    def _best_muxed_format(
        self, media_item: MediaItem, preferred_height: int | None = None
    ) -> MediaFormatInfo | None:
        """Fallback to a complete video+audio stream when no audio track exists."""
        candidates = [
            fmt
            for fmt in media_item.available_formats
            if fmt.url
            and self._format_has_video(fmt)
            and self._format_has_audio(fmt)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda fmt: (fmt.height or 0, fmt.filesize_bytes or 0), reverse=True)
        if preferred_height:
            within = [fmt for fmt in candidates if (fmt.height or 0) <= preferred_height]
            if within:
                return within[0]
        return candidates[0]

    @staticmethod
    def _destination_for_container(dest: Path, container: str | None) -> Path:
        """Keep the destination extension in sync with the stream being written."""
        ext = (container or "").lower().lstrip(".")
        if not ext or dest.suffix.lower() == f".{ext}":
            return dest
        return dest.with_suffix(f".{ext}")

    def _plan_streams(
        self,
        media_item: MediaItem,
        selected: MediaFormatInfo | None,
    ) -> tuple[MediaFormatInfo | None, MediaFormatInfo | None, str]:
        """Resolve a complete plan: direct/muxed stream, or video plus audio.

        Never returns a video-only plan when a separate audio track exists.
        """
        if selected is None and media_item.available_formats:
            # Respect the configured quality ceiling; "best" has no threshold.
            selected = media_item.find_best_format(
                default_config.default_video_resolution
            )

        if (
            selected
            and self._format_has_video(selected)
            and not self._format_has_audio(selected)
        ):
            target_container = self._desired_video_container(media_item) or (
                selected.container if selected else None
            )
            audio_format = self._best_audio_format(
                media_item, target_container=target_container
            )
            if audio_format and audio_format.url:
                return (
                    selected,
                    audio_format,
                    selected.url or media_item.original_url,
                )

            muxed = self._best_muxed_format(media_item, selected.height)
            if muxed and muxed.url:
                logger.warning(
                    f"No audio-only track for {selected.format_id}; "
                    f"falling back to muxed format {muxed.format_id} "
                    f"({muxed.height or '?'}p)"
                )
                return muxed, None, muxed.url

            # Facebook reels sometimes have no audio stream at all (silent
            # clips, or the page exposes only a video-only DASH rendition).
            # Likewise, standalone direct gallery-dl video files (format_id="original",
            # requires_merge=False) are already the source's complete file even
            # when the extractor omits audio codec metadata. Other providers keep
            # the strict check because a missing audio partner there usually means
            # a bad extraction, not a silent or unannotated progressive source.
            is_gallerydl = (media_item.provider or "").lower() == "gallerydl"
            is_gallerydl_facebook = (
                is_gallerydl
                and media_item.metadata_extra.get("extractor") == "facebook"
            )
            is_gallerydl_direct_original = (
                is_gallerydl
                and selected.is_direct_stream
                and not selected.requires_merge
                and selected.format_id == "original"
            )
            if is_gallerydl_facebook or is_gallerydl_direct_original:
                logger.info(
                    f"gallery-dl video {selected.format_id} has no declared audio track; "
                    "downloading the standalone stream."
                )
                return selected, None, selected.url or media_item.original_url

            raise DownloadError(
                "The selected quality is a video-only stream, and this source "
                "did not expose a matching audio track. XakuMedia will not save "
                "a silent video. Rescan the source or choose another quality."
            )

        url = (
            selected.url
            if selected and selected.url
            else media_item.original_url
        )
        return selected, None, url

    def _match_format(
        self,
        media_item: MediaItem,
        old: MediaFormatInfo | None,
    ) -> MediaFormatInfo | None:
        """Map a previously selected format onto a freshly extracted item."""
        if old is None:
            return None

        for candidate in media_item.available_formats:
            if candidate.format_id == old.format_id:
                return candidate

        if self._format_has_audio(old) and not self._format_has_video(old):
            return self._best_audio_format(media_item)

        if self._format_has_video(old):
            videos = [
                candidate
                for candidate in media_item.available_formats
                if self._format_has_video(candidate) and candidate.url
            ]
            if not videos:
                return None
            target_height = old.height or 0
            return min(
                videos,
                key=lambda candidate: abs((candidate.height or 0) - target_height),
            )

        return media_item.available_formats[0] if media_item.available_formats else None

    def _refresh_media_item(self, media_item: MediaItem) -> MediaItem | None:
        """Re-extract the owning post to replace expired or signed CDN URLs.

        yt-dlp and gallery-dl URLs can expire while a task waits in the queue.
        Re-running the provider for the same post returns a fresh stream URL and
        the headers needed to fetch it.
        """
        provider_name = (media_item.provider or "").lower()
        if provider_name not in ("gallerydl", "ytdlp"):
            return None

        page_url = (
            media_item.post_url
            or media_item.original_url
            or media_item.source_url
        )
        # Recover direct per-item Facebook page URLs even for legacy DB items
        extractor_hint = (media_item.metadata_extra or {}).get("extractor")
        if (
            extractor_hint == "facebook"
            and media_item.provider_media_id
            and (
                not media_item.post_url
                or media_item.post_url == media_item.source_url
                or "/photos" in (media_item.post_url or "")
            )
        ):
            raw_id = str(media_item.provider_media_id).split(":", 1)[0]
            if raw_id.isdigit():
                page_url = (
                    f"https://www.facebook.com/reel/{raw_id}"
                    if media_item.media_type == MediaType.VIDEO
                    else f"https://www.facebook.com/photo/?fbid={raw_id}"
                )

        if not page_url.lower().startswith(("http://", "https://")):
            return None

        provider = None
        try:
            from ..providers.registry import resolve_provider

            resolved = resolve_provider(page_url)
            if (resolved.name or "").lower() == provider_name:
                provider = resolved
        except Exception:
            provider = None

        if provider is None:
            if provider_name == "gallerydl":
                from ..providers.gallerydl import GalleryDlProvider

                provider = GalleryDlProvider()
            elif provider_name == "ytdlp":
                from ..providers.ytdlp import YtDlpProvider

                provider = YtDlpProvider()
            else:
                return None

        try:
            posts = list(
                provider.iter_posts(
                    page_url,
                    ScanOptions(
                        include_images=True,
                        include_videos=True,
                        max_posts=100,
                    ),
                    threading.Event(),
                )
            )
        except Exception as exc:
            logger.warning(
                f"Could not refresh media URLs for {page_url}: {exc}"
            )
            return None

        candidates = [item for post in posts for item in post.media_items if item]
        if not candidates:
            return None

        if media_item.provider_media_id:
            for candidate in candidates:
                if candidate.provider_media_id == media_item.provider_media_id:
                    logger.info(
                        f"Refreshed media URL for {media_item.provider_media_id} "
                        f"via {provider_name}."
                    )
                    return candidate

        same_type = [
            candidate
            for candidate in candidates
            if candidate.media_type == media_item.media_type
        ]
        if len(same_type) == 1:
            return same_type[0]

        for candidate in same_type:
            if candidate.attachment_index == media_item.attachment_index:
                return candidate

        return None

    def _align_destination(
        self,
        task: DownloadTask,
        dest: Path,
        selected: MediaFormatInfo | None,
        container: str | None = None,
    ) -> Path:
        """Match the destination suffix to the selected container."""
        target = container or (selected.container if selected else None)
        if not target:
            return dest
        aligned = self._destination_for_container(dest, target)
        if aligned == dest:
            return dest
        logger.info(
            f"Task {task.id}: destination extension adjusted "
            f"{dest.name} -> {aligned.name}"
        )
        task.destination_path = aligned
        task.temp_path = aligned.with_suffix(aligned.suffix + ".part")
        self.repository.save_download_task(task)
        return aligned

    @staticmethod
    def _desired_video_container(media_item: MediaItem) -> str | None:
        """Return the configured output container, or None for "original"."""
        if media_item.media_type != MediaType.VIDEO:
            return None
        container = default_config.default_video_container
        value = getattr(container, "value", container)
        value = str(value).lower()
        if value in ("", "original"):
            return None
        return value

    @staticmethod
    def _convert_container(
        source: Path,
        target: Path,
        cancel_event: threading.Event,
    ) -> Path:
        """Remux ``source`` into the configured container.

        A conversion failure keeps the already-downloaded source file instead of
        failing the whole task; the log records why the preference was skipped.
        """
        from ..processor.ffmpeg import convert_container

        try:
            return convert_container(
                source,
                target,
                is_cancelled=cancel_event.is_set,
            )
        except Exception as exc:
            logger.warning(
                f"Could not convert {source.name} to {target.suffix}: {exc}. "
                "Keeping the original container."
            )
            return source

    @staticmethod
    def _apply_output_preferences(
        media_item: MediaItem,
        final_path: Path,
        cancel_event: threading.Event,
    ) -> Path:
        """Apply the configured image format to a finished download."""
        if media_item.media_type != MediaType.IMAGE:
            return final_path

        target_format = default_config.default_image_format
        value = str(getattr(target_format, "value", target_format)).lower()
        if value in ("", "original"):
            return final_path
        if cancel_event.is_set():
            return final_path

        from ..processor.images import ImageConversionError, convert_image_format

        try:
            return convert_image_format(final_path, value)
        except ImageConversionError as exc:
            logger.warning(f"Image format preference skipped: {exc}")
            return final_path

    def _ensure_watchdog_started(self) -> None:
        """Start the lightweight stall watchdog thread lazily when active transfers exist."""
        with self._lock:
            if self._shutting_down:
                return
            if self._watchdog_thread is not None and self._watchdog_thread.is_alive():
                return
            self._watchdog_stop.clear()
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop,
                name="xaku-stall-watchdog",
                daemon=True,
            )
            self._watchdog_thread.start()

    def _watchdog_loop(self) -> None:
        """Periodically flag truly stalled transfers without misclassifying slow active ones."""
        interval = min(1.0, max(0.1, self.stall_threshold_seconds / 2.0))
        while not self._watchdog_stop.wait(interval):
            now = time.monotonic()
            stalled_snapshots: list[tuple[DownloadTask, str]] = []
            with self._lock:
                if self._shutting_down or not self._active_tasks:
                    if not self._active_tasks:
                        return
                    continue
                for tid, task in self._active_tasks.items():
                    if task.status not in (
                        TaskStatus.CONNECTING,
                        TaskStatus.WAITING_FOR_RESPONSE,
                        TaskStatus.DOWNLOADING,
                    ):
                        continue
                    activity = self._active_transfer_mono.get(tid)
                    if activity is None:
                        continue
                    last_activity_mono, _ = activity
                    if (now - last_activity_mono) >= self.stall_threshold_seconds:
                        msg = (
                            "Waiting for server response..."
                            if task.status == TaskStatus.WAITING_FOR_RESPONSE
                            and task.bytes_downloaded == 0
                            else "Download stalled; checking connection."
                        )
                        if task.status != TaskStatus.STALLED:
                            task.status = TaskStatus.STALLED
                            task.state_entered_at = datetime.now(UTC)
                        task.current_operation = msg
                        stalled_snapshots.append((task, msg))

            for task, msg in stalled_snapshots:
                _broadcast(
                    "progress",
                    ProgressUpdate(
                        task_id=task.id,
                        status=task.status,
                        bytes_downloaded=task.bytes_downloaded,
                        total_bytes=task.total_bytes,
                        progress_percent=task.progress_percent,
                        speed_bytes_sec=0.0,
                        avg_speed_bytes_sec=task.avg_speed_bytes_sec,
                        retry_count=task.retry_count,
                        detail_message=msg,
                        current_operation=msg,
                        host=task.host,
                        last_byte_at=task.last_byte_at,
                        state_entered_at=task.state_entered_at,
                    ).model_dump(mode="json"),
                )

    def _run_task(
        self,
        task: DownloadTask,
        url: str,
        cancel_event: threading.Event,
        pause_event: threading.Event,
    ) -> None:
        """Worker thread executing the stream download and optional FFmpeg stream merge."""
        task.host = task.host or _host_of_url(url)
        task.status = TaskStatus.DOWNLOADING
        task.current_operation = f"Starting transfer ({task.host})..."
        task.state_entered_at = datetime.now(UTC)
        with self._lock:
            self._active_transfer_mono[task.id] = (time.monotonic(), task.bytes_downloaded)
        self._ensure_watchdog_started()
        self.repository.update_download_progress(task)

        # Broadcast download started
        _broadcast("started", {"task": task.model_dump(mode="json")})

        last_db_persist = time.monotonic()

        def progress_callback(update: ProgressUpdate) -> None:
            nonlocal last_db_persist
            now = time.monotonic()
            prev_bytes = task.bytes_downloaded
            task.bytes_downloaded = update.bytes_downloaded
            task.total_bytes = update.total_bytes
            task.progress_percent = update.progress_percent
            task.speed_bytes_sec = update.speed_bytes_sec
            if update.avg_speed_bytes_sec > 0:
                task.avg_speed_bytes_sec = update.avg_speed_bytes_sec
            if update.host:
                task.host = update.host
            if update.last_byte_at is not None:
                task.last_byte_at = update.last_byte_at
            if update.current_operation:
                task.current_operation = update.current_operation
            task.retry_count = max(task.retry_count, update.retry_count)

            # Defer COMPLETED until _run_task finishes output conversion & DB save
            effective_status = (
                TaskStatus.FINALIZING
                if update.status == TaskStatus.COMPLETED
                else update.status
            )
            if effective_status != task.status:
                task.status = effective_status
                task.state_entered_at = datetime.now(UTC)

            # Update stall tracker when bytes advance or explicit transfer transitions occur
            with self._lock:
                if (
                    update.bytes_downloaded > prev_bytes
                    or effective_status in (TaskStatus.CONNECTING, TaskStatus.DOWNLOADING)
                ):
                    self._active_transfer_mono[task.id] = (now, update.bytes_downloaded)

            payload_update = update.model_copy(
                update={
                    "status": effective_status,
                    "retry_count": task.retry_count,
                    "host": task.host,
                }
            )
            _broadcast("progress", payload_update.model_dump(mode="json"))

            if now - last_db_persist >= 1.0:
                self.repository.update_download_progress(task)
                last_db_persist = now

        # Pick a complete download plan: a muxed stream when possible, or a
        # video track plus the best audio track. Never fall through to a silent
        # video-only file.
        selected = task.selected_format
        media_item = task.media_item
        dest = task.destination_path
        audio_format: MediaFormatInfo | None = None
        video_part: Path | None = None
        audio_part: Path | None = None
        merged_temp: Path | None = None
        video_bytes = 0
        desired_container = self._desired_video_container(media_item)

        def cleanup_parts() -> None:
            """Drop partial merge inputs so a retry starts from clean bytes."""
            nonlocal video_part, audio_part, merged_temp
            for part in (video_part, audio_part, merged_temp):
                if part is not None:
                    try:
                        part.unlink(missing_ok=True)
                    except OSError:
                        pass
            video_part = None
            audio_part = None
            merged_temp = None

        try:
            if not dest:
                raise DownloadError(
                    "Download destination path is missing; the task cannot be started."
                )

            selected, audio_format, url = self._plan_streams(media_item, selected)
            task.selected_format = selected
            # Sync the file extension with the actual stream container. A muxed
            # fallback or caller-supplied path can otherwise yield WebM bytes in
            # a ``.mp4`` file, which players may refuse to open. An explicit
            # container preference wins and the bytes are remuxed to match.
            dest = self._align_destination(
                task, dest, selected, container=desired_container
            )
            source_container = (selected.container if selected else "") or ""
            source_container = source_container.lower().lstrip(".")

            def run_plan() -> Path:
                """Execute the current stream plan once."""
                nonlocal selected, audio_format, url, media_item, dest
                nonlocal video_part, audio_part, merged_temp, video_bytes

                if audio_format and audio_format.url:
                    v_fmt_id = selected.format_id if selected else "unknown"
                    a_fmt_id = audio_format.format_id
                    logger.info(
                        f"Task {task.id} requires FFmpeg merge "
                        f"(video: {v_fmt_id}, audio: {a_fmt_id})"
                    )
                    video_part = dest.with_name(f"{dest.name}.video")
                    audio_part = dest.with_name(f"{dest.name}.audio")
                    merged_temp = dest.with_name(f"{dest.stem}.merged{dest.suffix}")
                    try:
                        merged_temp.unlink(missing_ok=True)
                    except OSError:
                        pass

                    video_bytes = 0
                    pair_lock = threading.Lock()
                    sibling_abort = threading.Event()
                    pair_state: dict[str, Any] = {
                        "v_bytes": 0,
                        "v_total": None,
                        "v_pct": 0.0,
                        "v_speed": 0.0,
                        "a_bytes": 0,
                        "a_total": None,
                        "a_pct": 0.0,
                        "a_speed": 0.0,
                    }
                    shared_client = (
                        None
                        if (
                            self._rust_client is not None
                            and self._rust_client.is_available()
                            and download_stream is _PYTHON_DOWNLOAD_STREAM
                        )
                        else self._stream_client()
                    )

                    class _PairCancelView:
                        def is_set(self) -> bool:
                            return cancel_event.is_set() or sibling_abort.is_set()

                        def wait(self, timeout: float | None = None) -> bool:
                            if self.is_set():
                                return True
                            return cancel_event.wait(timeout)

                    pair_cancel = _PairCancelView()

                    def _emit_pair_progress() -> None:
                        with pair_lock:
                            vb = pair_state["v_bytes"]
                            ab = pair_state["a_bytes"]
                            vt = pair_state["v_total"]
                            at = pair_state["a_total"]
                            vp = pair_state["v_pct"]
                            ap = pair_state["a_pct"]
                            speed = pair_state["v_speed"] + pair_state["a_speed"]
                        combined_bytes = vb + ab
                        combined_total = (vt + at) if (vt and at) else None
                        if combined_total and combined_total > 0:
                            pct = min(97.0, round((combined_bytes / combined_total) * 97.0, 1))
                        else:
                            pct = min(97.0, round((vp * 0.85) + (ap * 0.12), 1))
                        progress_callback(
                            ProgressUpdate(
                                task_id=task.id,
                                status=TaskStatus.DOWNLOADING,
                                bytes_downloaded=combined_bytes,
                                total_bytes=combined_total,
                                progress_percent=pct,
                                speed_bytes_sec=speed,
                                detail_message="Downloading video & audio tracks...",
                            )
                        )

                    def video_progress(up: ProgressUpdate) -> None:
                        with pair_lock:
                            pair_state["v_bytes"] = up.bytes_downloaded
                            pair_state["v_total"] = up.total_bytes
                            pair_state["v_pct"] = up.progress_percent
                            pair_state["v_speed"] = up.speed_bytes_sec
                        _emit_pair_progress()

                    def audio_progress(up: ProgressUpdate) -> None:
                        with pair_lock:
                            pair_state["a_bytes"] = up.bytes_downloaded
                            pair_state["a_total"] = up.total_bytes
                            pair_state["a_pct"] = up.progress_percent
                            pair_state["a_speed"] = up.speed_bytes_sec
                        _emit_pair_progress()

                    def _dl_video() -> Path:
                        return self._transfer_stream(
                            url=url,
                            destination_path=video_part,
                            task_id=f"{task.id}:v",
                            progress_callback=video_progress,
                            cancel_event=pair_cancel,
                            pause_event=pause_event,
                            headers=selected.http_headers if selected else None,
                            throttler=self.throttler,
                            client=shared_client,
                            dns_cache=self._dns_cache,
                            preserve_partial_on_error=True,
                        )

                    def _dl_audio() -> Path:
                        return self._transfer_stream(
                            url=audio_format.url,
                            destination_path=audio_part,
                            task_id=f"{task.id}:a",
                            progress_callback=audio_progress,
                            cancel_event=pair_cancel,
                            pause_event=pause_event,
                            headers=audio_format.http_headers or None,
                            throttler=self.throttler,
                            client=shared_client,
                            dns_cache=self._dns_cache,
                            preserve_partial_on_error=True,
                        )

                    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="xaku-av") as av_pool:
                        v_future = av_pool.submit(_dl_video)
                        a_future = av_pool.submit(_dl_audio)
                        first_err: BaseException | None = None
                        for fut in (v_future, a_future):
                            try:
                                fut.result()
                            except BaseException as exc:
                                if first_err is None:
                                    first_err = exc
                                    sibling_abort.set()
                        if first_err is not None:
                            if cancel_event.is_set() and not isinstance(
                                first_err, DownloadCancelledError
                            ):
                                raise DownloadCancelledError("Download cancelled by user")
                            raise first_err

                    try:
                        video_bytes = video_part.stat().st_size
                    except OSError:
                        pass

                    # 3. Transition to MERGING state
                    task.status = TaskStatus.MERGING
                    task.progress_percent = 97.0
                    self.repository.update_download_progress(task)
                    _broadcast(
                        "progress",
                        ProgressUpdate(
                            task_id=task.id,
                            status=TaskStatus.MERGING,
                            bytes_downloaded=task.bytes_downloaded,
                            total_bytes=task.total_bytes,
                            progress_percent=97.0,
                            detail_message="Merging audio and video tracks with FFmpeg...",
                        ).model_dump(mode="json"),
                    )

                    # 4. Perform FFmpeg multiplexing into a correctly suffixed temp file
                    from ..processor.ffmpeg import merge_video_audio

                    container = (
                        desired_container
                        or (
                            selected.container
                            if selected and selected.container
                            else dest.suffix.lstrip(".")
                        )
                    )
                    merge_video_audio(
                        video_path=video_part,
                        audio_path=audio_part,
                        output_path=merged_temp,
                        output_container=container,
                        is_cancelled=cancel_event.is_set,
                    )

                    # 5. Clean up temporary parts and atomically finalize
                    video_part.unlink(missing_ok=True)
                    audio_part.unlink(missing_ok=True)
                    video_part = None
                    audio_part = None

                    import os

                    os.replace(str(merged_temp), str(dest))
                    merged_temp = None
                    return dest

                # Direct single-stream download. When the configured container
                # differs from the source stream, fetch the source first and
                # remux afterwards so the extension always matches the bytes.
                download_target = dest
                if (
                    desired_container
                    and source_container
                    and source_container != desired_container
                ):
                    download_target = dest.with_suffix(f".{source_container}")

                final = self._transfer_stream(
                    url=url,
                    destination_path=download_target,
                    task_id=task.id,
                    progress_callback=progress_callback,
                    cancel_event=cancel_event,
                    pause_event=pause_event,
                    headers=selected.http_headers if selected else None,
                    throttler=self.throttler,
                    client=self._stream_client(),
                    dns_cache=self._dns_cache,
                    preserve_partial_on_error=True,
                )

                if download_target != dest:
                    return self._convert_container(download_target, dest, cancel_event)
                return final

            attempts = max(1, int(default_config.max_retries) + 1)
            final_path: Path | None = None
            for attempt in range(1, attempts + 1):
                try:
                    final_path = run_plan()
                    break
                except (DownloadCancelledError, DownloadPausedError):
                    raise
                except (
                    DownloadError,
                    PrivateMediaError,
                    MediaUnavailableError,
                    NetworkTimeoutError,
                    RateLimitError,
                    httpx.TransportError,
                ) as exc:
                    if attempt >= attempts:
                        raise

                    details = getattr(exc, "details", {}) or {}
                    status_code = details.get("status_code")
                    retry_after = getattr(exc, "retry_after_seconds", None)
                    if retry_after is None:
                        retry_after = details.get("retry_after_seconds")

                    is_rate_limit = isinstance(exc, RateLimitError) or status_code == 429
                    is_transient_http = isinstance(status_code, int) and 500 <= status_code < 600
                    is_transient_net = isinstance(
                        exc, (NetworkTimeoutError, httpx.TransportError)
                    ) or bool(details.get("transient"))

                    base_delay = min(30.0, 0.5 * (2 ** (attempt - 1)))
                    jittered_delay = base_delay * random.uniform(0.75, 1.25)
                    if retry_after is not None:
                        delay = max(0.05, min(60.0, float(retry_after)))
                    else:
                        delay = jittered_delay

                    task.retry_count = attempt
                    task.status = TaskStatus.RETRY_SCHEDULED
                    task.last_error = str(exc)
                    task.state_entered_at = datetime.now(UTC)

                    if is_rate_limit:
                        retry_msg = (
                            f"Rate limited; retrying in {max(1, int(round(delay)))} seconds."
                        )
                    elif is_transient_http:
                        retry_msg = (
                            f"Server temporarily unavailable; retrying in {delay:.1f}s."
                        )
                    elif is_transient_net:
                        retry_msg = (
                            f"Connection interrupted; attempting to resume "
                            f"(retry {attempt}/{attempts - 1})."
                        )
                    else:
                        retry_msg = f"Retrying download (attempt {attempt}/{attempts - 1})..."

                    task.current_operation = retry_msg
                    logger.warning(
                        f"Task {task.id}: attempt {attempt}/{attempts} failed "
                        f"({exc}); {retry_msg}"
                    )

                    # Refresh URLs on auth/expired-link errors, not 429/5xx/TCP drops
                    should_refresh_urls = (
                        isinstance(exc, (PrivateMediaError, MediaUnavailableError))
                        or status_code in (400, 401, 403, 404, 410)
                        or (
                            isinstance(exc, DownloadError)
                            and not is_rate_limit
                            and not is_transient_http
                            and not is_transient_net
                        )
                    )
                    preserve_single_part = (
                        audio_format is None
                        and not should_refresh_urls
                        and (is_transient_net or is_rate_limit or is_transient_http)
                    )

                    if not preserve_single_part:
                        cleanup_parts()
                        if dest and not isinstance(exc, NetworkTimeoutError):
                            try:
                                dest.with_suffix(dest.suffix + ".part").unlink(missing_ok=True)
                            except OSError:
                                pass

                    if should_refresh_urls:
                        refreshed_item = self._refresh_media_item(media_item)
                        if refreshed_item is not None:
                            fresh_selected = self._match_format(refreshed_item, selected)
                            fresh_audio = (
                                self._match_format(refreshed_item, audio_format)
                                if audio_format
                                else None
                            )
                            media_item = refreshed_item
                            task.media_item = media_item
                            selected = fresh_selected
                            audio_format = fresh_audio
                            selected, audio_format, url = self._plan_streams(
                                media_item, selected
                            )
                            task.selected_format = selected
                            dest = self._align_destination(
                                task, dest, selected, container=desired_container
                            )
                            source_container = (
                                (selected.container if selected else "") or ""
                            ).lower().lstrip(".")

                    self.repository.update_download_progress(task)
                    _broadcast(
                        "progress",
                        ProgressUpdate(
                            task_id=task.id,
                            status=TaskStatus.RETRY_SCHEDULED,
                            bytes_downloaded=task.bytes_downloaded,
                            total_bytes=task.total_bytes,
                            progress_percent=task.progress_percent,
                            speed_bytes_sec=0.0,
                            avg_speed_bytes_sec=task.avg_speed_bytes_sec,
                            retry_count=task.retry_count,
                            detail_message=retry_msg,
                            current_operation=retry_msg,
                            last_error=task.last_error,
                            host=task.host,
                            last_byte_at=task.last_byte_at,
                            state_entered_at=task.state_entered_at,
                        ).model_dump(mode="json"),
                    )

                    # Interruptible backoff sleep so cancel/pause respond immediately
                    deadline = time.monotonic() + delay
                    while True:
                        if cancel_event.is_set():
                            raise DownloadCancelledError("Download cancelled by user")
                        if pause_event.is_set():
                            raise DownloadPausedError("Download paused by user")
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        cancel_event.wait(min(0.2, remaining))

            if final_path is None:
                raise DownloadError(
                    "The download did not complete after the configured retries."
                )

            final_path = self._apply_output_preferences(
                media_item, final_path, cancel_event
            )

            task.mark_completed(final_path)
            self.repository.save_download_task(task)
            if record_download is not _ORIGINAL_RECORD_DOWNLOAD:
                record_download(media_item, final_path)
            else:
                enqueue_record_download(media_item, final_path)
                with self._lock:
                    should_flush = not self._pending_queue and len(self._active_tasks) <= 1
                if should_flush:
                    flush_manifest_writes()

            if default_config.chronological_date_naming:
                mapping = self._prepare_sequence_folder(
                    final_path.parent,
                    user_folder(media_item),
                    media_item.media_type,
                    exclude_task_id=task.id,
                )
                remapped = mapping.get(str(final_path))
                if remapped:
                    final_path = Path(remapped)
                    task.mark_completed(final_path)
                    self.repository.save_download_task(task)
            logger.info(f"Task {task.id} completed successfully: {final_path}")
            _broadcast("completed", {"task": task.model_dump(mode="json")})

        except DownloadPausedError:
            task.status = TaskStatus.PAUSED
            self.repository.save_download_task(task)
            logger.info(f"Task {task.id} paused by user.")
            _broadcast(
                "paused",
                {"task_id": task.id, "task": task.model_dump(mode="json")},
            )

        except Exception as exc:
            if video_part and video_part.exists():
                video_part.unlink(missing_ok=True)
            if audio_part and audio_part.exists():
                audio_part.unlink(missing_ok=True)
            if merged_temp and merged_temp.exists():
                merged_temp.unlink(missing_ok=True)

            if cancel_event.is_set():
                task.status = TaskStatus.CANCELLED
                logger.info(f"Task {task.id} cancelled.")
                _broadcast("cancelled", {"task_id": task.id})
            else:
                task.mark_failed(str(exc))
                logger.error(f"Task {task.id} failed: {exc}")
                _broadcast("failed", {"task_id": task.id, "error": str(exc)})
            self.repository.save_download_task(task)
        finally:
            with self._lock:
                self._cancel_events.pop(task.id, None)
                self._pause_events.pop(task.id, None)
                self._active_tasks.pop(task.id, None)
                self._active_transfer_mono.pop(task.id, None)
                host = self._task_hosts.pop(task.id, None)
                if host:
                    remaining = self._active_by_host.get(host, 0) - 1
                    if remaining <= 0:
                        self._active_by_host.pop(host, None)
                    else:
                        self._active_by_host[host] = remaining
                drained_idle = not self._active_tasks and not self._pending_queue
            if drained_idle:
                flush_manifest_writes()
            self._schedule_next()


# Default singleton instance
default_download_manager = DownloadManager()
