import { useCallback, useMemo, useState } from "react";
import type { DiscoveredMediaItem } from "../../../../desktop/shared/types";
import {
  applyBatchSelectionReplace,
  applyToggleMediaSelection,
  applyTogglePostSelection,
  buildItemJobMap,
  getScopedSelectedSet,
  pruneDeletedJobFromSelection,
  selectionScopeKey,
} from "./selectionUtils";
import { isItemHandled, isItemSkipped, type MediaFilter, type PostWithScan } from "./types";
import { visibleMedia } from "./utils";

export interface ScanSelectionControl {
  selectedById: Record<string, string>;
  anchorByScope: Record<string, string | null>;
  onSelectionStateChange: (
    updater: (prev: {
      selectedById: Record<string, string>;
      anchorByScope: Record<string, string | null>;
    }) => {
      selectedById: Record<string, string>;
      anchorByScope: Record<string, string | null>;
    }
  ) => void;
}

/** Selection persists independently from view mounting and filters. */
export function useScanSelection(
  posts: PostWithScan[],
  visiblePosts: PostWithScan[],
  filter: MediaFilter,
  downloaded: Set<string>,
  skipped: Set<string> = new Set(),
  showNewOnly: boolean = false,
  hideSkipped: boolean = false,
  focusedJobId: string | null = null,
  externalControl?: ScanSelectionControl
) {
  const [localState, setLocalState] = useState<{
    selectedById: Record<string, string>;
    anchorByScope: Record<string, string | null>;
  }>({
    selectedById: {},
    anchorByScope: {},
  });

  const selectedById = externalControl ? externalControl.selectedById : localState.selectedById;
  const anchorByScope = externalControl ? externalControl.anchorByScope : localState.anchorByScope;

  const updateSelectionState = useCallback(
    (
      updater: (prev: {
        selectedById: Record<string, string>;
        anchorByScope: Record<string, string | null>;
      }) => {
        selectedById: Record<string, string>;
        anchorByScope: Record<string, string | null>;
      }
    ) => {
      if (externalControl) {
        externalControl.onSelectionStateChange(updater);
      } else {
        setLocalState(updater);
      }
    },
    [externalControl]
  );

  const itemJobMap = useMemo(() => buildItemJobMap(posts), [posts]);

  const validItemIds = useMemo(() => {
    const ids = new Set<string>();
    for (const post of posts) {
      for (const item of post.media_items) {
        ids.add(item.id);
      }
    }
    return ids;
  }, [posts]);

  const selected = useMemo(
    () => getScopedSelectedSet(selectedById, focusedJobId, validItemIds),
    [selectedById, focusedJobId, validItemIds]
  );

  const anchorId = useMemo(
    () => anchorByScope[selectionScopeKey(focusedJobId)] ?? null,
    [anchorByScope, focusedJobId]
  );

  const visibleEntries = useMemo(
    () =>
      visiblePosts.flatMap((post) =>
        visibleMedia(post, filter)
          .filter(
            (item) =>
              (!showNewOnly || !isItemHandled(item, downloaded, skipped)) &&
              (!hideSkipped || !isItemSkipped(item, skipped))
          )
          .map((item) => ({ item, jobId: post._job_id }))
      ),
    [visiblePosts, filter, downloaded, skipped, showNewOnly, hideSkipped]
  );

  const visibleItems = useMemo(
    () => visibleEntries.map((entry) => entry.item),
    [visibleEntries]
  );

  const selectedItems = useMemo<DiscoveredMediaItem[]>(() => {
    if (selected.size === 0) return [];
    const items: DiscoveredMediaItem[] = [];
    for (const post of posts) {
      if (focusedJobId && post._job_id !== focusedJobId) continue;
      for (const item of post.media_items) {
        if (selected.has(item.id)) {
          items.push(item);
        }
      }
    }
    return items;
  }, [posts, focusedJobId, selected]);

  const toggleMedia = useCallback(
    (itemId: string, options?: { shiftKey?: boolean; visualOrderIds?: string[] }) => {
      const itemJobId = itemJobMap[itemId] ?? focusedJobId ?? "";
      updateSelectionState((prev) =>
        applyToggleMediaSelection({
          selectedById: prev.selectedById,
          anchorByScope: prev.anchorByScope,
          itemId,
          itemJobId,
          focusedJobId,
          shiftKey: options?.shiftKey ?? false,
          visualOrderIds: options?.visualOrderIds,
          itemJobMap,
        })
      );
    },
    [focusedJobId, itemJobMap, updateSelectionState]
  );

  const togglePost = useCallback(
    (post: PostWithScan, mediaFilter: MediaFilter = "all") => {
      const ids = visibleMedia(post, mediaFilter)
        .filter(
          (item) =>
            (!showNewOnly || !isItemHandled(item, downloaded, skipped)) &&
            (!hideSkipped || !isItemSkipped(item, skipped))
        )
        .map((item) => item.id);
      updateSelectionState((prev) =>
        applyTogglePostSelection({
          selectedById: prev.selectedById,
          anchorByScope: prev.anchorByScope,
          postItemIds: ids,
          jobId: post._job_id,
          focusedJobId,
        })
      );
    },
    [downloaded, skipped, showNewOnly, hideSkipped, focusedJobId, updateSelectionState]
  );

  const selectAllVisible = useCallback(() => {
    const entries = visibleEntries
      .filter((entry) => !isItemSkipped(entry.item, skipped))
      .map((entry) => ({ id: entry.item.id, jobId: entry.jobId }));
    updateSelectionState((prev) =>
      applyBatchSelectionReplace({
        selectedById: prev.selectedById,
        anchorByScope: prev.anchorByScope,
        focusedJobId,
        entries,
      })
    );
  }, [visibleEntries, skipped, focusedJobId, updateSelectionState]);

  const selectOnlyNew = useCallback(() => {
    const entries = visibleEntries
      .filter((entry) => !isItemHandled(entry.item, downloaded, skipped))
      .map((entry) => ({ id: entry.item.id, jobId: entry.jobId }));
    updateSelectionState((prev) =>
      applyBatchSelectionReplace({
        selectedById: prev.selectedById,
        anchorByScope: prev.anchorByScope,
        focusedJobId,
        entries,
      })
    );
  }, [visibleEntries, downloaded, skipped, focusedJobId, updateSelectionState]);

  const clearSelection = useCallback(() => {
    updateSelectionState((prev) =>
      applyBatchSelectionReplace({
        selectedById: prev.selectedById,
        anchorByScope: prev.anchorByScope,
        focusedJobId,
        entries: [],
      })
    );
  }, [focusedJobId, updateSelectionState]);

  const selectByType = useCallback(
    (type: "image" | "video") => {
      const entries = visibleEntries
        .filter(
          (entry) =>
            entry.item.media_type === type && !isItemSkipped(entry.item, skipped)
        )
        .map((entry) => ({ id: entry.item.id, jobId: entry.jobId }));
      updateSelectionState((prev) =>
        applyBatchSelectionReplace({
          selectedById: prev.selectedById,
          anchorByScope: prev.anchorByScope,
          focusedJobId,
          entries,
        })
      );
    },
    [visibleEntries, skipped, focusedJobId, updateSelectionState]
  );

  const selectAlbums = useCallback(() => {
    const entries = visiblePosts
      .filter((post) => post.media_items.length > 1)
      .flatMap((post) =>
        visibleMedia(post, filter)
          .filter((item) => !isItemSkipped(item, skipped))
          .map((item) => ({ id: item.id, jobId: post._job_id }))
      );
    updateSelectionState((prev) =>
      applyBatchSelectionReplace({
        selectedById: prev.selectedById,
        anchorByScope: prev.anchorByScope,
        focusedJobId,
        entries,
      })
    );
  }, [visiblePosts, filter, skipped, focusedJobId, updateSelectionState]);

  const invertSelection = useCallback(() => {
    const entries = visibleEntries
      .filter(
        (entry) =>
          !selected.has(entry.item.id) && !isItemSkipped(entry.item, skipped)
      )
      .map((entry) => ({ id: entry.item.id, jobId: entry.jobId }));
    updateSelectionState((prev) =>
      applyBatchSelectionReplace({
        selectedById: prev.selectedById,
        anchorByScope: prev.anchorByScope,
        focusedJobId,
        entries,
      })
    );
  }, [visibleEntries, selected, skipped, focusedJobId, updateSelectionState]);

  const pruneJobSelection = useCallback(
    (deletedJobId: string) => {
      updateSelectionState((prev) =>
        pruneDeletedJobFromSelection({
          selectedById: prev.selectedById,
          anchorByScope: prev.anchorByScope,
          deletedJobId,
          itemJobMap,
        })
      );
    },
    [itemJobMap, updateSelectionState]
  );

  return {
    selected,
    anchorId,
    selectedItems,
    visibleItems,
    toggleMedia,
    togglePost,
    selectAllVisible,
    selectOnlyNew,
    clearSelection,
    selectByType,
    selectAlbums,
    invertSelection,
    pruneJobSelection,
  };
}
