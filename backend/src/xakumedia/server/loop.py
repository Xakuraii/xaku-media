"""Line-delimited JSON-RPC loop over standard I/O."""

import json
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from pydantic import ValidationError

from ..core.config import default_config
from ..core.logging import get_logger, setup_logging
from .dispatcher import RpcDispatcher
from .protocol import (
    INVALID_REQUEST,
    PARSE_ERROR,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
)

logger = get_logger("server.loop")

_stdout_lock = threading.Lock()


def send_response(response: JsonRpcResponse) -> None:
    """Serialize and write a response line to stdout, then immediately flush."""
    line = response.model_dump_json()
    with _stdout_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def send_notification(notification: JsonRpcNotification) -> None:
    """Serialize and write a one-way notification line to stdout, then flush."""
    line = notification.model_dump_json()
    with _stdout_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def _graceful_shutdown_managers() -> None:
    """Stop scan and download background pools cleanly on server exit."""
    try:
        from ..scanning import default_scan_manager

        default_scan_manager.shutdown(wait=True)
    except Exception as exc:
        logger.warning(f"Error shutting down scan manager: {exc}")
    try:
        from ..downloader import default_download_manager

        default_download_manager.shutdown(wait=True, timeout=5.0)
    except Exception as exc:
        logger.warning(f"Error shutting down download manager: {exc}")
    try:
        from ..smart_collections import default_smart_collections_manager

        default_smart_collections_manager.shutdown()
    except Exception as exc:
        logger.warning(f"Error shutting down Smart Collections manager: {exc}")


def run_stdio_server(
    dispatcher: RpcDispatcher | None = None,
    *,
    max_workers: int = 16,
    shutdown_on_exit: bool = False,
) -> int:
    """Run the stdio JSON-RPC request-response loop until stdin closes.

    Requests are dispatched on a bounded worker pool so slow queries (directory
    scans, rescans, classification) never block urgent control commands such as
    ``cancel_download``, ``pause_download``, or ``ping``.
    """
    # Ensure UTF-8 I/O encoding on Windows
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    setup_logging(default_config.log_level)
    logger.info("XakuMedia Python stdio JSON-RPC server started.")

    try:
        from ..smart_collections import default_smart_collections_manager

        default_smart_collections_manager.set_notify_callback(
            lambda m, p: send_notification(JsonRpcNotification(method=m, params=p))
        )
    except Exception as exc:
        logger.warning(f"Failed wiring Smart Collections notification bridge: {exc}")

    active_dispatcher = dispatcher or RpcDispatcher()
    worker_count = max(1, int(max_workers))
    rpc_executor = ThreadPoolExecutor(
        max_workers=worker_count,
        thread_name_prefix="xaku-rpc",
    )
    in_flight: set[Future[None]] = set()
    in_flight_lock = threading.Lock()

    def _execute_and_reply(req: JsonRpcRequest) -> None:
        try:
            response = active_dispatcher.dispatch(req)
            send_response(response)
        except Exception as exc:  # pragma: no cover - defensive worker guard
            logger.error(f"Unhandled error in RPC worker for '{req.method}': {exc}", exc_info=True)

    def _track_future(fut: Future[None]) -> None:
        with in_flight_lock:
            in_flight.add(fut)

        def _done(done_fut: Future[None]) -> None:
            with in_flight_lock:
                in_flight.discard(done_fut)

        fut.add_done_callback(_done)

    try:
        while True:
            try:
                line = sys.stdin.readline()
                if not line:
                    # EOF: Parent Electron process closed stdin or terminated
                    logger.info("Stdin EOF encountered. Shutting down Python engine.")
                    break

                stripped = line.strip()
                if not stripped:
                    continue

                try:
                    raw_json = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    logger.warning(f"Failed to parse JSON payload: {exc}")
                    send_response(
                        JsonRpcResponse.fail(None, PARSE_ERROR, f"Invalid JSON payload: {exc}")
                    )
                    continue

                try:
                    request = JsonRpcRequest.model_validate(raw_json)
                except ValidationError as exc:
                    req_id = raw_json.get("id") if isinstance(raw_json, dict) else None
                    logger.warning(f"Invalid JSON-RPC request structure: {exc}")
                    send_response(
                        JsonRpcResponse.fail(
                            req_id,
                            INVALID_REQUEST,
                            "Invalid JSON-RPC request structure",
                            data=exc.errors(include_url=False),
                        )
                    )
                    continue

                future = rpc_executor.submit(_execute_and_reply, request)
                _track_future(future)

            except KeyboardInterrupt:
                logger.info("KeyboardInterrupt received. Exiting server loop.")
                break
            except Exception as exc:
                logger.critical(
                    f"Unexpected fatal error in stdio server loop: {exc}", exc_info=True
                )
                break
    finally:
        rpc_executor.shutdown(wait=True)
        if shutdown_on_exit:
            _graceful_shutdown_managers()

    logger.info("XakuMedia Python engine exited cleanly.")
    return 0
