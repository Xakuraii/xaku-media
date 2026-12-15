import React, { useMemo, useRef, useState } from "react";
import {
  Check,
  Columns2,
  Crown,
  Eye,
  Film,
  FolderOpen,
  Image as ImageIcon,
  Layers,
  Pause,
  Play,
  ShieldCheck,
  Sparkles,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type {
  DiscoveredMediaItem,
  SmartDuplicateGroupRecord,
  SmartDuplicateMemberRecord,
} from "../../../../desktop/shared/types";
import { LocalPlayableVideo, LocalVideoCardThumb } from "./LocalMediaPreview";
import {
  buildBulkActionResolutions,
  buildSelectedGroupResolutions,
  formatBytes,
  formatDuration,
  formatSimilarityPercent,
  localUrlForPath,
  matchKindBadgeInfo,
  memberToDiscoveredItem,
  toggleShiftRangeSelection,
  type BulkResolutionItem,
} from "./smartCollectionsUtils";

interface DuplicateReviewViewProps {
  groups: SmartDuplicateGroupRecord[];
  busyGroupId: string | null;
  bulkBusy?: boolean;
  onUpdateSelection: (groupId: string, selectedKeeperIds: string[]) => void;
  onResolveGroup: (params: {
    group_id: string;
    action:
      | "keep_selected"
      | "keep_recommended"
      | "keep_all"
      | "not_duplicate"
      | "replace_existing"
      | "review_later";
    keeper_asset_ids?: string[];
  }) => Promise<void>;
  onBatchResolveGroups?: (resolutions: BulkResolutionItem[]) => Promise<void>;
  onClearAllSelections?: (groupIds: string[]) => Promise<void>;
  onOpenPreview: (item: DiscoveredMediaItem, localPath?: string | null) => void;
}

const ALBUMS_PAGE_SIZE = 15;

export const DuplicateReviewView: React.FC<DuplicateReviewViewProps> = ({
  groups,
  busyGroupId,
  bulkBusy = false,
  onUpdateSelection,
  onResolveGroup,
  onBatchResolveGroups,
  onClearAllSelections,
  onOpenPreview,
}) => {
  const [visibleLimit, setVisibleLimit] = useState(ALBUMS_PAGE_SIZE);
  const [anchors, setAnchors] = useState<Record<string, string | null>>({});
  const [confirmBulkAction, setConfirmBulkAction] = useState<
    "keep_recommended" | "keep_all" | "not_duplicate" | null
  >(null);
  const [comparePair, setComparePair] = useState<{
    group: SmartDuplicateGroupRecord;
    left: SmartDuplicateMemberRecord;
    right: SmartDuplicateMemberRecord;
  } | null>(null);
  const [zoomed, setZoomed] = useState(false);
  const [syncPlaying, setSyncPlaying] = useState(false);
  const leftVidRef = useRef<HTMLVideoElement | null>(null);
  const rightVidRef = useRef<HTMLVideoElement | null>(null);

  const selectedResolutions = useMemo(
    () => buildSelectedGroupResolutions(groups),
    [groups]
  );
  const recommendedCount = useMemo(
    () => groups.filter((g) => Boolean(g.recommended_asset_id)).length,
    [groups]
  );
  const totalSelectedVersions = useMemo(
    () =>
      groups.reduce(
        (acc, g) => acc + (g.selected_keeper_ids ? g.selected_keeper_ids.length : 0),
        0
      ),
    [groups]
  );

  const visibleGroups = useMemo(
    () => groups.slice(0, visibleLimit),
    [groups, visibleLimit]
  );

  const openParentFolder = async (absPath?: string | null) => {
    if (!absPath || !window.api?.openMediaExternally) return;
    const sep = absPath.includes("\\") ? "\\" : "/";
    const idx = Math.max(absPath.lastIndexOf("\\"), absPath.lastIndexOf("/"));
    const dir = idx > 0 ? absPath.slice(0, idx) : absPath;
    await window.api.openMediaExternally(dir.replace(/[\\/]+$/, "") || sep);
  };

  const handleCardToggle = (
    group: SmartDuplicateGroupRecord,
    memberId: string,
    shiftKey: boolean
  ) => {
    const orderedIds = group.members.map((m) => m.asset_id);
    const { selectedIds, nextAnchorId } = toggleShiftRangeSelection({
      orderedIds,
      selectedIds: group.selected_keeper_ids || [],
      targetId: memberId,
      anchorId: anchors[group.id] ?? null,
      shiftKey,
    });
    setAnchors((prev) => ({ ...prev, [group.id]: nextAnchorId }));
    onUpdateSelection(group.id, selectedIds);
  };

  const handleSyncPlayPause = () => {
    const l = leftVidRef.current;
    const r = rightVidRef.current;
    if (!l || !r) return;
    if (syncPlaying) {
      l.pause();
      r.pause();
      setSyncPlaying(false);
    } else {
      r.currentTime = l.currentTime;
      void l.play();
      void r.play();
      setSyncPlaying(true);
    }
  };

  if (groups.length === 0) {
    return (
      <div className="bg-surface border border-hairline rounded-2xl p-10 text-center space-y-2 shadow-card">
        <ShieldCheck className="h-9 w-9 text-emerald-500 mx-auto" />
        <h3 className="text-sm font-bold text-ink">No Pending Duplicate Reviews</h3>
        <p className="text-xs font-mono text-muted max-w-md mx-auto">
          All discovered unique items have been automatically imported, and all detected duplicate albums are resolved.
        </p>
      </div>
    );
  }

  const runBulkResolutions = async (resolutions: BulkResolutionItem[]) => {
    if (resolutions.length === 0 || bulkBusy) return;
    setConfirmBulkAction(null);
    if (onBatchResolveGroups) {
      await onBatchResolveGroups(resolutions);
      return;
    }
    for (const r of resolutions) {
      await onResolveGroup({
        group_id: r.group_id,
        action: r.action,
        keeper_asset_ids: r.keeper_asset_ids,
      });
    }
  };

  return (
    <div className="space-y-4">
      <div className="sticky top-0 z-20 bg-surface/95 backdrop-blur border border-hairline rounded-2xl p-3.5 shadow-card space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
            <span className="font-semibold text-ink">
              Showing {visibleGroups.length} of {groups.length} suspected duplicate albums
            </span>
            {selectedResolutions.length > 0 && (
              <span className="px-2 py-0.5 rounded-full bg-[#e53945]/15 text-[#e53945] text-[10px] font-semibold">
                {selectedResolutions.length}{" "}
                {selectedResolutions.length === 1 ? "album" : "albums"} selected (
                {totalSelectedVersions} {totalSelectedVersions === 1 ? "item" : "items"})
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {selectedResolutions.length > 0 && (
              <>
                <button
                  type="button"
                  disabled={bulkBusy || busyGroupId !== null}
                  onClick={() => void runBulkResolutions(selectedResolutions)}
                  className="px-3 py-1.5 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white text-[11px] font-semibold flex items-center space-x-1 cursor-pointer disabled:opacity-50"
                >
                  <Check className="h-3.5 w-3.5" />
                  <span>
                    Apply Selected ({selectedResolutions.length})
                  </span>
                </button>
                <button
                  type="button"
                  disabled={bulkBusy || busyGroupId !== null}
                  onClick={() => {
                    const gids = groups
                      .filter((g) => (g.selected_keeper_ids?.length || 0) > 0)
                      .map((g) => g.id);
                    if (onClearAllSelections) {
                      void onClearAllSelections(gids);
                    } else {
                      gids.forEach((gid) => onUpdateSelection(gid, []));
                    }
                  }}
                  className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-[11px] font-medium text-muted hover:text-ink hover:bg-hairline/40 cursor-pointer disabled:opacity-50"
                >
                  Clear Selections
                </button>
              </>
            )}

            {recommendedCount > 0 && (
              <button
                type="button"
                disabled={bulkBusy || busyGroupId !== null}
                onClick={() => setConfirmBulkAction("keep_recommended")}
                className="px-2.5 py-1.5 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-emerald-500 hover:bg-emerald-500/25 text-[11px] font-semibold flex items-center space-x-1 cursor-pointer disabled:opacity-50"
              >
                <Crown className="h-3.5 w-3.5" />
                <span>Keep Best All ({recommendedCount})</span>
              </button>
            )}

            <button
              type="button"
              disabled={bulkBusy || busyGroupId !== null}
              onClick={() => setConfirmBulkAction("keep_all")}
              className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-[11px] font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer disabled:opacity-50"
            >
              <Layers className="h-3.5 w-3.5" />
              <span>Keep All ({groups.length})</span>
            </button>

            <button
              type="button"
              disabled={bulkBusy || busyGroupId !== null}
              onClick={() => setConfirmBulkAction("not_duplicate")}
              className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-[11px] font-medium text-muted hover:text-ink hover:bg-hairline/40 cursor-pointer disabled:opacity-50"
            >
              Not Duplicate All ({groups.length})
            </button>
          </div>
        </div>

        <p className="text-[11px] font-mono text-muted">
          Check keepers across multiple albums and click Apply Selected at the top, or use Shift-click to select ranges inside an album.
        </p>

        {confirmBulkAction && (
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-hairline text-xs font-mono">
            <span className="text-ink">
              {confirmBulkAction === "keep_recommended"
                ? `Apply Keep Best across all ${recommendedCount} recommended albums? Lower-quality Collection copies will be safely swapped.`
                : confirmBulkAction === "keep_all"
                  ? `Keep every version across all ${groups.length} pending albums?`
                  : `Mark all ${groups.length} pending albums as Not Duplicate?`}
            </span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={bulkBusy}
                onClick={() =>
                  void runBulkResolutions(
                    buildBulkActionResolutions(groups, confirmBulkAction)
                  )
                }
                className="px-3 py-1 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white text-[11px] font-semibold cursor-pointer disabled:opacity-50"
              >
                {bulkBusy ? "Applying..." : "Confirm All"}
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                onClick={() => setConfirmBulkAction(null)}
                className="px-2.5 py-1 rounded-lg bg-raised border border-hairline text-[11px] text-ink hover:bg-hairline/40 cursor-pointer"
              >
                Cancel
              </button>
            </div>
          </div>
        )}
      </div>

      {visibleGroups.map((group, idx) => {
        const selectedSet = new Set(group.selected_keeper_ids || []);
        const badge = matchKindBadgeInfo(group.match_kind);
        const isBusy = busyGroupId === group.id;
        const hasExistingMember = group.members.some((m) => m.is_existing_collection);
        const selectedIncludesOnlyNew =
          selectedSet.size > 0 &&
          hasExistingMember &&
          group.members
            .filter((m) => selectedSet.has(m.asset_id))
            .every((m) => !m.is_existing_collection);

        return (
          <div
            key={group.id}
            className="bg-surface border border-hairline rounded-2xl p-4 space-y-3 shadow-card"
          >
            {/* Album Header */}
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-hairline pb-3">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-bold text-ink">
                    Album #{idx + 1} · {group.members.length} candidates
                  </span>
                  <span
                    className={`px-2 py-0.5 rounded-full border text-[10px] font-mono font-semibold ${badge.className}`}
                  >
                    {badge.label}
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-raised border border-hairline text-[10px] font-mono text-ink/80">
                    Confidence {formatSimilarityPercent(group.confidence)}
                  </span>
                  {selectedSet.size > 0 && (
                    <span className="px-2 py-0.5 rounded-full bg-[#e53945]/15 text-[#e53945] text-[10px] font-mono font-semibold">
                      {selectedSet.size} selected to keep
                    </span>
                  )}
                </div>
                <p className="text-[11px] font-mono text-muted">
                  {group.summary_reason}
                  {group.recommendation_reason ? ` — ${group.recommendation_reason}` : ""}
                </p>
              </div>

              {/* Album Decision Controls */}
              <div className="flex flex-wrap items-center gap-1.5">
                {group.members.length >= 2 && (
                  <button
                    type="button"
                    onClick={() => {
                      setZoomed(false);
                      setSyncPlaying(false);
                      setComparePair({
                        group,
                        left: group.members[0],
                        right: group.members[1],
                      });
                    }}
                    className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-[11px] font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
                  >
                    <Columns2 className="h-3.5 w-3.5" />
                    <span>Side-by-Side</span>
                  </button>
                )}

                {selectedSet.size > 0 && (
                  <button
                    type="button"
                    disabled={isBusy || bulkBusy}
                    onClick={() =>
                      void onResolveGroup({
                        group_id: group.id,
                        action: selectedIncludesOnlyNew
                          ? "replace_existing"
                          : "keep_selected",
                        keeper_asset_ids: Array.from(selectedSet),
                      })
                    }
                    className="px-3 py-1.5 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                  >
                    {selectedIncludesOnlyNew
                      ? `Replace Existing (${selectedSet.size})`
                      : `Keep Selected (${selectedSet.size})`}
                  </button>
                )}

                {group.recommended_asset_id && (
                  <button
                    type="button"
                    disabled={isBusy || bulkBusy}
                    onClick={() =>
                      void onResolveGroup({
                        group_id: group.id,
                        action: "keep_recommended",
                        keeper_asset_ids: [group.recommended_asset_id!],
                      })
                    }
                    className="px-2.5 py-1.5 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-emerald-500 hover:bg-emerald-500/25 text-[11px] font-semibold flex items-center space-x-1 cursor-pointer disabled:opacity-50"
                  >
                    <Crown className="h-3.5 w-3.5" />
                    <span>Keep Best</span>
                  </button>
                )}

                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() =>
                    void onResolveGroup({
                      group_id: group.id,
                      action: "keep_all",
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-[11px] font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer disabled:opacity-50"
                >
                  <Layers className="h-3.5 w-3.5" />
                  <span>Keep All</span>
                </button>

                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() =>
                    void onResolveGroup({
                      group_id: group.id,
                      action: "not_duplicate",
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg bg-raised border border-hairline text-[11px] font-medium text-ink hover:bg-hairline/40 cursor-pointer disabled:opacity-50"
                >
                  Not Duplicate
                </button>

                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() =>
                    void onResolveGroup({
                      group_id: group.id,
                      action: "review_later",
                      keeper_asset_ids: Array.from(selectedSet),
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg bg-page border border-hairline text-[11px] font-mono text-muted hover:text-ink cursor-pointer"
                >
                  Review Later
                </button>
              </div>
            </div>

            {/* Horizontal Scan-Media-Style Media Strip */}
            <div className="flex items-stretch gap-3 overflow-x-auto pb-1.5">
              {group.members.map((m) => {
                const isSelected = selectedSet.has(m.asset_id);
                const mediaSrc = localUrlForPath(m.absolute_path);

                return (
                  <div
                    key={m.asset_id}
                    onClick={(e) => handleCardToggle(group, m.asset_id, e.shiftKey)}
                    className={`w-64 shrink-0 rounded-xl border overflow-hidden transition-all cursor-pointer flex flex-col select-none ${
                      isSelected
                        ? "border-[#e53945] ring-2 ring-[#e53945]/25 bg-[#e53945]/5"
                        : m.is_recommended
                        ? "border-emerald-500/40 bg-raised hover:border-emerald-500/70"
                        : "border-hairline bg-raised hover:border-ink/25"
                    }`}
                  >
                    {/* Thumbnail Area */}
                    <div className="relative h-40 bg-page overflow-hidden group">
                      {mediaSrc ? (
                        m.media_type === "image" ? (
                          <img
                            src={mediaSrc}
                            alt={m.filename}
                            loading="lazy"
                            decoding="async"
                            className="w-full h-full object-cover"
                          />
                        ) : (
                          <LocalVideoCardThumb
                            assetId={m.asset_id}
                            absPath={m.absolute_path}
                            videoCodec={m.video_codec}
                            className="w-full h-full object-cover"
                          />
                        )
                      ) : (
                        <div className="w-full h-full flex items-center justify-center text-muted">
                          {m.media_type === "image" ? (
                            <ImageIcon className="h-8 w-8" />
                          ) : (
                            <Film className="h-8 w-8" />
                          )}
                        </div>
                      )}

                      {/* Top Badges */}
                      <div className="absolute top-2 left-2 right-2 flex items-start justify-between gap-1">
                        <div className="flex flex-wrap gap-1">
                          <span
                            className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold backdrop-blur-sm ${
                              m.is_existing_collection
                                ? "bg-indigo-600/85 text-white"
                                : "bg-black/70 text-white"
                            }`}
                          >
                            {m.is_existing_collection ? "In Collection" : m.platform}
                          </span>
                          {m.is_recommended && (
                            <span className="px-1.5 py-0.5 rounded bg-emerald-600/90 text-white text-[10px] font-mono font-semibold flex items-center space-x-0.5">
                              <Sparkles className="h-2.5 w-2.5" />
                              <span>Best</span>
                            </span>
                          )}
                        </div>

                        <div
                          className={`h-5 w-5 rounded-md flex items-center justify-center border ${
                            isSelected
                              ? "bg-[#e53945] border-[#e53945] text-white"
                              : "bg-black/50 border-white/40 text-transparent"
                          }`}
                        >
                          <Check className="h-3.5 w-3.5" />
                        </div>
                      </div>

                      {/* Bottom Right Actions (Preview + Folder) */}
                      <div
                        className="absolute bottom-2 right-2 flex items-center space-x-1"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <button
                          type="button"
                          onClick={() =>
                            onOpenPreview(memberToDiscoveredItem(m), m.absolute_path)
                          }
                          className="p-1.5 rounded-lg bg-black/70 hover:bg-black text-white transition-colors cursor-pointer"
                          title="Full-screen preview"
                        >
                          <Eye className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => void openParentFolder(m.absolute_path)}
                          className="p-1.5 rounded-lg bg-black/70 hover:bg-black text-white transition-colors cursor-pointer"
                          title="Open source folder"
                        >
                          <FolderOpen className="h-3.5 w-3.5" />
                        </button>
                      </div>

                      {m.media_type === "video" && m.duration_seconds && (
                        <div className="absolute bottom-2 left-2 px-1.5 py-0.5 rounded bg-black/75 text-white text-[10px] font-mono">
                          {formatDuration(m.duration_seconds)}
                        </div>
                      )}
                    </div>

                    {/* Metadata Footer */}
                    <div className="p-2.5 space-y-1 flex-1 flex flex-col justify-between text-[11px] font-mono">
                      <div>
                        <div
                          className="font-semibold text-ink truncate"
                          title={m.relative_path}
                        >
                          {m.filename}
                        </div>
                        <div className="text-[10px] text-muted truncate">
                          {m.width && m.height ? `${m.width}×${m.height} · ` : ""}
                          {formatBytes(m.file_size)} · Sim{" "}
                          {formatSimilarityPercent(m.similarity_score)}
                        </div>
                      </div>

                      <div className="pt-1 border-t border-hairline/70 space-y-0.5">
                        <div className="text-[10px] text-ink/80 line-clamp-2">
                          {m.match_reason}
                        </div>
                        {m.overlap_seconds != null && (
                          <div className="text-[10px] text-amber-500">
                            Overlap: {m.overlap_seconds.toFixed(1)}s (
                            {Math.round((m.overlap_coverage || 0) * 100)}%)
                          </div>
                        )}
                        <div className="text-[10px] text-muted truncate">
                          Quality {m.quality_score.toFixed(1)} · {m.quality_notes}
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}

      {visibleLimit < groups.length && (
        <div className="flex justify-center pt-2">
          <button
            type="button"
            onClick={() => setVisibleLimit((n) => n + ALBUMS_PAGE_SIZE)}
            className="px-4 py-2 rounded-xl bg-surface border border-hairline text-xs font-mono text-ink hover:bg-raised cursor-pointer"
          >
            Load {Math.min(ALBUMS_PAGE_SIZE, groups.length - visibleLimit)} More Albums (
            {groups.length - visibleLimit} remaining)
          </button>
        </div>
      )}

      {/* Side-by-Side Comparison Modal */}
      {comparePair && (
        <div className="fixed inset-0 z-50 bg-black/85 backdrop-blur-sm flex flex-col p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-3 text-white">
            <div className="flex items-center space-x-3">
              <Columns2 className="h-5 w-5 text-[#e53945]" />
              <div>
                <h3 className="text-sm font-bold">Side-by-Side Comparison</h3>
                <p className="text-[11px] font-mono text-white/70">
                  {comparePair.group.summary_reason}
                </p>
              </div>
            </div>

            <div className="flex items-center space-x-2">
              {comparePair.group.media_type === "image" ? (
                <button
                  type="button"
                  onClick={() => setZoomed((z) => !z)}
                  className="px-3 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-xs font-mono flex items-center space-x-1.5 cursor-pointer"
                >
                  {zoomed ? (
                    <ZoomOut className="h-3.5 w-3.5" />
                  ) : (
                    <ZoomIn className="h-3.5 w-3.5" />
                  )}
                  <span>{zoomed ? "Fit View" : "Inspect 150%"}</span>
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleSyncPlayPause}
                  className="px-3 py-1.5 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-xs font-semibold flex items-center space-x-1.5 cursor-pointer"
                >
                  {syncPlaying ? (
                    <Pause className="h-3.5 w-3.5" />
                  ) : (
                    <Play className="h-3.5 w-3.5" />
                  )}
                  <span>{syncPlaying ? "Pause Both" : "Sync Play Both"}</span>
                </button>
              )}

              <button
                type="button"
                onClick={() => setComparePair(null)}
                className="p-2 rounded-lg bg-white/10 hover:bg-white/20 cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 flex-1 min-h-0">
            {(["left", "right"] as const).map((side) => {
              const member = comparePair[side];
              const src = localUrlForPath(member.absolute_path);
              return (
                <div
                  key={side}
                  className="bg-black/60 border border-white/15 rounded-2xl p-3 flex flex-col min-h-0 space-y-2"
                >
                  <div className="flex items-center justify-between gap-2 text-xs font-mono text-white">
                    <select
                      value={member.asset_id}
                      onChange={(e) => {
                        const found = comparePair.group.members.find(
                          (m) => m.asset_id === e.target.value
                        );
                        if (found) {
                          setComparePair((prev) =>
                            prev ? { ...prev, [side]: found } : null
                          );
                        }
                      }}
                      className="bg-white/10 border border-white/20 rounded-lg px-2 py-1 text-xs text-white focus:outline-none"
                    >
                      {comparePair.group.members.map((m) => (
                        <option key={m.asset_id} value={m.asset_id} className="text-black">
                          [{m.is_existing_collection ? "Collection" : m.platform}] {m.filename}
                        </option>
                      ))}
                    </select>
                    <span className="text-[11px] text-white/75">
                      {member.width && member.height
                        ? `${member.width}×${member.height} · `
                        : ""}
                      {formatBytes(member.file_size)}
                    </span>
                  </div>

                  <div className="flex-1 min-h-0 overflow-auto flex items-center justify-center bg-black rounded-xl">
                    {src ? (
                      member.media_type === "image" ? (
                        <img
                          src={src}
                          alt={member.filename}
                          className={`transition-transform ${
                            zoomed
                              ? "scale-150 cursor-zoom-out"
                              : "max-h-full max-w-full object-contain cursor-zoom-in"
                          }`}
                          onClick={() => setZoomed((z) => !z)}
                        />
                      ) : (
                        <LocalPlayableVideo
                          absPath={member.absolute_path}
                          videoCodec={member.video_codec}
                          videoRef={side === "left" ? leftVidRef : rightVidRef}
                          className="max-h-full max-w-full"
                        />
                      )
                    ) : (
                      <div className="text-xs font-mono text-white/60">
                        File missing or unreadable
                      </div>
                    )}
                  </div>

                  <div className="flex items-center justify-between text-[11px] font-mono text-white/80">
                    <span>
                      Quality {member.quality_score.toFixed(1)} · {member.quality_notes}
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        void onResolveGroup({
                          group_id: comparePair.group.id,
                          action: member.is_existing_collection
                            ? "keep_selected"
                            : "replace_existing",
                          keeper_asset_ids: [member.asset_id],
                        }).then(() => setComparePair(null))
                      }
                      className="px-2.5 py-1 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white font-semibold cursor-pointer"
                    >
                      Keep This Version
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
