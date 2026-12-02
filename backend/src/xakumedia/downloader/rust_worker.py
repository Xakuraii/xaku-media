"""Python adapters and lifecycle managers for Rust HTTP transfers (PyO3 native & CLI worker)."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .._native import get_native_module
from ..auth.headers import (
    alternate_user_agent,
    build_request_headers_for_url,
    is_signed_media_cdn_url,
)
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
    SSRFBlockedError,
)
from ..models.queue import ProgressUpdate, TaskStatus
from ..utils.paths import validate_destination_path
from ..utils.security import DnsCache, validate_url_security
from ..utils.security import validate_url_security as _ORIGINAL_VALIDATE_URL_SECURITY

logger = get_logger("downloader.rust_worker")

_STATUS_MAP = {
    "connecting": TaskStatus.CONNECTING,
    "waiting_for_response": TaskStatus.WAITING_FOR_RESPONSE,
    "retry_scheduled": TaskStatus.RETRY_SCHEDULED,
    "stalled": TaskStatus.STALLED,
    "downloading": TaskStatus.DOWNLOADING,
    "verifying": TaskStatus.VERIFYING,
    "finalizing": TaskStatus.FINALIZING,
}


def find_rust_worker_binary() -> Path | None:
    """Locate compiled ``xakumedia-worker`` binary if staged or built locally."""
    env_override = os.environ.get("XAKUMEDIA_RUST_WORKER_BIN")
    if env_override:
        p = Path(env_override)
        if p.is_file():
            return p

    exe_name = "xakumedia-worker.exe" if os.name == "nt" else "xakumedia-worker"
    repo_root = Path(__file__).resolve().parents[4]
    candidates = [
        Path(sys.executable).resolve().parent / exe_name,
        Path(sys.executable).resolve().parent.parent / "bin" / exe_name,
        repo_root / "build" / "bin" / exe_name,
        repo_root / "engine-rs" / "target" / "release" / exe_name,
        repo_root / "engine-rs" / "target" / "debug" / exe_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    which_hit = shutil.which(exe_name)
    return Path(which_hit) if which_hit else None


_AUTH_CACHE_LOCK = threading.Lock()
_DOMAIN_HEADERS_CACHE: tuple[float, dict[str, dict[str, str]]] = (0.0, {})
_COOKIE_PROFILE_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def _cached_auth_for_url(
    url: str,
    domain_headers: dict[str, dict[str, str]] | None,
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """Cache DB domain headers & domain cookie profile for 2s to eliminate per-file SQLite reads."""
    from ..auth.cookies import get_cookies_dict_from_file
    from ..db import default_repository

    now = time.monotonic()
    global _DOMAIN_HEADERS_CACHE

    if domain_headers is not None:
        resolved_domain_headers = domain_headers
    else:
        with _AUTH_CACHE_LOCK:
            ts, cached_map = _DOMAIN_HEADERS_CACHE
            if now - ts < 2.0:
                resolved_domain_headers = cached_map
            else:
                resolved_domain_headers = None  # type: ignore[assignment]
        if resolved_domain_headers is None:
            resolved_domain_headers = default_repository.list_all_domain_headers()
            with _AUTH_CACHE_LOCK:
                _DOMAIN_HEADERS_CACHE = (now, resolved_domain_headers)

    host = (urlsplit(url).hostname or "").lower()
    with _AUTH_CACHE_LOCK:
        c_hit = _COOKIE_PROFILE_CACHE.get(host)
        if c_hit is not None and now - c_hit[0] < 2.0:
            return resolved_domain_headers, dict(c_hit[1])

    loaded_cookies: dict[str, str] = {}
    if not is_signed_media_cdn_url(url):
        try:
            cookie_profile = default_repository.get_cookie_profile_for_domain(url)
            if cookie_profile and cookie_profile.cookie_file_path:
                loaded_cookies.update(get_cookies_dict_from_file(cookie_profile.cookie_file_path))
        except Exception:
            pass
    with _AUTH_CACHE_LOCK:
        if len(_COOKIE_PROFILE_CACHE) > 256:
            _COOKIE_PROFILE_CACHE.clear()
        _COOKIE_PROFILE_CACHE[host] = (now, loaded_cookies)
    return resolved_domain_headers, dict(loaded_cookies)


def _prepare_transfer_payload(
    *,
    url: str,
    destination_path: Path,
    task_id: str,
    progress_callback: Callable[[ProgressUpdate], None] | None,
    headers: dict[str, str] | None,
    cookies: dict[str, str] | None,
    timeout_seconds: float | None,
    allowed_root: Path | None,
    domain_headers: dict[str, dict[str, str]] | None,
    dns_cache: DnsCache | None,
    chunk_size: int,
    preserve_partial_on_error: bool,
    max_retries: int = 0,
    max_speed_kbps: int = 0,
) -> dict[str, Any] | None:
    """Validate target/path and prepare request payload; return None if file already complete."""
    from . import stream as _stream_mod

    if validate_url_security is not _ORIGINAL_VALIDATE_URL_SECURITY:
        validate_fn = validate_url_security
    elif _stream_mod.validate_url_security is not _ORIGINAL_VALIDATE_URL_SECURITY:
        validate_fn = _stream_mod.validate_url_security
    else:
        validate_fn = validate_url_security

    if dns_cache is not None:
        validate_fn(url, dns_cache=dns_cache)
    else:
        validate_fn(url)
    validate_destination_path(destination_path, allowed_root or default_config.download_dir)

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists() and destination_path.stat().st_size > 0:
        file_size = destination_path.stat().st_size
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
        return None

    resolved_domain_headers, req_cookies = _cached_auth_for_url(url, domain_headers)
    req_headers = build_request_headers_for_url(
        url,
        headers_map=resolved_domain_headers,
        extra_headers=headers,
    )
    if cookies:
        req_cookies.update(cookies)

    hostname = (urlsplit(url).hostname or "").lower()
    # Only allow loopback in Rust when Python's validate_url_security already permitted it.
    allow_private = hostname in {"127.0.0.1", "localhost", "::1"}
    temp_path = destination_path.with_suffix(destination_path.suffix + ".part")
    return {
        "task_id": task_id,
        "url": url,
        "destination_path": str(destination_path),
        "temp_path": str(temp_path),
        "headers": req_headers,
        "cookies": req_cookies,
        "timeout_seconds": float(
            timeout_seconds or default_config.request_timeout_seconds
        ),
        "chunk_size": int(chunk_size),
        "preserve_partial_on_error": preserve_partial_on_error,
        "allow_private": allow_private,
        "alternate_ua": alternate_user_agent(
            req_headers.get("User-Agent"),
            url=url,
            has_cookies=bool(req_cookies),
        ),
        "max_retries": int(max(0, max_retries)),
        "stall_threshold_secs": float(default_config.stall_threshold_seconds),
        "max_speed_kbps": int(max(0, max_speed_kbps)),
    }


def _emit_progress_from_msg(
    msg: dict[str, Any],
    task_id: str,
    progress_callback: Callable[[ProgressUpdate], None] | None,
) -> None:
    if not progress_callback:
        return
    status_enum = _STATUS_MAP.get(
        str(msg.get("status", "downloading")),
        TaskStatus.DOWNLOADING,
    )
    now_dt = datetime.now(UTC)
    progress_callback(
        ProgressUpdate(
            task_id=task_id,
            status=status_enum,
            bytes_downloaded=int(msg.get("bytes_downloaded") or 0),
            total_bytes=msg.get("total_bytes"),
            progress_percent=float(msg.get("progress_percent") or 0.0),
            speed_bytes_sec=float(msg.get("speed_bytes_sec") or 0.0),
            avg_speed_bytes_sec=float(msg.get("avg_speed_bytes_sec") or 0.0),
            eta_seconds=msg.get("eta_seconds"),
            detail_message=msg.get("detail_message"),
            current_operation=msg.get("current_operation"),
            host=msg.get("host"),
            last_byte_at=(
                now_dt if status_enum == TaskStatus.DOWNLOADING else None
            ),
            state_entered_at=now_dt,
        )
    )


def _raise_transfer_failure(msg: dict[str, Any]) -> None:
    err = str(msg.get("error") or "Transfer failed")
    code = str(msg.get("code") or "DOWNLOAD_ERROR")
    details = {
        "status_code": msg.get("status_code"),
        "retry_after_seconds": msg.get("retry_after_seconds"),
        "transient": bool(msg.get("transient")),
    }
    if code == "SSRF_BLOCKED":
        raise SSRFBlockedError(err, details=details)
    if code == "PRIVATE_MEDIA":
        raise PrivateMediaError(err, details=details)
    if code == "MEDIA_UNAVAILABLE":
        raise MediaUnavailableError(err, details=details)
    if code == "RATE_LIMITED":
        raise RateLimitError(
            err,
            retry_after_seconds=msg.get("retry_after_seconds"),
            details=details,
        )
    if code == "NETWORK_TIMEOUT":
        raise NetworkTimeoutError(err, details=details)
    if code == "INSUFFICIENT_DISK_SPACE":
        raise DiskSpaceError(err, details=details)
    if code == "DOWNLOAD_CANCELLED":
        raise DownloadCancelledError(err, details=details)
    if code == "DOWNLOAD_PAUSED":
        raise DownloadPausedError(err, details=details)
    raise DownloadError(err, details=details)


def _consume_task_events(
    *,
    task_id: str,
    destination_path: Path,
    ev_queue: queue.Queue[dict[str, Any]],
    progress_callback: Callable[[ProgressUpdate], None] | None,
    cancel_event: threading.Event | None,
    pause_event: threading.Event | None,
    send_cancel: Callable[[], None],
    send_pause: Callable[[], None],
) -> Path:
    sent_signal = False
    hostname = ""
    while True:
        if not sent_signal:
            if cancel_event and cancel_event.is_set():
                sent_signal = True
                send_cancel()
            elif pause_event and pause_event.is_set():
                sent_signal = True
                send_pause()

        try:
            msg = ev_queue.get(timeout=0.05)
        except queue.Empty:
            continue

        ev = msg.get("event")
        if msg.get("host"):
            hostname = str(msg["host"])
        if ev == "progress":
            _emit_progress_from_msg(msg, task_id, progress_callback)
            continue

        if ev == "completed":
            bytes_dl = int(msg.get("bytes_downloaded") or 0)
            total_b = msg.get("total_bytes")
            if progress_callback:
                progress_callback(
                    ProgressUpdate(
                        task_id=task_id,
                        status=TaskStatus.COMPLETED,
                        bytes_downloaded=bytes_dl,
                        total_bytes=total_b or bytes_dl,
                        progress_percent=100.0,
                        speed_bytes_sec=0.0,
                        eta_seconds=0.0,
                        detail_message="Completed",
                        current_operation="Completed",
                        host=hostname or None,
                        state_entered_at=datetime.now(UTC),
                    )
                )
            return Path(str(msg.get("destination_path") or destination_path))

        if ev == "paused":
            raise DownloadPausedError("Download paused by user")
        if ev == "cancelled":
            raise DownloadCancelledError("Download cancelled by user")
        if ev == "failed":
            _raise_transfer_failure(msg)


class NativeRustTransferClient:
    """In-process PyO3 Rust transfer engine eliminating subprocess and stdio overhead."""

    def __init__(
        self,
        max_concurrent: int = 16,
        max_per_host: int = 8,
        max_speed_kbps: int = 0,
    ) -> None:
        self.max_concurrent = max(1, min(32, int(max_concurrent)))
        self.max_per_host = max(1, min(32, int(max_per_host)))
        self.max_speed_kbps = max(0, int(max_speed_kbps))
        self._engine: Any = None
        self._engine_lock = threading.Lock()
        self._tasks_lock = threading.Lock()
        self._task_queues: dict[str, queue.Queue[dict[str, Any]]] = {}
        self._pump_thread: threading.Thread | None = None
        self._shutting_down = False

    def is_available(self) -> bool:
        return get_native_module() is not None

    def _ensure_started(self) -> Any:
        if self._shutting_down:
            raise DownloadError("Native transfer engine is shutting down.")
        if self._engine is not None:
            return self._engine
        with self._engine_lock:
            if self._engine is not None:
                return self._engine
            native = get_native_module()
            if native is None:
                raise DownloadError("Native _xaku_native module is not available.")
            self._engine = native.PyRustEngine(
                self.max_concurrent,
                self.max_per_host,
                self.max_speed_kbps,
            )
            self._pump_thread = threading.Thread(
                target=self._pump_loop,
                name="xaku-native-events",
                daemon=True,
            )
            self._pump_thread.start()
            return self._engine

    def _pump_loop(self) -> None:
        engine = self._engine
        while not self._shutting_down and engine is not None:
            try:
                events = engine.poll_events(100, 256)
            except Exception:
                break
            if not events:
                continue
            for msg in events:
                tid = msg.get("task_id")
                if isinstance(tid, str) and tid:
                    with self._tasks_lock:
                        q = self._task_queues.get(tid)
                    if q is not None:
                        q.put(msg)

    def ping(self, timeout: float = 2.0) -> bool:
        _ = timeout
        return get_native_module() is not None

    def configure(
        self,
        max_concurrent: int | None = None,
        max_per_host: int | None = None,
        max_speed_kbps: int | None = None,
    ) -> None:
        if max_concurrent is not None:
            self.max_concurrent = max(1, min(32, int(max_concurrent)))
        if max_per_host is not None:
            self.max_per_host = max(1, min(32, int(max_per_host)))
        if max_speed_kbps is not None:
            self.max_speed_kbps = max(0, int(max_speed_kbps))
        if self._engine is not None:
            self._engine.configure(
                self.max_concurrent,
                self.max_per_host,
                self.max_speed_kbps,
            )

    def run_batch(
        self,
        requests: list[dict[str, Any]],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Execute a coarse-grained batch inside Rust and return terminal event per task_id."""
        if not requests:
            return {}
        engine = self._ensure_started()
        queues: dict[str, queue.Queue[dict[str, Any]]] = {}
        for req in requests:
            queues[req["task_id"]] = queue.Queue()
        with self._tasks_lock:
            self._task_queues.update(queues)

        outcomes: dict[str, dict[str, Any]] = {}
        try:
            engine.submit_batch_json(json.dumps(requests, separators=(",", ":")))
            remaining = set(queues.keys())
            cancelled_sent = False
            while remaining:
                if cancel_event and cancel_event.is_set() and not cancelled_sent:
                    cancelled_sent = True
                    for tid in list(remaining):
                        engine.cancel(tid)
                done_now: list[str] = []
                for tid in remaining:
                    q = queues[tid]
                    while True:
                        try:
                            msg = q.get_nowait()
                        except queue.Empty:
                            break
                        if msg.get("event") in ("completed", "failed", "cancelled", "paused"):
                            outcomes[tid] = msg
                            done_now.append(tid)
                            break
                for tid in done_now:
                    remaining.discard(tid)
                if remaining:
                    # Wait briefly on next batch tick
                    first_q = queues[next(iter(remaining))]
                    try:
                        msg = first_q.get(timeout=0.02)
                        if msg.get("event") in ("completed", "failed", "cancelled", "paused"):
                            tid = str(msg.get("task_id") or "")
                            if tid:
                                outcomes[tid] = msg
                                remaining.discard(tid)
                    except queue.Empty:
                        pass
            return outcomes
        finally:
            with self._tasks_lock:
                for tid in queues:
                    self._task_queues.pop(tid, None)

    def download_stream(
        self,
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
        domain_headers: dict[str, dict[str, str]] | None = None,
        dns_cache: DnsCache | None = None,
        chunk_size: int = 512 * 1024,
        preserve_partial_on_error: bool = False,
        max_retries: int = 0,
    ) -> Path:
        """Execute a direct HTTP transfer in-process via the PyO3 Rust engine."""
        payload = _prepare_transfer_payload(
            url=url,
            destination_path=destination_path,
            task_id=task_id,
            progress_callback=progress_callback,
            headers=headers,
            cookies=cookies,
            timeout_seconds=timeout_seconds,
            allowed_root=allowed_root,
            domain_headers=domain_headers,
            dns_cache=dns_cache,
            chunk_size=chunk_size,
            preserve_partial_on_error=preserve_partial_on_error,
            max_retries=max_retries,
            max_speed_kbps=self.max_speed_kbps,
        )
        if payload is None:
            return destination_path

        engine = self._ensure_started()
        ev_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._tasks_lock:
            self._task_queues[task_id] = ev_queue
        try:
            engine.submit_json(json.dumps(payload, separators=(",", ":")))
            return _consume_task_events(
                task_id=task_id,
                destination_path=destination_path,
                ev_queue=ev_queue,
                progress_callback=progress_callback,
                cancel_event=cancel_event,
                pause_event=pause_event,
                send_cancel=lambda: engine.cancel(task_id),
                send_pause=lambda: engine.pause(task_id),
            )
        finally:
            with self._tasks_lock:
                self._task_queues.pop(task_id, None)

    def shutdown(self, timeout: float = 2.0) -> None:
        self._shutting_down = True
        with self._engine_lock:
            engine = self._engine
            self._engine = None
            if engine is not None:
                try:
                    engine.shutdown()
                except Exception:
                    pass
        if self._pump_thread is not None and self._pump_thread.is_alive():
            self._pump_thread.join(timeout=timeout)
        with self._tasks_lock:
            for q in self._task_queues.values():
                q.put(
                    {
                        "event": "paused",
                        "bytes_downloaded": 0,
                    }
                )


