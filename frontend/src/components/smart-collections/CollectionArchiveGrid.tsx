import React, { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckSquare,
  Eye,
  Film,
  Image as ImageIcon,
  RotateCcw,
  Search,
  Square,
  Trash2,
} from "lucide-react";
import type {
  DiscoveredMediaItem,
  SmartCollectionItemRecord,
  SmartMediaAssetRecord,
} from "../../../../desktop/shared/types";
import { LocalVideoCardThumb } from "./LocalMediaPreview";
import {
  collectionItemToDiscoveredItem,
  formatBytes,
  formatDuration,
  localUrlForPath,
  toggleShiftRangeSelection,
} from "./smartCollectionsUtils";

interface CollectionArchiveGridProps {
  items: SmartCollectionItemRecord[];
  failedAssets: SmartMediaAssetRecord[];
  mode: "archive" | "failed";
  deletingItems?: boolean;
  onDeleteItems?: (itemIds: string[]) => Promise<void>;
  onRetryFailed: () => void;
  onOpenPreview: (item: DiscoveredMediaItem, localPath?: string | null) => void;
}

const ARCHIVE_PAGE_SIZE = 48;

export const CollectionArchiveGrid: React.FC<CollectionArchiveGridProps> = ({
  items,
  failedAssets,
  mode,
  deletingItems = false,
  onDeleteItems,
  onRetryFailed,
  onOpenPreview,
}) => {
  const [mediaFilter, setMediaFilter] = useState<"all" | "image" | "video">("all");
  const [platformFilter, setPlatformFilter] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [visibleLimit, setVisibleLimit] = useState(ARCHIVE_PAGE_SIZE);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [anchorId, setAnchorId] = useState<string | null>(null);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);

  useEffect(() => {
    const valid = new Set(items.map((it) => it.id));
    setSelectedIds((prev) => {
      const next = prev.filter((id) => valid.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [items]);

  const platforms = useMemo(
    () =>
      Array.from(new Set(items.map((it) => it.source_platform).filter(Boolean))).sort(),
    [items]
  );

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter((it) => {
      if (mediaFilter !== "all" && it.media_type !== mediaFilter) return false;
      if (platformFilter !== "all" && it.source_platform !== platformFilter) return false;
      if (
        q &&
        !it.filename.toLowerCase().includes(q) &&
        !it.source_relative_path.toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });
  }, [items, mediaFilter, platformFilter, search]);

  if (mode === "failed") {
    return (
      <div className="bg-surface border border-hairline rounded-2xl p-5 space-y-4 shadow-card">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-bold text-ink">
              Failed / Unreadable Media ({failedAssets.length})
            </h3>
            <p className="text-[11px] font-mono text-muted">
              Corrupted, locked, or incomplete files are reported separately and never silently imported as unique.
            </p>
          </div>
          {failedAssets.length > 0 && (
            <button
              type="button"
              onClick={onRetryFailed}
              className="px-3 py-1.5 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 cursor-pointer"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              <span>Retry Failed Analysis</span>
            </button>
          )}
        </div>

        {failedAssets.length === 0 ? (
          <div className="p-8 text-center text-xs font-mono text-muted rounded-xl bg-raised border border-hairline">
            No failed or unreadable files in this collection.
          </div>
        ) : (
          <div className="divide-y divide-hairline border border-hairline rounded-xl bg-page overflow-hidden">
            {failedAssets.map((fa) => (
              <div
                key={fa.id}
                className="px-4 py-3 flex items-start justify-between gap-3 text-xs font-mono"
              >
                <div className="flex items-start space-x-2.5 min-w-0">
                  <AlertCircle className="h-4 w-4 text-rose-500 shrink-0 mt-0.5" />
                  <div className="min-w-0">
                    <div className="font-semibold text-ink truncate">
                      [{fa.platform}] {fa.relative_path}
                    </div>
                    <div className="text-[11px] text-rose-500 mt-0.5">
                      {fa.analysis_error || "Analysis failed"}
                    </div>
                  </div>
                </div>
                <span className="text-[11px] text-muted shrink-0">
                  {formatBytes(fa.file_size)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  const pageItems = filteredItems.slice(0, visibleLimit);
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const allFilteredSelected =
    filteredItems.length > 0 && filteredItems.every((it) => selectedSet.has(it.id));

  const toggleSelectItem = (itemId: string, shiftKey: boolean) => {
    const orderedIds = filteredItems.map((it) => it.id);
    const { selectedIds: nextIds, nextAnchorId } = toggleShiftRangeSelection({
      orderedIds,
      selectedIds,
      targetId: itemId,
      anchorId,
      shiftKey,
    });
    setSelectedIds(nextIds);
    setAnchorId(nextAnchorId);
  };

  return (
    <div className="space-y-4">
      <div className="bg-surface border border-hairline rounded-2xl p-3 shadow-card space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: "all", label: `All (${items.length})` },
                {
                  id: "image",
                  label: `Photos (${items.filter((i) => i.media_type === "image").length})`,
                },
                {
                  id: "video",
                  label: `Videos (${items.filter((i) => i.media_type === "video").length})`,
                },
              ] as const
            ).map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => {
                  setMediaFilter(f.id);
                  setVisibleLimit(ARCHIVE_PAGE_SIZE);
                }}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer ${
                  mediaFilter === f.id
                    ? "bg-[#e53945] text-white"
                    : "bg-raised text-ink hover:bg-hairline/40"
                }`}
              >
                {f.label}
              </button>
            ))}

            {platforms.length > 1 && (
              <select
                value={platformFilter}
                onChange={(e) => setPlatformFilter(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-xs font-mono text-ink"
              >
                <option value="all">All Platforms</option>
                {platforms.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {onDeleteItems && filteredItems.length > 0 && (
              <button
                type="button"
                disabled={deletingItems}
                onClick={() => {
                  if (allFilteredSelected) {
                    const filteredSet = new Set(filteredItems.map((it) => it.id));
                    setSelectedIds((prev) => prev.filter((id) => !filteredSet.has(id)));
                  } else {
                    const merged = new Set(selectedIds);
                    filteredItems.forEach((it) => merged.add(it.id));
                    setSelectedIds(Array.from(merged));
                  }
                }}
                className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1.5 cursor-pointer disabled:opacity-50"
              >
                {allFilteredSelected ? (
                  <CheckSquare className="h-3.5 w-3.5 text-[#e53945]" />
                ) : (
                  <Square className="h-3.5 w-3.5 text-muted" />
                )}
                <span>{allFilteredSelected ? "Deselect All" : `Select All (${filteredItems.length})`}</span>
              </button>
            )}

            {onDeleteItems && selectedIds.length > 0 && (
              <>
                <button
                  type="button"
                  disabled={deletingItems}
                  onClick={() => setConfirmDeleteOpen(true)}
                  className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold flex items-center space-x-1.5 cursor-pointer disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>Delete Selected ({selectedIds.length})</span>
                </button>
                <button
                  type="button"
                  disabled={deletingItems}
                  onClick={() => {
                    setSelectedIds([]);
                    setConfirmDeleteOpen(false);
                  }}
                  className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-xs text-muted hover:text-ink cursor-pointer"
                >
                  Clear
                </button>
              </>
            )}

            <div className="relative w-56">
              <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search collection files..."
                className="w-full pl-8 pr-3 py-1.5 bg-page border border-hairline rounded-lg text-xs text-ink focus:outline-none focus:border-[#e53945]"
              />
            </div>
          </div>
        </div>

        {confirmDeleteOpen && selectedIds.length > 0 && onDeleteItems && (
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-hairline text-xs font-mono">
            <span className="text-rose-500">
              Delete {selectedIds.length} selected file(s) from this Collection folder, database, and JSON manifests? (Original files in Download Library folders stay safe unless moved.)
            </span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={deletingItems}
                onClick={async () => {
                  const targets = [...selectedIds];
                  setConfirmDeleteOpen(false);
                  await onDeleteItems(targets);
                  setSelectedIds([]);
                }}
                className="px-3 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-semibold cursor-pointer disabled:opacity-50"
              >
                {deletingItems ? "Deleting..." : "Confirm Delete"}
              </button>
              <button
                type="button"
                disabled={deletingItems}
                onClick={() => setConfirmDeleteOpen(false)}
                className="px-2.5 py-1 rounded-lg bg-raised border border-hairline text-[11px] text-ink hover:bg-hairline/40 cursor-pointer"
              >
                Cancel
              </button>
            </div>
          </div>
        )}
      </div>

      {pageItems.length === 0 ? (
        <div className="bg-surface border border-hairline rounded-2xl p-10 text-center text-xs font-mono text-muted">
          No approved media in this collection yet. Run a scan or review pending duplicate albums.
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-3">
            {pageItems.map((it) => {
              const src = localUrlForPath(it.absolute_path);
              const isSelected = selectedSet.has(it.id);
              return (
                <div
                  key={it.id}
                  onClick={() =>
                    onOpenPreview(collectionItemToDiscoveredItem(it), it.absolute_path)
                  }
                  className={`bg-surface border rounded-xl overflow-hidden transition-all cursor-pointer group flex flex-col ${
                    isSelected
                      ? "border-[#e53945] ring-2 ring-[#e53945]/40"
                      : "border-hairline hover:border-[#e53945]/60"
                  }`}
                >
                  <div className="relative h-36 bg-page overflow-hidden">
                    {src ? (
                      it.media_type === "image" ? (
                        <img
                          src={src}
                          alt={it.filename}
                          loading="lazy"
                          decoding="async"
                          className="w-full h-full object-cover group-hover:scale-[1.02] transition-transform"
                        />
                      ) : (
                        <LocalVideoCardThumb
                          assetId={it.asset_id}
                          absPath={it.absolute_path}
                          videoCodec={it.video_codec}
                          className="w-full h-full object-cover"
                        />
                      )
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-muted">
                        {it.media_type === "image" ? (
                          <ImageIcon className="h-6 w-6" />
                        ) : (
                          <Film className="h-6 w-6" />
                        )}
                      </div>
                    )}
                    <span className="absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded bg-black/70 text-white text-[9px] font-mono">
                      {it.source_platform}
                    </span>
                    {onDeleteItems && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          toggleSelectItem(it.id, e.shiftKey);
                        }}
                        title={isSelected ? "Deselect item" : "Select item (Shift-click range)"}
                        className={`absolute top-1.5 right-1.5 h-5 w-5 rounded flex items-center justify-center border transition-all cursor-pointer ${
                          isSelected
                            ? "bg-[#e53945] border-[#e53945] text-white"
                            : "bg-black/60 border-white/40 text-transparent opacity-80 group-hover:opacity-100 hover:border-white"
                        }`}
                      >
                        <Check className="h-3.5 w-3.5" />
                      </button>
                    )}
                    <span className="absolute bottom-1.5 right-1.5 p-1 rounded bg-black/60 text-white opacity-0 group-hover:opacity-100 transition-opacity">
                      <Eye className="h-3 w-3" />
                    </span>
                    {it.media_type === "video" && it.duration_seconds && (
                      <span className="absolute bottom-1.5 left-1.5 px-1.5 py-0.5 rounded bg-black/75 text-white text-[9px] font-mono">
                        {formatDuration(it.duration_seconds)}
                      </span>
                    )}
                  </div>
                  <div className="p-2 text-[10px] font-mono space-y-0.5">
                    <div className="font-semibold text-ink truncate" title={it.filename}>
                      {it.filename}
                    </div>
                    <div className="text-muted flex items-center justify-between">
                      <span>
                        {it.width && it.height ? `${it.width}×${it.height}` : it.media_type}
                      </span>
                      <span>{formatBytes(it.file_size)}</span>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {visibleLimit < filteredItems.length && (
            <div className="flex justify-center pt-2">
              <button
                type="button"
                onClick={() => setVisibleLimit((n) => n + ARCHIVE_PAGE_SIZE)}
                className="px-4 py-2 rounded-xl bg-surface border border-hairline text-xs font-mono text-ink hover:bg-raised cursor-pointer"
              >
                Load More ({filteredItems.length - visibleLimit} remaining)
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
};
