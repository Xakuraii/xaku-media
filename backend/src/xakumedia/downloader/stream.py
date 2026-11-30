"""Chunked streaming download engine with .part file staging and progress telemetry."""

import errno
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

import httpx

from ..auth.headers import alternate_user_agent
from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import (
    DiskSpaceError,
    DownloadCancelledError,
    DownloadError,
    DownloadPausedError,
    MediaUnavailableError,
    NetworkTimeoutError,
    PrivateMediaError,
    RateLimitError,
)
from ..models.queue import ProgressUpdate, TaskStatus
from ..utils.paths import validate_destination_path
from ..utils.security import DnsCache, validate_url_security
from .throttler import BandwidthThrottler

logger = get_logger("downloader.stream")


@contextmanager
def _open_media_stream(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    cookies: dict[str, str] | None = None,
    timeout: httpx.Timeout | float | None = None,
) -> Iterator[httpx.Response]:
    """Open a GET stream, retrying once with an alternate UA when blocked (403).

    A number of hosts (e.g. Wikimedia's upload CDN) deny browser-spoofing UAs
    while accepting a descriptive one, so keep the request headers intact and
    only swap the User-Agent.

    Request options are passed per request rather than on the client so one
    pooled client can serve unrelated downloads without leaking headers or
    cookies across hosts.
    """
    with client.stream(
        "GET", url, headers=headers, cookies=cookies, timeout=timeout
    ) as response:
        alternate = alternate_user_agent(headers.get("User-Agent"))
        if response.status_code != 403 or alternate is None:
            yield response
            return

        logger.info(
            f"HTTP 403 with default user agent, retrying with alternate UA: {url}"
        )
        response.read()
        retry_headers = {**headers, "User-Agent": alternate}
        with client.stream(
            "GET", url, headers=retry_headers, cookies=cookies, timeout=timeout
        ) as retry:
            yield retry

CHUNK_SIZE = 512 * 1024  # 512 KB streaming buffer (tuned across 256 KB-1 MB sweeps)
PROGRESS_EMIT_INTERVAL = 0.25  # Emit progress update every 250ms to reduce overhead


def _atomic_replace(src: Path, dst: Path) -> None:
    """Atomically move ``src`` to ``dst``, falling back across filesystems on EXDEV."""
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            shutil.move(str(src), str(dst))
        else:
            raise


