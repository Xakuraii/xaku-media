import {
  DEFAULT_LARGE_FILE_MB,
  DEFAULT_LONG_VIDEO_SECONDS,
} from "./filterUtils";
import type { MediaFilter, PostWithScan } from "./types";

export const ALL_SCANS_SCOPE = "__all__";

export interface PersistentScanWorkspaceState {
  /** Maps selected media item ID -> owning scan job ID (`post._job_id`). */
  selectedById: Record<string, string>;
  /** Last plain-clicked anchor item ID per scan scope (`focusedJobId ?? "__all__"`). */
  anchorByScope: Record<string, string | null>;
  focusedJobId: string | null;
  filter: MediaFilter;
  search: string;
  hideSkipped: boolean;
  showNewOnly: boolean;
  skippedOnly: boolean;
  longVideosOnly: boolean;
  longVideoMinSeconds: number;
  largeFilesOnly: boolean;
  largeFileMinMb: number;
  includeUnknownSize: boolean;
  scrollTop: number;
}

export function createInitialScanWorkspaceState(): PersistentScanWorkspaceState {
  return {
    selectedById: {},
    anchorByScope: {},
    focusedJobId: null,
    filter: "all",
    search: "",
    hideSkipped: false,
    showNewOnly: false,
    skippedOnly: false,
    longVideosOnly: false,
    longVideoMinSeconds: DEFAULT_LONG_VIDEO_SECONDS,
    largeFilesOnly: false,
    largeFileMinMb: DEFAULT_LARGE_FILE_MB,
    includeUnknownSize: false,
    scrollTop: 0,
  };
}

export function selectionScopeKey(focusedJobId: string | null): string {
  return focusedJobId || ALL_SCANS_SCOPE;
}

export function buildItemJobMap(posts: PostWithScan[]): Record<string, string> {
  const map: Record<string, string> = {};
  for (const post of posts) {
    for (const item of post.media_items) {
      map[item.id] = post._job_id;
    }
  }
  return map;
}

export function getScopedSelectedSet(
  selectedById: Record<string, string>,
  focusedJobId: string | null,
  validItemIds?: Set<string>
): Set<string> {
  const next = new Set<string>();
  for (const [itemId, jobId] of Object.entries(selectedById)) {
    if (focusedJobId && jobId !== focusedJobId) continue;
    if (validItemIds && !validItemIds.has(itemId)) continue;
    next.add(itemId);
  }
  return next;
}

export function applyToggleMediaSelection(params: {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
  itemId: string;
  itemJobId: string;
  focusedJobId: string | null;
  shiftKey?: boolean;
  visualOrderIds?: string[];
  itemJobMap?: Record<string, string>;
}): {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
} {
  const {
    selectedById,
    anchorByScope,
    itemId,
    itemJobId,
    focusedJobId,
    shiftKey = false,
    visualOrderIds,
    itemJobMap,
  } = params;
  const scope = selectionScopeKey(focusedJobId);
  const currentAnchor = anchorByScope[scope] ?? null;

  if (shiftKey && visualOrderIds && visualOrderIds.length > 0) {
    const anchorIdx = currentAnchor ? visualOrderIds.indexOf(currentAnchor) : -1;
    const targetIdx = visualOrderIds.indexOf(itemId);

    if (anchorIdx !== -1 && targetIdx !== -1) {
      const start = Math.min(anchorIdx, targetIdx);
      const end = Math.max(anchorIdx, targetIdx);
      const nextSelectedById = { ...selectedById };
      for (let i = start; i <= end; i += 1) {
        const rangeId = visualOrderIds[i];
        nextSelectedById[rangeId] = itemJobMap?.[rangeId] ?? itemJobId;
      }
      return {
        selectedById: nextSelectedById,
        anchorByScope,
      };
    }

    // Invalid, missing, or filtered-out anchor: safely establish anchor at target item.
    return {
      selectedById: {
        ...selectedById,
        [itemId]: itemJobMap?.[itemId] ?? itemJobId,
      },
      anchorByScope: {
        ...anchorByScope,
        [scope]: itemId,
      },
    };
  }

  const nextSelectedById = { ...selectedById };
  if (Object.prototype.hasOwnProperty.call(nextSelectedById, itemId)) {
    delete nextSelectedById[itemId];
  } else {
    nextSelectedById[itemId] = itemJobMap?.[itemId] ?? itemJobId;
  }

  return {
    selectedById: nextSelectedById,
    anchorByScope: {
      ...anchorByScope,
      [scope]: itemId,
    },
  };
}

export function applyTogglePostSelection(params: {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
  postItemIds: string[];
  jobId: string;
  focusedJobId: string | null;
}): {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
} {
  const { selectedById, anchorByScope, postItemIds, jobId, focusedJobId } = params;
  const scope = selectionScopeKey(focusedJobId);
  const allSelected =
    postItemIds.length > 0 &&
    postItemIds.every((id) => Object.prototype.hasOwnProperty.call(selectedById, id));

  const nextSelectedById = { ...selectedById };
  for (const id of postItemIds) {
    if (allSelected) {
      delete nextSelectedById[id];
    } else {
      nextSelectedById[id] = jobId;
    }
  }

  return {
    selectedById: nextSelectedById,
    anchorByScope: {
      ...anchorByScope,
      [scope]: allSelected ? null : postItemIds[0] ?? null,
    },
  };
}

export function applyBatchSelectionReplace(params: {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
  focusedJobId: string | null;
  entries: Array<{ id: string; jobId: string }>;
}): {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
} {
  const { selectedById, anchorByScope, focusedJobId, entries } = params;
  const scope = selectionScopeKey(focusedJobId);
  const nextSelectedById: Record<string, string> = {};

  if (focusedJobId) {
    for (const [id, jobId] of Object.entries(selectedById)) {
      if (jobId !== focusedJobId) {
        nextSelectedById[id] = jobId;
      }
    }
  }

  for (const entry of entries) {
    nextSelectedById[entry.id] = entry.jobId;
  }

  return {
    selectedById: nextSelectedById,
    anchorByScope: {
      ...anchorByScope,
      [scope]: null,
    },
  };
}

export function pruneDeletedJobFromSelection(params: {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
  deletedJobId: string;
  itemJobMap?: Record<string, string>;
}): {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
} {
  const { selectedById, anchorByScope, deletedJobId, itemJobMap } = params;
  const nextSelectedById: Record<string, string> = {};
  const removedItemIds = new Set<string>();

  for (const [id, jobId] of Object.entries(selectedById)) {
    if (jobId === deletedJobId) {
      removedItemIds.add(id);
    } else {
      nextSelectedById[id] = jobId;
    }
  }

  const nextAnchorByScope: Record<string, string | null> = {};
  for (const [scope, anchorId] of Object.entries(anchorByScope)) {
    if (scope === deletedJobId) continue;
    if (
      anchorId &&
      (removedItemIds.has(anchorId) || itemJobMap?.[anchorId] === deletedJobId)
    ) {
      nextAnchorByScope[scope] = null;
    } else {
      nextAnchorByScope[scope] = anchorId;
    }
  }

  return {
    selectedById: nextSelectedById,
    anchorByScope: nextAnchorByScope,
  };
}
