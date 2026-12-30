"""Unified Smart Collections scan, incremental detection, review, and recovery coordinator."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..utils.stable_ids import stable_id
from .analyzer import (
    analyze_images_batch,
    detect_duplicates,
    enumerate_media_files,
    hash_files_batch,
)
from .manifests import (
    discover_and_restore_collections_from_root,
    restore_collection_from_dir,
    sync_collection_manifests,
)
from .models import (
    SC_ALGO_VERSION,
    SC_MANIFEST_SCHEMA_VERSION,
    SmartCollectionItem,
    SmartCollectionSummary,
    SmartDuplicateGroup,
    SmartDuplicateMember,
    SmartMediaAsset,
    SmartMediaFingerprint,
    SmartReviewDecision,
    SmartScanSession,
    StorageMode,
)
from .recovery import (
    execute_storage_recovery,
    import_unique_or_keeper_asset,
    plan_storage_recovery,
    restore_quarantine_operation,
    safe_replace_collection_item,
)
from .repository import SmartCollectionsRepository
from .storage import resolve_safe_relative, sanitize_collection_file_prefix
from .video_analyzer import VideoProcessRegistry, analyze_videos_batch

logger = get_logger("smart_collections.manager")

_PROGRESS_MIN_INTERVAL_SEC = 0.12
_IMAGE_BATCH_CHUNK = 128


@dataclass
class _ActiveScanRuntime:
    scan_id: str
    collection_id: str
    cancel_event: threading.Event = field(default_factory=threading.Event)
    pause_event: threading.Event = field(default_factory=threading.Event)
    video_registry: VideoProcessRegistry = field(default_factory=VideoProcessRegistry)
    thread: threading.Thread | None = None


def _norm_pair(a: str, b: str) -> str:
    return f"{a}::{b}" if a <= b else f"{b}::{a}"


def _collect_skipped_library_rel_paths(
    download_dir: Path,
    linked_sources: list[Any],
) -> set[str]:
    """Read ``xakumedia-library.json`` manifests in linked folders to ignore skipped files."""
    from ..downloader.library import MANIFEST_FILENAME

    skipped_rels: set[str] = set()
    base = download_dir.resolve()
    candidate_dirs: list[Path] = []
    for src in linked_sources:
        rel_path = getattr(src, "relative_path", None) or (
            src.get("relative_path") if isinstance(src, dict) else ""
        )
        if not rel_path:
            continue
        src_dir = base.joinpath(*Path(str(rel_path)).parts)
        if not src_dir.is_dir():
            continue
        candidate_dirs.append(src_dir)
        for sub in ("images", "videos"):
            sub_dir = src_dir / sub
            if sub_dir.is_dir():
                candidate_dirs.append(sub_dir)
        # Also include any immediate child subdirectories containing manifests
        try:
            for child in src_dir.iterdir():
                if (
                    child.is_dir()
                    and not child.is_symlink()
                    and child.name not in ("images", "videos")
                ):
                    candidate_dirs.append(child)
        except OSError:
            pass

    seen_dirs: set[Path] = set()
    for d in candidate_dirs:
        if d in seen_dirs:
            continue
        seen_dirs.add(d)
        mf = d / MANIFEST_FILENAME
        if not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        items = data.get("items")
        if not isinstance(items, dict):
            continue
        for entry in items.values():
            if not isinstance(entry, dict):
                continue
            if str(entry.get("status") or "").lower() != "skipped":
                continue
            fname = str(entry.get("filename") or "").strip()
            fpath = str(entry.get("file_path") or "").strip()
            if fname:
                try:
                    rel = (d / fname).resolve().relative_to(base).as_posix()
                    skipped_rels.add(rel.lower())
                except Exception:
                    pass
            if fpath:
                try:
                    p = Path(fpath)
                    rel2 = (
                        p.resolve().relative_to(base).as_posix()
                        if p.is_absolute()
                        else fpath.replace("\\", "/")
                    )
                    skipped_rels.add(rel2.lower())
                except Exception:
                    pass
    return skipped_rels


def _fp_is_reusable(
    existing_asset: SmartMediaAsset | None,
    existing_fp: SmartMediaFingerprint | None,
    *,
    file_size: int,
    mtime_ns: int,
) -> bool:
    if existing_asset is None or existing_fp is None:
        return False
    if existing_asset.analysis_status != "ok":
        return False
    if existing_fp.algo_version != SC_ALGO_VERSION:
        return False
    if not existing_fp.exact_blake3:
        return False
    return existing_asset.file_size == file_size and existing_asset.mtime_ns == mtime_ns


class SmartCollectionsManager:
    """High-level coordinator owning Smart Collections scans, review decisions, and storage."""

    def __init__(
        self,
        repository: SmartCollectionsRepository | None = None,
        *,
        download_dir: Path | None = None,
        notify_callback: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.repo = repository or SmartCollectionsRepository()
        self._explicit_download_dir = Path(download_dir) if download_dir else None
        self.notify_callback = notify_callback
        self._lock = threading.Lock()
        self._active_scans: dict[str, _ActiveScanRuntime] = {}
        self._last_emit_at: dict[str, float] = {}

    @property
    def download_dir(self) -> Path:
        return self._explicit_download_dir or default_config.download_dir

    def set_notify_callback(self, cb: Callable[[str, dict[str, Any]], None] | None) -> None:
        self.notify_callback = cb

    def _emit_progress(self, session: SmartScanSession, *, force: bool = False) -> None:
        if self.notify_callback is None:
            return
        now = time.monotonic()
        with self._lock:
            prev = self._last_emit_at.get(session.collection_id, 0.0)
            if not force and (now - prev) < _PROGRESS_MIN_INTERVAL_SEC:
                return
            self._last_emit_at[session.collection_id] = now
        try:
            self.notify_callback("smart_collections:progress", session.model_dump())
        except Exception as exc:
            logger.debug(f"Failed emitting Smart Collections progress: {exc}")

    # ------------------------------------------------------------------
    # Collection CRUD & Discovery
    # ------------------------------------------------------------------
    def list_collections(self) -> list[dict[str, Any]]:
        return [c.model_dump() for c in self.repo.list_collections(download_dir=self.download_dir)]

    def get_collection(self, collection_id: str) -> dict[str, Any] | None:
        col = self.repo.get_collection(collection_id, download_dir=self.download_dir)
        return col.model_dump() if col else None

    def create_collection(
        self,
        *,
        name: str,
        source_folders: list[dict[str, str]],
        storage_mode: StorageMode = "hardlink",
        category: str | None = None,
    ) -> dict[str, Any]:
        col = self.repo.create_collection(
            name=name,
            category=category,
            source_folders=source_folders,
            storage_mode=storage_mode,
            download_dir=self.download_dir,
        )
        sync_collection_manifests(col.id, self.repo, download_dir=self.download_dir)
        return col.model_dump()

    def update_sources(
        self,
        collection_id: str,
        *,
        add_sources: list[dict[str, str]] | None = None,
        remove_source_ids: list[str] | None = None,
        relink_map: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, Any] | None:
        col = self.repo.update_collection_sources(
            collection_id,
            add_sources=add_sources,
            remove_source_ids=remove_source_ids,
            relink_map=relink_map,
            download_dir=self.download_dir,
        )
        if col is None:
            return None
        sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
        return col.model_dump()

    def rename_collection(self, collection_id: str, new_name: str) -> dict[str, Any] | None:
        col = self.repo.rename_collection(
            collection_id,
            new_name,
            download_dir=self.download_dir,
        )
        if col is None:
            return None
        sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
        return col.model_dump()

    def update_settings(
        self,
        collection_id: str,
        *,
        storage_mode: StorageMode | None = None,
        category: str | None = None,
        clear_category: bool = False,
        thumbnail_path: str | None = None,
    ) -> dict[str, Any] | None:
        _ = thumbnail_path
        col = self.repo.update_collection_settings(
            collection_id,
            storage_mode=storage_mode,
            category=category,
            clear_category=clear_category,
            download_dir=self.download_dir,
        )
        if col is None:
            return None
        sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
        return col.model_dump()

    def list_categories(self) -> list[dict[str, Any]]:
        return [c.model_dump() for c in self.repo.list_categories()]

    def create_category(self, name: str) -> dict[str, Any]:
        return self.repo.create_category(name).model_dump()

    def rename_category(self, old_name: str, new_name: str) -> dict[str, Any]:
        cat = self.repo.rename_category(old_name, new_name)
        for col in self.repo.list_collections(download_dir=self.download_dir):
            if col.category and col.category.strip().lower() == cat.name.strip().lower():
                sync_collection_manifests(col.id, self.repo, download_dir=self.download_dir)
        return cat.model_dump()

    def delete_category(self, name: str) -> dict[str, Any]:
        res = self.repo.delete_category(name)
        for cid in res.get("affected_collections", []):
            try:
                sync_collection_manifests(cid, self.repo, download_dir=self.download_dir)
            except Exception:
                pass
        return res

    def delete_collection(
        self, collection_id: str, *, delete_files: bool = False
    ) -> dict[str, Any]:
        with self._lock:
            rt = self._active_scans.get(collection_id)
            if rt is not None:
                rt.cancel_event.set()
                rt.video_registry.terminate_all()
        return self.repo.delete_collection(
            collection_id,
            delete_collection_files=delete_files,
            download_dir=self.download_dir,
        )

    def discover_collections_from_root(self) -> list[dict[str, Any]]:
        discover_and_restore_collections_from_root(
            self.repo,
            download_dir=self.download_dir,
        )
        return self.list_collections()

    def rebuild_collection_from_manifest(self, folder_path: str) -> dict[str, Any] | None:
        res = restore_collection_from_dir(
            Path(folder_path),
            self.repo,
            download_dir=self.download_dir,
        )
        col_id = res.get("collection_id") if isinstance(res, dict) else None
        return self.get_collection(str(col_id)) if col_id else None

    def sync_manifests(self, collection_id: str) -> dict[str, Any]:
        return sync_collection_manifests(
            collection_id,
            self.repo,
            download_dir=self.download_dir,
        )

    # ------------------------------------------------------------------
    # Scan Lifecycle & Execution
    # ------------------------------------------------------------------
    def start_scan(
        self,
        collection_id: str,
        *,
        retry_failed_only: bool = False,
        force_reanalyze: bool = False,
        rescan_all: bool = False,
        background: bool = True,
    ) -> dict[str, Any]:
        col = self.repo.get_collection(collection_id, download_dir=self.download_dir)
        if col is None:
            raise ValueError(f"Smart Collection '{collection_id}' not found.")

        effective_rescan_all = bool(rescan_all or force_reanalyze)

        with self._lock:
            existing_rt = self._active_scans.get(collection_id)
            if existing_rt is not None and existing_rt.thread and existing_rt.thread.is_alive():
                raise RuntimeError("A scan is already running for this collection.")

            existing_items = self.repo.list_collection_items(collection_id, status="approved")
            is_initial = not existing_items and col.last_scan_at is None
            if effective_rescan_all and not is_initial:
                scan_type: Any = "rescan"
            else:
                scan_type = "initial" if is_initial else "incremental"
            scan_id = f"scscan_{uuid.uuid4().hex[:12]}"
            session = SmartScanSession(
                id=scan_id,
                collection_id=collection_id,
                scan_type=scan_type,
                status="running",
                phase="enumerating",
            )
            self.repo.save_scan_session(session)
            rt = _ActiveScanRuntime(scan_id=scan_id, collection_id=collection_id)
            self._active_scans[collection_id] = rt

        self._emit_progress(session, force=True)

        if not background:
            final_session = self._run_scan_sync(
                col,
                session,
                rt,
                retry_failed_only=retry_failed_only,
                force_reanalyze=force_reanalyze,
                rescan_all=effective_rescan_all,
            )
            return final_session.model_dump()

        thread = threading.Thread(
            target=self._run_scan_sync,
            args=(col, session, rt),
            kwargs={
                "retry_failed_only": retry_failed_only,
                "force_reanalyze": force_reanalyze,
                "rescan_all": effective_rescan_all,
            },
            name=f"sc-scan-{collection_id[:8]}",
            daemon=True,
        )
        rt.thread = thread
        thread.start()
        return session.model_dump()

    def pause_scan(self, collection_id: str) -> dict[str, Any] | None:
        with self._lock:
            rt = self._active_scans.get(collection_id)
            if rt is None:
                return None
            rt.pause_event.set()
        latest = self.repo.get_latest_scan_session(collection_id)
        if latest:
            latest.status = "paused"
            latest.phase = "paused"
            self.repo.save_scan_session(latest)
            self._emit_progress(latest, force=True)
            return latest.model_dump()
        return None

    def resume_scan(self, collection_id: str) -> dict[str, Any] | None:
        with self._lock:
            rt = self._active_scans.get(collection_id)
            if rt is None:
                return None
            rt.pause_event.clear()
        latest = self.repo.get_latest_scan_session(collection_id)
        if latest:
            latest.status = "running"
            latest.phase = "analyzing"
            self.repo.save_scan_session(latest)
            self._emit_progress(latest, force=True)
            return latest.model_dump()
        return None

    def cancel_scan(self, collection_id: str) -> dict[str, Any] | None:
        with self._lock:
            rt = self._active_scans.get(collection_id)
            if rt is None:
                return None
            rt.cancel_event.set()
            rt.pause_event.clear()
            rt.video_registry.terminate_all()
        latest = self.repo.get_latest_scan_session(collection_id)
        if latest:
            latest.status = "cancelling"
            self._emit_progress(latest, force=True)
            return latest.model_dump()
        return None

    def get_scan_status(self, collection_id: str) -> dict[str, Any] | None:
        session = self.repo.get_latest_scan_session(collection_id)
        return session.model_dump() if session else None

    def shutdown(self) -> None:
        """Cleanly abort active scans and kill any spawned FFmpeg processes on app shutdown."""
        with self._lock:
            runtimes = list(self._active_scans.values())
        for rt in runtimes:
            rt.cancel_event.set()
            rt.pause_event.clear()
            rt.video_registry.terminate_all()
        for rt in runtimes:
            if rt.thread and rt.thread.is_alive():
                rt.thread.join(timeout=3.0)

    def _wait_if_paused(self, rt: _ActiveScanRuntime, session: SmartScanSession) -> bool:
        """Block while paused; return True if cancelled."""
        while rt.pause_event.is_set():
            if rt.cancel_event.is_set():
                return True
            if session.status != "paused":
                session.status = "paused"
                session.phase = "paused"
                self.repo.save_scan_session(session)
                self._emit_progress(session, force=True)
            time.sleep(0.15)
        if session.status == "paused" and not rt.cancel_event.is_set():
            session.status = "running"
        return rt.cancel_event.is_set()

    def _run_scan_sync(
        self,
        col: SmartCollectionSummary,
        session: SmartScanSession,
        rt: _ActiveScanRuntime,
        *,
        retry_failed_only: bool = False,
        force_reanalyze: bool = False,
        rescan_all: bool = False,
    ) -> SmartScanSession:
        t0 = time.monotonic()
        base_dl = self.download_dir
        col_id = col.id

        def _update_elapsed() -> None:
            session.elapsed_seconds = round(time.monotonic() - t0, 2)
            done_work = session.reused_fingerprints + session.newly_analyzed + session.failed_files
            if done_work > 0 and session.remaining_files > 0 and session.newly_analyzed > 0:
                rate = session.newly_analyzed / max(session.elapsed_seconds, 0.25)
                if rate > 0.05:
                    session.eta_seconds = round(session.remaining_files / rate, 1)
            else:
                session.eta_seconds = None

        try:
            # 1. Enumerate linked source folders + existing collection folder cleanly in Rust
            source_specs = [
                {
                    "source_id": s.id,
                    "platform": s.platform,
                    "relative_path": s.relative_path,
                }
                for s in col.linked_sources
                if s.status == "active"
            ]
            col_rel_dir = f"Collections/{col.folder_name}"

            # Validate active vs missing sources and exclude manifest-skipped items
            refreshed_sources: list[tuple[str, int, int, str]] = []
            raw_scanned = enumerate_media_files(base_dl, source_specs, col_rel_dir)
            skipped_rels = _collect_skipped_library_rel_paths(base_dl, col.linked_sources)
            scanned = [
                entry
                for entry in raw_scanned
                if not (
                    entry.get("origin") == "source"
                    and str(entry.get("relative_path") or "").lower() in skipped_rels
                )
            ]

            src_counts: dict[str, tuple[int, int]] = {}
            for entry in scanned:
                sid = entry.get("source_id")
                if sid:
                    c, b = src_counts.get(sid, (0, 0))
                    src_counts[sid] = (c + 1, b + int(entry.get("file_size") or 0))
            for s in col.linked_sources:
                src_abs = (base_dl / s.relative_path).resolve()
                st_str = "active" if src_abs.is_dir() else "missing"
                c, b = src_counts.get(s.id, (0, 0))
                refreshed_sources.append((s.id, c, b, st_str))
            self.repo.update_source_stats(col_id, refreshed_sources)

            existing_assets_list = self.repo.list_assets(col_id, include_missing=True)
            existing_by_rel = {a.relative_path: a for a in existing_assets_list}
            existing_fps_map = self.repo.get_fingerprints_map(col_id)

            # Build lookup by exact_blake3 for zero-decode reuse on renamed/moved files
            # (only reuse fingerprints built with the current algorithm version!)
            fp_by_exact: dict[str, tuple[SmartMediaAsset, SmartMediaFingerprint]] = {}
            for ea in existing_assets_list:
                efp = existing_fps_map.get(ea.id)
                if (
                    efp
                    and efp.exact_blake3
                    and efp.algo_version == SC_ALGO_VERSION
                    and ea.analysis_status == "ok"
                ):
                    fp_by_exact.setdefault(efp.exact_blake3, (ea, efp))

            present_keys = {(str(e["origin"]), str(e["relative_path"])) for e in scanned}
            self.repo.mark_missing_assets(col_id, present_keys)

            session.discovered_files = len(scanned)
            session.previously_indexed = sum(
                1 for ea in existing_assets_list if ea.analysis_status == "ok" and not ea.is_missing
            )
            session.remaining_files = len(scanned)
            session.phase = "indexing"
            _update_elapsed()
            self.repo.save_scan_session(session)
            self._emit_progress(session, force=True)

            if self._wait_if_paused(rt, session):
                raise InterruptedError("Scan cancelled")

            # 2. Classify assets into reusable vs analyze queues
            upserted_assets: list[SmartMediaAsset] = []
            reused_assets: list[SmartMediaAsset] = []
            reused_fps: list[SmartMediaFingerprint] = []
            unreadable_assets: list[SmartMediaAsset] = []
            to_hash_candidates: list[tuple[SmartMediaAsset, Path]] = []

            now_iso = datetime.now(UTC).isoformat()

            for entry in scanned:
                rel = str(entry["relative_path"])
                prev_asset = existing_by_rel.get(rel)
                asset_id = prev_asset.id if prev_asset else stable_id("sc_asset", col_id, rel)
                prev_fp = existing_fps_map.get(asset_id) if prev_asset else None

                readable = bool(entry.get("readable", True))
                size = int(entry.get("file_size") or 0)
                mtime = int(entry.get("mtime_ns") or 0)

                if not readable or size <= 0:
                    err_asset = SmartMediaAsset(
                        id=asset_id,
                        collection_id=col_id,
                        source_id=entry.get("source_id"),
                        origin=entry["origin"],
                        platform=entry["platform"],
                        relative_path=rel,
                        filename=entry["filename"],
                        media_type=entry["media_type"],
                        extension=entry["extension"],
                        file_size=size,
                        mtime_ns=mtime,
                        analysis_status="failed",
                        analysis_error=entry.get("error") or "Unreadable file",
                        last_analyzed_at=now_iso,
                        is_missing=False,
                    )
                    unreadable_assets.append(err_asset)
                    continue

                if retry_failed_only and prev_asset and prev_asset.analysis_status == "ok":
                    reused_assets.append(prev_asset)
                    if prev_fp:
                        reused_fps.append(prev_fp)
                    continue

                if not force_reanalyze and _fp_is_reusable(
                    prev_asset,
                    prev_fp,
                    file_size=size,
                    mtime_ns=mtime,
                ):
                    # Reuse unchanged valid fingerprint immediately
                    assert prev_asset is not None
                    kept_asset = prev_asset.model_copy(
                        update={
                            "source_id": entry.get("source_id") or prev_asset.source_id,
                            "origin": entry["origin"],
                            "platform": entry["platform"],
                            "is_missing": False,
                        }
                    )
                    reused_assets.append(kept_asset)
                    assert prev_fp is not None
                    reused_fps.append(prev_fp)
                    continue

                # File is new, modified, missing-fp, or failed previously
                abs_path = resolve_safe_relative(rel, base_dl)
                pending_asset = SmartMediaAsset(
                    id=asset_id,
                    collection_id=col_id,
                    source_id=entry.get("source_id"),
                    origin=entry["origin"],
                    platform=entry["platform"],
                    relative_path=rel,
                    filename=entry["filename"],
                    media_type=entry["media_type"],
                    extension=entry["extension"],
                    file_size=size,
                    mtime_ns=mtime,
                    analysis_status="pending",
                    is_missing=False,
                )
                to_hash_candidates.append((pending_asset, abs_path))

            if unreadable_assets:
                self.repo.upsert_assets_batch(unreadable_assets)
                session.failed_files += len(unreadable_assets)
            if reused_assets:
                self.repo.upsert_assets_batch(reused_assets)
                session.reused_fingerprints = len(reused_assets)

            session.remaining_files = len(to_hash_candidates)
            _update_elapsed()
            self._emit_progress(session, force=True)

            # 3. Check exact hash on changed/renamed files so renamed copies reuse fingerprints
            images_to_analyze: list[tuple[SmartMediaAsset, Path]] = []
            videos_to_analyze: list[tuple[SmartMediaAsset, Path, str]] = []

            if to_hash_candidates:
                session.phase = "hashing"
                self._emit_progress(session, force=True)
                hash_pairs = [(a.id, str(p)) for a, p in to_hash_candidates]
                hash_results = hash_files_batch(hash_pairs)
                hash_map = {h["asset_id"]: h for h in hash_results}

                reused_renamed_assets: list[SmartMediaAsset] = []
                reused_renamed_fps: list[SmartMediaFingerprint] = []

                for asset, abs_path in to_hash_candidates:
                    hr = hash_map.get(asset.id)
                    if not hr or not hr.get("ok"):
                        asset.analysis_status = "failed"
                        asset.analysis_error = (hr or {}).get("error") or "Hash failed"
                        asset.last_analyzed_at = now_iso
                        upserted_assets.append(asset)
                        session.failed_files += 1
                        continue
                    eh = str(hr["exact_blake3"])
                    cached_match = None if force_reanalyze else fp_by_exact.get(eh)
                    if cached_match is not None:
                        src_a, src_fp = cached_match
                        asset.width = src_a.width
                        asset.height = src_a.height
                        asset.duration_seconds = src_a.duration_seconds
                        asset.fps = src_a.fps
                        asset.bitrate_bps = src_a.bitrate_bps
                        asset.has_audio = src_a.has_audio
                        asset.video_codec = src_a.video_codec
                        asset.audio_codec = src_a.audio_codec
                        asset.sharpness_score = src_a.sharpness_score
                        asset.analysis_status = "ok"
                        asset.analysis_error = None
                        asset.last_analyzed_at = now_iso
                        cloned_fp = src_fp.model_copy(
                            update={
                                "asset_id": asset.id,
                                "collection_id": col_id,
                                "updated_at": now_iso,
                            }
                        )
                        reused_renamed_assets.append(asset)
                        reused_renamed_fps.append(cloned_fp)
                        session.reused_fingerprints += 1
                        session.remaining_files = max(0, session.remaining_files - 1)
                    elif asset.media_type == "image":
                        images_to_analyze.append((asset, abs_path))
                    else:
                        videos_to_analyze.append((asset, abs_path, eh))

                if reused_renamed_assets:
                    self.repo.upsert_assets_batch(reused_renamed_assets)
                    self.repo.upsert_fingerprints_batch(reused_renamed_fps)
                    reused_assets.extend(reused_renamed_assets)
                    reused_fps.extend(reused_renamed_fps)

            newly_ok_asset_ids: set[str] = set()

            # 4. Chunked Rust image analysis with checkpoint persistence
            if images_to_analyze:
                session.phase = "analyzing_images"
                self._emit_progress(session, force=True)
                asset_by_id = {a.id: a for a, _ in images_to_analyze}

                for start in range(0, len(images_to_analyze), _IMAGE_BATCH_CHUNK):
                    if self._wait_if_paused(rt, session):
                        raise InterruptedError("Scan cancelled")
                    chunk = images_to_analyze[start : start + _IMAGE_BATCH_CHUNK]
                    inputs = [{"asset_id": a.id, "abs_path": str(p)} for a, p in chunk]
                    outputs = analyze_images_batch(inputs)

                    batch_assets: list[SmartMediaAsset] = []
                    batch_fps: list[SmartMediaFingerprint] = []
                    for out in outputs:
                        a = asset_by_id[out["asset_id"]]
                        a.last_analyzed_at = datetime.now(UTC).isoformat()
                        if out.get("ok"):
                            a.width = out.get("width")
                            a.height = out.get("height")
                            a.sharpness_score = out.get("sharpness_score")
                            a.analysis_status = "ok"
                            a.analysis_error = None
                            batch_assets.append(a)
                            batch_fps.append(
                                SmartMediaFingerprint(
                                    asset_id=a.id,
                                    collection_id=col_id,
                                    algo_version=SC_ALGO_VERSION,
                                    schema_version=SC_MANIFEST_SCHEMA_VERSION,
                                    exact_blake3=out.get("exact_blake3") or "",
                                    decoded_pixel_blake3=out.get("decoded_pixel_blake3"),
                                    phash_64=out.get("phash_64"),
                                    dhash_64=out.get("dhash_64"),
                                    pdq_256=out.get("pdq_256"),
                                    region_hashes=out.get("region_hashes") or [],
                                    color_hist=out.get("color_hist") or [],
                                )
                            )
                            newly_ok_asset_ids.add(a.id)
                            session.newly_analyzed += 1
                        else:
                            a.analysis_status = "failed"
                            a.analysis_error = out.get("error") or "Image analysis failed"
                            batch_assets.append(a)
                            session.failed_files += 1
                        session.remaining_files = max(0, session.remaining_files - 1)

                    if batch_assets:
                        self.repo.upsert_assets_batch(batch_assets)
                    if batch_fps:
                        self.repo.upsert_fingerprints_batch(batch_fps)
                    session.checkpoint = {
                        "analyzed_count": session.newly_analyzed,
                        "phase": session.phase,
                    }
                    _update_elapsed()
                    self.repo.save_scan_session(session)
                    self._emit_progress(session)

            # 5. Bounded FFprobe/FFmpeg video analysis piped to Rust frame hashing
            if videos_to_analyze:
                session.phase = "analyzing_videos"
                self._emit_progress(session, force=True)
                v_asset_by_id = {a.id: a for a, _, _ in videos_to_analyze}
                v_batch_assets: list[SmartMediaAsset] = []
                v_batch_fps: list[SmartMediaFingerprint] = []
                v_lock = threading.Lock()

                def _on_video_done(res: dict[str, Any]) -> None:
                    aid = res["asset_id"]
                    va = v_asset_by_id[aid]
                    va.last_analyzed_at = datetime.now(UTC).isoformat()
                    if res.get("ok"):
                        va.width = res.get("width")
                        va.height = res.get("height")
                        va.duration_seconds = res.get("duration_seconds")
                        va.fps = res.get("fps")
                        va.bitrate_bps = res.get("bitrate_bps")
                        va.has_audio = bool(res.get("has_audio"))
                        va.video_codec = res.get("video_codec")
                        va.audio_codec = res.get("audio_codec")
                        va.analysis_status = "ok"
                        va.analysis_error = None
                        vfp = SmartMediaFingerprint(
                            asset_id=va.id,
                            collection_id=col_id,
                            algo_version=SC_ALGO_VERSION,
                            schema_version=SC_MANIFEST_SCHEMA_VERSION,
                            exact_blake3=str(res.get("exact_blake3") or ""),
                            video_frames=res.get("video_frames") or [],
                        )
                        with v_lock:
                            v_batch_assets.append(va)
                            v_batch_fps.append(vfp)
                            newly_ok_asset_ids.add(va.id)
                            session.newly_analyzed += 1
                    else:
                        va.analysis_status = "failed"
                        va.analysis_error = res.get("error") or "Video analysis failed"
                        with v_lock:
                            v_batch_assets.append(va)
                            session.failed_files += 1

                    session.remaining_files = max(0, session.remaining_files - 1)
                    if len(v_batch_assets) >= 16:
                        with v_lock:
                            fl_a = v_batch_assets[:]
                            fl_f = v_batch_fps[:]
                            v_batch_assets.clear()
                            v_batch_fps.clear()
                        self.repo.upsert_assets_batch(fl_a)
                        if fl_f:
                            self.repo.upsert_fingerprints_batch(fl_f)
                        self.repo.save_scan_session(session)
                    _update_elapsed()
                    self._emit_progress(session)

                analyze_videos_batch(
                    [
                        {
                            "asset_id": a.id,
                            "abs_path": str(p),
                            "exact_blake3": eh,
                        }
                        for a, p, eh in videos_to_analyze
                    ],
                    cancel_event=rt.cancel_event,
                    pause_event=rt.pause_event,
                    on_item_done=_on_video_done,
                    registry=rt.video_registry,
                )
                if v_batch_assets:
                    self.repo.upsert_assets_batch(v_batch_assets)
                if v_batch_fps:
                    self.repo.upsert_fingerprints_batch(v_batch_fps)

            if upserted_assets:
                self.repo.upsert_assets_batch(upserted_assets)

            if rt.cancel_event.is_set():
                raise InterruptedError("Scan cancelled")

            # 6. Unified candidate comparison & duplicate detection (new-vs-new + new-vs-existing)
            session.phase = "matching"
            _update_elapsed()
            self.repo.save_scan_session(session)
            self._emit_progress(session, force=True)

            all_assets = self.repo.list_assets(col_id, include_missing=False)
            all_fps = self.repo.get_fingerprints_map(col_id)
            approved_items = self.repo.list_collection_items(col_id, status="approved")
            approved_source_paths = {it.source_relative_path for it in approved_items}

            decisions = self.repo.list_review_decisions(col_id)
            excluded_keys: set[str] = set()
            suppressed_pairs: list[str] = []
            for dec in decisions:
                excluded_keys.update(dec.excluded_keys)
                suppressed_pairs.append(dec.pair_key)

            # Build normalized pair suppressions keyed by asset_id
            rel_to_asset_id = {a.relative_path: a.id for a in all_assets}
            suppressed_asset_pairs: set[str] = set()
            for dec in decisions:
                suppressed_asset_pairs.add(dec.pair_key)
                id_a = rel_to_asset_id.get(dec.asset_a_key)
                id_b = rel_to_asset_id.get(dec.asset_b_key)
                if id_a and id_b:
                    suppressed_asset_pairs.add(_norm_pair(id_a, id_b))

            pending_groups_existing = self.repo.list_duplicate_groups(
                col_id,
                status="pending",
                download_dir=base_dl,
            )
            pending_source_ids = {
                m.asset_id for grp in pending_groups_existing for m in grp.members
            }

            pool_payload: list[dict[str, Any]] = []
            asset_obj_by_id: dict[str, SmartMediaAsset] = {}
            fp_obj_by_id: dict[str, SmartMediaFingerprint] = {}
            incoming_candidate_ids: set[str] = set()

            for a in all_assets:
                asset_obj_by_id[a.id] = a
                fp = all_fps.get(a.id)
                if a.analysis_status != "ok" or fp is None:
                    continue
                fp_obj_by_id[a.id] = fp

                # Skip source copy of an already-imported approved collection item
                if a.origin == "source" and a.relative_path in approved_source_paths:
                    continue
                # Skip previously explicitly excluded source originals
                if a.origin == "source" and a.relative_path in excluded_keys:
                    continue

                is_source_candidate = (a.origin == "source") and (
                    a.id in newly_ok_asset_ids
                    or a.id in pending_source_ids
                    or a.relative_path not in approved_source_paths
                )
                # In Rescan All mode, every active Collection archive item is ALSO queried so
                # duplicates that slipped through earlier scans are detected across the archive.
                is_query = is_source_candidate or (rescan_all and a.origin == "collection")
                if is_source_candidate:
                    incoming_candidate_ids.add(a.id)

                try:
                    abs_str = str(resolve_safe_relative(a.relative_path, base_dl))
                except Exception:
                    abs_str = None

                pool_payload.append(
                    {
                        "asset_id": a.id,
                        "origin": a.origin,
                        "platform": a.platform,
                        "relative_path": a.relative_path,
                        "abs_path": abs_str,
                        "filename": a.filename,
                        "media_type": a.media_type,
                        "extension": a.extension,
                        "file_size": a.file_size,
                        "width": a.width,
                        "height": a.height,
                        "duration_seconds": a.duration_seconds,
                        "fps": a.fps,
                        "bitrate_bps": a.bitrate_bps,
                        "has_audio": a.has_audio,
                        "sharpness_score": a.sharpness_score,
                        "exact_blake3": fp.exact_blake3,
                        "decoded_pixel_blake3": fp.decoded_pixel_blake3,
                        "phash_64": fp.phash_64,
                        "dhash_64": fp.dhash_64,
                        "pdq_256": fp.pdq_256,
                        "region_hashes": fp.region_hashes,
                        "color_hist": fp.color_hist,
                        "video_frames": fp.video_frames,
                        "is_query": is_query,
                    }
                )

            should_run_detection = bool(incoming_candidate_ids) or (
                rescan_all and len(pool_payload) >= 2
            )
            dup_resp = (
                detect_duplicates(
                    pool_payload,
                    suppressed_pairs=sorted(suppressed_asset_pairs),
                    verify_ssim_on_disk=True,
                )
                if should_run_detection
                else {"groups": [], "duplicate_asset_ids": [], "candidate_pairs_evaluated": 0}
            )

            dup_groups_raw = dup_resp.get("groups") or []
            dup_asset_ids = set(dup_resp.get("duplicate_asset_ids") or [])

            # Preserve pending user selections when identical group signature stays pending
            prev_selections_by_sig = {
                frozenset(m.asset_id for m in g.members): g.selected_keeper_ids
                for g in pending_groups_existing
                if g.selected_keeper_ids
            }

            groups_to_save: list[SmartDuplicateGroup] = []
            for raw_g in dup_groups_raw:
                members_raw = raw_g.get("members") or []
                if len(members_raw) < 2:
                    continue
                sig = frozenset(m["asset_id"] for m in members_raw)
                gid = stable_id("sc_grp", col_id, *sorted(sig))
                saved_sel = prev_selections_by_sig.get(sig, [])
                members_out = [
                    SmartDuplicateMember(
                        group_id=gid,
                        asset_id=m["asset_id"],
                        is_existing_collection=bool(m.get("is_existing_collection")),
                        similarity_score=float(m.get("similarity_score") or 0.0),
                        match_kind=m.get("match_kind") or "visual",
                        match_reason=str(m.get("match_reason") or ""),
                        overlap_seconds=m.get("overlap_seconds"),
                        overlap_coverage=m.get("overlap_coverage"),
                        quality_score=float(m.get("quality_score") or 0.0),
                        quality_notes=str(m.get("quality_notes") or ""),
                        decision="pending",
                        is_recommended=bool(m.get("is_recommended")),
                    )
                    for m in members_raw
                ]
                groups_to_save.append(
                    SmartDuplicateGroup(
                        id=gid,
                        collection_id=col_id,
                        scan_id=session.id,
                        media_type=raw_g.get("media_type") or "image",
                        match_kind=raw_g.get("match_kind") or "visual",
                        status="pending",
                        recommended_asset_id=raw_g.get("recommended_asset_id"),
                        recommendation_reason=raw_g.get("recommendation_reason"),
                        confidence=float(raw_g.get("confidence") or 0.0),
                        summary_reason=raw_g.get("summary_reason"),
                        selected_keeper_ids=saved_sel,
                        members=members_out,
                    )
                )

            self.repo.save_duplicate_groups_batch(
                col_id,
                groups_to_save,
                clear_pending=True,
            )

            # 7. Auto-import verified unique source assets (zero duplicate candidates)
            session.phase = "importing_unique"
            self._emit_progress(session, force=True)

            unique_imported = 0
            for aid in sorted(incoming_candidate_ids):
                if rt.cancel_event.is_set():
                    raise InterruptedError("Scan cancelled")
                if aid in dup_asset_ids:
                    continue
                asset = asset_obj_by_id.get(aid)
                fp = fp_obj_by_id.get(aid)
                if asset is None or fp is None or asset.analysis_status != "ok":
                    continue
                if asset.origin != "source" or asset.relative_path in approved_source_paths:
                    continue
                imported_item = import_unique_or_keeper_asset(
                    self.repo,
                    collection_id=col_id,
                    asset=asset,
                    exact_blake3=fp.exact_blake3,
                    storage_mode=col.storage_mode,
                    download_dir=base_dl,
                )
                if imported_item is not None:
                    approved_source_paths.add(asset.relative_path)
                    unique_imported += 1

            # 8. Finalize counters, manifests, and completion event
            now_done = datetime.now(UTC).isoformat()
            session.duplicate_candidates = len(dup_asset_ids)
            session.duplicate_groups = len(groups_to_save)
            session.unique_auto_imported = unique_imported
            session.remaining_files = 0
            session.status = "completed"
            session.phase = "completed"
            session.finished_at = now_done
            _update_elapsed()
            self.repo.update_collection_scan_meta(
                col_id,
                last_scan_at=now_done,
                last_scan_status="completed",
            )
            self.repo.save_scan_session(session)
            sync_collection_manifests(col_id, self.repo, download_dir=base_dl)
            self._emit_progress(session, force=True)
            return session

        except InterruptedError:
            now_done = datetime.now(UTC).isoformat()
            session.status = "cancelled"
            session.phase = "cancelled"
            session.finished_at = now_done
            _update_elapsed()
            self.repo.update_collection_scan_meta(
                col_id,
                last_scan_at=now_done,
                last_scan_status="cancelled",
            )
            self.repo.save_scan_session(session)
            sync_collection_manifests(col_id, self.repo, download_dir=base_dl)
            self._emit_progress(session, force=True)
            return session

        except Exception as exc:
            logger.exception(f"Smart Collection scan failed for '{col_id}': {exc}")
            now_done = datetime.now(UTC).isoformat()
            session.status = "failed"
            session.phase = "failed"
            session.error_message = str(exc)
            session.finished_at = now_done
            _update_elapsed()
            self.repo.update_collection_scan_meta(
                col_id,
                last_scan_at=now_done,
                last_scan_status="failed",
            )
            self.repo.save_scan_session(session)
            self._emit_progress(session, force=True)
            return session

        finally:
            with self._lock:
                cur = self._active_scans.get(col_id)
                if cur is rt:
                    self._active_scans.pop(col_id, None)

    # ------------------------------------------------------------------
    # Review Albums, Previews & Resolution Decisions
    # ------------------------------------------------------------------
    def list_duplicate_groups(
        self,
        collection_id: str,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        groups = self.repo.list_duplicate_groups(
            collection_id,
            status=status,
            download_dir=self.download_dir,
        )
        return [g.model_dump() for g in groups]

    def update_group_selection(
        self,
        group_id: str,
        selected_keeper_ids: list[str],
    ) -> bool:
        self.repo.update_group_selection(group_id, selected_keeper_ids)
        return True

    def resolve_review_group(
        self,
        *,
        collection_id: str,
        group_id: str,
        action: str,
        keeper_asset_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._resolve_review_group_internal(
            collection_id=collection_id,
            group_id=group_id,
            action=action,
            keeper_asset_ids=keeper_asset_ids,
            sync_manifests=True,
        )

    def batch_resolve_review_groups(
        self,
        *,
        collection_id: str,
        resolutions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Resolve multiple duplicate review albums in one pass and sync manifests once."""
        if not resolutions:
            return {
                "status": "resolved",
                "resolved_count": 0,
                "imported_count": 0,
                "resolved_group_ids": [],
                "errors": [],
            }
        resolved_ids: list[str] = []
        errors: list[str] = []
        total_imported = 0
        for item in resolutions:
            gid = str(item.get("group_id") or "").strip()
            act = str(item.get("action") or "").strip()
            keepers = item.get("keeper_asset_ids")
            if not gid or not act:
                continue
            try:
                res = self._resolve_review_group_internal(
                    collection_id=collection_id,
                    group_id=gid,
                    action=act,
                    keeper_asset_ids=keepers if isinstance(keepers, list) else None,
                    sync_manifests=False,
                )
                resolved_ids.append(gid)
                total_imported += int(res.get("imported_count") or 0)
            except Exception as exc:
                errors.append(f"{gid}: {exc}")

        if resolved_ids:
            sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)

        return {
            "status": "resolved" if not errors else "partial",
            "resolved_count": len(resolved_ids),
            "imported_count": total_imported,
            "resolved_group_ids": resolved_ids,
            "errors": errors,
        }

    def _resolve_review_group_internal(
        self,
        *,
        collection_id: str,
        group_id: str,
        action: str,
        keeper_asset_ids: list[str] | None = None,
        sync_manifests: bool = True,
    ) -> dict[str, Any]:
        col = self.repo.get_collection(collection_id, download_dir=self.download_dir)
        if col is None:
            raise ValueError(f"Smart Collection '{collection_id}' not found.")
        groups = self.repo.list_duplicate_groups(collection_id, download_dir=self.download_dir)
        grp = next((g for g in groups if g.id == group_id), None)
        if grp is None:
            raise ValueError(f"Duplicate review group '{group_id}' not found.")

        if action == "review_later":
            self.repo.update_group_selection(group_id, keeper_asset_ids or [])
            if sync_manifests:
                sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
            return {"status": "pending", "group_id": group_id}

        fps = self.repo.get_fingerprints_map(collection_id)
        assets = {a.id: a for a in self.repo.list_assets(collection_id, include_missing=False)}
        member_by_id = {m.asset_id: m for m in grp.members}

        if action == "keep_recommended" and grp.recommended_asset_id:
            selected_ids = [grp.recommended_asset_id]
        elif action in ("keep_all", "not_duplicate"):
            selected_ids = [m.asset_id for m in grp.members]
        else:
            selected_ids = [aid for aid in (keeper_asset_ids or []) if aid in member_by_id]
            if not selected_ids:
                raise ValueError("Select at least one version to keep.")

        selected_set = set(selected_ids)
        imported_items: list[SmartCollectionItem] = []

        # Safely replace or remove dropped existing Collection archive items
        existing_members = [m for m in grp.members if m.is_existing_collection]
        existing_items = {
            it.asset_id: it
            for it in self.repo.list_collection_items(collection_id, status="approved")
        }
        existing_by_col_rel = {
            it.collection_relative_path: it for it in existing_items.values()
        }

        dropped_existing = [
            em for em in existing_members if em.asset_id not in selected_set
        ]
        extra_dropped_existing: list[SmartDuplicateMember] = []

        if (
            action in ("replace_existing", "keep_selected", "keep_recommended")
            and dropped_existing
        ):
            if all(em.asset_id not in selected_set for em in existing_members):
                # Replace first dropped existing member safely using the first new keeper
                first_new_id = next(
                    (
                        aid
                        for aid in selected_ids
                        if aid in assets and assets[aid].origin == "source"
                    ),
                    None,
                )
                replaced_first = False
                if first_new_id:
                    for idx_em, em in enumerate(dropped_existing):
                        old_item = existing_items.get(em.asset_id) or existing_by_col_rel.get(
                            em.relative_path
                        )
                        if old_item:
                            new_asset = assets[first_new_id]
                            fp = fps.get(first_new_id)
                            replaced = safe_replace_collection_item(
                                self.repo,
                                collection_id=collection_id,
                                old_item=old_item,
                                replacement_asset=new_asset,
                                exact_blake3=fp.exact_blake3 if fp else "",
                                storage_mode=col.storage_mode,
                                download_dir=self.download_dir,
                            )
                            imported_items.append(replaced)
                            selected_set.add(first_new_id)
                            extra_dropped_existing = (
                                dropped_existing[:idx_em] + dropped_existing[idx_em + 1 :]
                            )
                            replaced_first = True
                            break
                if not replaced_first:
                    extra_dropped_existing = dropped_existing
            else:
                # At least one existing collection version is being kept -> remove every other
                # dropped duplicate existing collection item cleanly from Collections/<Name>/.
                extra_dropped_existing = dropped_existing

        removed_existing_source_rels: list[str] = []
        removed_existing_bytes = 0
        if extra_dropped_existing:
            to_remove_items: list[SmartCollectionItem] = []
            for em in extra_dropped_existing:
                old_item = existing_items.get(em.asset_id) or existing_by_col_rel.get(
                    em.relative_path
                )
                if old_item is not None:
                    to_remove_items.append(old_item)
            if to_remove_items:
                deleted_existing = self.repo.delete_collection_items_batch(
                    collection_id,
                    [it.id for it in to_remove_items],
                )
                allowed_prefix = f"Collections/{col.folder_name}/".lower()
                for it in deleted_existing:
                    rel_norm = it.collection_relative_path.replace("\\", "/")
                    if rel_norm.lower().startswith(allowed_prefix):
                        try:
                            target = resolve_safe_relative(rel_norm, self.download_dir)
                            if target.is_file():
                                target.unlink(missing_ok=True)
                        except Exception:
                            pass
                    removed_existing_bytes += int(it.file_size or 0)
                    if it.source_relative_path:
                        removed_existing_source_rels.append(it.source_relative_path)
                if deleted_existing:
                    self._resequence_remaining_items_after_delete(
                        collection_id=collection_id,
                        col=col,
                        affected_types={it.media_type for it in deleted_existing},
                    )

        # Import any newly kept source versions
        already_approved_rels = {
            it.source_relative_path
            for it in self.repo.list_collection_items(collection_id, status="approved")
        }
        for aid in selected_ids:
            asset = assets.get(aid)
            if asset is None or asset.origin != "source":
                continue
            if asset.relative_path in already_approved_rels:
                continue
            fp = fps.get(aid)
            item = import_unique_or_keeper_asset(
                self.repo,
                collection_id=collection_id,
                asset=asset,
                exact_blake3=fp.exact_blake3 if fp else "",
                storage_mode=col.storage_mode,
                download_dir=self.download_dir,
            )
            if item:
                imported_items.append(item)
                already_approved_rels.add(asset.relative_path)

        member_decisions: dict[str, str] = {}
        excluded_bytes_delta = removed_existing_bytes
        for m in grp.members:
            if m.asset_id in selected_set:
                member_decisions[m.asset_id] = "keep"
            else:
                member_decisions[m.asset_id] = "exclude"
                if not m.is_existing_collection:
                    excluded_bytes_delta += int(m.file_size or 0)

        self.repo.mark_group_resolved(
            group_id,
            selected_keeper_ids=sorted(selected_set),
            member_decisions=member_decisions,
        )

        # Persist pairwise relationship-aware decisions so rescans don't nag unchanged pairs
        dec_type = (
            "not_duplicate"
            if action == "not_duplicate"
            else "keep_all"
            if action == "keep_all"
            else "keep_selected"
        )
        kept_keys = [
            member_by_id[aid].relative_path for aid in selected_ids if aid in member_by_id
        ]
        excl_keys = sorted(
            {
                *[m.relative_path for m in grp.members if m.asset_id not in selected_set],
                *removed_existing_source_rels,
            }
        )
        decisions_to_save: list[SmartReviewDecision] = []
        m_list = grp.members
        for i in range(len(m_list)):
            for j in range(i + 1, len(m_list)):
                ka = m_list[i].relative_path
                kb = m_list[j].relative_path
                pk = _norm_pair(ka, kb)
                decisions_to_save.append(
                    SmartReviewDecision(
                        id=stable_id("sc_dec", collection_id, pk),
                        collection_id=collection_id,
                        pair_key=pk,
                        asset_a_key=ka,
                        asset_b_key=kb,
                        decision_type=dec_type,
                        kept_keys=kept_keys,
                        excluded_keys=excl_keys,
                    )
                )
        if decisions_to_save:
            self.repo.upsert_review_decisions_batch(decisions_to_save)
        if excluded_bytes_delta > 0:
            self.repo.update_collection_scan_meta(
                collection_id,
                excluded_bytes_delta=excluded_bytes_delta,
            )

        if sync_manifests:
            sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
        return {
            "status": "resolved",
            "group_id": group_id,
            "imported_count": len(imported_items),
            "kept_ids": sorted(selected_set),
        }

    def delete_collection_items(
        self,
        *,
        collection_id: str,
        item_ids: list[str],
    ) -> dict[str, Any]:
        """Delete selected files from Collections/<Name>/, SQLite, and portable JSON manifests."""
        col = self.repo.get_collection(collection_id, download_dir=self.download_dir)
        if col is None:
            raise ValueError(f"Smart Collection '{collection_id}' not found.")

        deleted_items = self.repo.delete_collection_items_batch(collection_id, item_ids)
        if not deleted_items:
            return {"deleted_count": 0, "deleted_bytes": 0, "deleted_item_ids": []}

        allowed_prefix = f"Collections/{col.folder_name}/".lower()
        deleted_bytes = 0
        decisions: list[SmartReviewDecision] = []
        for it in deleted_items:
            rel_norm = it.collection_relative_path.replace("\\", "/")
            if rel_norm.lower().startswith(allowed_prefix):
                try:
                    target = resolve_safe_relative(rel_norm, self.download_dir)
                    if target.is_file():
                        target.unlink(missing_ok=True)
                except Exception:
                    pass
            deleted_bytes += int(it.file_size or 0)
            src_rel = str(it.source_relative_path or "").strip()
            if src_rel:
                pk = f"manual_exclude|{src_rel}"
                decisions.append(
                    SmartReviewDecision(
                        id=stable_id("sc_dec", collection_id, pk),
                        collection_id=collection_id,
                        pair_key=pk,
                        asset_a_key=src_rel,
                        asset_b_key=src_rel,
                        decision_type="keep_selected",
                        kept_keys=[],
                        excluded_keys=[src_rel],
                    )
                )

        if decisions:
            self.repo.upsert_review_decisions_batch(decisions)
        if deleted_bytes > 0:
            self.repo.update_collection_scan_meta(
                collection_id,
                excluded_bytes_delta=deleted_bytes,
            )

        renamed_count = self._resequence_remaining_items_after_delete(
            collection_id=collection_id,
            col=col,
            affected_types={it.media_type for it in deleted_items},
        )

        sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
        return {
            "deleted_count": len(deleted_items),
            "deleted_bytes": deleted_bytes,
            "deleted_item_ids": [it.id for it in deleted_items],
            "renamed_count": renamed_count,
        }

    def _resequence_remaining_items_after_delete(
        self,
        *,
        collection_id: str,
        col: SmartCollectionSummary,
        affected_types: set[str],
    ) -> int:
        """Renumber remaining approved files sequentially cleanly on disk, DB, and manifests."""
        seq_pat = re.compile(r"_(?:img|vdo)_(\d+)\.[^.]+$", re.IGNORECASE)

        def _seq_key(it: SmartCollectionItem) -> tuple[int, str, str, str]:
            m = seq_pat.search(it.filename)
            num = int(m.group(1)) if m else 10**9
            return (num, it.imported_at, it.filename.lower(), it.id)

        prefix = sanitize_collection_file_prefix(col.name)
        all_approved = self.repo.list_collection_items(collection_id, status="approved")
        db_renames: list[tuple[str, str, str, str]] = []
        disk_moves: list[tuple[Path, Path]] = []
        new_img_counter: int | None = None
        new_vdo_counter: int | None = None

        for mtype in sorted(affected_types):
            if mtype not in ("image", "video"):
                continue
            is_video = mtype == "video"
            subdir = "videos" if is_video else "images"
            tag = "vdo" if is_video else "img"
            typed_items = sorted(
                [it for it in all_approved if it.media_type == mtype],
                key=_seq_key,
            )

            owned_paths: set[Path] = set()
            abs_by_id: dict[str, Path] = {}
            for it in typed_items:
                try:
                    ap = resolve_safe_relative(it.collection_relative_path, self.download_dir)
                    abs_by_id[it.id] = ap
                    if ap.exists():
                        owned_paths.add(ap)
                except Exception:
                    continue

            seq = 1
            max_seq = 0
            for it in typed_items:
                ext = Path(it.filename).suffix.lstrip(".").lower() or (
                    "mp4" if is_video else "jpg"
                )
                while True:
                    cand_name = f"{prefix}_{tag}_{seq:04d}.{ext}"
                    cand_rel = f"Collections/{col.folder_name}/{subdir}/{cand_name}"
                    cand_abs = resolve_safe_relative(cand_rel, self.download_dir)
                    if cand_abs.exists() and cand_abs not in owned_paths:
                        seq += 1
                        continue
                    break
                max_seq = seq
                seq += 1

                if it.collection_relative_path != cand_rel:
                    old_abs = abs_by_id.get(it.id)
                    db_renames.append((it.id, it.collection_relative_path, cand_rel, cand_name))
                    if old_abs is not None and old_abs.is_file():
                        disk_moves.append((old_abs, cand_abs))

            if is_video:
                new_vdo_counter = max_seq
            else:
                new_img_counter = max_seq

        if disk_moves:
            staged: list[tuple[Path, Path]] = []
            for old_abs, dest_abs in disk_moves:
                if old_abs == dest_abs:
                    continue
                tmp_abs = old_abs.with_name(f".reseq_{uuid.uuid4().hex[:8]}.tmp")
                os.replace(old_abs, tmp_abs)
                staged.append((tmp_abs, dest_abs))
            for tmp_abs, dest_abs in staged:
                dest_abs.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp_abs, dest_abs)

        self.repo.resequence_collection_items_batch(
            collection_id,
            db_renames,
            image_counter=new_img_counter,
            video_counter=new_vdo_counter,
        )
        return len(db_renames)

    def list_collection_items(self, collection_id: str) -> list[dict[str, Any]]:
        items = self.repo.list_collection_items(collection_id, status="approved")
        base_dl = self.download_dir
        assets_by_id = {a.id: a for a in self.repo.list_assets(collection_id, include_missing=True)}
        out: list[dict[str, Any]] = []
        for it in items:
            row = it.model_dump()
            try:
                abs_p = resolve_safe_relative(it.collection_relative_path, base_dl)
                row["absolute_path"] = str(abs_p)
            except Exception:
                row["absolute_path"] = None
            a = assets_by_id.get(it.asset_id)
            if a is not None:
                row["width"] = a.width
                row["height"] = a.height
                row["duration_seconds"] = a.duration_seconds
                row["video_codec"] = a.video_codec
            out.append(row)
        return out

    def list_failed_assets(self, collection_id: str) -> list[dict[str, Any]]:
        failed = [
            a
            for a in self.repo.list_assets(collection_id, include_missing=False)
            if a.analysis_status == "failed"
        ]
        out = []
        for a in failed:
            d = a.model_dump()
            try:
                d["absolute_path"] = str(resolve_safe_relative(a.relative_path, self.download_dir))
            except Exception:
                d["absolute_path"] = None
            out.append(d)
        return out

    # ------------------------------------------------------------------
    # Recover Storage
    # ------------------------------------------------------------------
    def plan_storage_recovery(self, collection_id: str) -> dict[str, Any]:
        return plan_storage_recovery(
            self.repo,
            collection_id,
            download_dir=self.download_dir,
        ).model_dump()

    def execute_storage_recovery(
        self,
        collection_id: str,
        *,
        asset_ids: list[str] | None = None,
        method: str = "recycle_bin",
    ) -> dict[str, Any]:
        target_ids = asset_ids
        if target_ids is None:
            plan = self.plan_storage_recovery(collection_id)
            target_ids = [c["asset_id"] for c in plan["candidates"]]
        res = execute_storage_recovery(
            self.repo,
            collection_id,
            target_ids,
            use_recycle_bin=(method != "quarantine"),
            download_dir=self.download_dir,
        )
        sync_collection_manifests(collection_id, self.repo, download_dir=self.download_dir)
        return res.model_dump()

    def undo_storage_recovery(self, operation_id: str) -> dict[str, Any]:
        res = restore_quarantine_operation(
            self.repo,
            operation_id,
            download_dir=self.download_dir,
        )
        col_id = res.get("collection_id")
        if col_id:
            sync_collection_manifests(str(col_id), self.repo, download_dir=self.download_dir)
        return res


default_smart_collections_manager = SmartCollectionsManager()
