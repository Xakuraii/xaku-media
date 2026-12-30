"""JSON-RPC handler registration for Smart Collections."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .manager import SmartCollectionsManager, default_smart_collections_manager
from .repository import SmartCollectionsRepository

_MANAGERS_BY_DB: dict[str, SmartCollectionsManager] = {}
_MANAGERS_LOCK = threading.Lock()


def _manager_for_dispatcher(dispatcher: Any) -> SmartCollectionsManager:
    repo = getattr(dispatcher, "repository", None)
    db_path = getattr(repo, "db_path", None)
    if db_path is not None:
        key = str(Path(db_path).resolve())
        with _MANAGERS_LOCK:
            mgr = _MANAGERS_BY_DB.get(key)
            if mgr is None:
                sc_repo = SmartCollectionsRepository(db_path=db_path)
                mgr = SmartCollectionsManager(
                    repository=sc_repo,
                    notify_callback=default_smart_collections_manager.notify_callback,
                )
                _MANAGERS_BY_DB[key] = mgr
            return mgr
    return default_smart_collections_manager


def register_smart_collections_handlers(dispatcher: Any) -> None:
    """Register all ``sc_*`` Smart Collections RPC methods cleanly."""

    def sc_list_collections_handler(_params: dict[str, Any]) -> dict[str, Any]:
        mgr = _manager_for_dispatcher(dispatcher)
        return {"collections": mgr.list_collections()}

    def sc_get_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        if not col_id:
            raise TypeError("Parameter 'collection_id' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        col = mgr.get_collection(col_id)
        if col is None:
            raise ValueError(f"Smart Collection '{col_id}' not found.")
        return {"collection": col}

    def sc_create_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "").strip()
        sources = params.get("source_folders") or []
        storage_mode = str(params.get("storage_mode") or "hardlink")
        category = params.get("category")
        if not name:
            raise TypeError("Parameter 'name' is required.")
        if not isinstance(sources, list):
            raise TypeError("Parameter 'source_folders' must be a list.")
        mgr = _manager_for_dispatcher(dispatcher)
        cat_clean = (
            str(category).strip() if isinstance(category, str) and category.strip() else None
        )
        col = mgr.create_collection(
            name=name,
            source_folders=sources,
            storage_mode=storage_mode,  # type: ignore[arg-type]
            category=cat_clean,
        )
        return {"collection": col}

    def sc_update_sources_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        if not col_id:
            raise TypeError("Parameter 'collection_id' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        col = mgr.update_sources(
            col_id,
            add_sources=params.get("add_sources"),
            remove_source_ids=params.get("remove_source_ids"),
            relink_map=params.get("relink_map"),
        )
        if col is None:
            raise ValueError(f"Smart Collection '{col_id}' not found.")
        return {"collection": col}

    def sc_rename_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        new_name = str(params.get("new_name") or "").strip()
        if not col_id or not new_name:
            raise TypeError("Parameters 'collection_id' and 'new_name' are required.")
        mgr = _manager_for_dispatcher(dispatcher)
        col = mgr.rename_collection(col_id, new_name)
        if col is None:
            raise ValueError(f"Smart Collection '{col_id}' not found.")
        return {"collection": col}

    def sc_update_settings_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        if not col_id:
            raise TypeError("Parameter 'collection_id' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        col = mgr.update_settings(
            col_id,
            storage_mode=params.get("storage_mode"),
            category=params.get("category"),
            clear_category=bool(params.get("clear_category", False)),
            thumbnail_path=params.get("thumbnail_path"),
        )
        if col is None:
            raise ValueError(f"Smart Collection '{col_id}' not found.")
        return {"collection": col}

    def sc_list_categories_handler(_params: dict[str, Any]) -> dict[str, Any]:
        mgr = _manager_for_dispatcher(dispatcher)
        return {"categories": mgr.list_categories()}

    def sc_create_category_handler(params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "").strip()
        if not name:
            raise TypeError("Parameter 'name' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return {"category": mgr.create_category(name)}

    def sc_rename_category_handler(params: dict[str, Any]) -> dict[str, Any]:
        old_name = str(params.get("old_name") or "").strip()
        new_name = str(params.get("new_name") or "").strip()
        if not old_name or not new_name:
            raise TypeError("Parameters 'old_name' and 'new_name' are required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return {"category": mgr.rename_category(old_name, new_name)}

    def sc_delete_category_handler(params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "").strip()
        if not name:
            raise TypeError("Parameter 'name' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return mgr.delete_category(name)

    def sc_delete_collection_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        if not col_id:
            raise TypeError("Parameter 'collection_id' is required.")
        delete_files = bool(params.get("delete_files", False))
        mgr = _manager_for_dispatcher(dispatcher)
        deleted = mgr.delete_collection(col_id, delete_files=delete_files)
        return {"deleted": deleted, "collection_id": col_id}

    def sc_discover_collections_handler(_params: dict[str, Any]) -> dict[str, Any]:
        mgr = _manager_for_dispatcher(dispatcher)
        restored = mgr.discover_collections_from_root()
        return {"restored": restored, "collections": mgr.list_collections()}

    def sc_sync_manifests_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        if not col_id:
            raise TypeError("Parameter 'collection_id' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return mgr.sync_manifests(col_id)

    def sc_rebuild_from_manifest_handler(params: dict[str, Any]) -> dict[str, Any]:
        folder_path = str(params.get("folder_path") or "").strip()
        if not folder_path:
            raise TypeError("Parameter 'folder_path' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        col = mgr.rebuild_collection_from_manifest(folder_path)
        return {"collection": col}

    def sc_start_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        if not col_id:
            raise TypeError("Parameter 'collection_id' is required.")
        retry_failed = bool(params.get("retry_failed_only", False))
        force = bool(params.get("force_reanalyze", False))
        rescan_all = bool(params.get("rescan_all", False))
        mgr = _manager_for_dispatcher(dispatcher)
        session = mgr.start_scan(
            col_id,
            retry_failed_only=retry_failed,
            force_reanalyze=force,
            rescan_all=rescan_all,
            background=True,
        )
        return {"session": session}

    def sc_pause_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"session": mgr.pause_scan(col_id)}

    def sc_resume_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"session": mgr.resume_scan(col_id)}

    def sc_cancel_scan_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"session": mgr.cancel_scan(col_id)}

    def sc_get_scan_status_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"session": mgr.get_scan_status(col_id)}

    def sc_list_duplicate_groups_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        status = params.get("status")
        mgr = _manager_for_dispatcher(dispatcher)
        return {"groups": mgr.list_duplicate_groups(col_id, status=status)}

    def sc_update_group_selection_handler(params: dict[str, Any]) -> dict[str, Any]:
        group_id = str(params.get("group_id") or "").strip()
        keeper_ids = params.get("selected_keeper_ids") or []
        if not group_id or not isinstance(keeper_ids, list):
            raise TypeError("Parameters 'group_id' and list 'selected_keeper_ids' are required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return {"updated": mgr.update_group_selection(group_id, keeper_ids)}

    def sc_resolve_review_group_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        group_id = str(params.get("group_id") or "").strip()
        action = str(params.get("action") or "").strip()
        keeper_ids = params.get("keeper_asset_ids")
        if not col_id or not group_id or not action:
            raise TypeError(
                "Parameters 'collection_id', 'group_id', and 'action' are required."
            )
        mgr = _manager_for_dispatcher(dispatcher)
        return mgr.resolve_review_group(
            collection_id=col_id,
            group_id=group_id,
            action=action,
            keeper_asset_ids=keeper_ids,
        )

    def sc_batch_resolve_review_groups_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        resolutions = params.get("resolutions")
        if not col_id or not isinstance(resolutions, list):
            raise TypeError("Parameters 'collection_id' and list 'resolutions' are required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return mgr.batch_resolve_review_groups(
            collection_id=col_id,
            resolutions=resolutions,
        )

    def sc_list_collection_items_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"items": mgr.list_collection_items(col_id)}

    def sc_delete_collection_items_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        item_ids = params.get("item_ids")
        if not col_id or not isinstance(item_ids, list):
            raise TypeError("Parameters 'collection_id' and list 'item_ids' are required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return mgr.delete_collection_items(collection_id=col_id, item_ids=item_ids)

    def sc_list_failed_assets_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"assets": mgr.list_failed_assets(col_id)}

    def sc_plan_storage_recovery_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        mgr = _manager_for_dispatcher(dispatcher)
        return {"plan": mgr.plan_storage_recovery(col_id)}

    def sc_execute_storage_recovery_handler(params: dict[str, Any]) -> dict[str, Any]:
        col_id = str(params.get("collection_id") or "").strip()
        asset_ids = params.get("asset_ids")
        method = str(params.get("method") or "recycle_bin")
        mgr = _manager_for_dispatcher(dispatcher)
        return {
            "result": mgr.execute_storage_recovery(
                col_id,
                asset_ids=asset_ids,
                method=method,
            )
        }

    def sc_undo_storage_recovery_handler(params: dict[str, Any]) -> dict[str, Any]:
        op_id = str(params.get("operation_id") or "").strip()
        if not op_id:
            raise TypeError("Parameter 'operation_id' is required.")
        mgr = _manager_for_dispatcher(dispatcher)
        return mgr.undo_storage_recovery(op_id)

    dispatcher.register("sc_list_collections", sc_list_collections_handler)
    dispatcher.register("sc_get_collection", sc_get_collection_handler)
    dispatcher.register("sc_create_collection", sc_create_collection_handler)
    dispatcher.register("sc_update_sources", sc_update_sources_handler)
    dispatcher.register("sc_rename_collection", sc_rename_collection_handler)
    dispatcher.register("sc_update_settings", sc_update_settings_handler)
    dispatcher.register("sc_list_categories", sc_list_categories_handler)
    dispatcher.register("sc_create_category", sc_create_category_handler)
    dispatcher.register("sc_rename_category", sc_rename_category_handler)
    dispatcher.register("sc_delete_category", sc_delete_category_handler)
    dispatcher.register("sc_delete_collection", sc_delete_collection_handler)
    dispatcher.register("sc_discover_collections", sc_discover_collections_handler)
    dispatcher.register("sc_sync_manifests", sc_sync_manifests_handler)
    dispatcher.register("sc_rebuild_from_manifest", sc_rebuild_from_manifest_handler)
    dispatcher.register("sc_start_scan", sc_start_scan_handler)
    dispatcher.register("sc_pause_scan", sc_pause_scan_handler)
    dispatcher.register("sc_resume_scan", sc_resume_scan_handler)
    dispatcher.register("sc_cancel_scan", sc_cancel_scan_handler)
    dispatcher.register("sc_get_scan_status", sc_get_scan_status_handler)
    dispatcher.register("sc_list_duplicate_groups", sc_list_duplicate_groups_handler)
    dispatcher.register("sc_update_group_selection", sc_update_group_selection_handler)
    dispatcher.register("sc_resolve_review_group", sc_resolve_review_group_handler)
    dispatcher.register(
        "sc_batch_resolve_review_groups", sc_batch_resolve_review_groups_handler
    )
    dispatcher.register("sc_list_collection_items", sc_list_collection_items_handler)
    dispatcher.register(
        "sc_delete_collection_items", sc_delete_collection_items_handler
    )
    dispatcher.register("sc_list_failed_assets", sc_list_failed_assets_handler)
    dispatcher.register("sc_plan_storage_recovery", sc_plan_storage_recovery_handler)
    dispatcher.register("sc_execute_storage_recovery", sc_execute_storage_recovery_handler)
    dispatcher.register("sc_undo_storage_recovery", sc_undo_storage_recovery_handler)
