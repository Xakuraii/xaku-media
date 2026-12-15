import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Check, FolderPlus, HardDrive, Loader2, RotateCcw, Search, X } from "lucide-react";
import {
  buildPlatformCategories,
  extractSelectableFolders,
  FolderAvatarPreviewLightbox,
  FolderAvatarThumbnail,
  type AvatarPreviewTarget,
  type SelectableLibraryFolder,
} from "./LibraryFolderPickerRow";
import { formatBytes } from "./smartCollectionsUtils";

export { extractSelectableFolders, type SelectableLibraryFolder } from "./LibraryFolderPickerRow";

interface CreateCollectionModalProps {
  open: boolean;
  categories?: string[];
  onClose: () => void;
  onCreate: (payload: {
    name: string;
    category?: string | null;
    storage_mode: "hardlink" | "copy" | "move";
    source_folders: Array<{
      platform: string;
      source_name: string;
      relative_path: string;
    }>;
  }) => Promise<void>;
}

export const CreateCollectionModal: React.FC<CreateCollectionModalProps> = ({
  open,
  categories: existingCategories = [],
  onClose,
  onCreate,
}) => {
  const [name, setName] = useState("");
  const [categoryInput, setCategoryInput] = useState("");
  const [storageMode, setStorageMode] = useState<"hardlink" | "copy" | "move">("hardlink");
  const [folders, setFolders] = useState<SelectableLibraryFolder[]>([]);
  const [selectedPaths, setSelectedPaths] = useState<Set<string>>(new Set());
  const [platformFilter, setPlatformFilter] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [previewAvatar, setPreviewAvatar] = useState<AvatarPreviewTarget | null>(null);

  const loadFolders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [snap, sourcesRes] = await Promise.all([
        window.api?.scanDownloadLibrary?.(),
        window.api?.getSavedSources?.().catch(() => null),
      ]);
      const savedSources = sourcesRes?.sources || [];
      setFolders(
        extractSelectableFolders(
          snap || null,
          savedSources,
          window.api?.toMediaLoaderUrl
        )
      );
    } catch (err: any) {
      setError(err?.message || "Failed to load Download Library folders.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setName("");
    setCategoryInput("");
    setStorageMode("hardlink");
    setSelectedPaths(new Set());
    setPlatformFilter("all");
    setSearch("");
    setError(null);
    setPreviewAvatar(null);
    void loadFolders();
  }, [open, loadFolders]);

  const categories = useMemo(() => buildPlatformCategories(folders), [folders]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return folders.filter((f) => {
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
  }, [folders, platformFilter, search]);

  if (!open) return null;

  const toggleFolder = (rel: string) => {
    setSelectedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(rel)) next.delete(rel);
      else next.add(rel);
      return next;
    });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Please enter a custom collection name.");
      return;
    }
    const chosen = folders
      .filter((f) => selectedPaths.has(f.relative_path))
      .map((f) => ({
        platform: f.platform,
        source_name: f.source_name,
        relative_path: f.relative_path,
      }));
    if (chosen.length === 0) {
      setError("Select at least one Download Library folder to link.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await onCreate({
        name: trimmed,
        category: categoryInput.trim() || null,
        storage_mode: storageMode,
        source_folders: chosen,
      });
      onClose();
    } catch (err: any) {
      setError(err?.message || "Failed to create Smart Collection.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
      <div className="bg-surface border border-hairline rounded-2xl w-full max-w-2xl shadow-2xl overflow-hidden flex flex-col max-h-[90vh]">
        <div className="px-5 py-4 border-b border-hairline flex items-center justify-between">
          <div className="flex items-center space-x-2.5">
            <FolderPlus className="h-5 w-5 text-[#e53945]" />
            <div>
              <h2 className="text-sm font-bold text-ink">Create Smart Collection</h2>
              <p className="text-[11px] font-mono text-muted">
                Combine creator folders across platforms into Collections/&lt;Name&gt;/
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-raised text-muted hover:text-ink transition-colors cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-4 overflow-y-auto flex-1">
          <div>
            <label className="block text-[11px] font-mono uppercase text-muted mb-1">
              Creator / Collection Name
            </label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g., Hana Takahashi"
              className="w-full px-3.5 py-2 bg-page border border-hairline rounded-xl text-sm text-ink focus:outline-none focus:border-[#e53945]"
              autoFocus
            />
          </div>

          <div>
            <label className="block text-[11px] font-mono uppercase text-muted mb-1">
              Category (Optional)
            </label>
            <div className="space-y-1.5">
              <input
                type="text"
                value={categoryInput}
                onChange={(e) => setCategoryInput(e.target.value)}
                placeholder="Pick below or type a new category (e.g., Models, Cosplay, VIP)"
                className="w-full px-3.5 py-2 bg-page border border-hairline rounded-xl text-xs text-ink focus:outline-none focus:border-[#e53945]"
              />
              {existingCategories.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  {existingCategories.map((cat) => {
                    const active = categoryInput.trim().toLowerCase() === cat.toLowerCase();
                    return (
                      <button
                        key={cat}
                        type="button"
                        onClick={() => setCategoryInput(active ? "" : cat)}
                        className={`px-2.5 py-1 rounded-full border text-[11px] font-mono cursor-pointer transition-colors ${
                          active
                            ? "bg-[#e53945] border-[#e53945] text-white"
                            : "bg-raised border-hairline text-ink hover:bg-hairline/40"
                        }`}
                      >
                        {cat}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          <div>
            <label className="block text-[11px] font-mono uppercase text-muted mb-1.5">
              Collection Storage Mode
            </label>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
              {(
                [
                  {
                    id: "hardlink",
                    title: "Hard Link (Recommended)",
                    desc: "Zero extra disk usage on same volume; originals stay intact.",
                  },
                  {
                    id: "copy",
                    title: "Safe Copy",
                    desc: "Creates an independent duplicate inside Collections/.",
                  },
                  {
                    id: "move",
                    title: "Move Originals",
                    desc: "Relocates approved files out of source folders after verify.",
                  },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setStorageMode(opt.id)}
                  className={`text-left p-2.5 rounded-xl border transition-all cursor-pointer ${
                    storageMode === opt.id
                      ? "border-[#e53945] bg-[#e53945]/10"
                      : "border-hairline bg-raised hover:border-ink/20"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-ink">{opt.title}</span>
                    {storageMode === opt.id && <Check className="h-3.5 w-3.5 text-[#e53945]" />}
                  </div>
                  <p className="text-[10px] font-mono text-muted mt-1 leading-snug">{opt.desc}</p>
                </button>
              ))}
            </div>
          </div>

          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="text-[11px] font-mono uppercase text-muted">
                Link Existing Download Library Folders ({selectedPaths.size} selected)
              </label>
              <div className="relative w-52">
                <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Filter folders..."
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

            <div className="border border-hairline rounded-xl bg-page max-h-64 overflow-y-auto divide-y divide-hairline">
              {loading ? (
                <div className="p-6 flex items-center justify-center space-x-2 text-xs font-mono text-muted">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>Scanning Download Library folders...</span>
                </div>
              ) : filtered.length === 0 ? (
                <div className="p-6 text-center text-xs font-mono text-muted">
                  {folders.length === 0
                    ? "No matching Download Library folders found. Download media first, or check your Download Directory."
                    : "No folders match the active platform filter or search query."}
                </div>
              ) : (
                filtered.map((f) => {
                  const checked = selectedPaths.has(f.relative_path);
                  return (
                    <div
                      key={f.relative_path}
                      role="button"
                      tabIndex={0}
                      onClick={() => toggleFolder(f.relative_path)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          toggleFolder(f.relative_path);
                        }
                      }}
                      className={`w-full px-3.5 py-2.5 flex items-center justify-between text-left transition-colors cursor-pointer ${
                        checked ? "bg-[#e53945]/10" : "hover:bg-raised"
                      }`}
                    >
                      <div className="flex items-center space-x-3 min-w-0">
                        <div
                          className={`h-4 w-4 rounded flex items-center justify-center border shrink-0 ${
                            checked
                              ? "bg-[#e53945] border-[#e53945] text-white"
                              : "border-hairline bg-surface"
                          }`}
                        >
                          {checked && <Check className="h-3 w-3" />}
                        </div>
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
                            <span className="text-xs font-semibold text-ink truncate">
                              {f.source_name}
                            </span>
                          </div>
                          <p className="text-[10px] font-mono text-muted truncate mt-0.5">
                            {f.relative_path}
                          </p>
                        </div>
                      </div>
                      <div className="text-right shrink-0 ml-3 font-mono text-[10px] text-muted">
                        <div>{f.item_count} items</div>
                        <div className="flex items-center justify-end space-x-1">
                          <HardDrive className="h-2.5 w-2.5" />
                          <span>{formatBytes(f.total_bytes)}</span>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>

          {error && (
            <div className="px-3 py-2 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs font-mono text-rose-500 flex items-center justify-between gap-2">
              <span className="min-w-0 break-all">{error}</span>
              {!loading && folders.length === 0 && (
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

          <div className="pt-2 flex items-center justify-end space-x-2.5">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 cursor-pointer"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || loading}
              className="px-4 py-2 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 disabled:opacity-50 cursor-pointer"
            >
              {submitting && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              <span>Create Collection</span>
            </button>
          </div>
        </form>
      </div>

      <FolderAvatarPreviewLightbox
        target={previewAvatar}
        onClose={() => setPreviewAvatar(null)}
      />
    </div>
  );
};
