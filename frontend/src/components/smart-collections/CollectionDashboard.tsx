import React, { useMemo, useState } from "react";
import {
  AlertTriangle,
  Edit3,
  Film,
  FolderOpen,
  FolderPlus,
  FolderSearch,
  HardDrive,
  Image as ImageIcon,
  Link2,
  MoreHorizontal,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  Sparkles,
  Tag,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import type {
  SmartCollectionCategoryRecord,
  SmartCollectionSummary,
  SmartScanSessionRecord,
} from "../../../../desktop/shared/types";
import { formatBytes, localUrlForPath } from "./smartCollectionsUtils";

interface CollectionDashboardProps {
  collections: SmartCollectionSummary[];
  categories: SmartCollectionCategoryRecord[];
  activeScansByCollection: Record<string, SmartScanSessionRecord>;
  loading: boolean;
  onCreateClick: () => void;
  onOpenCollection: (col: SmartCollectionSummary, tab?: "overview" | "review" | "archive" | "failed") => void;
  onStartScan: (collectionId: string, opts?: { force?: boolean; rescanAll?: boolean }) => void;
  onManageSources: (col: SmartCollectionSummary) => void;
  onRecoverStorage: (collectionId: string) => void;
  onRenameCollection: (collectionId: string, newName: string) => Promise<void>;
  onDeleteCollection: (collectionId: string, deleteFiles: boolean) => Promise<void>;
  onDiscoverFromRoot: () => Promise<void>;
  onSyncManifests: (collectionId: string) => Promise<void>;
  onSetCollectionCategory: (collectionId: string, category: string | null) => Promise<void>;
  onCreateCategory: (name: string) => Promise<void>;
  onRenameCategory: (oldName: string, newName: string) => Promise<void>;
  onDeleteCategory: (name: string) => Promise<void>;
}

export const CollectionDashboard: React.FC<CollectionDashboardProps> = ({
  collections,
  categories,
  activeScansByCollection,
  loading,
  onCreateClick,
  onOpenCollection,
  onStartScan,
  onManageSources,
  onRecoverStorage,
  onRenameCollection,
  onDeleteCollection,
  onDiscoverFromRoot,
  onSyncManifests,
  onSetCollectionCategory,
  onCreateCategory,
  onRenameCategory,
  onDeleteCategory,
}) => {
  const [renameTarget, setRenameTarget] = useState<SmartCollectionSummary | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<SmartCollectionSummary | null>(null);
  const [deletePhysicalFiles, setDeletePhysicalFiles] = useState(false);
  const [maintenanceOpenId, setMaintenanceOpenId] = useState<string | null>(null);
  const [selectedCategoryFilter, setSelectedCategoryFilter] = useState<string>("__all__");
  const [searchQuery, setSearchQuery] = useState("");
  const [categoryManagerOpen, setCategoryManagerOpen] = useState(false);
  const [newCategoryName, setNewCategoryName] = useState("");
  const [editingCategoryName, setEditingCategoryName] = useState<string | null>(null);
  const [editingCategoryDraft, setEditingCategoryDraft] = useState("");
  const [assignCategoryTarget, setAssignCategoryTarget] =
    useState<SmartCollectionSummary | null>(null);
  const [assignCategoryDraft, setAssignCategoryDraft] = useState("");
  const [busy, setBusy] = useState(false);

  const categoryEntries = useMemo(() => {
    const counts = new Map<string, { name: string; count: number }>();
    for (const c of categories) {
      const clean = c.name.trim();
      if (!clean) continue;
      counts.set(clean.toLowerCase(), { name: clean, count: 0 });
    }
    let uncategorized = 0;
    for (const col of collections) {
      const raw = (col.category || "").trim();
      if (!raw) {
        uncategorized += 1;
        continue;
      }
      const key = raw.toLowerCase();
      const existing = counts.get(key);
      if (existing) {
        existing.count += 1;
      } else {
        counts.set(key, { name: raw, count: 1 });
      }
    }
    const list = Array.from(counts.values()).sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
    return { list, uncategorized };
  }, [categories, collections]);

  const filteredCollections = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return collections.filter((col) => {
      const catNorm = (col.category || "").trim().toLowerCase();
      if (selectedCategoryFilter === "__uncategorized__") {
        if (catNorm) return false;
      } else if (selectedCategoryFilter !== "__all__") {
        if (catNorm !== selectedCategoryFilter.toLowerCase()) return false;
      }
      if (!q) return true;
      return (
        col.name.toLowerCase().includes(q) ||
        catNorm.includes(q) ||
        col.linked_platforms.some((p) => p.toLowerCase().includes(q)) ||
        col.linked_sources.some((s) => s.source_name.toLowerCase().includes(q))
      );
    });
  }, [collections, selectedCategoryFilter, searchQuery]);

  const totals = collections.reduce(
    (acc, c) => {
      acc.approved += c.approved_count;
      acc.pending += c.pending_review_count;
      acc.excludedBytes += c.excluded_duplicate_bytes;
      acc.recoveredBytes += c.recovered_bytes_actual;
      return acc;
    },
    { approved: 0, pending: 0, excludedBytes: 0, recoveredBytes: 0 }
  );

  const submitRename = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!renameTarget || !renameDraft.trim()) return;
    setBusy(true);
    try {
      await onRenameCollection(renameTarget.id, renameDraft.trim());
      setRenameTarget(null);
    } finally {
      setBusy(false);
    }
  };

  const submitDelete = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    try {
      await onDeleteCollection(deleteTarget.id, deletePhysicalFiles);
      setDeleteTarget(null);
      setDeletePhysicalFiles(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-ink flex items-center space-x-2.5">
            <Sparkles className="h-6 w-6 text-[#e53945]" />
            <span>Smart Collections</span>
          </h1>
          <p className="text-sm text-muted mt-1">
            Combine downloaded creator folders across platforms into unified, deduplicated collections under <code className="text-xs font-mono">Collections/</code>.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={loading}
            onClick={() => void onDiscoverFromRoot()}
            className="px-3.5 py-2 rounded-xl bg-surface border border-hairline text-xs font-medium text-ink hover:bg-raised flex items-center space-x-1.5 cursor-pointer"
            title="Restore collections from portable JSON manifests inside Download Root/Collections"
          >
            <FolderSearch className="h-4 w-4 text-muted" />
            <span>Restore From Disk</span>
          </button>
          <button
            type="button"
            onClick={onCreateClick}
            className="px-4 py-2 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 shadow-sm cursor-pointer"
          >
            <FolderPlus className="h-4 w-4" />
            <span>Create Collection</span>
          </button>
        </div>
      </div>

      {/* Summary Stats Ribbon */}
      {collections.length > 0 && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="bg-surface border border-hairline rounded-2xl p-3.5 shadow-card">
            <div className="text-[11px] font-mono uppercase text-muted">Collections</div>
            <div className="text-xl font-bold text-ink mt-0.5">{collections.length}</div>
          </div>
          <div className="bg-surface border border-hairline rounded-2xl p-3.5 shadow-card">
            <div className="text-[11px] font-mono uppercase text-muted">Approved Media</div>
            <div className="text-xl font-bold text-ink mt-0.5">{totals.approved}</div>
          </div>
          <div className="bg-surface border border-hairline rounded-2xl p-3.5 shadow-card">
            <div className="text-[11px] font-mono uppercase text-muted">Pending Reviews</div>
            <div
              className={`text-xl font-bold mt-0.5 ${
                totals.pending > 0 ? "text-amber-500" : "text-emerald-500"
              }`}
            >
              {totals.pending} albums
            </div>
          </div>
          <div className="bg-surface border border-hairline rounded-2xl p-3.5 shadow-card">
            <div className="text-[11px] font-mono uppercase text-muted">
              Excluded / Reclaimed
            </div>
            <div className="text-sm font-bold font-mono text-ink mt-1">
              {formatBytes(totals.excludedBytes)} excl ·{" "}
              <span className="text-emerald-500">{formatBytes(totals.recoveredBytes)} freed</span>
            </div>
          </div>
        </div>
      )}

      {/* Category Filter & Search Toolbar */}
      {(collections.length > 0 || categoryEntries.list.length > 0) && (
        <div className="bg-surface border border-hairline rounded-2xl p-3.5 shadow-card space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={() => setSelectedCategoryFilter("__all__")}
                className={`px-3 py-1 rounded-full border text-xs font-mono cursor-pointer transition-colors ${
                  selectedCategoryFilter === "__all__"
                    ? "bg-[#e53945] border-[#e53945] text-white font-semibold"
                    : "bg-raised border-hairline text-ink hover:bg-hairline/40"
                }`}
              >
                All ({collections.length})
              </button>

              {categoryEntries.list.map((c) => {
                const isSelected =
                  selectedCategoryFilter.toLowerCase() === c.name.toLowerCase();
                return (
                  <button
                    key={c.name}
                    type="button"
                    onClick={() => setSelectedCategoryFilter(c.name)}
                    className={`px-3 py-1 rounded-full border text-xs font-mono cursor-pointer transition-colors flex items-center space-x-1 ${
                      isSelected
                        ? "bg-[#e53945] border-[#e53945] text-white font-semibold"
                        : "bg-raised border-hairline text-ink hover:bg-hairline/40"
                    }`}
                  >
                    <Tag className="h-3 w-3 opacity-75" />
                    <span>
                      {c.name} ({c.count})
                    </span>
                  </button>
                );
              })}

              {categoryEntries.uncategorized > 0 && (
                <button
                  type="button"
                  onClick={() => setSelectedCategoryFilter("__uncategorized__")}
                  className={`px-3 py-1 rounded-full border text-xs font-mono cursor-pointer transition-colors ${
                    selectedCategoryFilter === "__uncategorized__"
                      ? "bg-[#e53945] border-[#e53945] text-white font-semibold"
                      : "bg-raised border-hairline text-muted hover:text-ink hover:bg-hairline/40"
                  }`}
                >
                  Uncategorized ({categoryEntries.uncategorized})
                </button>
              )}

              <button
                type="button"
                onClick={() => setCategoryManagerOpen((v) => !v)}
                className="px-2.5 py-1 rounded-full border border-dashed border-hairline text-[11px] font-mono text-muted hover:text-[#e53945] hover:border-[#e53945]/50 flex items-center space-x-1 cursor-pointer"
                title="Create, rename, or remove user categories"
              >
                <Plus className="h-3 w-3" />
                <span>{categoryManagerOpen ? "Close Categories" : "Categories"}</span>
              </button>
            </div>

            <div className="relative w-60">
              <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search collections..."
                className="w-full pl-8 pr-3 py-1.5 bg-page border border-hairline rounded-lg text-xs text-ink focus:outline-none focus:border-[#e53945]"
              />
            </div>
          </div>

          {categoryManagerOpen && (
            <div className="pt-2.5 border-t border-hairline space-y-2.5">
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  const clean = newCategoryName.trim();
                  if (!clean || busy) return;
                  setBusy(true);
                  try {
                    await onCreateCategory(clean);
                    setNewCategoryName("");
                  } finally {
                    setBusy(false);
                  }
                }}
                className="flex flex-wrap items-center gap-2"
              >
                <input
                  type="text"
                  value={newCategoryName}
                  onChange={(e) => setNewCategoryName(e.target.value)}
                  placeholder="New category name (e.g., Models, Cosplay, Friends)..."
                  className="flex-1 min-w-[220px] px-3 py-1.5 bg-page border border-hairline rounded-lg text-xs text-ink focus:outline-none focus:border-[#e53945]"
                />
                <button
                  type="submit"
                  disabled={busy || !newCategoryName.trim()}
                  className="px-3 py-1.5 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold cursor-pointer disabled:opacity-50"
                >
                  Add Category
                </button>
              </form>

              {categoryEntries.list.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {categoryEntries.list.map((c) => (
                    <div
                      key={c.name}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-raised border border-hairline text-xs font-mono"
                    >
                      {editingCategoryName === c.name ? (
                        <form
                          onSubmit={async (e) => {
                            e.preventDefault();
                            const nextName = editingCategoryDraft.trim();
                            if (!nextName || busy) return;
                            setBusy(true);
                            try {
                              await onRenameCategory(c.name, nextName);
                              if (
                                selectedCategoryFilter.toLowerCase() ===
                                c.name.toLowerCase()
                              ) {
                                setSelectedCategoryFilter(nextName);
                              }
                              setEditingCategoryName(null);
                            } finally {
                              setBusy(false);
                            }
                          }}
                          className="inline-flex items-center gap-1"
                        >
                          <input
                            type="text"
                            value={editingCategoryDraft}
                            onChange={(e) => setEditingCategoryDraft(e.target.value)}
                            className="w-28 px-1.5 py-0.5 bg-page border border-hairline rounded text-xs text-ink"
                            autoFocus
                          />
                          <button
                            type="submit"
                            className="text-emerald-500 font-semibold cursor-pointer"
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingCategoryName(null)}
                            className="text-muted cursor-pointer"
                          >
                            ×
                          </button>
                        </form>
                      ) : (
                        <>
                          <span className="text-ink">
                            {c.name} ({c.count})
                          </span>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingCategoryName(c.name);
                              setEditingCategoryDraft(c.name);
                            }}
                            title="Rename category"
                            className="text-muted hover:text-ink cursor-pointer"
                          >
                            <Edit3 className="h-3 w-3" />
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              setBusy(true);
                              try {
                                await onDeleteCategory(c.name);
                                if (
                                  selectedCategoryFilter.toLowerCase() ===
                                  c.name.toLowerCase()
                                ) {
                                  setSelectedCategoryFilter("__all__");
                                }
                              } finally {
                                setBusy(false);
                              }
                            }}
                            title="Delete category (keeps all collections)"
                            className="text-muted hover:text-rose-500 cursor-pointer"
                          >
                            <Trash2 className="h-3 w-3" />
                          </button>
                        </>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Collection Cards Grid */}
      {collections.length === 0 ? (
        <div className="bg-surface border border-hairline rounded-2xl p-12 text-center space-y-3 shadow-card">
          <Sparkles className="h-10 w-10 text-[#e53945] mx-auto opacity-85" />
          <h2 className="text-base font-bold text-ink">No Smart Collections Yet</h2>
          <p className="text-xs font-mono text-muted max-w-lg mx-auto">
            Create a collection by selecting existing Facebook, Instagram, TikTok, YouTube, or X creator folders from your Download Library. Rust perceptual and FFmpeg temporal analysis will auto-import unique media and group suspected duplicates for quick review.
          </p>
          <div className="pt-2 flex items-center justify-center space-x-2">
            <button
              type="button"
              onClick={onCreateClick}
              className="px-4 py-2 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 cursor-pointer"
            >
              <FolderPlus className="h-4 w-4" />
              <span>Create First Collection</span>
            </button>
          </div>
        </div>
      ) : filteredCollections.length === 0 ? (
        <div className="bg-surface border border-hairline rounded-2xl p-8 text-center space-y-2 shadow-card">
          <p className="text-xs font-mono text-muted">
            No collections match the current category or search filter.
          </p>
          <button
            type="button"
            onClick={() => {
              setSelectedCategoryFilter("__all__");
              setSearchQuery("");
            }}
            className="px-3 py-1.5 rounded-lg bg-raised border border-hairline text-xs font-mono text-ink hover:bg-hairline/40 cursor-pointer"
          >
            Show All ({collections.length})
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {filteredCollections.map((col) => {
            const activeSession = activeScansByCollection[col.id];
            const isScanning =
              activeSession &&
              (activeSession.status === "running" || activeSession.status === "queued");
            const thumbSrc = localUrlForPath(col.thumbnail_path);

            return (
              <div
                key={col.id}
                className="bg-surface border border-hairline rounded-2xl p-4 space-y-3.5 shadow-card hover:border-ink/20 transition-colors relative"
              >
                {/* Header */}
                <div className="flex items-start justify-between gap-3">
                  <div
                    onClick={() => onOpenCollection(col, "overview")}
                    className="flex items-start space-x-3.5 min-w-0 cursor-pointer flex-1"
                  >
                    <div className="h-16 w-16 rounded-xl border border-hairline bg-raised overflow-hidden shrink-0 flex items-center justify-center">
                      {thumbSrc ? (
                        <img
                          src={thumbSrc}
                          alt={col.name}
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <FolderOpen className="h-6 w-6 text-[#e53945]" />
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <h3 className="text-base font-bold text-ink truncate hover:text-[#e53945] transition-colors">
                          {col.name}
                        </h3>
                        <span className="px-1.5 py-0.5 rounded bg-raised border border-hairline text-[10px] font-mono uppercase text-muted">
                          {col.storage_mode}
                        </span>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setAssignCategoryTarget(col);
                            setAssignCategoryDraft(col.category || "");
                          }}
                          title="Assign or change collection category"
                          className={`px-1.5 py-0.5 rounded border text-[10px] font-mono inline-flex items-center space-x-1 cursor-pointer transition-colors ${
                            col.category
                              ? "bg-[#e53945]/10 border-[#e53945]/30 text-[#e53945] hover:bg-[#e53945]/20"
                              : "bg-page border-hairline text-muted hover:text-ink"
                          }`}
                        >
                          <Tag className="h-2.5 w-2.5" />
                          <span>{col.category || "+ Category"}</span>
                        </button>
                      </div>
                      <div className="flex flex-wrap items-center gap-1 mt-1">
                        {col.linked_platforms.map((p) => (
                          <span
                            key={p}
                            className="px-1.5 py-0.5 rounded bg-page border border-hairline text-[10px] font-mono text-ink/80"
                          >
                            {p}
                          </span>
                        ))}
                        <span className="text-[10px] font-mono text-muted">
                          · {col.linked_sources.length} linked folder
                          {col.linked_sources.length === 1 ? "" : "s"}
                        </span>
                      </div>
                      <p className="text-[10px] font-mono text-muted mt-1">
                        Last scan:{" "}
                        {col.last_scan_at
                          ? `${new Date(col.last_scan_at).toLocaleString()} (${col.last_scan_status})`
                          : "Never scanned"}
                      </p>
                    </div>
                  </div>

                  {/* Quick Maintenance Dropdown */}
                  <div className="relative">
                    <button
                      type="button"
                      onClick={() =>
                        setMaintenanceOpenId(maintenanceOpenId === col.id ? null : col.id)
                      }
                      className="p-1.5 rounded-lg bg-raised border border-hairline text-muted hover:text-ink cursor-pointer"
                      title="Collection actions & Advanced Maintenance"
                    >
                      <MoreHorizontal className="h-4 w-4" />
                    </button>
                    {maintenanceOpenId === col.id && (
                      <div className="absolute right-0 mt-1 w-56 rounded-xl bg-surface border border-hairline shadow-2xl z-30 py-1 text-xs">
                        <button
                          type="button"
                          onClick={() => {
                            setMaintenanceOpenId(null);
                            setRenameTarget(col);
                            setRenameDraft(col.name);
                          }}
                          className="w-full px-3 py-2 text-left hover:bg-raised flex items-center space-x-2 text-ink cursor-pointer"
                        >
                          <Edit3 className="h-3.5 w-3.5" />
                          <span>Rename Collection</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setMaintenanceOpenId(null);
                            setAssignCategoryTarget(col);
                            setAssignCategoryDraft(col.category || "");
                          }}
                          className="w-full px-3 py-2 text-left hover:bg-raised flex items-center space-x-2 text-ink cursor-pointer"
                        >
                          <Tag className="h-3.5 w-3.5" />
                          <span>Set Category...</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setMaintenanceOpenId(null);
                            void window.api?.openMediaExternally?.(col.folder_path);
                          }}
                          className="w-full px-3 py-2 text-left hover:bg-raised flex items-center space-x-2 text-ink cursor-pointer"
                        >
                          <FolderOpen className="h-3.5 w-3.5" />
                          <span>Open Collection Folder</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setMaintenanceOpenId(null);
                            void onSyncManifests(col.id);
                          }}
                          className="w-full px-3 py-2 text-left hover:bg-raised flex items-center space-x-2 text-ink cursor-pointer"
                        >
                          <ShieldCheck className="h-3.5 w-3.5" />
                          <span>Sync Portable JSON Manifests</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setMaintenanceOpenId(null);
                            onStartScan(col.id, { rescanAll: true, force: true });
                          }}
                          className="w-full px-3 py-2 text-left hover:bg-raised flex items-center space-x-2 text-ink cursor-pointer"
                        >
                          <Wrench className="h-3.5 w-3.5" />
                          <span>Force Reanalyze &amp; Rescan All</span>
                        </button>
                        <div className="border-t border-hairline my-1" />
                        <button
                          type="button"
                          onClick={() => {
                            setMaintenanceOpenId(null);
                            setDeletePhysicalFiles(false);
                            setDeleteTarget(col);
                          }}
                          className="w-full px-3 py-2 text-left hover:bg-rose-500/10 text-rose-500 flex items-center space-x-2 cursor-pointer"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          <span>Delete Collection...</span>
                        </button>
                      </div>
                    )}
                  </div>
                </div>

                {/* Metrics Grid */}
                <div className="grid grid-cols-3 sm:grid-cols-6 gap-2 text-[11px] font-mono">
                  <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
                    <div className="text-[10px] text-muted flex items-center space-x-1">
                      <ImageIcon className="h-2.5 w-2.5" />
                      <span>Photos</span>
                    </div>
                    <div className="font-bold text-ink">{col.photos_count}</div>
                  </div>
                  <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
                    <div className="text-[10px] text-muted flex items-center space-x-1">
                      <Film className="h-2.5 w-2.5" />
                      <span>Videos</span>
                    </div>
                    <div className="font-bold text-ink">{col.videos_count}</div>
                  </div>
                  <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
                    <div className="text-[10px] text-muted">Indexed</div>
                    <div className="font-bold text-ink">{col.indexed_count}</div>
                  </div>
                  <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
                    <div className="text-[10px] text-muted">Logical</div>
                    <div className="font-bold text-ink">
                      {formatBytes(col.collection_size_bytes)}
                    </div>
                  </div>
                  <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
                    <div className="text-[10px] text-muted">Pending</div>
                    <div
                      className={`font-bold ${
                        col.pending_review_count > 0 ? "text-amber-500" : "text-emerald-500"
                      }`}
                    >
                      {col.pending_review_count}
                    </div>
                  </div>
                  <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
                    <div className="text-[10px] text-muted">Freed</div>
                    <div className="font-bold text-emerald-500">
                      {formatBytes(col.recovered_bytes_actual)}
                    </div>
                  </div>
                </div>

                {/* Actions Row */}
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    disabled={Boolean(isScanning)}
                    onClick={() => onStartScan(col.id)}
                    className="px-3 py-1.5 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 disabled:opacity-50 cursor-pointer"
                  >
                    {isScanning ? (
                      <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Play className="h-3.5 w-3.5" />
                    )}
                    <span>{isScanning ? "Scanning..." : "New Scan"}</span>
                  </button>

                  {(col.approved_count > 0 || col.indexed_count > 0) && (
                    <button
                      type="button"
                      disabled={Boolean(isScanning)}
                      onClick={() => onStartScan(col.id, { rescanAll: true })}
                      title="Re-scan all existing Collection archive items & linked folders to detect any missed duplicates"
                      className="px-2.5 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:border-[#e53945]/40 hover:text-[#e53945] flex items-center space-x-1 disabled:opacity-50 cursor-pointer"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Rescan All</span>
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() =>
                      onOpenCollection(
                        col,
                        col.pending_review_count > 0 ? "review" : "archive"
                      )
                    }
                    className={`px-3 py-1.5 rounded-xl border text-xs font-medium cursor-pointer ${
                      col.pending_review_count > 0
                        ? "bg-amber-500/15 border-amber-500/30 text-amber-500 hover:bg-amber-500/25"
                        : "bg-raised border-hairline text-ink hover:bg-hairline/40"
                    }`}
                  >
                    {col.pending_review_count > 0
                      ? `Review Duplicates (${col.pending_review_count})`
                      : "Open Collection"}
                  </button>

                  <button
                    type="button"
                    onClick={() => onManageSources(col)}
                    className="px-2.5 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
                  >
                    <Link2 className="h-3.5 w-3.5" />
                    <span>Folders</span>
                  </button>

                  <button
                    type="button"
                    onClick={() => onRecoverStorage(col.id)}
                    className="px-2.5 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
                  >
                    <HardDrive className="h-3.5 w-3.5" />
                    <span>Recover Storage</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Rename Modal */}
      {renameTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
          <form
            onSubmit={submitRename}
            className="bg-surface border border-hairline rounded-2xl w-full max-w-md p-5 space-y-4 shadow-2xl"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-ink">Rename Collection</h3>
              <button
                type="button"
                onClick={() => setRenameTarget(null)}
                className="p-1 rounded-lg hover:bg-raised text-muted cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <input
              type="text"
              value={renameDraft}
              onChange={(e) => setRenameDraft(e.target.value)}
              className="w-full px-3.5 py-2 bg-page border border-hairline rounded-xl text-sm text-ink focus:outline-none focus:border-[#e53945]"
              autoFocus
            />
            <p className="text-[11px] font-mono text-muted">
              Renames the folder inside Collections/ and updates all links, items, fingerprints, and manifests safely.
            </p>
            <div className="flex justify-end space-x-2">
              <button
                type="button"
                onClick={() => setRenameTarget(null)}
                className="px-3.5 py-1.5 rounded-xl bg-raised border border-hairline text-xs text-ink cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={busy || !renameDraft.trim()}
                className="px-4 py-1.5 rounded-xl bg-[#e53945] text-white text-xs font-semibold cursor-pointer"
              >
                Save Name
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Assign Category Modal */}
      {assignCategoryTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (!assignCategoryTarget || busy) return;
              setBusy(true);
              try {
                await onSetCollectionCategory(
                  assignCategoryTarget.id,
                  assignCategoryDraft.trim() || null
                );
                setAssignCategoryTarget(null);
              } finally {
                setBusy(false);
              }
            }}
            className="bg-surface border border-hairline rounded-2xl w-full max-w-md p-5 space-y-4 shadow-2xl"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-ink">
                Category for &ldquo;{assignCategoryTarget.name}&rdquo;
              </h3>
              <button
                type="button"
                onClick={() => setAssignCategoryTarget(null)}
                className="p-1 rounded-lg hover:bg-raised text-muted cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <input
              type="text"
              value={assignCategoryDraft}
              onChange={(e) => setAssignCategoryDraft(e.target.value)}
              placeholder="Enter category name or leave empty to clear"
              className="w-full px-3.5 py-2 bg-page border border-hairline rounded-xl text-sm text-ink focus:outline-none focus:border-[#e53945]"
              autoFocus
            />
            {categoryEntries.list.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {categoryEntries.list.map((c) => (
                  <button
                    key={c.name}
                    type="button"
                    onClick={() => setAssignCategoryDraft(c.name)}
                    className={`px-2.5 py-1 rounded-full border text-[11px] font-mono cursor-pointer ${
                      assignCategoryDraft.trim().toLowerCase() === c.name.toLowerCase()
                        ? "bg-[#e53945] border-[#e53945] text-white"
                        : "bg-raised border-hairline text-ink hover:bg-hairline/40"
                    }`}
                  >
                    {c.name}
                  </button>
                ))}
              </div>
            )}
            <div className="flex justify-between items-center">
              <button
                type="button"
                disabled={busy}
                onClick={async () => {
                  if (!assignCategoryTarget) return;
                  setBusy(true);
                  try {
                    await onSetCollectionCategory(assignCategoryTarget.id, null);
                    setAssignCategoryTarget(null);
                  } finally {
                    setBusy(false);
                  }
                }}
                className="px-3 py-1.5 rounded-xl bg-raised border border-hairline text-xs text-muted hover:text-ink cursor-pointer"
              >
                Clear Category
              </button>
              <div className="flex space-x-2">
                <button
                  type="button"
                  onClick={() => setAssignCategoryTarget(null)}
                  className="px-3.5 py-1.5 rounded-xl bg-raised border border-hairline text-xs text-ink cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  className="px-4 py-1.5 rounded-xl bg-[#e53945] text-white text-xs font-semibold cursor-pointer"
                >
                  Save Category
                </button>
              </div>
            </div>
          </form>
        </div>
      )}

      {/* Delete Modal — distinguishes records-only vs files */}
      {deleteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
          <div className="bg-surface border border-hairline rounded-2xl w-full max-w-md p-5 space-y-4 shadow-2xl">
            <div className="flex items-start space-x-3">
              <AlertTriangle className="h-5 w-5 text-rose-500 shrink-0 mt-0.5" />
              <div>
                <h3 className="text-sm font-bold text-ink">
                  Delete Collection &ldquo;{deleteTarget.name}&rdquo;
                </h3>
                <p className="text-xs font-mono text-muted mt-1">
                  Original media in your linked Download Library source folders (Facebook, Instagram, TikTok, etc.) will NEVER be deleted.
                </p>
              </div>
            </div>

            <div className="space-y-2 text-xs">
              <label className="flex items-start space-x-2.5 p-3 rounded-xl border border-hairline bg-raised cursor-pointer">
                <input
                  type="radio"
                  name="deleteMode"
                  checked={!deletePhysicalFiles}
                  onChange={() => setDeletePhysicalFiles(false)}
                  className="mt-0.5 accent-[#e53945]"
                />
                <div>
                  <div className="font-semibold text-ink">Remove app database &amp; JSON manifests</div>
                  <div className="text-[11px] font-mono text-muted">
                    Deletes database records and Smart Collection JSON manifests while keeping imported media files in Collections/{deleteTarget.folder_name}/.
                  </div>
                </div>
              </label>

              <label className="flex items-start space-x-2.5 p-3 rounded-xl border border-rose-500/30 bg-rose-500/5 cursor-pointer">
                <input
                  type="radio"
                  name="deleteMode"
                  checked={deletePhysicalFiles}
                  onChange={() => setDeletePhysicalFiles(true)}
                  className="mt-0.5 accent-rose-500"
                />
                <div>
                  <div className="font-semibold text-rose-500">
                    Remove records AND delete Collections/{deleteTarget.folder_name}/
                  </div>
                  <div className="text-[11px] font-mono text-muted">
                    Deletes files inside the Collections folder only (source downloads stay untouched).
                  </div>
                </div>
              </label>
            </div>

            <div className="flex justify-end space-x-2">
              <button
                type="button"
                onClick={() => setDeleteTarget(null)}
                className="px-3.5 py-1.5 rounded-xl bg-raised border border-hairline text-xs text-ink cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void submitDelete()}
                className="px-4 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold cursor-pointer"
              >
                Delete Collection
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