def download_stream(
    url: str,
    destination_path: Path,
    task_id: str,
    progress_callback: Callable[[ProgressUpdate], None] | None = None,
    cancel_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    timeout_seconds: float | None = None,
    allowed_root: Path | None = None,
    throttler: BandwidthThrottler | None = None,
    client: httpx.Client | None = None,
    domain_headers: dict[str, dict[str, str]] | None = None,
    dns_cache: DnsCache | None = None,
    chunk_size: int = CHUNK_SIZE,
) -> Path:
    """Download a remote media stream to disk with .part staging, atomic rename, and telemetry.

    Supports chunked HTTP range resumption if an existing .part file is present.
    Pass ``client`` to share one connection pool across files; headers, cookies,
    and the timeout still come from this download and are sent per request.
    """
    # 1. Security validations
    if dns_cache is not None:
        validate_url_security(url, dns_cache=dns_cache)
    else:
        validate_url_security(url)
    validate_destination_path(destination_path, allowed_root or default_config.download_dir)

    # 2. Check if destination already exists and is non-empty
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists() and destination_path.stat().st_size > 0:
        file_size = destination_path.stat().st_size
        logger.info(
            f"Destination file already exists ({file_size} bytes): "
            f"{destination_path.name}"
        )
        if progress_callback:
            progress_callback(
                ProgressUpdate(
                    task_id=task_id,
                    status=TaskStatus.DOWNLOADING,
                    bytes_downloaded=file_size,
                    total_bytes=file_size,
                    progress_percent=100.0,
                    speed_bytes_sec=0.0,
                    detail_message="Using existing completed file",
                )
            )
        return destination_path

    # 3. Prepare staging file
    temp_path = destination_path.with_suffix(destination_path.suffix + ".part")

    existing_bytes = 0
    if temp_path.exists():
        try:
            existing_bytes = temp_path.stat().st_size
        except OSError:
            existing_bytes = 0

    from ..auth.cookies import get_cookies_dict_from_file
    from ..auth.headers import build_request_headers_for_url
    from ..db import default_repository

    # Resolve domain-specific headers and merge
    resolved_domain_headers = (
        domain_headers
        if domain_headers is not None
        else default_repository.list_all_domain_headers()
    )
    req_headers = build_request_headers_for_url(
        url,
        headers_map=resolved_domain_headers,
        extra_headers=headers,
    )

    # Resolve domain-specific cookies and merge
    req_cookies: dict[str, str] = {}
    try:
        cookie_profile = default_repository.get_cookie_profile_for_domain(url)
        if cookie_profile and cookie_profile.cookie_file_path:
            req_cookies.update(get_cookies_dict_from_file(cookie_profile.cookie_file_path))
    except Exception as c_err:
        logger.debug(f"Could not load domain cookies for {url}: {c_err}")

    if cookies:
        req_cookies.update(cookies)

    if existing_bytes > 0:
        req_headers["Range"] = f"bytes={existing_bytes}-"

    base_timeout = float(timeout_seconds or default_config.request_timeout_seconds)
    timeout = httpx.Timeout(
        connect=min(10.0, base_timeout),
        read=base_timeout,
        write=base_timeout,
        pool=10.0,
    )

    try:
        client_context = (
            nullcontext(client)
            if client is not None
            else httpx.Client(timeout=timeout, follow_redirects=True)
        )
        with client_context as http_client:
            with _open_media_stream(
                http_client, url, req_headers, req_cookies, timeout
            ) as response:
                if response.status_code in (401, 403):
                    raise PrivateMediaError(
                        f"Access denied ({response.status_code}): {response.reason_phrase}"
                    )
                if response.status_code in (404, 410):
                    raise MediaUnavailableError(
                        f"Media not found ({response.status_code}): {response.reason_phrase}"
                    )
                if response.status_code == 429:
                    raise RateLimitError(
                        f"Rate limited by server ({response.status_code}): {response.reason_phrase}"
                    )
                if response.status_code == 416:
                    # Range not satisfiable (file might already be complete)
                    if existing_bytes > 0:
                        _atomic_replace(temp_path, destination_path)
                        return destination_path
                    raise DownloadError(f"HTTP error 416: {response.reason_phrase}")
                if response.is_error:
                    raise DownloadError(
                        f"HTTP error {response.status_code}: {response.reason_phrase}"
                    )

                is_resuming = response.status_code == 206
                write_mode = "ab" if is_resuming else "wb"
                bytes_downloaded = existing_bytes if is_resuming else 0

                content_length = response.headers.get("content-length")
                content_range = response.headers.get("content-range")
                total_bytes = None
                if content_range and "/" in content_range:
                    range_total = content_range.split("/")[-1]
                    if range_total.isdigit():
                        total_bytes = int(range_total)
                elif content_length and content_length.isdigit():
                    total_bytes = bytes_downloaded + int(content_length)

                if total_bytes is not None and total_bytes > bytes_downloaded:
                    remaining_needed = total_bytes - bytes_downloaded
                    try:
                        free_bytes = shutil.disk_usage(destination_path.parent).free
                    except OSError:
                        free_bytes = None
                    if free_bytes is not None and free_bytes < remaining_needed:
                        raise DiskSpaceError(
                            f"Insufficient disk space: need {remaining_needed} bytes, "
                            f"only {free_bytes} bytes free."
                        )

                start_time = time.monotonic()
                last_emit_time = start_time
                last_emit_bytes = bytes_downloaded
                effective_chunk_size = max(1, int(chunk_size))

                with open(temp_path, write_mode) as f:
                    for chunk in response.iter_bytes(chunk_size=effective_chunk_size):
                        if cancel_event and cancel_event.is_set():
                            raise DownloadCancelledError("Download cancelled by user")
                        if pause_event and pause_event.is_set():
                            raise DownloadPausedError("Download paused by user")

                        if not chunk:
                            continue

                        if throttler:
                            throttler.consume(
                                len(chunk),
                                cancel_event=cancel_event,
                                pause_event=pause_event,
                            )
                            if cancel_event and cancel_event.is_set():
                                raise DownloadCancelledError("Download cancelled by user")
                            if pause_event and pause_event.is_set():
                                raise DownloadPausedError("Download paused by user")

                        f.write(chunk)
                        bytes_downloaded += len(chunk)

                        now = time.monotonic()
                        if progress_callback and (now - last_emit_time >= PROGRESS_EMIT_INTERVAL):
                            elapsed_since_last = now - last_emit_time
                            bytes_since_last = bytes_downloaded - last_emit_bytes
                            speed = (
                                bytes_since_last / elapsed_since_last
                                if elapsed_since_last > 0
                                else 0.0
                            )

                            percent = (
                                round((bytes_downloaded / total_bytes) * 100.0, 1)
                                if total_bytes and total_bytes > 0
                                else 0.0
                            )
                            eta = (
                                round((total_bytes - bytes_downloaded) / speed, 1)
                                if total_bytes and speed > 0 and bytes_downloaded < total_bytes
                                else None
                            )

                            progress_callback(
                                ProgressUpdate(
                                    task_id=task_id,
                                    status=TaskStatus.DOWNLOADING,
                                    bytes_downloaded=bytes_downloaded,
                                    total_bytes=total_bytes,
                                    progress_percent=percent,
                                    speed_bytes_sec=round(speed, 1),
                                    eta_seconds=eta,
                                )
                            )
                            last_emit_time = now
                            last_emit_bytes = bytes_downloaded

                    # Flush Python userspace buffers before closing and atomically replacing
                    f.flush()

        # Atomic replace to final target destination
        _atomic_replace(temp_path, destination_path)
        logger.info(
            f"Successfully downloaded stream to {destination_path} ({bytes_downloaded} bytes)"
        )

        if progress_callback:
            progress_callback(
                ProgressUpdate(
                    task_id=task_id,
                    status=TaskStatus.COMPLETED,
                    bytes_downloaded=bytes_downloaded,
                    total_bytes=total_bytes or bytes_downloaded,
                    progress_percent=100.0,
                    speed_bytes_sec=0.0,
                    eta_seconds=0.0,
                )
            )

        return destination_path

    except DownloadPausedError:
        # Preserve temporary .part file on disk so download can be resumed seamlessly
        logger.info(f"Stream download paused for task {task_id}; preserved partial file.")
        raise
    except httpx.TimeoutException as exc:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise NetworkTimeoutError(f"Connection timed out: {exc}") from exc
    except OSError as exc:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise DiskSpaceError(f"Filesystem write failed: {exc}") from exc
    except Exception:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise
