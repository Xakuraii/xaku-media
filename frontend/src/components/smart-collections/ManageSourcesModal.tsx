import React, { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  FolderOpen,
  Link2,
  Loader2,
  Plus,
  Search,
  Trash2,
  X,
} from "lucide-react";
import type {
  SmartCollectionSummary,
} from "../../../../desktop/shared/types";
import {
  extractSelectableFolders,
  type SelectableLibraryFolder,
} from "./CreateCollectionModal";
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
  const [downloadDir, setDownloadDir] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState("");
  const [relinkTargetId, setRelinkTargetId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!collection) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    window.api
      ?.scanDownloadLibrary?.()
      .then((snap) => {
        if (!cancelled && snap) {
          setDownloadDir(snap.root_dir);
          setAvailable(extractSelectableFolders(snap));
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err?.message || "Failed to list Download Library folders.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [collection?.id]);

  const linkedRels = useMemo(
    () => new Set((collection?.linked_sources || []).map((s) => s.relative_path)),
    [collection?.linked_sources]
  );

  const unlinkedAvailable = useMemo(() => {
    const q = search.trim().toLowerCase();
    return available.filter((f) => {
      if (linkedRels.has(f.relative_path) && !relinkTargetId) return false;
      if (!q) return true;
      return (
        f.source_name.toLowerCase().includes(q) ||
        f.platform.toLowerCase().includes(q) ||
        f.relative_path.toLowerCase().includes(q)
      );
    });
  }, [available, linkedRels, search, relinkTargetId]);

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
                  return (
                    <div
                      key={src.id}
                      className={`p-3 rounded-xl border flex items-center justify-between gap-2 ${
                        isMissing
                          ? "bg-amber-500/10 border-amber-500/30"
                          : "bg-raised border-hairline"
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center space-x-2">
                          <span className="px-1.5 py-0.5 rounded bg-page border border-hairline text-[10px] font-mono text-ink/80">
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
                          {src.relative_path} · {src.file_count} files ·{" "}
                          {formatBytes(src.total_bytes)}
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
            <div className="flex items-center justify-between">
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

            <div className="border border-hairline rounded-xl bg-page max-h-52 overflow-y-auto divide-y divide-hairline">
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
                    <div className="min-w-0">
                      <div className="flex items-center space-x-2">
                        <span className="px-1.5 py-0.5 rounded bg-raised border border-hairline text-[10px] font-mono text-ink/80">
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
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleAddFolder(f)}
                      className="px-2.5 py-1 rounded-lg bg-[#e53945]/15 text-[#e53945] hover:bg-[#e53945] hover:text-white text-[11px] font-semibold flex items-center space-x-1 transition-colors cursor-pointer shrink-0"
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
            <div className="px-3 py-2 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs font-mono text-rose-500">
              {error}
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
    </div>
  );
};
