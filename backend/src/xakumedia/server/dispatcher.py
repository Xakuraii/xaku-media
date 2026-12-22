"""Method dispatcher for handling IPC JSON-RPC requests."""

import platform
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .. import __version__
from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import XakuMediaError
from .protocol import (
    DOMAIN_ERROR,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    JsonRpcRequest,
    JsonRpcResponse,
)

logger = get_logger("server.dispatcher")

HandlerFunc = Callable[[dict[str, Any]], Any]


def _capabilities_for(url: str) -> dict[str, Any] | None:
    """Best-effort capability report; classification must not fail because of it."""
    try:
        from ..providers.registry import provider_capabilities

        return provider_capabilities(url).model_dump()
    except Exception:
        return None


class RpcDispatcher:
    """Dispatches JSON-RPC requests to registered handler functions."""

    def __init__(self, repository: Any = None) -> None:
        self.repository = repository
        self._handlers: dict[str, HandlerFunc] = {}
        self._register_default_handlers()

    def register(self, method: str, handler: HandlerFunc) -> None:
        """Register a handler for a named JSON-RPC method."""
        self._handlers[method] = handler

    def dispatch(self, request: JsonRpcRequest) -> JsonRpcResponse:
        """Execute the method handler corresponding to the request."""
        handler = self._handlers.get(request.method)
        if not handler:
            return JsonRpcResponse.fail(
                request.id,
                METHOD_NOT_FOUND,
                f"Method '{request.method}' not found",
            )

        try:
            result = handler(request.params)
            return JsonRpcResponse.success(request.id, result)
        except TypeError as exc:
            logger.warning(f"Invalid params for method '{request.method}': {exc}")
            return JsonRpcResponse.fail(
                request.id,
                INVALID_PARAMS,
                f"Invalid params for method '{request.method}': {exc}",
            )
        except XakuMediaError as exc:
            logger.warning(f"Domain error in method '{request.method}': {exc.message}")
            return JsonRpcResponse.fail(
                request.id,
                DOMAIN_ERROR,
                exc.message,
                data=exc.to_dict(),
            )
        except Exception as exc:
            logger.error(f"Internal error executing '{request.method}': {exc}", exc_info=True)
            return JsonRpcResponse.fail(
                request.id,
                INTERNAL_ERROR,
                f"Internal error: {exc}",
            )

    def _register_default_handlers(self) -> None:
        """Register default system and health-check RPC handlers."""

        def ping_handler(params: dict[str, Any]) -> dict[str, Any]:
            return {
                "status": "ok",
                "message": "pong",
                "version": __version__,
                "timestamp": datetime.now(UTC).isoformat(),
            }

        def version_handler(params: dict[str, Any]) -> dict[str, Any]:
            return {
                "version": __version__,
                "engine": "xakumedia",
            }

        def system_info_handler(params: dict[str, Any]) -> dict[str, Any]:
            return {
                "engine_version": __version__,
                "python_version": platform.python_version(),
                "python_executable": sys.executable,
                "platform": platform.platform(),
                "system": platform.system(),
                "machine": platform.machine(),
                "data_dir": str(default_config.data_dir),
                "cache_dir": str(default_config.cache_dir),
                "download_dir": str(default_config.download_dir),
            }

        def echo_handler(params: dict[str, Any]) -> dict[str, Any]:
            return params

        def classify_url_handler(params: dict[str, Any]) -> dict[str, Any]:
            url = params.get("url")
            if not url or not isinstance(url, str):
                raise TypeError("Parameter 'url' is required and must be a string.")

            import gallery_dl.extractor as gdl_extractor

            from ..db import default_repository
            from ..exceptions.base import (
                MediaUnavailableError,
                NetworkTimeoutError,
                UnsupportedSourceError,
            )
            from ..extractors.gallery import extract_gallery_info
            from ..extractors.video import extract_video_info
            from ..scanners.direct import classify_direct_url

            classified = None
            media_items = []
            direct_error: Exception | None = None

            # 1. First probe whether the URL is a direct media file (fast HEAD/Range GET).
            # A failed probe (403/404/timeout) must not abort classification: many
            # gallery/video sites reject HEAD or bot-style probes while gallery-dl
            # or yt-dlp can still extract their media, so remember the error and
            # let the fallbacks below run.
            try:
                classified, direct_item = classify_direct_url(url)
                if direct_item is not None:
                    media_items = [direct_item]
            except UnsupportedSourceError:
                pass
            except (MediaUnavailableError, NetworkTimeoutError) as exc:
                direct_error = exc

            # 2. Check if a gallery-dl extractor recognizes the URL
            if not media_items:
                try:
                    if gdl_extractor.find(url):
                        classified, media_items = extract_gallery_info(url)
                except UnsupportedSourceError:
                    pass

            # 3. If not a gallery, attempt platform video extraction via yt-dlp
            if not media_items:
                try:
                    classified, video_item = extract_video_info(url)
                    if video_item is not None:
                        media_items = [video_item]
                except UnsupportedSourceError as ytdlp_exc:
                    # 4. Universal public web fallback (HTML galleries, embeds, video tags)
                    from ..models.post import ScanOptions
                    from ..providers.web import GenericWebProvider

                    if GenericWebProvider.match(url):
                        web_provider = GenericWebProvider()
                        classified = web_provider.classify(url)
                        posts = list(
                            web_provider.iter_posts(
                                url,
                                ScanOptions(max_posts=3),
                                threading.Event(),
                            )
                        )
                        media_items = [m for p in posts for m in p.media_items]
                    else:
                        if direct_error is not None:
                            raise direct_error
                        raise ytdlp_exc

            # If no provider produced media, surface the direct-probe failure
            # (e.g. "HTTP 404") instead of a generic unsupported-source error.
            if not media_items and direct_error is not None:
                raise direct_error

            # Automatically persist scan event in SQLite database
            scan_id = None
            if classified and media_items:
                try:
                    scan_id = default_repository.save_scan_result(classified, media_items)
                except Exception as exc:
                    logger.warning(f"Could not persist scan result to database: {exc}")

            return {
                "scan_id": scan_id,
                "classified_url": classified.model_dump() if classified else None,
                "media_item": media_items[0].model_dump() if media_items else None,
                "media_items": [m.model_dump() for m in media_items],
                "capabilities": _capabilities_for(url),
            }

        def extract_video_handler(params: dict[str, Any]) -> dict[str, Any]:
            url = params.get("url")
            if not url or not isinstance(url, str):
                raise TypeError("Parameter 'url' is required and must be a string.")

            from ..extractors.video import extract_video_info

            classified, media_item = extract_video_info(url)
            return {
                "classified_url": classified.model_dump(),
                "media_item": media_item.model_dump() if media_item else None,
                "media_items": [media_item.model_dump()] if media_item else [],
            }

        def extract_gallery_handler(params: dict[str, Any]) -> dict[str, Any]:
            url = params.get("url")
            if not url or not isinstance(url, str):
                raise TypeError("Parameter 'url' is required and must be a string.")

            from ..extractors.gallery import extract_gallery_info

            classified, media_items = extract_gallery_info(url)
            return {
                "classified_url": classified.model_dump(),
                "media_item": media_items[0].model_dump() if media_items else None,
                "media_items": [m.model_dump() for m in media_items],
            }

        def get_scan_history_handler(params: dict[str, Any]) -> dict[str, Any]:
            limit = int(params.get("limit", 50))
            offset = int(params.get("offset", 0))
            from ..db import default_repository

            history = default_repository.get_scan_history(limit, offset)
            return {"items": history, "count": len(history)}

        def get_scan_items_handler(params: dict[str, Any]) -> dict[str, Any]:
            scan_id = params.get("scan_id")
            if not scan_id or not isinstance(scan_id, str):
                raise TypeError("Parameter 'scan_id' is required and must be a string.")
            from ..db import default_repository

            items = default_repository.get_scan_items(scan_id)
            return {"items": [item.model_dump() for item in items]}

        def clear_scan_history_handler(params: dict[str, Any]) -> dict[str, Any]:
            scan_id = params.get("scan_id")
            from ..db import default_repository
            from ..scanning import default_scan_manager

            repo = self.repository or default_repository
            deleted = repo.clear_scan_history(scan_id)
            default_scan_manager.drop_jobs_for_scan_id(scan_id)
            return {"deleted_count": deleted}

        def delete_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
            job_id = params.get("job_id")
            scan_id = params.get("scan_id")
            if not job_id and not scan_id:
                raise TypeError("Parameter 'job_id' or 'scan_id' is required.")
            from ..scanning import default_scan_manager

            return default_scan_manager.delete_job(
                job_id=str(job_id) if job_id else None,
                scan_id=str(scan_id) if scan_id else None,
                repository=self.repository,
            )

        def start_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
            url = params.get("url")
            if not url or not isinstance(url, str):
                raise TypeError("Parameter 'url' is required and must be a string.")

            from ..models.post import ScanOptions
            from ..scanning import default_scan_manager

            raw_options = params.get("options")
            options = (
                ScanOptions.model_validate(raw_options)
                if isinstance(raw_options, dict)
                else ScanOptions()
            )
            return default_scan_manager.start(url, options)

        def cancel_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
            job_id = params.get("job_id")
            if not job_id or not isinstance(job_id, str):
                raise TypeError("Parameter 'job_id' is required and must be a string.")
            from ..scanning import default_scan_manager

            return default_scan_manager.cancel(job_id)

        def get_scan_status_handler(params: dict[str, Any]) -> dict[str, Any]:
            job_id = params.get("job_id")
            if not job_id or not isinstance(job_id, str):
                raise TypeError("Parameter 'job_id' is required and must be a string.")
            from ..scanning import default_scan_manager

            return default_scan_manager.get(job_id)

        def list_scan_jobs_handler(params: dict[str, Any]) -> dict[str, Any]:
            limit = int(params.get("limit", 20))
            from ..scanning import default_scan_manager

            jobs = default_scan_manager.list_jobs(limit)
            return {"jobs": jobs, "count": len(jobs)}

        def get_scan_posts_handler(params: dict[str, Any]) -> dict[str, Any]:
            scan_id = params.get("scan_id")
            if not scan_id or not isinstance(scan_id, str):
                raise TypeError("Parameter 'scan_id' is required and must be a string.")
            from ..db import default_repository
            from ..downloader.library import annotate_items

            posts = default_repository.get_scan_posts(scan_id)
            for post in posts:
                default_repository.apply_source_album_rules(post.media_items)
                annotate_items(post.media_items)
            return {"posts": [post.model_dump(mode="json") for post in posts]}

        def skip_media_items_handler(params: dict[str, Any]) -> dict[str, Any]:
            raw_items = params.get("items")
            if not raw_items or not isinstance(raw_items, list):
                raise TypeError("Parameter 'items' is required and must be a non-empty list.")

            from ..db import default_repository
            from ..downloader.library import record_skipped
            from ..models.media import MediaItem

            items = [MediaItem.model_validate(item) for item in raw_items]
            default_repository.apply_source_album_rules(items)
            identities = record_skipped(items)
            return {
                "count": len(items),
                "identities": identities,
                "status": "skipped",
            }

        def unskip_media_items_handler(params: dict[str, Any]) -> dict[str, Any]:
            raw_items = params.get("items")
            if not raw_items or not isinstance(raw_items, list):
                raise TypeError("Parameter 'items' is required and must be a non-empty list.")

            from ..db import default_repository
            from ..downloader.library import unskip_items
            from ..models.media import MediaItem

            items = [MediaItem.model_validate(item) for item in raw_items]
            default_repository.apply_source_album_rules(items)
            identities = unskip_items(items)
            return {
                "count": len(identities),
                "identities": identities,
                "status": "unskipped",
            }

        def get_library_stats_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..downloader.library import scan_download_library

            db_stats = default_repository.get_library_stats()
            snapshot = scan_download_library(include_items=False)
            totals = snapshot["totals"]
            return {
                **db_stats,
                "media_total": int(totals["downloaded"]),
                "images": int(totals["images"]),
                "videos": int(totals["videos"]),
                "skipped": int(totals["skipped"]),
                "users": int(totals["users"]),
                "platforms": int(totals["platforms"]),
                "root_dir": snapshot["root_dir"],
            }

        def get_provider_capabilities_handler(params: dict[str, Any]) -> dict[str, Any]:
            url = params.get("url")
            if not url or not isinstance(url, str):
                raise TypeError("Parameter 'url' is required and must be a string.")
            from ..providers.registry import provider_capabilities

            return {"capabilities": provider_capabilities(url).model_dump()}

        def save_media_item_handler(params: dict[str, Any]) -> dict[str, Any]:
            item_data = params.get("media_item")
            if not item_data or not isinstance(item_data, dict):
                raise TypeError("Parameter 'media_item' is required and must be an object.")
            is_saved = bool(params.get("is_saved", True))
            from ..db import default_repository
            from ..models.media import MediaItem

            item = MediaItem.model_validate(item_data)
            default_repository.save_media_item(item, is_saved=is_saved)
            return {"status": "ok", "id": item.id}

        def get_saved_media_handler(params: dict[str, Any]) -> dict[str, Any]:
            media_type = params.get("media_type")
            limit = int(params.get("limit", 50))
            offset = int(params.get("offset", 0))
            from ..db import default_repository

            items = default_repository.get_saved_media(media_type, limit, offset)
            return {"items": [item.model_dump() for item in items], "count": len(items)}

        def toggle_save_media_handler(params: dict[str, Any]) -> dict[str, Any]:
            media_id = params.get("media_id")
            if not media_id or not isinstance(media_id, str):
                raise TypeError("Parameter 'media_id' is required and must be a string.")
            from ..db import default_repository

            new_state = default_repository.toggle_save_media(media_id)
            return {"id": media_id, "is_saved": new_state}

        def toggle_save_post_handler(params: dict[str, Any]) -> dict[str, Any]:
            post_id = params.get("post_id")
            if not post_id or not isinstance(post_id, str):
                raise TypeError("Parameter 'post_id' is required and must be a string.")
            from ..db import default_repository

            new_state = default_repository.toggle_save_post(post_id)
            return {"id": post_id, "is_saved": new_state}

        def delete_media_item_handler(params: dict[str, Any]) -> dict[str, Any]:
            media_id = params.get("media_id")
            if not media_id or not isinstance(media_id, str):
                raise TypeError("Parameter 'media_id' is required and must be a string.")
            from ..db import default_repository

            deleted = default_repository.delete_media_item(media_id)
            return {"id": media_id, "deleted": deleted}

        def start_download_handler(params: dict[str, Any]) -> dict[str, Any]:
            media_data = params.get("media_item")
            if not media_data or not isinstance(media_data, dict):
                raise TypeError("Parameter 'media_item' is required and must be an object.")

            from ..downloader import default_download_manager
            from ..models.media import MediaFormatInfo, MediaItem

            item = MediaItem.model_validate(media_data)
            format_data = params.get("selected_format")
            fmt = MediaFormatInfo.model_validate(format_data) if format_data else None
            dest = params.get("destination_path")

            task = default_download_manager.start_download(
                media_item=item,
                selected_format=fmt,
                destination_path=dest,
            )
            return {"task": task.model_dump(mode="json")}

        def cancel_download_handler(params: dict[str, Any]) -> dict[str, Any]:
            task_id = params.get("task_id")
            if not task_id or not isinstance(task_id, str):
                raise TypeError("Parameter 'task_id' is required and must be a string.")

            from ..downloader import default_download_manager

            cancelled = default_download_manager.cancel_download(task_id)
            return {"task_id": task_id, "cancelled": cancelled}

        def get_download_tasks_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager
            from ..models.queue import TaskStatus

            status_str = params.get("status")
            status = TaskStatus(status_str) if status_str else None
            limit = int(params.get("limit", 250))

            tasks = default_download_manager.get_tasks(status=status, limit=limit)
            return {
                "tasks": [t.model_dump(mode="json") for t in tasks],
                "count": len(tasks),
            }

        def start_batch_download_handler(params: dict[str, Any]) -> dict[str, Any]:
            items = params.get("items")
            if not items or not isinstance(items, list):
                raise TypeError("Parameter 'items' is required and must be a non-empty list.")

            from ..db import default_repository
            from ..downloader import default_download_manager
            from ..downloader.layout import album_rule_key

            rules = default_repository.get_source_album_rules()
            if rules:
                for entry in items:
                    if not isinstance(entry, dict):
                        continue
                    m_raw = entry.get("media_item")
                    if not isinstance(m_raw, dict):
                        continue
                    extra = m_raw.get("metadata_extra")
                    if isinstance(extra, dict) and (
                        extra.get("album_folder") or extra.get("album_mode") == "direct"
                    ):
                        continue
                    src = str(m_raw.get("source_url") or "")
                    rule = rules.get(album_rule_key(src)) if src else None
                    if rule and rule.get("mode") == "album" and rule.get("name"):
                        if not isinstance(extra, dict):
                            extra = {}
                            m_raw["metadata_extra"] = extra
                        extra["album_folder"] = rule["name"]

            target_dir = params.get("target_dir")
            tasks = default_download_manager.start_batch_download(
                items=items,
                target_dir=target_dir,
            )
            return {
                "tasks": [t.model_dump(mode="json") for t in tasks],
                "count": len(tasks),
            }

        def get_source_album_rules_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            return {"rules": default_repository.get_source_album_rules()}

        def set_source_album_rule_handler(params: dict[str, Any]) -> dict[str, Any]:
            source_url = params.get("source_url")
            mode = params.get("mode")
            album_name = params.get("album_name")
            if not source_url or not isinstance(source_url, str):
                raise TypeError("Parameter 'source_url' is required and must be a string.")
            if not mode or not isinstance(mode, str):
                raise TypeError("Parameter 'mode' is required and must be a string.")
            from ..db import default_repository

            key, rule = default_repository.set_source_album_rule(
                source_url=source_url,
                mode=mode,
                album_name=str(album_name) if album_name is not None else None,
            )
            return {"key": key, "rule": rule}

        def pause_download_handler(params: dict[str, Any]) -> dict[str, Any]:
            task_id = params.get("task_id")
            if not task_id or not isinstance(task_id, str):
                raise TypeError("Parameter 'task_id' is required and must be a string.")

            from ..downloader import default_download_manager

            paused = default_download_manager.pause_download(task_id)
            return {"task_id": task_id, "paused": paused}

        def resume_download_handler(params: dict[str, Any]) -> dict[str, Any]:
            task_id = params.get("task_id")
            if not task_id or not isinstance(task_id, str):
                raise TypeError("Parameter 'task_id' is required and must be a string.")

            from ..downloader import default_download_manager

            resumed = default_download_manager.resume_download(task_id)
            return {"task_id": task_id, "resumed": resumed}

        def pause_all_downloads_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager

            count = default_download_manager.pause_all()
            return {"paused_count": count}

        def resume_all_downloads_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager

            count = default_download_manager.resume_all()
            return {"resumed_count": count}

        def retry_download_handler(params: dict[str, Any]) -> dict[str, Any]:
            task_id = params.get("task_id")
            if not task_id or not isinstance(task_id, str):
                raise TypeError("Parameter 'task_id' is required and must be a string.")

            from ..downloader import default_download_manager

            retried = default_download_manager.retry_download(task_id)
            return {"task_id": task_id, "retried": retried}

        def retry_all_downloads_handler(params: dict[str, Any]) -> dict[str, Any]:
            include_cancelled = bool(params.get("include_cancelled", False))
            from ..downloader import default_download_manager

            return default_download_manager.retry_all_failed(
                include_cancelled=include_cancelled
            )

        def cancel_all_downloads_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager

            count = default_download_manager.cancel_all()
            return {"cancelled_count": count}

        def clear_completed_downloads_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager

            count = default_download_manager.clear_completed()
            return {"cleared_count": count}

        def set_download_concurrency_handler(params: dict[str, Any]) -> dict[str, Any]:
            concurrency = params.get("concurrency")
            per_host = params.get("per_host")
            if concurrency is None and per_host is None:
                raise TypeError("Parameter 'concurrency' is required.")

            from ..downloader import default_download_manager

            actual = (
                default_download_manager.set_concurrency(int(concurrency))
                if concurrency is not None
                else default_download_manager.max_concurrent
            )
            actual_per_host = (
                default_download_manager.set_per_host_concurrency(int(per_host))
                if per_host is not None
                else default_download_manager.max_per_host
            )
            return {
                "max_concurrent": actual,
                "max_per_host": actual_per_host,
            }

        def set_speed_limit_handler(params: dict[str, Any]) -> dict[str, Any]:
            speed = params.get("speed_limit_kbps")
            if speed is None:
                speed = params.get("max_speed_kbps")
            if speed is None:
                raise TypeError("Parameter 'speed_limit_kbps' is required.")

            from ..downloader import default_download_manager

            actual = default_download_manager.set_speed_limit(int(speed))
            return {"speed_limit_kbps": actual}

        def get_speed_limit_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager

            actual = default_download_manager.get_speed_limit()
            return {"speed_limit_kbps": actual}

        def get_download_queue_state_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader import default_download_manager

            return default_download_manager.get_queue_state()

        def recover_interrupted_tasks_handler(params: dict[str, Any]) -> dict[str, Any]:
            auto_resume = params.get("auto_resume")
            if auto_resume is not None:
                auto_resume = bool(auto_resume)

            from ..downloader import default_download_manager

            return default_download_manager.recover_interrupted_tasks(auto_resume=auto_resume)

        # FFmpeg & Media Processing RPC Handlers
        def get_ffmpeg_info_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..processor.ffmpeg import get_ffmpeg_info

            return get_ffmpeg_info()

        def inspect_media_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..processor.ffmpeg import inspect_media

            file_path_str = params.get("file_path")
            if not file_path_str or not isinstance(file_path_str, str):
                raise TypeError("Parameter 'file_path' is required and must be a string.")

            return inspect_media(Path(file_path_str))

        def merge_streams_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..processor.ffmpeg import merge_video_audio

            video_path_str = params.get("video_path")
            audio_path_str = params.get("audio_path")
            output_path_str = params.get("output_path")

            if not video_path_str or not audio_path_str or not output_path_str:
                raise TypeError(
                    "Parameters 'video_path', 'audio_path', and 'output_path' are required."
                )

            output = merge_video_audio(
                video_path=Path(video_path_str),
                audio_path=Path(audio_path_str),
                output_path=Path(output_path_str),
                output_container=params.get("output_container"),
            )
            return {"output_path": str(output), "success": True}

        def convert_format_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..processor.ffmpeg import convert_container

            input_path_str = params.get("input_path")
            output_path_str = params.get("output_path")

            if not input_path_str or not output_path_str:
                raise TypeError("Parameters 'input_path' and 'output_path' are required.")

            output = convert_container(
                input_path=Path(input_path_str),
                output_path=Path(output_path_str),
            )
            return {"output_path": str(output), "success": True}

        def generate_thumbnail_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..processor.thumbnail import generate_media_thumbnail

            source_path = params.get("source_path")
            item_id = params.get("item_id")
            if not source_path or not item_id:
                raise TypeError("Parameters 'source_path' and 'item_id' are required.")

            return generate_media_thumbnail(
                source_path=Path(source_path),
                item_id=str(item_id),
                media_type=params.get("media_type", "image"),
                force_regenerate=bool(params.get("force_regenerate", False)),
                timestamp_sec=float(params.get("timestamp_sec", 1.0)),
            )

        def prepare_playable_preview_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..processor.ffmpeg import prepare_playable_preview

            file_path = params.get("source_path") or params.get("file_path")
            if not file_path or not isinstance(file_path, str):
                raise TypeError("Parameter 'source_path' is required.")
            src = Path(file_path)
            playable = prepare_playable_preview(src)
            transcoded = False
            try:
                transcoded = playable.resolve() != src.resolve()
            except Exception:
                transcoded = str(playable) != str(src)
            return {
                "preview_path": str(playable),
                "playable_path": str(playable),
                "transcoded": transcoded,
            }

        def query_saved_media_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            items = repo.query_saved_media(
                query=params.get("query"),
                media_type=params.get("media_type"),
                container=params.get("container"),
                sort_by=params.get("sort_by", "newest"),
                limit=int(params.get("limit", 50)),
                offset=int(params.get("offset", 0)),
            )
            return {
                "items": [item.model_dump(mode="json") for item in items],
                "count": len(items),
            }

        def export_media_metadata_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            media_id = params.get("media_id")
            if not media_id:
                raise TypeError("Parameter 'media_id' is required.")
            return repo.export_media_metadata(media_id)

        def delete_downloaded_media_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            task_id = params.get("task_id")
            if not task_id:
                raise TypeError("Parameter 'task_id' is required.")
            delete_disk = bool(params.get("delete_file_from_disk", True))
            return repo.delete_downloaded_media(task_id, delete_file_from_disk=delete_disk)

        def get_preferences_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            return repo.get_all_preferences()

        def update_preferences_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            preferences = params.get("preferences")
            if not isinstance(preferences, dict):
                preferences = {k: v for k, v in params.items() if k != "preferences"}
            return repo.update_preferences(preferences)

        def reset_preferences_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            return repo.reset_preferences()

        # Auth, Cookies & Custom Headers Handlers
        def list_supported_browsers_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..auth.cookies import list_supported_browsers

            return {"browsers": list_supported_browsers()}

        def import_browser_cookies_handler(params: dict[str, Any]) -> dict[str, Any]:
            browser = params.get("browser")
            if not browser:
                raise TypeError("Parameter 'browser' is required.")
            domain = params.get("domain")

            from ..auth.cookies import extract_browser_cookies
            from ..db import default_repository

            repo = self.repository or default_repository
            profile, _ = extract_browser_cookies(str(browser), domain_filter=domain)
            repo.save_cookie_profile(profile)
            return {"profile": profile.model_dump()}

        def save_cookies_text_handler(params: dict[str, Any]) -> dict[str, Any]:
            domain = params.get("domain")
            content = params.get("content")
            if not domain or not content:
                raise TypeError("Parameters 'domain' and 'content' are required.")

            from ..auth.cookies import save_cookies_text
            from ..db import default_repository

            repo = self.repository or default_repository
            profile, _ = save_cookies_text(str(domain), str(content))
            repo.save_cookie_profile(profile)
            return {"profile": profile.model_dump()}

        def import_cookies_file_handler(params: dict[str, Any]) -> dict[str, Any]:
            file_path = params.get("file_path")
            if not file_path:
                raise TypeError("Parameter 'file_path' is required.")
            domain = params.get("domain")

            from ..auth.cookies import import_cookies_file, import_cookies_file_profiles
            from ..db import default_repository

            repo = self.repository or default_repository
            if domain:
                profiles = [import_cookies_file(str(file_path), domain_hint=str(domain))[0]]
            else:
                # A cookies.txt export usually covers many sites. Split it into
                # one profile per site so each site's session is actually found.
                profiles = import_cookies_file_profiles(str(file_path))
            for profile in profiles:
                repo.save_cookie_profile(profile)
            return {
                "profiles": [profile.model_dump() for profile in profiles],
                "profile": profiles[0].model_dump() if profiles else None,
                "count": len(profiles),
            }

        def list_cookie_profiles_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            profiles = repo.list_cookie_profiles()
            return {"profiles": [p.model_dump() for p in profiles], "count": len(profiles)}

        def delete_cookie_profile_handler(params: dict[str, Any]) -> dict[str, Any]:
            profile_id = params.get("profile_id")
            if not profile_id:
                raise TypeError("Parameter 'profile_id' is required.")

            from ..db import default_repository

            repo = self.repository or default_repository
            deleted = repo.delete_cookie_profile(str(profile_id))
            return {"deleted": deleted, "profile_id": profile_id}

        def get_domain_headers_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            domain = params.get("domain")
            if domain:
                headers = repo.get_domain_headers(str(domain))
                return {"domain": domain, "headers": headers}
            all_headers = repo.list_all_domain_headers()
            return {"domain_headers": all_headers}

        def set_domain_headers_handler(params: dict[str, Any]) -> dict[str, Any]:
            domain = params.get("domain")
            headers = params.get("headers")
            if not domain or headers is None or not isinstance(headers, dict):
                raise TypeError("Parameters 'domain' and 'headers' (dict) are required.")

            from ..db import default_repository

            repo = self.repository or default_repository
            repo.save_domain_headers(str(domain), headers)
            return {"domain": domain, "headers": headers}

        def delete_domain_headers_handler(params: dict[str, Any]) -> dict[str, Any]:
            domain = params.get("domain")
            if not domain:
                raise TypeError("Parameter 'domain' is required.")

            from ..db import default_repository

            repo = self.repository or default_repository
            deleted = repo.delete_domain_headers(str(domain))
            return {"deleted": deleted, "domain": domain}

        def fetch_preview_range_handler(params: dict[str, Any]) -> dict[str, Any]:
            import base64
            import re as _re
            from urllib.parse import urljoin, urlsplit

            from ..utils.security import validate_url_security

            raw_url = str(params.get("url") or "").strip()
            if not raw_url:
                raise TypeError("Parameter 'url' is required.")
            method = "HEAD" if str(params.get("method") or "GET").upper() == "HEAD" else "GET"
            raw_headers = params.get("headers") or {}
            range_header = params.get("range_header")
            cookie_header = params.get("cookie_header")

            max_slice = 2 * 1024 * 1024
            req_headers: dict[str, str] = {}
            if isinstance(raw_headers, dict):
                for k, v in raw_headers.items():
                    if isinstance(k, str) and isinstance(v, str):
                        lk = k.lower()
                        if lk in ("host", "content-length", "connection", "range", "cookie"):
                            continue
                        req_headers[k] = v

            if isinstance(range_header, str) and range_header.strip():
                m = _re.match(r"^\s*bytes=(\d*)-(\d*)\s*$", range_header, _re.IGNORECASE)
                if m and m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), start + max_slice - 1)
                    else:
                        end = start + max_slice - 1
                    req_headers["Range"] = f"bytes={start}-{end}"
                else:
                    req_headers["Range"] = range_header.strip()
            elif method == "GET":
                req_headers["Range"] = f"bytes=0-{max_slice - 1}"

            def _same_site(host_a: str, host_b: str) -> bool:
                a = host_a.lower().strip(".")
                b = host_b.lower().strip(".")
                if a == b:
                    return True
                pa = a.split(".")
                pb = b.split(".")
                ra = ".".join(pa[-2:]) if len(pa) >= 2 else a
                rb = ".".join(pb[-2:]) if len(pb) >= 2 else b
                return ra == rb

            try:
                from curl_cffi import requests as cf_requests  # type: ignore[import-untyped]
            except Exception as exc:
                return {"status": 502, "headers": {}, "body_b64": "", "error": str(exc)}

            current_url = raw_url
            initial_host = urlsplit(raw_url).hostname or ""
            forward_keys = (
                "content-type",
                "content-length",
                "content-range",
                "accept-ranges",
                "cache-control",
                "etag",
                "last-modified",
            )

            for _ in range(6):
                validate_url_security(current_url)
                target_host = urlsplit(current_url).hostname or ""
                hop_headers = dict(req_headers)
                if (
                    isinstance(cookie_header, str)
                    and cookie_header.strip()
                    and _same_site(initial_host, target_host)
                ):
                    hop_headers["Cookie"] = cookie_header.strip()

                resp = cf_requests.request(
                    method,
                    current_url,
                    headers=hop_headers,
                    impersonate="chrome",
                    stream=True,
                    allow_redirects=False,
                    timeout=15,
                )
                try:
                    status = int(resp.status_code)
                    location = resp.headers.get("location") or resp.headers.get("Location")
                    if status in (301, 302, 303, 307, 308) and location:
                        current_url = urljoin(current_url, str(location))
                        continue

                    out_headers: dict[str, str] = {}
                    lower_resp_headers = {
                        str(k).lower(): str(v) for k, v in (resp.headers or {}).items()
                    }
                    for fk in forward_keys:
                        val = lower_resp_headers.get(fk)
                        if val:
                            out_headers[fk] = val

                    if method == "HEAD":
                        return {"status": status, "headers": out_headers, "body_b64": ""}

                    buf = bytearray()
                    for chunk in resp.iter_content(chunk_size=128 * 1024):
                        if not chunk:
                            continue
                        remaining = max_slice - len(buf)
                        if remaining <= 0:
                            break
                        buf.extend(chunk[:remaining])
                        if len(buf) >= max_slice:
                            break

                    if "content-length" in out_headers and len(buf) > 0:
                        out_headers["content-length"] = str(len(buf))
                    return {
                        "status": status,
                        "headers": out_headers,
                        "body_b64": base64.b64encode(bytes(buf)).decode("ascii"),
                    }
                finally:
                    try:
                        resp.close()
                    except Exception:
                        pass

            return {"status": 502, "headers": {}, "body_b64": ""}

        def get_cookie_header_handler(params: dict[str, Any]) -> dict[str, Any]:
            url = params.get("url")
            source_url = params.get("source_url")
            candidates = [
                str(candidate).strip()
                for candidate in (url, source_url)
                if isinstance(candidate, str) and candidate.strip()
            ]
            if not candidates:
                raise TypeError("Parameter 'url' or 'source_url' is required.")

            from ..auth.cookies import get_cookies_dict_from_file
            from ..db import default_repository

            repo = self.repository or default_repository
            for candidate in candidates:
                profile = repo.get_cookie_profile_for_domain(candidate)
                if not profile or not profile.cookie_file_path:
                    continue
                try:
                    cookies_dict = get_cookies_dict_from_file(profile.cookie_file_path)
                except Exception as exc:
                    logger.debug(f"Could not read cookie file for {candidate}: {exc}")
                    continue
                if cookies_dict:
                    cookie_header = "; ".join(f"{k}={v}" for k, v in cookies_dict.items())
                    return {"cookie_header": cookie_header}
            return {"cookie_header": None}

        def save_source_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..models.source import SavedSource
            from ..scanning.favorite_cache import canonical_source_cache_key
            from ..sources.avatars import (
                _emit_source_updated,
                cache_avatar_image_async,
                get_cached_avatar_path,
                invalidate_cached_avatar,
            )
            from ..sources.rescan import enrich_source_metadata
            from ..utils.stable_ids import stable_id

            repo = self.repository or default_repository
            url = params.get("url")
            if not url:
                raise TypeError("Parameter 'url' is required.")

            cleaned_url = str(url).strip()
            title = params.get("title") or cleaned_url
            canonical_key = canonical_source_cache_key(cleaned_url) or cleaned_url.lower()
            source_id = params.get("id") or stable_id("source", canonical_key)
            tags = params.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]

            source = SavedSource(
                id=source_id,
                url=cleaned_url,
                title=str(title).strip(),
                platform=params.get("platform"),
                category=params.get("category"),
                author=params.get("author"),
                thumbnail_url=params.get("thumbnail_url"),
                tags=tags,
                is_favorite=bool(params.get("is_favorite", False)),
                last_scanned_at=params.get("last_scanned_at"),
                last_item_count=params.get("last_item_count", 0),
            )
            explicit_thumb = bool(
                isinstance(params.get("thumbnail_url"), str)
                and params.get("thumbnail_url", "").strip()
            )
            source = enrich_source_metadata(
                source,
                repository=repo,
                fetch_remote=False,
                preserve_thumbnail=explicit_thumb,
            )
            existing = repo.get_source_by_url(source.url) or repo.get_source(source.id)
            thumb_changed = False
            if existing is not None:
                if existing.id != source.id:
                    source.id = existing.id
                source.tags = list(dict.fromkeys([*(existing.tags or []), *(source.tags or [])]))
                if "is_favorite" not in params:
                    source.is_favorite = existing.is_favorite
                source.created_at = existing.created_at
                if not source.last_scanned_at:
                    source.last_scanned_at = existing.last_scanned_at
                source.last_item_count = max(
                    int(source.last_item_count or 0),
                    int(existing.last_item_count or 0),
                )
                if not source.thumbnail_url and existing.thumbnail_url:
                    source.thumbnail_url = existing.thumbnail_url
                if (
                    explicit_thumb
                    and source.thumbnail_url
                    and source.thumbnail_url != existing.thumbnail_url
                ):
                    thumb_changed = True
                    invalidate_cached_avatar(source.url)
                    if existing.url != source.url:
                        invalidate_cached_avatar(existing.url)
                    source.cached_avatar_path = None
            elif explicit_thumb and source.thumbnail_url:
                thumb_changed = True
                invalidate_cached_avatar(source.url)
                source.cached_avatar_path = None

            if not thumb_changed and not source.cached_avatar_path:
                source.cached_avatar_path = get_cached_avatar_path(
                    source.url,
                    expected_remote_url=source.thumbnail_url,
                    strict_remote=bool(source.thumbnail_url),
                )

            cached_path = source.cached_avatar_path
            saved = repo.save_source(source)
            if cached_path and not saved.cached_avatar_path:
                saved.cached_avatar_path = cached_path

            payload = saved.model_dump()
            _emit_source_updated(payload)
            worker = cache_avatar_image_async(
                saved,
                saved.thumbnail_url,
                force_refresh=thumb_changed or explicit_thumb,
                repository=repo,
            )
            if explicit_thumb and worker is not None:
                worker.join(timeout=0.35)
                cached_now = get_cached_avatar_path(
                    saved.url,
                    expected_remote_url=saved.thumbnail_url,
                    strict_remote=bool(saved.thumbnail_url),
                )
                if cached_now:
                    saved.cached_avatar_path = cached_now
                    payload = saved.model_dump()
            return {"source": payload}

        def get_saved_sources_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..sources.avatars import get_cached_avatar_path, prefetch_missing_avatars_async
            from ..sources.rescan import (
                _is_usable_avatar_url,
                enrich_source_metadata,
                repair_saved_facebook_sources,
            )

            repo = self.repository or default_repository
            repair_saved_facebook_sources(repo, fetch_remote=False)
            tag = params.get("tag")
            sources = repo.list_saved_sources(tag=tag)
            repaired: list[Any] = []
            for s in sources:
                needs_repair = (
                    not _is_usable_avatar_url(s.thumbnail_url)
                    or not s.author
                    or s.author.strip().lower() in ("gallery", "unknown")
                )
                if needs_repair:
                    before = (s.thumbnail_url, s.author, s.title, s.platform)
                    enrich_source_metadata(s, repository=repo, fetch_remote=False)
                    if (s.thumbnail_url, s.author, s.title, s.platform) != before:
                        try:
                            s = repo.save_source(s)
                        except Exception:
                            pass
                if not s.cached_avatar_path:
                    s.cached_avatar_path = get_cached_avatar_path(s.url)
                repaired.append(s)
            prefetch_missing_avatars_async(repaired, max_count=80, repository=repo)
            return {"sources": [s.model_dump() for s in repaired], "count": len(repaired)}

        def get_source_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..sources.avatars import get_cached_avatar_path

            repo = self.repository or default_repository
            source_id = params.get("source_id")
            url = params.get("url")
            if source_id:
                s = repo.get_source(str(source_id))
            elif url:
                s = repo.get_source_by_url(str(url))
            else:
                raise TypeError("Parameter 'source_id' or 'url' is required.")
            if s is not None and not s.cached_avatar_path:
                s.cached_avatar_path = get_cached_avatar_path(s.url)
            return {"source": s.model_dump() if s else None}

        def refresh_source_avatar_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..sources.avatars import _emit_source_updated
            from ..sources.rescan import refresh_source_avatar

            repo = self.repository or default_repository
            source_id = params.get("source_id")
            if not source_id:
                raise TypeError("Parameter 'source_id' is required.")
            refreshed = refresh_source_avatar(str(source_id), repository=repo)
            if refreshed is None:
                return {"source": None}
            payload = refreshed.model_dump()
            _emit_source_updated(payload)
            return {"source": payload}

        def get_database_backup_info_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..db.backup import get_backup_info

            _ = params
            repo = self.repository or default_repository
            return get_backup_info(repository=repo)

        def export_database_backup_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..db.backup import export_portable_backup

            file_path = params.get("file_path")
            if not file_path:
                raise TypeError("Parameter 'file_path' is required.")
            repo = self.repository or default_repository
            return export_portable_backup(
                str(file_path),
                repository=repo,
                include_manifest_cache=bool(params.get("include_manifest_cache", True)),
                include_scan_history=bool(params.get("include_scan_history", True)),
            )

        def import_database_backup_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..db.backup import import_portable_backup

            file_path = params.get("file_path")
            if not file_path:
                raise TypeError("Parameter 'file_path' is required.")
            mode = str(params.get("mode") or "merge")
            repo = self.repository or default_repository
            result = import_portable_backup(str(file_path), repository=repo, mode=mode)
            try:
                from ..downloader import default_download_manager, default_throttler

                default_download_manager.set_concurrency(default_config.max_concurrent_downloads)
                default_download_manager.set_per_host_concurrency(
                    default_config.max_downloads_per_host
                )
                default_throttler.set_speed_limit(default_config.max_download_speed_kbps)
            except Exception:
                pass
            return result

        def delete_saved_source_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            source_id = params.get("source_id")
            if not source_id:
                raise TypeError("Parameter 'source_id' is required.")
            deleted = repo.delete_saved_source(str(source_id))
            return {"deleted": deleted, "source_id": source_id}

        def set_source_favorite_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..sources.avatars import get_cached_avatar_path

            repo = self.repository or default_repository
            source_id = params.get("source_id")
            if not source_id:
                raise TypeError("Parameter 'source_id' is required.")
            is_favorite = bool(params.get("is_favorite", False))
            updated = repo.set_source_favorite(str(source_id), is_favorite)
            if updated is not None and not updated.cached_avatar_path:
                updated.cached_avatar_path = get_cached_avatar_path(updated.url)
            return {"source": updated.model_dump() if updated else None}

        def clear_favorite_cache_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            url = params.get("url")
            if not url or not isinstance(url, str):
                raise TypeError("Parameter 'url' is required and must be a string.")
            cleared = repo.clear_favorite_cache(url)
            return {"cleared": cleared, "url": url}

        def list_source_collections_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            _ = params
            repo = self.repository or default_repository
            collections = repo.list_source_collections()
            return {
                "collections": [c.model_dump() for c in collections],
                "count": len(collections),
            }

        def create_source_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            name = params.get("name")
            if not name or not isinstance(name, str):
                raise TypeError("Parameter 'name' is required and must be a string.")
            source_ids = params.get("source_ids") or []
            if not isinstance(source_ids, list):
                raise TypeError("Parameter 'source_ids' must be a list of strings.")
            color = params.get("color")
            parent_id = params.get("parent_id")
            child_ids = params.get("child_ids") or []
            if not isinstance(child_ids, list):
                raise TypeError("Parameter 'child_ids' must be a list of strings.")
            merge_if_exists = bool(params.get("merge_if_exists", False))
            created = repo.create_source_collection(
                name=name,
                source_ids=[str(sid) for sid in source_ids],
                color=color if isinstance(color, str) else None,
                parent_id=str(parent_id) if parent_id else None,
                child_ids=[str(cid) for cid in child_ids],
                merge_if_exists=merge_if_exists,
            )
            return {"collection": created.model_dump()}

        def update_source_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            collection_id = params.get("collection_id")
            if not collection_id:
                raise TypeError("Parameter 'collection_id' is required.")
            name = params.get("name")
            has_color = "color" in params
            color = params.get("color")
            has_parent = "parent_id" in params
            parent_id = params.get("parent_id")
            source_ids = params.get("source_ids")
            normalized_source_ids = (
                [str(sid) for sid in source_ids] if isinstance(source_ids, list) else None
            )
            child_ids = params.get("child_ids")
            normalized_child_ids = (
                [str(cid) for cid in child_ids] if isinstance(child_ids, list) else None
            )
            updated = repo.update_source_collection(
                str(collection_id),
                name=str(name) if name is not None else None,
                color=color if isinstance(color, str) else None,
                update_color=has_color,
                parent_id=str(parent_id) if parent_id else None,
                update_parent=has_parent,
                source_ids=normalized_source_ids,
                child_ids=normalized_child_ids,
            )
            return {"collection": updated.model_dump() if updated else None}

        def add_sources_to_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            collection_id = params.get("collection_id")
            source_ids = params.get("source_ids")
            if not collection_id:
                raise TypeError("Parameter 'collection_id' is required.")
            if not isinstance(source_ids, list):
                raise TypeError("Parameter 'source_ids' must be a list of strings.")
            updated = repo.add_sources_to_collection(
                str(collection_id), [str(sid) for sid in source_ids]
            )
            return {"collection": updated.model_dump() if updated else None}

        def remove_sources_from_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            collection_id = params.get("collection_id")
            source_ids = params.get("source_ids")
            if not collection_id:
                raise TypeError("Parameter 'collection_id' is required.")
            if not isinstance(source_ids, list):
                raise TypeError("Parameter 'source_ids' must be a list of strings.")
            updated = repo.remove_sources_from_collection(
                str(collection_id), [str(sid) for sid in source_ids]
            )
            return {"collection": updated.model_dump() if updated else None}

        def delete_source_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository

            repo = self.repository or default_repository
            collection_id = params.get("collection_id")
            if not collection_id:
                raise TypeError("Parameter 'collection_id' is required.")
            deleted = repo.delete_source_collection(str(collection_id))
            return {"deleted": deleted, "collection_id": str(collection_id)}

        def rescan_source_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..sources.rescan import incremental_rescan_source

            repo = self.repository or default_repository
            source_id = params.get("source_id")
            if not source_id:
                raise TypeError("Parameter 'source_id' is required.")

            result = incremental_rescan_source(str(source_id), repository=repo)
            return {"result": result.model_dump()}

        def rescan_all_sources_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..db import default_repository
            from ..sources.rescan import rescan_all_sources

            repo = self.repository or default_repository
            tag = params.get("tag")
            summary = rescan_all_sources(repository=repo, tag=tag)
            return {"summary": summary.model_dump()}

        def scan_download_library_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader.library import scan_download_library

            base_dir = params.get("base_dir")
            return scan_download_library(base_dir)

        def delete_library_file_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..core.config import default_config
            from ..db import default_repository
            from ..downloader.library import purge_deleted_db_records, remove_files
            from ..utils.paths import validate_destination_path

            file_path_str = params.get("file_path")
            if not file_path_str or not isinstance(file_path_str, str):
                raise TypeError("Parameter 'file_path' is required and must be a string.")

            target = validate_destination_path(
                Path(file_path_str), default_config.download_dir
            )
            deleted = False
            if target.exists() and target.is_file():
                target.unlink()
                deleted = True
            removed_entries: list[dict[str, Any]] = []
            remove_files([target], removed_entries_out=removed_entries)

            repo = self.repository or default_repository
            purge_deleted_db_records(repo, [target], removed_entries)
            return {"deleted": deleted, "file_path": str(target)}

        def delete_library_files_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..core.config import default_config
            from ..db import default_repository
            from ..downloader.library import (
                purge_deleted_db_records,
                remove_files,
                unskip_entry_by_id,
            )
            from ..utils.paths import validate_destination_path

            raw_paths = params.get("file_paths") or []
            raw_skipped = params.get("skipped_entries") or []
            raw_identities = params.get("file_identities") or []
            if (
                not isinstance(raw_paths, list)
                or not isinstance(raw_skipped, list)
                or not isinstance(raw_identities, list)
            ):
                raise TypeError(
                    "Parameters 'file_paths', 'skipped_entries', and 'file_identities' "
                    "must be lists."
                )

            validated_targets: list[Path] = []
            deleted_files = 0
            for raw_p in raw_paths:
                if not raw_p or not isinstance(raw_p, str):
                    continue
                target = validate_destination_path(Path(raw_p), default_config.download_dir)
                if target.exists() and target.is_file():
                    target.unlink()
                    deleted_files += 1
                validated_targets.append(target)

            identities_by_dir: dict[Path, set[str]] = {}
            for entry in raw_identities:
                if not isinstance(entry, dict):
                    continue
                folder_str = entry.get("folder_path")
                identity = entry.get("identity")
                if not folder_str or not identity:
                    continue
                folder = validate_destination_path(
                    Path(str(folder_str)), default_config.download_dir
                )
                identities_by_dir.setdefault(folder, set()).add(str(identity))

            removed_entries: list[dict[str, Any]] = []
            manifest_removed = (
                remove_files(
                    validated_targets,
                    identities_by_dir=identities_by_dir,
                    removed_entries_out=removed_entries,
                )
                if (validated_targets or identities_by_dir)
                else 0
            )

            if validated_targets or removed_entries:
                repo = self.repository or default_repository
                purge_deleted_db_records(repo, validated_targets, removed_entries)

            skipped_removed = 0
            for entry in raw_skipped:
                if not isinstance(entry, dict):
                    continue
                folder_str = entry.get("folder_path")
                identity = entry.get("identity")
                if not folder_str or not identity:
                    continue
                folder = validate_destination_path(
                    Path(str(folder_str)), default_config.download_dir
                )
                if unskip_entry_by_id(folder, str(identity)):
                    skipped_removed += 1

            return {
                "deleted_files": deleted_files,
                "manifest_removed": manifest_removed,
                "skipped_removed": skipped_removed,
            }

        def unskip_library_entry_handler(params: dict[str, Any]) -> dict[str, Any]:
            from pathlib import Path

            from ..core.config import default_config
            from ..downloader.library import unskip_entry_by_id
            from ..utils.paths import validate_destination_path

            folder_path_str = params.get("folder_path")
            identity = params.get("identity")
            if not folder_path_str or not isinstance(folder_path_str, str):
                raise TypeError("Parameter 'folder_path' is required and must be a string.")
            if not identity or not isinstance(identity, str):
                raise TypeError("Parameter 'identity' is required and must be a string.")

            folder = validate_destination_path(
                Path(folder_path_str), default_config.download_dir
            )
            removed = unskip_entry_by_id(folder, identity)
            return {"removed": removed, "identity": identity}

        def delete_library_user_folder_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader.library import delete_user_folder

            user_folder_path = params.get("user_folder_path")
            if not user_folder_path or not isinstance(user_folder_path, str):
                raise TypeError("Parameter 'user_folder_path' is required and must be a string.")
            repo = self.repository
            return delete_user_folder(user_folder_path, repository=repo)

        def merge_library_user_folders_handler(params: dict[str, Any]) -> dict[str, Any]:
            from ..downloader.library import merge_user_folders

            user_folder_paths = params.get("user_folder_paths")
            target_username = params.get("target_username")
            if not isinstance(user_folder_paths, list) or len(user_folder_paths) < 2:
                raise TypeError("Parameter 'user_folder_paths' must contain at least 2 paths.")
            if not target_username or not isinstance(target_username, str):
                raise TypeError("Parameter 'target_username' is required and must be a string.")
            repo = self.repository
            return merge_user_folders(user_folder_paths, target_username, repository=repo)

        self.register("ping", ping_handler)
        self.register("get_version", version_handler)
        self.register("get_system_info", system_info_handler)
        self.register("echo", echo_handler)
        self.register("classify_url", classify_url_handler)
        self.register("extract_video", extract_video_handler)
        self.register("extract_gallery", extract_gallery_handler)
        self.register("get_scan_history", get_scan_history_handler)
        self.register("get_scan_items", get_scan_items_handler)
        self.register("clear_scan_history", clear_scan_history_handler)
        self.register("delete_scan", delete_scan_handler)
        self.register("start_scan", start_scan_handler)
        self.register("cancel_scan", cancel_scan_handler)
        self.register("get_scan_status", get_scan_status_handler)
        self.register("list_scan_jobs", list_scan_jobs_handler)
        self.register("get_scan_posts", get_scan_posts_handler)
        self.register("skip_media_items", skip_media_items_handler)
        self.register("unskip_media_items", unskip_media_items_handler)
        self.register("get_source_album_rules", get_source_album_rules_handler)
        self.register("set_source_album_rule", set_source_album_rule_handler)
        self.register("get_library_stats", get_library_stats_handler)
        self.register("get_provider_capabilities", get_provider_capabilities_handler)
        self.register("save_media_item", save_media_item_handler)
        self.register("get_saved_media", get_saved_media_handler)
        self.register("query_saved_media", query_saved_media_handler)
        self.register("toggle_save_media", toggle_save_media_handler)
        self.register("toggle_save_post", toggle_save_post_handler)
        self.register("delete_media_item", delete_media_item_handler)
        self.register("export_media_metadata", export_media_metadata_handler)
        self.register("delete_downloaded_media", delete_downloaded_media_handler)
        self.register("start_download", start_download_handler)
        self.register("cancel_download", cancel_download_handler)
        self.register("get_download_tasks", get_download_tasks_handler)
        self.register("start_batch_download", start_batch_download_handler)
        self.register("pause_download", pause_download_handler)
        self.register("resume_download", resume_download_handler)
        self.register("pause_all_downloads", pause_all_downloads_handler)
        self.register("resume_all_downloads", resume_all_downloads_handler)
        self.register("retry_download", retry_download_handler)
        self.register("retry_all_downloads", retry_all_downloads_handler)
        self.register("cancel_all_downloads", cancel_all_downloads_handler)
        self.register("clear_completed_downloads", clear_completed_downloads_handler)
        self.register("set_download_concurrency", set_download_concurrency_handler)
        self.register("set_speed_limit", set_speed_limit_handler)
        self.register("get_speed_limit", get_speed_limit_handler)
        self.register("get_download_queue_state", get_download_queue_state_handler)
        self.register("recover_interrupted_tasks", recover_interrupted_tasks_handler)
        self.register("get_ffmpeg_info", get_ffmpeg_info_handler)
        self.register("inspect_media", inspect_media_handler)
        self.register("merge_streams", merge_streams_handler)
        self.register("convert_format", convert_format_handler)
        self.register("generate_thumbnail", generate_thumbnail_handler)
        self.register("prepare_playable_preview", prepare_playable_preview_handler)
        self.register("get_preferences", get_preferences_handler)
        self.register("update_preferences", update_preferences_handler)
        self.register("reset_preferences", reset_preferences_handler)
        self.register("list_supported_browsers", list_supported_browsers_handler)
        self.register("import_browser_cookies", import_browser_cookies_handler)
        self.register("save_cookies_text", save_cookies_text_handler)
        self.register("import_cookies_file", import_cookies_file_handler)
        self.register("list_cookie_profiles", list_cookie_profiles_handler)
        self.register("delete_cookie_profile", delete_cookie_profile_handler)
        self.register("get_domain_headers", get_domain_headers_handler)
        self.register("set_domain_headers", set_domain_headers_handler)
        self.register("delete_domain_headers", delete_domain_headers_handler)
        self.register("get_cookie_header", get_cookie_header_handler)
        self.register("fetch_preview_range", fetch_preview_range_handler)
        self.register("save_source", save_source_handler)
        self.register("get_saved_sources", get_saved_sources_handler)
        self.register("get_source", get_source_handler)
        self.register("delete_saved_source", delete_saved_source_handler)
        self.register("set_source_favorite", set_source_favorite_handler)
        self.register("clear_favorite_cache", clear_favorite_cache_handler)
        self.register("list_source_collections", list_source_collections_handler)
        self.register("create_source_collection", create_source_collection_handler)
        self.register("update_source_collection", update_source_collection_handler)
        self.register("add_sources_to_collection", add_sources_to_collection_handler)
        self.register("remove_sources_from_collection", remove_sources_from_collection_handler)
        self.register("delete_source_collection", delete_source_collection_handler)
        self.register("rescan_source", rescan_source_handler)
        self.register("rescan_all_sources", rescan_all_sources_handler)
        self.register("refresh_source_avatar", refresh_source_avatar_handler)
        self.register("get_database_backup_info", get_database_backup_info_handler)
        self.register("export_database_backup", export_database_backup_handler)
        self.register("import_database_backup", import_database_backup_handler)
        self.register("scan_download_library", scan_download_library_handler)
        self.register("delete_library_file", delete_library_file_handler)
        self.register("delete_library_files", delete_library_files_handler)
        self.register("unskip_library_entry", unskip_library_entry_handler)
        self.register("delete_library_user_folder", delete_library_user_folder_handler)
        self.register("merge_library_user_folders", merge_library_user_folders_handler)

        from ..smart_collections.rpc import register_smart_collections_handlers

        register_smart_collections_handlers(self)

