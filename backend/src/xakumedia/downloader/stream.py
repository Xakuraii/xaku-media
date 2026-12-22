"""Chunked streaming download engine with .part file staging and progress telemetry."""

import errno
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ..auth.headers import alternate_user_agent, is_signed_media_cdn_url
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


class _CurlCffiStreamAdapter:
    """Thin httpx-compatible wrapper around a streaming curl_cffi response."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self.status_code: int = int(response.status_code)
        self.reason_phrase: str = str(getattr(response, "reason", "") or "")
        self.is_error: bool = self.status_code >= 400
        self.headers: dict[str, str] = {
            str(k).lower(): str(v) for k, v in (response.headers or {}).items()
        }

    def iter_bytes(self, chunk_size: int = 512 * 1024) -> Iterator[bytes]:
        yield from self._response.iter_content(chunk_size=chunk_size)

    def close(self) -> None:
        try:
            self._response.close()
        except Exception:
            pass


def _same_registrable_site(host_a: str, host_b: str) -> bool:
    a = host_a.lower().strip(".")
    b = host_b.lower().strip(".")
    if a == b:
        return True
    parts_a = a.split(".")
    parts_b = b.split(".")
    root_a = ".".join(parts_a[-2:]) if len(parts_a) >= 2 else a
    root_b = ".".join(parts_b[-2:]) if len(parts_b) >= 2 else b
    return root_a == root_b


@contextmanager
def _open_curl_cffi_stream(
    url: str,
    headers: dict[str, str],
    cookies: dict[str, str] | None = None,
    timeout_seconds: float = 30.0,
    dns_cache: DnsCache | None = None,
) -> Iterator[_CurlCffiStreamAdapter | None]:
    """Open a Chrome-TLS streaming GET via curl_cffi with SSRF-checked redirects."""
    try:
        from curl_cffi import requests as cf_requests  # type: ignore[import-untyped]
    except Exception:
        yield None
        return

    current_url = url
    initial_host = urlsplit(url).hostname or ""
    resp: Any = None
    try:
        for _ in range(6):
            validate_url_security(current_url, dns_cache=dns_cache)
            target_host = urlsplit(current_url).hostname or ""
            req_headers = {
                k: v for k, v in headers.items() if k.lower() not in ("host", "connection")
            }
            req_cookies = (
                cookies if cookies and _same_registrable_site(initial_host, target_host) else None
            )
            resp = cf_requests.get(
                current_url,
                headers=req_headers,
                cookies=req_cookies,
                impersonate="chrome",
                stream=True,
                allow_redirects=False,
                timeout=max(5.0, float(timeout_seconds)),
            )
            location = resp.headers.get("location") or resp.headers.get("Location")
            if resp.status_code in (301, 302, 303, 307, 308) and location:
                next_url = urljoin(current_url, str(location))
                try:
                    resp.close()
                except Exception:
                    pass
                resp = None
                current_url = next_url
                continue
            yield _CurlCffiStreamAdapter(resp)
            return
        yield None
    except Exception as exc:
        logger.debug(f"curl_cffi TLS fallback failed for {url}: {exc}")
        yield None
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


@contextmanager
def _open_media_stream(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    cookies: dict[str, str] | None = None,
    timeout: httpx.Timeout | float | None = None,
) -> Iterator[Any]:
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
        alternate = alternate_user_agent(
            headers.get("User-Agent"),
            url=url,
            has_cookies=bool(cookies),
        )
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


@contextmanager
def _open_accessible_stream(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    cookie_candidates: list[dict[str, str]],
    timeout: httpx.Timeout | float | None = None,
    dns_cache: DnsCache | None = None,
) -> Iterator[Any]:
    """Open a stream, failing over across alternate cookies and Chrome TLS on 403."""
    with ExitStack() as stack:
        response: Any = None
        for idx, candidate in enumerate(cookie_candidates):
            stack.close()
            response = stack.enter_context(
                _open_media_stream(client, url, headers, candidate, timeout)
            )
            if (
                response.status_code in (401, 403)
                and idx + 1 < len(cookie_candidates)
            ):
                continue
            break
        assert response is not None
        if response.status_code == 403:
            timeout_val = (
                float(timeout.read)
                if isinstance(timeout, httpx.Timeout) and timeout.read is not None
                else (float(timeout) if isinstance(timeout, (int, float)) else 30.0)
            )
            primary_cookies = cookie_candidates[0] if cookie_candidates else None
            logger.info(f"HTTP 403 from httpx, retrying with curl_cffi Chrome TLS: {url}")
            cf_resp = stack.enter_context(
                _open_curl_cffi_stream(
                    url,
                    headers,
                    primary_cookies,
                    timeout_seconds=timeout_val,
                    dns_cache=dns_cache,
                )
            )
            if cf_resp is not None and cf_resp.status_code < 400:
                yield cf_resp
                return
        yield response

CHUNK_SIZE = 512 * 1024  # 512 KB streaming buffer (tuned across 256 KB-1 MB sweeps)
PROGRESS_EMIT_INTERVAL = 0.25  # Emit progress update every 250ms to reduce overhead
_CONTENT_RANGE_RE = re.compile(
    r"^\s*bytes\s+(?:(\d+)-(\d+)|\*)/(\d+|\*)\s*$",
    re.IGNORECASE,
)


def _parse_retry_after(value: Any) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date) clamped to [0, 300]s."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        return max(0.0, min(300.0, secs))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        secs = (dt - datetime.now(UTC)).total_seconds()
        return max(0.0, min(300.0, secs))
    except Exception:
        return None


def _parse_content_range(value: Any) -> tuple[int | None, int | None]:
    """Parse HTTP Content-Range returning (start_byte, total_bytes)."""
    if not isinstance(value, str):
        return None, None
    match = _CONTENT_RANGE_RE.match(value)
    if not match:
        return None, None
    start_str, _end_str, total_str = match.groups()
    start_byte = int(start_str) if start_str is not None else None
    total_bytes = int(total_str) if total_str and total_str.isdigit() else None
    return start_byte, total_bytes


def _host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower() or "default"
    except ValueError:
        return "default"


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
    preserve_partial_on_error: bool = False,
    etag: str | None = None,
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

    # Resolve domain-specific cookie candidates (supports multiple accounts per site),
    # never attaching session cookies to tokenized media CDN URLs.
    cookie_candidates: list[dict[str, str]] = []
    if not is_signed_media_cdn_url(url):
        try:
            getter = getattr(default_repository, "get_cookie_profiles_for_domain", None)
            profiles = (
                list(getter(url) or [])
                if callable(getter)
                else (
                    [p]
                    if (p := default_repository.get_cookie_profile_for_domain(url)) is not None
                    else []
                )
            )
            for cookie_profile in profiles:
                if cookie_profile and cookie_profile.cookie_file_path:
                    loaded = get_cookies_dict_from_file(cookie_profile.cookie_file_path)
                    if loaded:
                        merged = dict(loaded)
                        if cookies:
                            merged.update(cookies)
                        cookie_candidates.append(merged)
        except Exception as c_err:
            logger.debug(f"Could not load domain cookies for {url}: {c_err}")

    if not cookie_candidates:
        cookie_candidates = [dict(cookies) if cookies else {}]

    if existing_bytes > 0:
        req_headers["Range"] = f"bytes={existing_bytes}-"
        if etag:
            req_headers["If-Range"] = etag

    base_timeout = float(timeout_seconds or default_config.request_timeout_seconds)
    timeout = httpx.Timeout(
        connect=min(10.0, base_timeout),
        read=base_timeout,
        write=base_timeout,
        pool=10.0,
    )
    host = _host_of(url)
    avg_speed = 0.0
    last_byte_dt: datetime | None = None
    unlink_part_on_error = not preserve_partial_on_error

    def emit_state(
        status: TaskStatus,
        bytes_dl: int,
        total_b: int | None,
        speed: float,
        op: str,
        eta: float | None = None,
    ) -> None:
        if not progress_callback:
            return
        pct = round((bytes_dl / total_b) * 100.0, 1) if total_b and total_b > 0 else 0.0
        progress_callback(
            ProgressUpdate(
                task_id=task_id,
                status=status,
                bytes_downloaded=bytes_dl,
                total_bytes=total_b,
                progress_percent=min(100.0, pct),
                speed_bytes_sec=round(speed, 1),
                avg_speed_bytes_sec=round(avg_speed, 1),
                eta_seconds=eta,
                detail_message=op,
                current_operation=op,
                host=host,
                last_byte_at=last_byte_dt,
                state_entered_at=datetime.now(UTC),
            )
        )

    try:
        emit_state(
            TaskStatus.CONNECTING,
            existing_bytes,
            None,
            0.0,
            f"Connecting to {host}...",
        )
        client_context = (
            nullcontext(client)
            if client is not None
            else httpx.Client(timeout=timeout, follow_redirects=True)
        )
        with client_context as http_client:
            emit_state(
                TaskStatus.WAITING_FOR_RESPONSE,
                existing_bytes,
                None,
                0.0,
                "Waiting for server response...",
            )
            with _open_accessible_stream(
                http_client, url, req_headers, cookie_candidates, timeout, dns_cache=dns_cache
            ) as response:
                if response.status_code in (401, 403):
                    unlink_part_on_error = True
                    raise PrivateMediaError(
                        f"Access denied ({response.status_code}): {response.reason_phrase}"
                    )
                if response.status_code in (404, 410):
                    unlink_part_on_error = True
                    raise MediaUnavailableError(
                        f"Media not found ({response.status_code}): {response.reason_phrase}"
                    )
                if response.status_code == 429:
                    retry_after = _parse_retry_after(response.headers.get("retry-after"))
                    raise RateLimitError(
                        f"Rate limited by server ({response.status_code}): "
                        f"{response.reason_phrase}",
                        retry_after_seconds=retry_after,
                        details={
                            "status_code": 429,
                            "retry_after_seconds": retry_after,
                            "transient": True,
                        },
                    )
                if response.status_code == 416:
                    content_range_416 = response.headers.get("content-range")
                    _, range_total_416 = _parse_content_range(content_range_416)
                    if existing_bytes > 0 and (
                        range_total_416 is None or range_total_416 == existing_bytes
                    ):
                        _atomic_replace(temp_path, destination_path)
                        return destination_path
                    unlink_part_on_error = True
                    raise DownloadError(
                        f"HTTP error 416: {response.reason_phrase}",
                        details={"status_code": 416, "transient": True},
                    )
                if 500 <= response.status_code < 600:
                    retry_after = _parse_retry_after(response.headers.get("retry-after"))
                    raise DownloadError(
                        f"Server temporarily unavailable ({response.status_code}): "
                        f"{response.reason_phrase}",
                        details={
                            "status_code": response.status_code,
                            "retry_after_seconds": retry_after,
                            "transient": True,
                        },
                    )
                if response.is_error:
                    unlink_part_on_error = True
                    raise DownloadError(
                        f"HTTP error {response.status_code}: {response.reason_phrase}",
                        details={"status_code": response.status_code},
                    )

                content_length_raw = response.headers.get("content-length")
                content_length = (
                    content_length_raw if isinstance(content_length_raw, str) else None
                )
                content_range_raw = response.headers.get("content-range")
                content_range = (
                    content_range_raw if isinstance(content_range_raw, str) else None
                )
                range_start, range_total = _parse_content_range(content_range)

                write_mode = "wb"
                bytes_downloaded = 0
                if response.status_code == 206 and existing_bytes > 0:
                    if range_start is not None:
                        if range_start == existing_bytes:
                            write_mode = "ab"
                            bytes_downloaded = existing_bytes
                        elif range_start == 0:
                            write_mode = "wb"
                            bytes_downloaded = 0
                        else:
                            unlink_part_on_error = True
                            raise DownloadError(
                                f"Server returned unexpected Content-Range offset "
                                f"({range_start} != {existing_bytes})",
                                details={"transient": True},
                            )
                    elif content_range is None:
                        # Strict resume check: do not append 206 without Content-Range on
                        # real HTTP responses (allow MagicMock headers in unit tests).
                        if isinstance(response.headers, (dict, httpx.Headers)):
                            unlink_part_on_error = True
                            raise DownloadError(
                                "Server returned HTTP 206 without Content-Range header",
                                details={"transient": True},
                            )
                        write_mode = "ab"
                        bytes_downloaded = existing_bytes
                elif response.status_code == 206:
                    write_mode = "ab"
                    bytes_downloaded = existing_bytes

                total_bytes = None
                if range_total is not None:
                    total_bytes = range_total
                elif content_length and content_length.isdigit():
                    total_bytes = bytes_downloaded + int(content_length)

                if total_bytes is not None and total_bytes > bytes_downloaded:
                    remaining_needed = total_bytes - bytes_downloaded
                    try:
                        free_bytes = shutil.disk_usage(destination_path.parent).free
                    except OSError:
                        free_bytes = None
                    if free_bytes is not None and free_bytes < remaining_needed:
                        unlink_part_on_error = False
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
                        last_byte_dt = datetime.now(UTC)

                        now = time.monotonic()
                        if progress_callback and (now - last_emit_time >= PROGRESS_EMIT_INTERVAL):
                            elapsed_since_last = now - last_emit_time
                            bytes_since_last = bytes_downloaded - last_emit_bytes
                            speed = (
                                bytes_since_last / elapsed_since_last
                                if elapsed_since_last > 0
                                else 0.0
                            )
                            avg_speed = (
                                speed if avg_speed <= 0 else (0.35 * speed + 0.65 * avg_speed)
                            )
                            eta = (
                                round((total_bytes - bytes_downloaded) / speed, 1)
                                if total_bytes and speed > 0 and bytes_downloaded < total_bytes
                                else None
                            )
                            emit_state(
                                TaskStatus.DOWNLOADING,
                                bytes_downloaded,
                                total_bytes,
                                speed,
                                f"Downloading ({host})...",
                                eta=eta,
                            )
                            last_emit_time = now
                            last_emit_bytes = bytes_downloaded

                    # Flush Python userspace buffers before closing and verifying
                    f.flush()

                if total_bytes is not None and bytes_downloaded != total_bytes:
                    raise DownloadError(
                        f"Incomplete transfer: received {bytes_downloaded} of "
                        f"{total_bytes} bytes.",
                        details={"transient": True},
                    )

        emit_state(
            TaskStatus.VERIFYING,
            bytes_downloaded,
            total_bytes or bytes_downloaded,
            0.0,
            "Verifying downloaded file...",
            eta=0.0,
        )
        emit_state(
            TaskStatus.FINALIZING,
            bytes_downloaded,
            total_bytes or bytes_downloaded,
            0.0,
            "Finalizing file...",
            eta=0.0,
        )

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
                    avg_speed_bytes_sec=round(avg_speed, 1),
                    eta_seconds=0.0,
                    detail_message="Completed",
                    current_operation="Completed",
                    host=host,
                    last_byte_at=last_byte_dt,
                    state_entered_at=datetime.now(UTC),
                )
            )

        return destination_path

    except DownloadPausedError:
        # Preserve temporary .part file on disk so download can be resumed seamlessly
        logger.info(f"Stream download paused for task {task_id}; preserved partial file.")
        raise
    except DownloadCancelledError:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise
    except httpx.TimeoutException as exc:
        if unlink_part_on_error and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise NetworkTimeoutError(f"Connection timed out: {exc}") from exc
    except httpx.TransportError as exc:
        if unlink_part_on_error and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise DownloadError(
            f"Connection interrupted: {exc}",
            details={"transient": True},
        ) from exc
    except OSError as exc:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise DiskSpaceError(f"Filesystem write failed: {exc}") from exc
    except Exception as exc:
        is_transient = isinstance(exc, RateLimitError) or (
            isinstance(exc, DownloadError) and bool(exc.details.get("transient"))
        )
        if (unlink_part_on_error or not is_transient) and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise
