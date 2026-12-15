import type {
  DiscoveredMediaItem,
  SmartCollectionItemRecord,
  SmartDuplicateGroupRecord,
  SmartDuplicateMemberRecord,
  SmartStorageRecoveryPlan,
} from "../../../../desktop/shared/types";

export function formatBytes(bytes?: number | null): string {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = n;
  let u = 0;
  while (val >= 1024 && u < units.length - 1) {
    val /= 1024;
    u += 1;
  }
  return `${val.toFixed(val >= 100 || u === 0 ? 0 : 1)} ${units[u]}`;
}

export function formatDuration(seconds?: number | null): string {
  const s = Number(seconds || 0);
  if (!Number.isFinite(s) || s <= 0) return "0:00";
  const total = Math.round(s);
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function formatSimilarityPercent(score?: number | null): string {
  const v = Number(score || 0);
  if (!Number.isFinite(v) || v <= 0) return "—";
  return `${(v * 100).toFixed(1)}%`;
}

export function matchKindBadgeInfo(matchKind: string): {
  label: string;
  className: string;
} {
  switch (matchKind) {
    case "exact":
      return {
        label: "Exact Match",
        className:
          "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border-emerald-500/30",
      };
    case "partial_overlap":
      return {
        label: "Partial Overlap",
        className:
          "bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/30",
      };
    default:
      return {
        label: "Visual Match",
        className:
          "bg-sky-500/15 text-sky-600 dark:text-sky-400 border-sky-500/30",
      };
  }
}

export function toggleShiftRangeSelection(params: {
  orderedIds: string[];
  selectedIds: string[];
  targetId: string;
  anchorId: string | null;
  shiftKey?: boolean;
}): { selectedIds: string[]; nextAnchorId: string | null } {
  const { orderedIds, selectedIds, targetId, anchorId, shiftKey } = params;
  const current = new Set(selectedIds);

  if (shiftKey && anchorId && orderedIds.includes(anchorId) && orderedIds.includes(targetId)) {
    const startIdx = orderedIds.indexOf(anchorId);
    const endIdx = orderedIds.indexOf(targetId);
    const lo = Math.min(startIdx, endIdx);
    const hi = Math.max(startIdx, endIdx);
    for (let i = lo; i <= hi; i += 1) {
      current.add(orderedIds[i]);
    }
    return {
      selectedIds: orderedIds.filter((id) => current.has(id)),
      nextAnchorId: anchorId,
    };
  }

  if (current.has(targetId)) {
    current.delete(targetId);
  } else {
    current.add(targetId);
  }

  return {
    selectedIds: orderedIds.filter((id) => current.has(id)),
    nextAnchorId: targetId,
  };
}

export function summarizeRecoveryAccounting(plan: SmartStorageRecoveryPlan): {
  candidateCount: number;
  hardlinkedCount: number;
  independentCount: number;
  logicalBytes: number;
  physicalReclaimableBytes: number;
} {
  const candidates = plan.candidates || [];
  const hardlinkedCount = candidates.filter((c) => c.nlink_count > 1).length;
  return {
    candidateCount: candidates.length,
    hardlinkedCount,
    independentCount: Math.max(0, candidates.length - hardlinkedCount),
    logicalBytes: Number(plan.total_logical_bytes || 0),
    physicalReclaimableBytes: Number(plan.estimated_physical_bytes || 0),
  };
}

export function localUrlForPath(absPath?: string | null): string | null {
  if (!absPath) return null;
  if (typeof window !== "undefined" && window.api?.toMediaLoaderUrl) {
    return window.api.toMediaLoaderUrl(absPath);
  }
  return null;
}

export function memberToDiscoveredItem(
  m: SmartDuplicateMemberRecord
): DiscoveredMediaItem {
  const loaderUrl = localUrlForPath(m.absolute_path);
  return {
    id: m.asset_id,
    source_url: m.absolute_path || m.relative_path,
    media_type: m.media_type,
    title: m.filename,
    author: m.is_existing_collection ? "Collection" : m.platform,
    thumbnail_url: m.media_type === "image" ? loaderUrl : null,
    original_url: m.absolute_path || m.relative_path,
    filesize_bytes: m.file_size || null,
    duration_seconds: m.duration_seconds ?? null,
    available_formats: [],
    created_at: new Date().toISOString(),
    provider: m.platform,
  };
}

export function collectionItemToDiscoveredItem(
  it: SmartCollectionItemRecord
): DiscoveredMediaItem {
  const loaderUrl = localUrlForPath(it.absolute_path);
  return {
    id: it.id,
    source_url: it.absolute_path || it.collection_relative_path,
    media_type: it.media_type,
    title: it.filename,
    author: it.source_platform || "Collection",
    thumbnail_url: it.media_type === "image" ? loaderUrl : null,
    original_url: it.absolute_path || it.collection_relative_path,
    filesize_bytes: it.file_size || null,
    duration_seconds: it.duration_seconds ?? null,
    available_formats: [],
    created_at: it.imported_at || new Date().toISOString(),
    provider: it.source_platform,
  };
}

export interface BulkResolutionItem {
  group_id: string;
  action:
    | "keep_selected"
    | "keep_recommended"
    | "keep_all"
    | "not_duplicate"
    | "replace_existing"
    | "review_later";
  keeper_asset_ids?: string[];
}

export function buildSelectedGroupResolutions(
  groups: SmartDuplicateGroupRecord[]
): BulkResolutionItem[] {
  const items: BulkResolutionItem[] = [];
  for (const grp of groups) {
    const selectedIds = grp.selected_keeper_ids || [];
    if (selectedIds.length === 0) continue;
    const selectedSet = new Set(selectedIds);
    const hasExistingMember = grp.members.some((m) => m.is_existing_collection);
    const selectedIncludesOnlyNew =
      hasExistingMember &&
      grp.members
        .filter((m) => selectedSet.has(m.asset_id))
        .every((m) => !m.is_existing_collection);
    items.push({
      group_id: grp.id,
      action: selectedIncludesOnlyNew ? "replace_existing" : "keep_selected",
      keeper_asset_ids: selectedIds,
    });
  }
  return items;
}

export function buildBulkActionResolutions(
  groups: SmartDuplicateGroupRecord[],
  action: "keep_recommended" | "keep_all" | "not_duplicate"
): BulkResolutionItem[] {
  const items: BulkResolutionItem[] = [];
  for (const grp of groups) {
    if (action === "keep_recommended") {
      if (!grp.recommended_asset_id) continue;
      items.push({
        group_id: grp.id,
        action: "keep_recommended",
        keeper_asset_ids: [grp.recommended_asset_id],
      });
    } else {
      items.push({
        group_id: grp.id,
        action,
      });
    }
  }
  return items;
}
