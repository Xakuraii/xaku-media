import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  FolderOpen,
  Link2,
  Loader2,
  Plus,
  RotateCcw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import type {
  SavedSourceRecord,
  SmartCollectionSummary,
} from "../../../../desktop/shared/types";
import { resolveLibraryUserAvatar } from "../downloadLibraryUtils";
import {
  buildPlatformCategories,
  extractSelectableFolders,
  FolderAvatarPreviewLightbox,
  FolderAvatarThumbnail,
  type AvatarPreviewTarget,
  type SelectableLibraryFolder,
} from "./LibraryFolderPickerRow";
import { formatBytes } from "./smartCollectionsUtils";

interface ManageSourcesModalProps {
  collection: SmartCollectionSummary | null;
  onClose: () => void;
  onUpdateSources: (payload: {
    collection_id: string;
    add_sources?: Array<{
      platform: string;
      source_name: string;
      relative_path: string;
    }>;
    remove_source_ids?: string[];
    relink_map?: Record<
      string,
      { relative_path: string; source_name?: string; platform?: string }
    >;
  }) => Promise<void>;
}

export const ManageSourcesModal: React.FC<ManageSourcesModalProps> = ({
  collection,
  onClose,
  onUpdateSources,
}) => {
  const [available, setAvailable] = useState<SelectableLibraryFolder[]>([]);
  const [savedSources, setSavedSources] = useState<SavedSourceRecord[]>([]);
  const [downloadDir, setDownloadDir] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [platformFilter, setPlatformFilter] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [relinkTargetId, setRelinkTargetId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [previewAvatar, setPreviewAvatar] = useState<AvatarPreviewTarget | null>(null);

  const loadFolders = useCallback(async () => {
    if (!collection) return;
    setLoading(true);
    setError(null);
    try {
      const [snap, sourcesRes] = await Promise.all([
        window.api?.scanDownloadLibrary?.(),
        window.api?.getSavedSources?.().catch(() => null),
      ]);
      const sourcesList = sourcesRes?.sources || [];
      setSavedSources(sourcesList);
      if (snap) {
        setDownloadDir(snap.root_dir);
        setAvailable(
          extractSelectableFolders(
            snap,
            sourcesList,
            window.api?.toMediaLoaderUrl
          )
        );
      }
    } catch (err: any) {
      setError(err?.message || "Failed to list Download Library folders.");
    } finally {
      setLoading(false);
    }
  }, [collection]);

  useEffect(() => {
    if (!collection) return;
    setPlatformFilter("all");
    setSearch("");
    setPreviewAvatar(null);
    void loadFolders();
  }, [collection?.id, loadFolders]);

  const availableByRel = useMemo(() => {
    const map = new Map<string, SelectableLibraryFolder>();
    for (const f of available) {
      map.set(f.relative_path.toLowerCase(), f);
    }
    return map;
  }, [available]);

  const linkedRels = useMemo(
    () => new Set((collection?.linked_sources || []).map((s) => s.relative_path)),
    [collection?.linked_sources]
  );

  const unlinkedPool = useMemo(
    () =>
      available.filter((f) => !(linkedRels.has(f.relative_path) && !relinkTargetId)),
    [available, linkedRels, relinkTargetId]
  );

  const categories = useMemo(
    () => buildPlatformCategories(unlinkedPool),
    [unlinkedPool]
  );

  const unlinkedAvailable = useMemo(() => {
    const q = search.trim().toLowerCase();
    return unlinkedPool.filter((f) => {
      if (platformFilter !== "all" && f.platform !== platformFilter) {
        return false;
      }
      if (!q) return true;
      return (
        f.source_name.toLowerCase().includes(q) ||
        f.platform.toLowerCase().includes(q) ||
        f.relative_path.toLowerCase().includes(q)
      );
    });
  }, [unlinkedPool, platformFilter, search]);

  if (!collection) return null;

  const handleAddFolder = async (folder: SelectableLibraryFolder) => {
    setBusy(true);
    setError(null);
    try {
      if (relinkTargetId) {
        await onUpdateSources({
          collection_id: collection.id,
          relink_map: {
            [relinkTargetId]: {
              relative_path: folder.relative_path,
              source_name: folder.source_name,
              platform: folder.platform,
            },
          },
        });
        setRelinkTargetId(null);
      } else {
        await onUpdateSources({
          collection_id: collection.id,
          add_sources: [
            {
              platform: folder.platform,
              source_name: folder.source_name,
              relative_path: folder.relative_path,
            },
          ],
        });
      }
    } catch (err: any) {
      setError(err?.message || "Failed updating linked folders.");
    } finally {
      setBusy(false);
    }
  };

  const handleRemoveSource = async (sourceId: string) => {
    setBusy(true);
    setError(null);
    try {
      await onUpdateSources({
        collection_id: collection.id,
        remove_source_ids: [sourceId],
      });
    } catch (err: any) {
      setError(err?.message || "Failed removing source folder.");
    } finally {
      setBusy(false);
    }
  };

  const handleOpenFolder = async (relPath: string) => {
    if (!downloadDir || !window.api?.openMediaExternally) return;
    const sep = downloadDir.includes("\\") ? "\\" : "/";
    const full = `${downloadDir.replace(/[\\/]+$/, "")}${sep}${relPath.replace(/\//g, sep)}`;
    await window.api.openMediaExternally(full);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
      <div className="bg-surface border border-hairline rounded-2xl w-full max-w-2xl shadow-2xl overflow-hidden flex flex-col max-h-[88vh]">
        <div className="px-5 py-4 border-b border-hairline flex items-center justify-between">
          <div>
            <h2 className="text-sm font-bold text-ink">
              Linked Folders — {collection.name}
            </h2>
            <p className="text-[11px] font-mono text-muted">
              Removing a linked source never deletes previously approved media inside Collections/.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-raised text-muted hover:text-ink cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-5 space-y-4 overflow-y-auto flex-1">
          <div className="space-y-2">
            <h3 className="text-[11px] font-mono uppercase text-muted">
              Currently Linked ({collection.linked_sources.length})
            </h3>
            {collection.linked_sources.length === 0 ? (
              <div className="p-4 rounded-xl bg-raised border border-hairline text-xs font-mono text-muted">
                No source folders linked. Add one below to run scans.
              </div>
            ) : (
              <div className="space-y-1.5">
                {collection.linked_sources.map((src) => {
                  const isMissing = src.status !== "active";
                  const matchedFolder = availableByRel.get(src.relative_path.toLowerCase());
                  const linkedAvatar =
                    matchedFolder?.avatar ||
                    resolveLibraryUserAvatar(
                      src.platform,
                      {
                        name: src.source_name,
                        path: src.relative_path,
                        downloaded_count: src.file_count,
                        skipped_count: 0,
                        video_count: 0,
                        image_count: 0,
                        size_bytes: src.total_bytes,
                        folders: [],
                      },
                      savedSources,
                      window.api?.toMediaLoaderUrl
                    );
                  const displayCount =
                    src.file_count > 0 ? src.file_count : matchedFolder?.item_count ?? 0;
                  const displayBytes =
                    src.total_bytes > 0 ? src.total_bytes : matchedFolder?.total_bytes ?? 0;
                  return (
                    <div
                      key={src.id}
                      className={`p-3 rounded-xl border flex items-center justify-between gap-2 ${
                        isMissing
                          ? "bg-amber-500/10 border-amber-500/30"
                          : "bg-raised border-hairline"
                      }`}
                    >
                      <div className="flex items-center space-x-2.5 min-w-0">
                        <FolderAvatarThumbnail
                          avatar={linkedAvatar}
                          onPreview={() =>
                            setPreviewAvatar({
                              sourceName: src.source_name,
                              platform: src.platform,
                              avatar: linkedAvatar,
                            })
                          }
                        />
                        <div className="min-w-0">
                          <div className="flex items-center space-x-2">
                            <span className="px-1.5 py-0.5 rounded bg-page border border-hairline text-[10px] font-mono text-ink/80 shrink-0">
                              {src.platform}
                            </span>
                            <span className="text-xs font-semibold text-ink truncate">
                              {src.source_name}
                            </span>
                            {isMissing && (
                              <span className="inline-flex items-center space-x-1 text-[10px] font-mono text-amber-500">
                                <AlertTriangle className="h-3 w-3" />
                                <span>Missing</span>
                              </span>
                            )}
                          </div>
                          <div className="text-[10px] font-mono text-muted truncate mt-0.5">
                            {src.relative_path} · {displayCount} files ·{" "}
                            {formatBytes(displayBytes)}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center space-x-1.5 shrink-0">
                        {isMissing && (
                          <button
                            type="button"
                            onClick={() =>
                              setRelinkTargetId(relinkTargetId === src.id ? null : src.id)
                            }
                            className="px-2 py-1 rounded-lg bg-amber-500/20 text-amber-400 text-[11px] font-mono flex items-center space-x-1 hover:bg-amber-500/30 cursor-pointer"
                          >
                            <Link2 className="h-3 w-3" />
                            <span>{relinkTargetId === src.id ? "Pick folder..." : "Relink"}</span>
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => void handleOpenFolder(src.relative_path)}
                          className="p-1.5 rounded-lg bg-page border border-hairline text-muted hover:text-ink cursor-pointer"
                          title="Open source folder"
                        >
                          <FolderOpen className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleRemoveSource(src.id)}
                          className="p-1.5 rounded-lg bg-page border border-hairline text-rose-500 hover:bg-rose-500/10 cursor-pointer"
                          title="Unlink folder (keeps approved collection files)"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-[11px] font-mono uppercase text-muted">
                {relinkTargetId
                  ? "Select Replacement Folder to Relink"
                  : "Add Another Download Library Folder"}
              </h3>
              <div className="relative w-48">
                <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search..."
                  className="w-full pl-8 pr-2.5 py-1 bg-page border border-hairline rounded-lg text-xs text-ink focus:outline-none focus:border-[#e53945]"
                />
              </div>
            </div>

            {categories.length > 2 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {categories.map((cat) => {
                  const active = platformFilter === cat.id;
                  return (
                    <button
                      key={cat.id}
                      type="button"
                      onClick={() => setPlatformFilter(cat.id)}
                      className={`px-2.5 py-1 rounded-lg border text-[11px] font-mono transition-colors cursor-pointer ${
                        active
                          ? "bg-[#e53945] border-[#e53945] text-white font-semibold"
                          : "bg-raised border-hairline text-muted hover:text-ink"
                      }`}
                    >
                      {cat.label} ({cat.count})
                    </button>
                  );
                })}
              </div>
            )}

            <div className="border border-hairline rounded-xl bg-page max-h-56 overflow-y-auto divide-y divide-hairline">
              {loading ? (
                <div className="p-4 flex items-center justify-center space-x-2 text-xs font-mono text-muted">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>Loading folders...</span>
                </div>
              ) : unlinkedAvailable.length === 0 ? (
                <div className="p-4 text-center text-xs font-mono text-muted">
                  All discovered Download Library folders are already linked or none matched.
                </div>
              ) : (
                unlinkedAvailable.map((f) => (
                  <div
                    key={f.relative_path}
                    className="px-3.5 py-2 flex items-center justify-between hover:bg-raised"
                  >
                    <div className="flex items-center space-x-2.5 min-w-0">
                      <FolderAvatarThumbnail
                        avatar={f.avatar}
                        onPreview={() =>
                          setPreviewAvatar({
                            sourceName: f.source_name,
                            platform: f.platform,
                            avatar: f.avatar,
                          })
                        }
                      />
                      <div className="min-w-0">
                        <div className="flex items-center space-x-2">
                          <span className="px-1.5 py-0.5 rounded bg-raised border border-hairline text-[10px] font-mono text-ink/80 shrink-0">
                            {f.platform}
                          </span>
                          <span className="text-xs font-medium text-ink truncate">
                            {f.source_name}
                          </span>
                        </div>
                        <p className="text-[10px] font-mono text-muted truncate">
                          {f.relative_path} · {f.item_count} files
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleAddFolder(f)}
                      className="ml-2 px-2.5 py-1 rounded-lg bg-[#e53945]/15 text-[#e53945] hover:bg-[#e53945] hover:text-white text-[11px] font-semibold flex items-center space-x-1 transition-colors cursor-pointer shrink-0"
                    >
                      {relinkTargetId ? (
                        <Check className="h-3 w-3" />
                      ) : (
                        <Plus className="h-3 w-3" />
                      )}
                      <span>{relinkTargetId ? "Relink Here" : "Link"}</span>
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>

          {error && (
            <div className="px-3 py-2 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs font-mono text-rose-500 flex items-center justify-between gap-2">
              <span className="min-w-0 break-all">{error}</span>
              {!loading && available.length === 0 && (
                <button
                  type="button"
                  onClick={() => void loadFolders()}
                  className="shrink-0 px-2.5 py-1 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 text-rose-400 font-semibold inline-flex items-center space-x-1 cursor-pointer"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>Retry</span>
                </button>
              )}
            </div>
          )}
        </div>

        <div className="px-5 py-3 border-t border-hairline flex justify-end">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 cursor-pointer"
          >
            Done
          </button>
        </div>
      </div>

      <FolderAvatarPreviewLightbox
        target={previewAvatar}
        onClose={() => setPreviewAvatar(null)}
      />
    </div>
  );
};