class RustTransferClient:
    """Thread-safe multiplexer driving the standalone ``xakumedia-worker`` CLI process."""

    def __init__(
        self,
        binary_path: Path | None = None,
        max_concurrent: int = 16,
        max_per_host: int = 8,
    ) -> None:
        self.binary_path = binary_path or find_rust_worker_binary()
        self.max_concurrent = max(1, min(32, int(max_concurrent)))
        self.max_per_host = max(1, min(32, int(max_per_host)))
        self._proc: subprocess.Popen[str] | None = None
        self._proc_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._tasks_lock = threading.Lock()
        self._task_queues: dict[str, queue.Queue[dict[str, Any]]] = {}
        self._pong_events: dict[str, threading.Event] = {}
        self._reader_thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._shutting_down = False

    def is_available(self) -> bool:
        return self.binary_path is not None and self.binary_path.is_file()

    def _ensure_started(self) -> None:
        if self._shutting_down:
            raise DownloadError("Transfer worker client is shutting down.")
        if self._proc is not None and self._proc.poll() is None:
            return

        with self._proc_lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            if not self.is_available():
                raise DownloadError("Rust worker binary is not available.")

            env = os.environ.copy()
            env["XAKUMEDIA_MAX_CONCURRENT"] = str(self.max_concurrent)
            env["XAKUMEDIA_MAX_PER_HOST"] = str(self.max_per_host)

            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self._ready_event.clear()
            self._proc = subprocess.Popen(
                [str(self.binary_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=creationflags,
            )
            self._reader_thread = threading.Thread(
                target=self._reader_loop,
                name="xaku-rust-stdout",
                daemon=True,
            )
            self._reader_thread.start()

        if not self._ready_event.wait(timeout=5.0):
            raise DownloadError("Rust transfer worker did not become ready in time.")

    def _send_command(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                raise DownloadError(
                    "Rust transfer worker is not running.",
                    details={"transient": True},
                )
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except OSError as exc:
                raise DownloadError(
                    f"Failed sending command to Rust worker: {exc}",
                    details={"transient": True},
                ) from exc

    def _reader_loop(self) -> None:
        proc = self._proc
        stdout = proc.stdout if proc is not None else None
        try:
            if stdout is None:
                return
            for raw_line in stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                ev = msg.get("event")
                if ev == "ready":
                    self._ready_event.set()
                    continue
                if ev == "pong":
                    pid = msg.get("id")
                    if isinstance(pid, str):
                        with self._tasks_lock:
                            ev_obj = self._pong_events.get(pid)
                        if ev_obj:
                            ev_obj.set()
                    continue
                tid = msg.get("task_id")
                if isinstance(tid, str) and tid:
                    with self._tasks_lock:
                        q = self._task_queues.get(tid)
                    if q is not None:
                        q.put(msg)
        finally:
            self._ready_event.set()
            with self._tasks_lock:
                for q in self._task_queues.values():
                    q.put(
                        {
                            "event": "failed",
                            "error": "Rust transfer worker exited unexpectedly",
                            "code": "DOWNLOAD_ERROR",
                            "transient": True,
                        }
                    )

    def ping(self, timeout: float = 2.0) -> bool:
        self._ensure_started()
        ping_id = f"p-{threading.get_ident()}-{id(self)}"
        ev = threading.Event()
        with self._tasks_lock:
            self._pong_events[ping_id] = ev
        try:
            self._send_command({"cmd": "ping", "id": ping_id})
            return ev.wait(timeout=timeout)
        finally:
            with self._tasks_lock:
                self._pong_events.pop(ping_id, None)

    def configure(self, max_concurrent: int | None = None, max_per_host: int | None = None) -> None:
        if max_concurrent is not None:
            self.max_concurrent = max(1, min(32, int(max_concurrent)))
        if max_per_host is not None:
            self.max_per_host = max(1, min(32, int(max_per_host)))
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._send_command(
                    {
                        "cmd": "configure",
                        "max_concurrent": self.max_concurrent,
                        "max_per_host": self.max_per_host,
                    }
                )
            except DownloadError:
                pass

    def download_stream(
        self,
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
        domain_headers: dict[str, dict[str, str]] | None = None,
        dns_cache: DnsCache | None = None,
        chunk_size: int = 512 * 1024,
        preserve_partial_on_error: bool = False,
    ) -> Path:
        """Execute a direct HTTP transfer via the Rust worker subprocess."""
        payload = _prepare_transfer_payload(
            url=url,
            destination_path=destination_path,
            task_id=task_id,
            progress_callback=progress_callback,
            headers=headers,
            cookies=cookies,
            timeout_seconds=timeout_seconds,
            allowed_root=allowed_root,
            domain_headers=domain_headers,
            dns_cache=dns_cache,
            chunk_size=chunk_size,
            preserve_partial_on_error=preserve_partial_on_error,
        )
        if payload is None:
            return destination_path

        self._ensure_started()
        ev_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._tasks_lock:
            self._task_queues[task_id] = ev_queue
        try:
            self._send_command({"cmd": "download", **payload})

            def _send_cancel() -> None:
                try:
                    self._send_command({"cmd": "cancel", "task_id": task_id})
                except DownloadError as exc:
                    raise DownloadCancelledError("Download cancelled by user") from exc

            def _send_pause() -> None:
                try:
                    self._send_command({"cmd": "pause", "task_id": task_id})
                except DownloadError as exc:
                    raise DownloadPausedError("Download paused by user") from exc

            return _consume_task_events(
                task_id=task_id,
                destination_path=destination_path,
                ev_queue=ev_queue,
                progress_callback=progress_callback,
                cancel_event=cancel_event,
                pause_event=pause_event,
                send_cancel=_send_cancel,
                send_pause=_send_pause,
            )
        finally:
            with self._tasks_lock:
                self._task_queues.pop(task_id, None)

    def shutdown(self, timeout: float = 2.0) -> None:
        self._shutting_down = True
        with self._proc_lock:
            proc = self._proc
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write('{"cmd":"shutdown"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
                proc.wait(timeout=timeout)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            finally:
                self._proc = None


def create_rust_transfer_client(
    max_concurrent: int = 16,
    max_per_host: int = 8,
) -> NativeRustTransferClient | RustTransferClient:
    """Return the preferred in-process PyO3 transfer engine, or CLI worker fallback."""
    if get_native_module() is not None:
        return NativeRustTransferClient(
            max_concurrent=max_concurrent,
            max_per_host=max_per_host,
        )
    return RustTransferClient(
        max_concurrent=max_concurrent,
        max_per_host=max_per_host,
    )
