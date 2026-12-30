import React, { useCallback, useEffect, useState } from "react";
import {
  ArrowLeft,
  FolderOpen,
  HardDrive,
  Link2,
  Play,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import type {
  DiscoveredMediaItem,
  SmartCollectionCategoryRecord,
  SmartCollectionItemRecord,
  SmartCollectionSummary,
  SmartDuplicateGroupRecord,
  SmartMediaAssetRecord,
  SmartScanSessionRecord,
} from "../../../../desktop/shared/types";
import { CollectionArchiveGrid } from "./CollectionArchiveGrid";
import { CollectionDashboard } from "./CollectionDashboard";
import { CreateCollectionModal } from "./CreateCollectionModal";
import { DuplicateReviewView } from "./DuplicateReviewView";
import { ManageSourcesModal } from "./ManageSourcesModal";
import { ScanProgressPanel } from "./ScanProgressPanel";
import { StorageRecoveryModal } from "./StorageRecoveryModal";
import { formatBytes, type BulkResolutionItem } from "./smartCollectionsUtils";

interface SmartCollectionsViewProps {
  onOpenPreview: (item: DiscoveredMediaItem, localPath?: string | null) => void;
}

type DetailTab = "overview" | "review" | "archive" | "failed";

export const SmartCollectionsView: React.FC<SmartCollectionsViewProps> = ({
  onOpenPreview,
}) => {
  const [collections, setCollections] = useState<SmartCollectionSummary[]>([]);
  const [categories, setCategories] = useState<SmartCollectionCategoryRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedCollectionId, setSelectedCollectionId] = useState<string | null>(null);
  const [detailTab, setDetailTab] = useState<DetailTab>("overview");
  const [activeScans, setActiveScans] = useState<
    Record<string, SmartScanSessionRecord>
  >({});

  const [pendingGroups, setPendingGroups] = useState<SmartDuplicateGroupRecord[]>([]);
  const [collectionItems, setCollectionItems] = useState<SmartCollectionItemRecord[]>([]);
  const [failedAssets, setFailedAssets] = useState<SmartMediaAssetRecord[]>([]);
  const [busyGroupId, setBusyGroupId] = useState<string | null>(null);
  const [bulkResolving, setBulkResolving] = useState(false);
  const [deletingArchiveItems, setDeletingArchiveItems] = useState(false);
  const [startingScanId, setStartingScanId] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [manageSourcesTarget, setManageSourcesTarget] =
    useState<SmartCollectionSummary | null>(null);
  const [recoveryTargetId, setRecoveryTargetId] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  const refreshCollections = useCallback(async () => {
    if (!window.api?.scListCollections) {
      setLoading(false);
      return;
    }
    try {
      const [colRes, catRes] = await Promise.all([
        window.api.scListCollections(),
        window.api.scListCategories?.().catch(() => null),
      ]);
      setCollections(colRes.collections || []);
      if (catRes?.categories) {
        setCategories(catRes.categories);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  const refreshCollectionDetail = useCallback(async (colId: string) => {
    if (!window.api) return;
    const [colRes, statusRes, grpRes, itemsRes, failRes] = await Promise.all([
      window.api.scGetCollection?.(colId),
      window.api.scGetScanStatus?.(colId),
      window.api.scListDuplicateGroups?.(colId, "pending"),
      window.api.scListCollectionItems?.(colId),
      window.api.scListFailedAssets?.(colId),
    ]);
    if (colRes?.collection) {
      setCollections((prev) =>
        prev.map((c) => (c.id === colId ? colRes.collection : c))
      );
      setManageSourcesTarget((cur) =>
        cur && cur.id === colId ? colRes.collection : cur
      );
    }
    if (statusRes?.session) {
      setActiveScans((prev) => ({ ...prev, [colId]: statusRes.session! }));
    }
    setPendingGroups(grpRes?.groups || []);
    setCollectionItems(itemsRes?.items || []);
    setFailedAssets(failRes?.assets || []);
  }, []);

  useEffect(() => {
    void refreshCollections();
  }, [refreshCollections]);

  useEffect(() => {
    if (selectedCollectionId) {
      void refreshCollectionDetail(selectedCollectionId);
    }
  }, [selectedCollectionId, refreshCollectionDetail]);

  useEffect(() => {
    if (!window.api?.onSmartCollectionsProgress) return;
    return window.api.onSmartCollectionsProgress((session) => {
      setActiveScans((prev) => ({
        ...prev,
        [session.collection_id]: session,
      }));
      if (
        session.status === "completed" ||
        session.status === "cancelled" ||
        session.status === "failed"
      ) {
        void refreshCollections();
        if (selectedCollectionId === session.collection_id) {
          void refreshCollectionDetail(session.collection_id);
        }
      }
    });
  }, [refreshCollections, refreshCollectionDetail, selectedCollectionId]);

  const activeCollection =
    collections.find((c) => c.id === selectedCollectionId) || null;

  const handleStartScan = async (
    collectionId: string,
    opts?: { retryFailed?: boolean; force?: boolean; rescanAll?: boolean }
  ) => {
    if (startingScanId === collectionId) return;
    setBanner(null);
    setStartingScanId(collectionId);
    try {
      const res = await window.api?.scStartScan?.({
        collection_id: collectionId,
        retry_failed_only: Boolean(opts?.retryFailed),
        force_reanalyze: Boolean(opts?.force),
        rescan_all: Boolean(opts?.rescanAll),
      });
      if (res?.session) {
        setActiveScans((prev) => ({ ...prev, [collectionId]: res.session }));
      }
    } catch (err: any) {
      setBanner(err?.message || "Failed starting Smart Collection scan.");
    } finally {
      setStartingScanId((cur) => (cur === collectionId ? null : cur));
    }
  };

  const handleUpdateGroupSelection = (
    groupId: string,
    selectedKeeperIds: string[]
  ) => {
    setPendingGroups((prev) =>
      prev.map((g) =>
        g.id === groupId ? { ...g, selected_keeper_ids: selectedKeeperIds } : g
      )
    );
    void window.api?.scUpdateGroupSelection?.(groupId, selectedKeeperIds);
  };

  const handleResolveGroup = async (params: {
    group_id: string;
    action:
      | "keep_selected"
      | "keep_recommended"
      | "keep_all"
      | "not_duplicate"
      | "replace_existing"
      | "review_later";
    keeper_asset_ids?: string[];
  }) => {
    if (!selectedCollectionId) return;
    setBusyGroupId(params.group_id);
    try {
      await window.api?.scResolveReviewGroup?.({
        collection_id: selectedCollectionId,
        ...params,
      });
      await refreshCollectionDetail(selectedCollectionId);
      await refreshCollections();
    } catch (err: any) {
      setBanner(err?.message || "Failed resolving duplicate album.");
    } finally {
      setBusyGroupId(null);
    }
  };

  const handleBatchResolveGroups = async (resolutions: BulkResolutionItem[]) => {
    if (!selectedCollectionId || resolutions.length === 0) return;
    setBulkResolving(true);
    try {
      if (window.api?.scBatchResolveReviewGroups) {
        const res = await window.api.scBatchResolveReviewGroups({
          collection_id: selectedCollectionId,
          resolutions,
        });
        if (res?.errors?.length) {
          setBanner(
            `Resolved ${res.resolved_count} albums (${res.errors.length} errors): ${res.errors[0]}`
          );
        } else {
          setBanner(
            `Resolved ${res?.resolved_count ?? resolutions.length} duplicate album(s).`
          );
        }
      } else {
        for (const item of resolutions) {
          await window.api?.scResolveReviewGroup?.({
            collection_id: selectedCollectionId,
            ...item,
          });
        }
      }
      await refreshCollectionDetail(selectedCollectionId);
      await refreshCollections();
    } catch (err: any) {
      setBanner(err?.message || "Failed resolving duplicate albums.");
    } finally {
      setBulkResolving(false);
    }
  };

  const handleClearAllSelections = async (groupIds: string[]) => {
    if (groupIds.length === 0) return;
    const clearSet = new Set(groupIds);
    setPendingGroups((prev) =>
      prev.map((g) => (clearSet.has(g.id) ? { ...g, selected_keeper_ids: [] } : g))
    );
    await Promise.all(
      groupIds.map((gid) => window.api?.scUpdateGroupSelection?.(gid, []))
    );
  };

  const handleDeleteArchiveItems = async (itemIds: string[]) => {
    if (!selectedCollectionId || itemIds.length === 0) return;
    setDeletingArchiveItems(true);
    try {
      const res = await window.api?.scDeleteCollectionItems?.({
        collection_id: selectedCollectionId,
        item_ids: itemIds,
      });
      await refreshCollectionDetail(selectedCollectionId);
      await refreshCollections();
      if (res) {
        const reseqNote =
          res.renamed_count && res.renamed_count > 0
            ? ` and renumbered ${res.renamed_count} remaining file(s) sequentially`
            : "";
        setBanner(
          `Removed ${res.deleted_count} item(s) (${formatBytes(res.deleted_bytes)})${reseqNote} in Collection archive, database, and JSON manifests.`
        );
      }
    } catch (err: any) {
      setBanner(err?.message || "Failed deleting selected collection items.");
    } finally {
      setDeletingArchiveItems(false);
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-5">
      {banner && (
        <div className="px-4 py-2.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs font-mono text-amber-500 flex items-center justify-between">
          <span>{banner}</span>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="text-ink/70 hover:text-ink underline cursor-pointer"
          >
            Dismiss
          </button>
        </div>
      )}

      {!activeCollection ? (
        <CollectionDashboard
          collections={collections}
          categories={categories}
          activeScansByCollection={activeScans}
          loading={loading}
          onCreateClick={() => setCreateOpen(true)}
          onOpenCollection={(col, tab) => {
            setSelectedCollectionId(col.id);
            setDetailTab(tab || (col.pending_review_count > 0 ? "review" : "overview"));
          }}
          onStartScan={(cid, opts) => {
            setSelectedCollectionId(cid);
            setDetailTab("overview");
            void handleStartScan(cid, {
              force: opts?.force,
              rescanAll: opts?.rescanAll,
            });
          }}
          onManageSources={(col) => setManageSourcesTarget(col)}
          onRecoverStorage={(cid) => setRecoveryTargetId(cid)}
          onRenameCollection={async (cid, newName) => {
            await window.api?.scRenameCollection?.(cid, newName);
            await refreshCollections();
          }}
          onSetCollectionCategory={async (cid, category) => {
            await window.api?.scUpdateSettings?.({
              collection_id: cid,
              category: category ?? null,
              clear_category: !category,
            });
            await refreshCollections();
          }}
          onCreateCategory={async (name) => {
            await window.api?.scCreateCategory?.(name);
            await refreshCollections();
          }}
          onRenameCategory={async (oldName, newName) => {
            await window.api?.scRenameCategory?.(oldName, newName);
            await refreshCollections();
          }}
          onDeleteCategory={async (name) => {
            await window.api?.scDeleteCategory?.(name);
            await refreshCollections();
          }}
          onDeleteCollection={async (cid, deleteFiles) => {
            await window.api?.scDeleteCollection?.(cid, deleteFiles);
            setActiveScans((prev) => {
              const next = { ...prev };
              delete next[cid];
              return next;
            });
            if (selectedCollectionId === cid) {
              setSelectedCollectionId(null);
            }
            if (manageSourcesTarget?.id === cid) {
              setManageSourcesTarget(null);
            }
            await refreshCollections();
          }}
          onDiscoverFromRoot={async () => {
            const res = await window.api?.scDiscoverCollections?.();
            setCollections(res?.collections || []);
            setBanner(
              `Discovered and synced ${res?.restored?.length ?? 0} collections from Collections/ manifests.`
            );
          }}
          onSyncManifests={async (cid) => {
            await window.api?.scSyncManifests?.(cid);
            setBanner("Synchronized collection.json, fingerprints.json, and review_history.json.");
          }}
        />
      ) : (
        <div className="space-y-5">
          {/* Collection Detail Top Bar */}
          <div className="bg-surface border border-hairline rounded-2xl p-4 flex flex-wrap items-center justify-between gap-3 shadow-card">
            <div className="flex items-center space-x-3">
              <button
                type="button"
                onClick={() => setSelectedCollectionId(null)}
                className="p-2 rounded-xl bg-raised border border-hairline text-ink hover:bg-hairline/40 cursor-pointer"
                title="Back to Smart Collections Dashboard"
              >
                <ArrowLeft className="h-4 w-4" />
              </button>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="text-lg font-bold text-ink">{activeCollection.name}</h1>
                  {activeCollection.category && (
                    <span className="px-2 py-0.5 rounded-full bg-[#e53945]/10 border border-[#e53945]/30 text-[10px] font-mono text-[#e53945]">
                      {activeCollection.category}
                    </span>
                  )}
                </div>
                <p className="text-[11px] font-mono text-muted">
                  Collections/{activeCollection.folder_name} · {activeCollection.photos_count} photos ·{" "}
                  {activeCollection.videos_count} videos ·{" "}
                  {formatBytes(activeCollection.collection_size_bytes)} logical (
                  {formatBytes(activeCollection.additional_physical_bytes)} extra phys)
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => void handleStartScan(activeCollection.id)}
                disabled={
                  startingScanId === activeCollection.id ||
                  activeScans[activeCollection.id]?.status === "running" ||
                  activeScans[activeCollection.id]?.status === "queued"
                }
                className="px-3.5 py-1.5 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 disabled:opacity-50 cursor-pointer"
              >
                {activeScans[activeCollection.id]?.status === "running" ? (
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Play className="h-3.5 w-3.5" />
                )}
                <span>New Scan</span>
              </button>

              <button
                type="button"
                onClick={() =>
                  void handleStartScan(activeCollection.id, { rescanAll: true })
                }
                disabled={
                  startingScanId === activeCollection.id ||
                  activeScans[activeCollection.id]?.status === "running" ||
                  activeScans[activeCollection.id]?.status === "queued"
                }
                title="Re-scan all existing Collection archive items & linked folders to detect any missed duplicates"
                className="px-3 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:border-[#e53945]/40 hover:text-[#e53945] flex items-center space-x-1.5 disabled:opacity-50 cursor-pointer"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Rescan All</span>
              </button>

              <button
                type="button"
                onClick={() => setManageSourcesTarget(activeCollection)}
                className="px-3 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
              >
                <Link2 className="h-3.5 w-3.5" />
                <span>Folders ({activeCollection.linked_sources.length})</span>
              </button>

              <button
                type="button"
                onClick={() =>
                  void window.api?.openMediaExternally?.(activeCollection.folder_path)
                }
                className="px-3 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
              >
                <FolderOpen className="h-3.5 w-3.5" />
                <span>Open Folder</span>
              </button>

              <button
                type="button"
                onClick={() => setRecoveryTargetId(activeCollection.id)}
                className="px-3 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
              >
                <HardDrive className="h-3.5 w-3.5" />
                <span>Recover Storage</span>
              </button>
            </div>
          </div>

          <ScanProgressPanel
            session={activeScans[activeCollection.id] || null}
            onPause={() => void window.api?.scPauseScan?.(activeCollection.id)}
            onResume={() => void window.api?.scResumeScan?.(activeCollection.id)}
            onCancel={() => void window.api?.scCancelScan?.(activeCollection.id)}
            onRetryFailed={() =>
              void handleStartScan(activeCollection.id, { retryFailed: true })
            }
            onOpenReview={() => setDetailTab("review")}
          />

          {/* Detail Sub-tabs */}
          <div className="flex flex-wrap items-center gap-2 border-b border-hairline pb-2">
            {(
              [
                { id: "overview", label: "Overview" },
                {
                  id: "review",
                  label: `Review Duplicates (${pendingGroups.length})`,
                },
                {
                  id: "archive",
                  label: `Collection Archive (${collectionItems.length})`,
                },
                {
                  id: "failed",
                  label: `Failed / Unreadable (${failedAssets.length})`,
                },
              ] as const
            ).map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setDetailTab(t.id)}
                className={`px-3.5 py-1.5 rounded-xl text-xs font-semibold cursor-pointer ${
                  detailTab === t.id
                    ? "bg-[#e53945] text-white"
                    : "bg-surface border border-hairline text-ink hover:bg-raised"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          {detailTab === "overview" && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="bg-surface border border-hairline rounded-2xl p-4 space-y-2.5 shadow-card">
                  <h3 className="text-xs font-bold uppercase font-mono text-muted">
                    Linked Creator Folders
                  </h3>
                  {activeCollection.linked_sources.map((s) => (
                    <div
                      key={s.id}
                      className="px-3 py-2 rounded-xl bg-raised border border-hairline flex items-center justify-between text-xs font-mono"
                    >
                      <span className="truncate">
                        [{s.platform}] {s.relative_path}
                      </span>
                      <span className="text-muted shrink-0 ml-2">
                        {s.file_count} files · {formatBytes(s.total_bytes)}
                      </span>
                    </div>
                  ))}
                </div>

                <div className="bg-surface border border-hairline rounded-2xl p-4 space-y-2.5 shadow-card">
                  <h3 className="text-xs font-bold uppercase font-mono text-muted">
                    Storage &amp; Portable Manifest Health
                  </h3>
                  <div className="grid grid-cols-2 gap-2 text-xs font-mono">
                    <div className="p-2.5 rounded-xl bg-raised border border-hairline">
                      <div className="text-[10px] text-muted">Storage Mode</div>
                      <div className="font-bold text-ink uppercase">
                        {activeCollection.storage_mode}
                      </div>
                    </div>
                    <div className="p-2.5 rounded-xl bg-raised border border-hairline">
                      <div className="text-[10px] text-muted">Next Counters</div>
                      <div className="font-bold text-ink">
                        img #{activeCollection.image_counter + 1} · vdo #
                        {activeCollection.video_counter + 1}
                      </div>
                    </div>
                    <div className="p-2.5 rounded-xl bg-raised border border-hairline">
                      <div className="text-[10px] text-muted">Duplicates Excluded</div>
                      <div className="font-bold text-amber-500">
                        {formatBytes(activeCollection.excluded_duplicate_bytes)}
                      </div>
                    </div>
                    <div className="p-2.5 rounded-xl bg-raised border border-hairline">
                      <div className="text-[10px] text-muted">Recovered Space</div>
                      <div className="font-bold text-emerald-500">
                        {formatBytes(activeCollection.recovered_bytes_actual)}
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              {pendingGroups.length > 0 && (
                <DuplicateReviewView
                  groups={pendingGroups}
                  busyGroupId={busyGroupId}
                  bulkBusy={bulkResolving}
                  onUpdateSelection={handleUpdateGroupSelection}
                  onResolveGroup={handleResolveGroup}
                  onBatchResolveGroups={handleBatchResolveGroups}
                  onClearAllSelections={handleClearAllSelections}
                  onOpenPreview={onOpenPreview}
                />
              )}
            </div>
          )}

          {detailTab === "review" && (
            <DuplicateReviewView
              groups={pendingGroups}
              busyGroupId={busyGroupId}
              bulkBusy={bulkResolving}
              onUpdateSelection={handleUpdateGroupSelection}
              onResolveGroup={handleResolveGroup}
              onBatchResolveGroups={handleBatchResolveGroups}
              onClearAllSelections={handleClearAllSelections}
              onOpenPreview={onOpenPreview}
            />
          )}

          {detailTab === "archive" && (
            <CollectionArchiveGrid
              items={collectionItems}
              failedAssets={failedAssets}
              mode="archive"
              deletingItems={deletingArchiveItems}
              onDeleteItems={handleDeleteArchiveItems}
              onRetryFailed={() =>
                void handleStartScan(activeCollection.id, { retryFailed: true })
              }
              onOpenPreview={onOpenPreview}
            />
          )}

          {detailTab === "failed" && (
            <CollectionArchiveGrid
              items={collectionItems}
              failedAssets={failedAssets}
              mode="failed"
              onRetryFailed={() =>
                void handleStartScan(activeCollection.id, { retryFailed: true })
              }
              onOpenPreview={onOpenPreview}
            />
          )}
        </div>
      )}

      <CreateCollectionModal
        open={createOpen}
        categories={categories.map((c) => c.name)}
        onClose={() => setCreateOpen(false)}
        onCreate={async (payload) => {
          const res = await window.api?.scCreateCollection?.(payload);
          await refreshCollections();
          if (res?.collection) {
            setSelectedCollectionId(res.collection.id);
            setDetailTab("overview");
            void handleStartScan(res.collection.id);
          }
        }}
      />

      <ManageSourcesModal
        collection={manageSourcesTarget}
        onClose={() => setManageSourcesTarget(null)}
        onUpdateSources={async (payload) => {
          await window.api?.scUpdateSources?.(payload);
          await refreshCollections();
          if (selectedCollectionId) {
            await refreshCollectionDetail(selectedCollectionId);
          }
        }}
      />

      <StorageRecoveryModal
        collectionId={recoveryTargetId}
        onClose={() => setRecoveryTargetId(null)}
        onCompleted={() => {
          void refreshCollections();
          if (selectedCollectionId) {
            void refreshCollectionDetail(selectedCollectionId);
          }
        }}
      />
    </div>
  );
};
