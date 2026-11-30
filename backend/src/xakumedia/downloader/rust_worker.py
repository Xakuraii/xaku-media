"""Python adapter and lifecycle manager for the optional Rust HTTP transfer worker."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..auth.headers import alternate_user_agent, build_request_headers_for_url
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

logger = get_logger("downloader.rust_worker")

_STATUS_MAP = {
    "connecting": TaskStatus.CONNECTING,
    "waiting_for_response": TaskStatus.WAITING_FOR_RESPONSE,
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


class RustTransferClient:
    """Thread-safe multiplexer driving one Rust worker process over JSON Lines stdio."""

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
        if dns_cache is not None:
            validate_url_security(url, dns_cache=dns_cache)
        else:
            validate_url_security(url)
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
            return destination_path

        from ..auth.cookies import get_cookies_dict_from_file
        from ..db import default_repository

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
        req_cookies: dict[str, str] = {}
        try:
            cookie_profile = default_repository.get_cookie_profile_for_domain(url)
            if cookie_profile and cookie_profile.cookie_file_path:
                req_cookies.update(get_cookies_dict_from_file(cookie_profile.cookie_file_path))
        except Exception:
            pass
        if cookies:
            req_cookies.update(cookies)

        hostname = (urlsplit(url).hostname or "").lower()
        # Only permit loopback in Rust when Python's validate_url_security already
        # permitted this loopback URL (e.g., local test/benchmark harness).
        allow_private = hostname in {"127.0.0.1", "localhost", "::1"}

        self._ensure_started()
        ev_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._tasks_lock:
            self._task_queues[task_id] = ev_queue

        sent_signal = False
        temp_path = destination_path.with_suffix(destination_path.suffix + ".part")
        try:
            self._send_command(
                {
                    "cmd": "download",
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
                    "alternate_ua": alternate_user_agent(req_headers.get("User-Agent")),
                }
            )

            while True:
                if not sent_signal:
                    if cancel_event and cancel_event.is_set():
                        sent_signal = True
                        try:
                            self._send_command({"cmd": "cancel", "task_id": task_id})
                        except DownloadError:
                            raise DownloadCancelledError("Download cancelled by user")
                    elif pause_event and pause_event.is_set():
                        sent_signal = True
                        try:
                            self._send_command({"cmd": "pause", "task_id": task_id})
                        except DownloadError:
                            raise DownloadPausedError("Download paused by user")

                try:
                    msg = ev_queue.get(timeout=0.05)
                except queue.Empty:
                    continue

                ev = msg.get("event")
                if ev == "progress":
                    if progress_callback:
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
