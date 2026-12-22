import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  Check,
  CheckSquare,
  ChevronRight,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  Film,
  Folder,
  FolderOpen,
  GitMerge,
  HardDrive,
  Image as ImageIcon,
  Loader2,
  Music,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Square,
  Trash2,
  User,
  X,
  ArrowUpDown,
  ArrowUp,
  ArrowDown,
  ZoomIn,
  Calendar,
} from "lucide-react";
import type {
  DiscoveredMediaItem,
  DownloadLibrarySnapshot,
  LibraryEntryItem,
  LibraryKindFolder,
  LibraryPlatformFolder,
  LibraryUserFolder,
  SavedSourceRecord,
} from "../../../desktop/shared/types";
import {
  applyShiftRangeSelection,
  isVideoAvatarSrc,
  libraryEntryKey,
  resolveLibraryUserAvatar,
  sortLibraryFolders,
  sortLibraryItems,
  sortLibraryPlatforms,
  sortLibraryUsers,
  summarizeLibraryUserFolders,
  type LibrarySortField,
  type LibrarySortOrder,
  type ResolvedLibraryAvatar,
} from "./downloadLibraryUtils";
import { LocalVideoCardThumb } from "./smart-collections/LocalMediaPreview";

const LIBRARY_PAGE_SIZE = 48;

interface AvatarPreviewTarget {
  userName: string;
  platformName: string;
  avatar: ResolvedLibraryAvatar;
}

const LibraryUserAvatar: React.FC<{
  avatar: ResolvedLibraryAvatar;
  sizeClass?: string;
  onPreview?: (e: React.MouseEvent) => void;
}> = ({ avatar, sizeClass = "h-12 w-12", onPreview }) => {
  const [candidateIdx, setCandidateIdx] = useState(0);
  const candidatesKey = avatar.candidates.join("|");

  useEffect(() => {
    setCandidateIdx(0);
  }, [candidatesKey]);

  const activeSrc =
    candidateIdx < avatar.candidates.length ? avatar.candidates[candidateIdx] : null;

  const content = activeSrc ? (
    isVideoAvatarSrc(activeSrc) ? (
      <video
        key={activeSrc}
        src={`${activeSrc}#t=0.5`}
        muted
        playsInline
        preload="metadata"
        onError={() => setCandidateIdx((i) => i + 1)}
        className={`${sizeClass} shrink-0 rounded-xl border border-hairline bg-raised object-cover`}
      />
    ) : (
      <img
        key={activeSrc}
        src={activeSrc}
        alt={avatar.label}
        decoding="async"
        referrerPolicy="no-referrer"
        onError={() => setCandidateIdx((i) => i + 1)}
        className={`${sizeClass} shrink-0 rounded-xl border border-hairline bg-raised object-cover`}
      />
    )
  ) : (
    <div
      className={`flex ${sizeClass} shrink-0 items-center justify-center rounded-xl border border-hairline bg-raised text-muted`}
    >
      <User className="h-5 w-5" />
    </div>
  );

  if (!activeSrc || !onPreview) {
    return content;
  }

  return (
    <span
      role="button"
      tabIndex={0}
      onClick={(e) => {
        e.stopPropagation();
        onPreview(e);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          e.stopPropagation();
          onPreview(e as unknown as React.MouseEvent);
        }
      }}
      title={
        avatar.isSavedAvatar
          ? `Preview Saved Source avatar for ${avatar.label}`
          : `Preview folder image for ${avatar.label}`
      }
      className={`group/avatar relative ${sizeClass} shrink-0 cursor-zoom-in rounded-xl focus:outline-none focus:ring-2 focus:ring-accent/50`}
    >
      {content}
      <span className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-xl bg-black/50 text-white opacity-0 transition-opacity group-hover/avatar:opacity-100">
        <ZoomIn className="h-4 w-4" />
      </span>
    </span>
  );
};

interface DownloadLibraryViewProps {
  onPreviewItem: (item: DiscoveredMediaItem, localPath?: string | null) => void;
  onDownloadItem?: (item: DiscoveredMediaItem) => void;
  onOpenScan?: () => void;
  onOpenExternal?: (url: string) => void;
}

type StatusFilter = "all" | "downloaded" | "skipped" | "video" | "image";

function formatBytes(value?: number | null): string {
  if (!value || value <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(size >= 100 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

function toDiscoveredItem(entry: LibraryEntryItem): DiscoveredMediaItem {
  return {
    id: entry.identity,
    source_url: entry.source_url || entry.original_url || entry.file_path || "",
    media_type: entry.media_type,
    title: entry.title || entry.filename || "Media Item",
    author: entry.author || "media",
    thumbnail_url:
      entry.file_path && entry.media_type === "image" && window.api?.toMediaLoaderUrl
        ? window.api.toMediaLoaderUrl(entry.file_path)
        : null,
    original_url: entry.original_url || entry.source_url || "",
    filesize_bytes: entry.size_bytes ?? null,
    available_formats: entry.extension
      ? [
          {
            format_id: "library",
            container: entry.extension,
            filesize_bytes: entry.size_bytes ?? null,
            is_direct_stream: true,
            url: entry.original_url || entry.source_url || null,
            requires_merge: false,
          },
        ]
      : [],
    created_at: entry.updated_at || new Date().toISOString(),
    provider: entry.provider ?? null,
    provider_media_id: entry.provider_media_id ?? null,
    post_url: entry.post_url ?? null,
    attachment_index: entry.attachment_index ?? 0,
    extension: entry.extension ?? null,
    library_status: entry.status,
  };
}

export const DownloadLibraryView: React.FC<DownloadLibraryViewProps> = ({
  onPreviewItem,
  onDownloadItem,
  onOpenScan,
  onOpenExternal,
}) => {
  const [snapshot, setSnapshot] = useState<DownloadLibrarySnapshot | null>(null);
  const [savedSources, setSavedSources] = useState<SavedSourceRecord[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [selectedPlatform, setSelectedPlatform] = useState<string | null>(null);
  const [selectedUser, setSelectedUser] = useState<string | null>(null);
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState<string>("");
  const [filter, setFilter] = useState<StatusFilter>("all");
  const [sortField, setSortField] = useState<LibrarySortField>("date");
  const [sortOrder, setSortOrder] = useState<LibrarySortOrder>("desc");
  const [visibleLimit, setVisibleLimit] = useState<number>(LIBRARY_PAGE_SIZE);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<LibraryEntryItem | null>(null);
  const [deleteUserTarget, setDeleteUserTarget] = useState<LibraryUserFolder | null>(null);
  const [selectedItemKeys, setSelectedItemKeys] = useState<Set<string>>(new Set());
  const [selectionAnchorKey, setSelectionAnchorKey] = useState<string | null>(null);
  const [bulkDeleteOpen, setBulkDeleteOpen] = useState<boolean>(false);
  const [previewAvatarTarget, setPreviewAvatarTarget] = useState<AvatarPreviewTarget | null>(null);
  const [previewCandidateIdx, setPreviewCandidateIdx] = useState<number>(0);
  const [mergeMode, setMergeMode] = useState<boolean>(false);
  const [mergeSelectedPaths, setMergeSelectedPaths] = useState<string[]>([]);
  const [mergeModalOpen, setMergeModalOpen] = useState<boolean>(false);
  const [mergeTargetName, setMergeTargetName] = useState<string>("");
  const refreshTimerRef = useRef<number | null>(null);
  const loadingInFlightRef = useRef<boolean>(false);

  const loadLibrary = useCallback(async (silent = false) => {
    if (!window.api?.scanDownloadLibrary) {
      setLoading(false);
      return;
    }
    if (silent && loadingInFlightRef.current) return;
    loadingInFlightRef.current = true;
    try {
      if (!silent) setLoading(true);
      else setRefreshing(true);
      setError(null);
      const [data, sourcesRes] = await Promise.all([
        window.api.scanDownloadLibrary(),
        window.api.getSavedSources
          ? window.api.getSavedSources()
          : Promise.resolve({ sources: [], count: 0 }),
      ]);
      setSnapshot(data);
      setSavedSources(sourcesRes.sources || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      loadingInFlightRef.current = false;
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  const scheduleLibraryRefresh = useCallback(() => {
    if (refreshTimerRef.current !== null) {
      window.clearTimeout(refreshTimerRef.current);
    }
    refreshTimerRef.current = window.setTimeout(() => {
      refreshTimerRef.current = null;
      void loadLibrary(true);
    }, 600);
  }, [loadLibrary]);

  useEffect(() => {
    void loadLibrary(false);
    const offLibrary = window.api?.onLibraryChanged?.(() => {
      scheduleLibraryRefresh();
    });
    const offDownload = window.api?.onDownloadCompleted?.(() => {
      scheduleLibraryRefresh();
    });
    const offSourceUpdated = window.api?.onSourceUpdated?.((payload) => {
      const incoming = payload?.source;
      if (!incoming?.id) return;
      setSavedSources((prev) => {
        const idx = prev.findIndex((s) => s.id === incoming.id || s.url === incoming.url);
        if (idx === -1) return [incoming, ...prev];
        const next = prev.slice();
        next[idx] = incoming;
        return next;
      });
    });
    return () => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
      offLibrary?.();
      offDownload?.();
      offSourceUpdated?.();
    };
  }, [loadLibrary, scheduleLibraryRefresh]);

  useEffect(() => {
    setPreviewCandidateIdx(0);
    if (!previewAvatarTarget) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPreviewAvatarTarget(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [previewAvatarTarget]);

  const currentPlatform: LibraryPlatformFolder | null = useMemo(() => {
    if (!snapshot || !selectedPlatform) return null;
    return snapshot.platforms.find((p) => p.name === selectedPlatform) ?? null;
  }, [snapshot, selectedPlatform]);

  const currentUser: LibraryUserFolder | null = useMemo(() => {
    if (!currentPlatform || !selectedUser) return null;
    return currentPlatform.users.find((u) => u.name === selectedUser) ?? null;
  }, [currentPlatform, selectedUser]);

  const currentFolder: LibraryKindFolder | null = useMemo(() => {
    if (!currentUser || !selectedFolder) return null;
    return currentUser.folders.find((f) => f.name === selectedFolder) ?? null;
  }, [currentUser, selectedFolder]);

  // Reset stale drill-down levels if a folder disappears after deletion.
  useEffect(() => {
    if (!snapshot) return;
    if (selectedPlatform && !currentPlatform) {
      setSelectedPlatform(null);
      setSelectedUser(null);
      setSelectedFolder(null);
    } else if (selectedUser && !currentUser) {
      setSelectedUser(null);
      setSelectedFolder(null);
    } else if (selectedFolder && !currentFolder) {
      setSelectedFolder(null);
    }
  }, [snapshot, selectedPlatform, selectedUser, selectedFolder, currentPlatform, currentUser, currentFolder]);

  const activeFolderItems = useMemo(() => {
    const entries: Array<{ item: LibraryEntryItem; folderPath: string }> = [];
    if (currentFolder) {
      for (const item of currentFolder.items) {
        entries.push({ item, folderPath: currentFolder.path });
      }
    } else if (currentUser) {
      for (const folder of currentUser.folders) {
        for (const item of folder.items) {
          entries.push({ item, folderPath: folder.path });
        }
      }
    }
    const query = searchQuery.trim().toLowerCase();
    const filtered = entries.filter(({ item }) => {
      if (filter === "downloaded" && item.status !== "downloaded") return false;
      if (filter === "skipped" && item.status !== "skipped") return false;
      if (filter === "video" && item.media_type !== "video") return false;
      if (filter === "image" && item.media_type !== "image") return false;
      if (!query) return true;
      const haystack = [item.title, item.filename, item.author, item.source_url, item.original_url]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(query);
    });
    return sortLibraryItems(filtered, sortField, sortOrder);
  }, [currentFolder, currentUser, filter, searchQuery, sortField, sortOrder]);

  useEffect(() => {
    setVisibleLimit(LIBRARY_PAGE_SIZE);
    setSelectedItemKeys(new Set());
    setSelectionAnchorKey(null);
  }, [selectedPlatform, selectedUser, selectedFolder, filter, searchQuery, sortField, sortOrder]);

  const orderedEntryKeys = useMemo(
    () => activeFolderItems.map(({ item, folderPath }) => libraryEntryKey(folderPath, item)),
    [activeFolderItems]
  );

  const selectedEntries = useMemo(
    () =>
      activeFolderItems.filter(({ item, folderPath }) =>
        selectedItemKeys.has(libraryEntryKey(folderPath, item))
      ),
    [activeFolderItems, selectedItemKeys]
  );

  const selectedDownloadedEntries = useMemo(
    () => selectedEntries.filter(({ item }) => item.status !== "skipped"),
    [selectedEntries]
  );

  const selectedSkippedEntries = useMemo(
    () => selectedEntries.filter(({ item }) => item.status === "skipped"),
    [selectedEntries]
  );

  const handleToggleItemSelection = (entryKey: string, shiftKey: boolean) => {
    const res = applyShiftRangeSelection(
      orderedEntryKeys,
      selectedItemKeys,
      selectionAnchorKey,
      entryKey,
      shiftKey
    );
    setSelectedItemKeys(res.next);
    setSelectionAnchorKey(res.anchor);
  };

  const handleSelectAllItems = () => {
    if (selectedItemKeys.size === orderedEntryKeys.length && orderedEntryKeys.length > 0) {
      setSelectedItemKeys(new Set());
      setSelectionAnchorKey(null);
    } else {
      setSelectedItemKeys(new Set(orderedEntryKeys));
      setSelectionAnchorKey(orderedEntryKeys[0] ?? null);
    }
  };

  const handleClearSelection = () => {
    setSelectedItemKeys(new Set());
    setSelectionAnchorKey(null);
  };

  const visibleFolderItems = useMemo(
    () => (activeFolderItems.length > visibleLimit ? activeFolderItems.slice(0, visibleLimit) : activeFolderItems),
    [activeFolderItems, visibleLimit]
  );
  const remainingFolderItems = Math.max(0, activeFolderItems.length - visibleFolderItems.length);

  const filteredPlatforms = useMemo(() => {
    if (!snapshot) return [];
    const query = searchQuery.trim().toLowerCase();
    const base = !query
      ? snapshot.platforms
      : snapshot.platforms.filter(
          (p) =>
            p.name.toLowerCase().includes(query) ||
            p.users.some((u) => u.name.toLowerCase().includes(query))
        );
    return sortLibraryPlatforms(base, sortField, sortOrder);
  }, [snapshot, searchQuery, sortField, sortOrder]);

  const filteredUsers = useMemo(() => {
    if (!currentPlatform) return [];
    const query = searchQuery.trim().toLowerCase();
    const base = !query
      ? currentPlatform.users
      : currentPlatform.users.filter((u) => u.name.toLowerCase().includes(query));
    return sortLibraryUsers(base, sortField, sortOrder);
  }, [currentPlatform, searchQuery, sortField, sortOrder]);

  const sortedUserFolders = useMemo(() => {
    if (!currentUser) return [];
    return sortLibraryFolders(currentUser.folders, sortField, sortOrder);
  }, [currentUser, sortField, sortOrder]);

  const userAvatarMap = useMemo(() => {
    const map = new Map<string, ResolvedLibraryAvatar>();
    if (!currentPlatform) return map;
    for (const user of currentPlatform.users) {
      map.set(
        user.path,
        resolveLibraryUserAvatar(
          currentPlatform.name,
          user,
          savedSources,
          window.api?.toMediaLoaderUrl
        )
      );
    }
    return map;
  }, [currentPlatform, savedSources]);

  const currentUserAvatar = useMemo(() => {
    if (!currentPlatform || !currentUser) return null;
    return (
      userAvatarMap.get(currentUser.path) ??
      resolveLibraryUserAvatar(
        currentPlatform.name,
        currentUser,
        savedSources,
        window.api?.toMediaLoaderUrl
      )
    );
  }, [currentPlatform, currentUser, userAvatarMap, savedSources]);

  const activePath =
    currentFolder?.path || currentUser?.path || currentPlatform?.path || snapshot?.root_dir;

  const handleGoUp = () => {
    if (selectedFolder) {
      setSelectedFolder(null);
      return;
    }
    if (selectedUser) {
      setSelectedUser(null);
      return;
    }
    if (selectedPlatform) {
      setSelectedPlatform(null);
    }
  };

  const handleUnskip = async (folderPath: string, entry: LibraryEntryItem) => {
    if (!window.api?.unskipLibraryEntry) return;
    setBusyKey(entry.identity);
    try {
      await window.api.unskipLibraryEntry(folderPath, entry.identity);
      await loadLibrary(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget?.file_path || !window.api?.deleteLibraryFile) return;
    setBusyKey(deleteTarget.identity);
    try {
      await window.api.deleteLibraryFile(deleteTarget.file_path);
      setDeleteTarget(null);
      handleClearSelection();
      await loadLibrary(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleConfirmBulkDelete = async () => {
    if (selectedEntries.length === 0) return;
    setBusyKey("bulk-delete");
    try {
      const filePaths = selectedDownloadedEntries
        .map(({ item }) => item.file_path)
        .filter((p): p is string => Boolean(p));
      const fileIdentities = selectedDownloadedEntries.map(({ item, folderPath }) => ({
        folder_path: folderPath,
        identity: item.identity,
      }));
      const skippedEntries = selectedSkippedEntries.map(({ item, folderPath }) => ({
        folder_path: folderPath,
        identity: item.identity,
      }));

      if (window.api?.deleteLibraryFiles) {
        await window.api.deleteLibraryFiles(filePaths, skippedEntries, fileIdentities);
      } else {
        for (const fp of filePaths) {
          await window.api?.deleteLibraryFile?.(fp);
        }
        for (const sk of skippedEntries) {
          await window.api?.unskipLibraryEntry?.(sk.folder_path, sk.identity);
        }
      }
      setBulkDeleteOpen(false);
      handleClearSelection();
      await loadLibrary(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleConfirmDeleteUser = async () => {
    if (!deleteUserTarget?.path || !window.api?.deleteLibraryUserFolder) return;
    setBusyKey(deleteUserTarget.path);
    try {
      await window.api.deleteLibraryUserFolder(deleteUserTarget.path);
      if (selectedUser === deleteUserTarget.name) {
        setSelectedUser(null);
        setSelectedFolder(null);
      }
      setDeleteUserTarget(null);
      await loadLibrary(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const selectedMergeUsers: LibraryUserFolder[] = useMemo(() => {
    if (!currentPlatform || mergeSelectedPaths.length === 0) return [];
    const byPath = new Map(currentPlatform.users.map((u) => [u.path, u]));
    return mergeSelectedPaths
      .map((p) => byPath.get(p))
      .filter((u): u is LibraryUserFolder => Boolean(u));
  }, [currentPlatform, mergeSelectedPaths]);

  const toggleMergeSelection = (userPath: string) => {
    setMergeSelectedPaths((prev) =>
      prev.includes(userPath) ? prev.filter((p) => p !== userPath) : [...prev, userPath]
    );
  };

  const openMergeModal = () => {
    if (selectedMergeUsers.length < 2) return;
    const defaultName =
      selectedMergeUsers[selectedMergeUsers.length - 1]?.name ||
      selectedMergeUsers[0]?.name ||
      "";
    setMergeTargetName(defaultName);
    setMergeModalOpen(true);
  };

  const handleConfirmMerge = async () => {
    const trimmed = mergeTargetName.trim();
    if (
      !trimmed ||
      mergeSelectedPaths.length < 2 ||
      !window.api?.mergeLibraryUserFolders
    ) {
      return;
    }
    setBusyKey("merge-users");
    try {
      const result = await window.api.mergeLibraryUserFolders(
        mergeSelectedPaths,
        trimmed
      );
      setMergeModalOpen(false);
      setMergeMode(false);
      setMergeSelectedPaths([]);
      setMergeTargetName("");
      if (result?.target_username) {
        setSelectedUser(result.target_username);
        setSelectedFolder(null);
      }
      await loadLibrary(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl space-y-6">
      {/* Header */}
      <div className="flex flex-col gap-4 border-b border-hairline pb-5 md:flex-row md:items-center md:justify-between">
        <div className="flex items-center space-x-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-accent/25 bg-accent/10 text-accent shadow-card">
            <HardDrive className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-ink">Download Library</h1>
            <p className="mt-0.5 font-mono text-xs text-muted">
              Folders detected from <span className="text-ink/90">xakumedia-library.json</span> in{" "}
              <span className="text-ink/90">{snapshot?.root_dir || "Settings download folder"}</span>.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {snapshot && (
            <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-muted">
              <span className="rounded-full border border-hairline bg-surface px-2.5 py-1">
                {snapshot.totals.downloaded} files
              </span>
              <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-amber-700 dark:text-amber-300">
                {snapshot.totals.skipped} skipped
              </span>
              <span className="rounded-full border border-hairline bg-surface px-2.5 py-1">
                {formatBytes(snapshot.totals.size_bytes)}
              </span>
            </div>
          )}
          {activePath && (
            <button
              type="button"
              onClick={() => window.api?.openPath?.(activePath)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface px-3 py-2 font-mono text-xs text-ink/80 transition-colors hover:bg-raised hover:text-ink"
              title="Open current folder in File Explorer"
            >
              <FolderOpen className="h-3.5 w-3.5" />
              <span>Open Folder</span>
            </button>
          )}
          {currentPlatform &&
            !currentUser &&
            currentPlatform.users.length >= 2 &&
            window.api?.mergeLibraryUserFolders && (
              <button
                type="button"
                onClick={() => {
                  setMergeMode((prev) => {
                    if (prev) setMergeSelectedPaths([]);
                    return !prev;
                  });
                }}
                className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 font-mono text-xs transition-colors ${
                  mergeMode
                    ? "border-accent bg-accent/15 text-accent font-semibold"
                    : "border-hairline bg-surface text-ink/80 hover:bg-raised hover:text-ink"
                }`}
                title="Merge two or more user folders when a creator changed username"
              >
                <GitMerge className="h-3.5 w-3.5" />
                <span>{mergeMode ? "Exit Merge" : "Merge Folders"}</span>
              </button>
            )}
          {currentUser && !currentFolder && window.api?.deleteLibraryUserFolder && (
            <button
              type="button"
              onClick={() => setDeleteUserTarget(currentUser)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 font-mono text-xs font-medium text-red-700 transition-colors hover:bg-red-500/20 dark:text-red-300"
              title="Permanently delete this entire user folder and its database records"
            >
              <Trash2 className="h-3.5 w-3.5" />
              <span>Delete User</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => void loadLibrary(true)}
            disabled={refreshing}
            className="inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface px-3 py-2 font-mono text-xs text-ink/80 transition-colors hover:bg-raised hover:text-ink disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {/* Breadcrumb & Search Bar */}
      <div className="flex flex-col gap-3 rounded-xl border border-hairline bg-surface p-3.5 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex flex-wrap items-center gap-1.5 font-mono text-xs">
          {selectedPlatform && (
            <button
              type="button"
              onClick={handleGoUp}
              className="mr-1 inline-flex items-center gap-1 rounded-lg border border-hairline bg-raised px-2 py-1 text-muted transition-colors hover:text-ink"
              title="Back one folder"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              setSelectedPlatform(null);
              setSelectedUser(null);
              setSelectedFolder(null);
            }}
            className={`rounded-md px-2 py-1 transition-colors ${
              !selectedPlatform
                ? "bg-accent/10 font-semibold text-accent"
                : "text-muted hover:bg-raised hover:text-ink"
            }`}
          >
            Library
          </button>
          {currentPlatform && (
            <>
              <ChevronRight className="h-3.5 w-3.5 text-faint" />
              <button
                type="button"
                onClick={() => {
                  setSelectedUser(null);
                  setSelectedFolder(null);
                }}
                className={`rounded-md px-2 py-1 transition-colors ${
                  !selectedUser
                    ? "bg-accent/10 font-semibold text-accent"
                    : "text-muted hover:bg-raised hover:text-ink"
                }`}
              >
                {currentPlatform.name}
              </button>
            </>
          )}
          {currentUser && (
            <>
              <ChevronRight className="h-3.5 w-3.5 text-faint" />
              <button
                type="button"
                onClick={() => setSelectedFolder(null)}
                className={`rounded-md px-2 py-1 transition-colors ${
                  !selectedFolder
                    ? "bg-accent/10 font-semibold text-accent"
                    : "text-muted hover:bg-raised hover:text-ink"
                }`}
              >
                {currentUser.name}
              </button>
            </>
          )}
          {currentFolder && (
            <>
              <ChevronRight className="h-3.5 w-3.5 text-faint" />
              <span className="rounded-md bg-accent/10 px-2 py-1 font-semibold text-accent">
                {currentFolder.name}
              </span>
            </>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 sm:justify-end">
          {/* Sort by Date or Character Asc/Desc */}
          <div className="flex items-center gap-1 rounded-lg border border-hairline bg-page p-1 font-mono text-[11px]">
            <button
              type="button"
              onClick={() => {
                if (sortField === "date") {
                  setSortOrder((prev) => (prev === "desc" ? "asc" : "desc"));
                } else {
                  setSortField("date");
                  setSortOrder("desc");
                }
              }}
              className={`inline-flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
                sortField === "date"
                  ? "bg-accent/15 font-semibold text-accent"
                  : "text-muted hover:text-ink"
              }`}
              title="Sort by latest date"
            >
              <Calendar className="h-3 w-3" />
              <span>Date</span>
            </button>
            <button
              type="button"
              onClick={() => {
                if (sortField === "name") {
                  setSortOrder((prev) => (prev === "asc" ? "desc" : "asc"));
                } else {
                  setSortField("name");
                  setSortOrder("asc");
                }
              }}
              className={`inline-flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
                sortField === "name"
                  ? "bg-accent/15 font-semibold text-accent"
                  : "text-muted hover:text-ink"
              }`}
              title="Sort alphabetically by character / name"
            >
              <ArrowUpDown className="h-3 w-3" />
              <span>Name</span>
            </button>
            <button
              type="button"
              onClick={() => setSortOrder((prev) => (prev === "asc" ? "desc" : "asc"))}
              className="inline-flex items-center gap-1 rounded-md border-l border-hairline pl-2 pr-1.5 py-1 text-ink/80 transition-colors hover:text-accent"
              title={
                sortField === "date"
                  ? sortOrder === "desc"
                    ? "Date: Newest first (click for Oldest first)"
                    : "Date: Oldest first (click for Newest first)"
                  : sortOrder === "asc"
                    ? "Name: A → Z (click for Z → A)"
                    : "Name: Z → A (click for A → Z)"
              }
            >
              {sortOrder === "asc" ? (
                <ArrowUp className="h-3 w-3 text-accent" />
              ) : (
                <ArrowDown className="h-3 w-3 text-accent" />
              )}
              <span>
                {sortField === "date"
                  ? sortOrder === "desc"
                    ? "Newest"
                    : "Oldest"
                  : sortOrder === "asc"
                    ? "A–Z"
                    : "Z–A"}
              </span>
            </button>
          </div>

          <div className="relative sm:w-56">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={
                currentUser
                  ? "Filter files & skipped..."
                  : currentPlatform
                  ? "Filter users..."
                  : "Search platform or user..."
              }
              className="w-full rounded-lg border border-hairline bg-page py-1.5 pl-8 pr-7 font-mono text-xs text-ink placeholder-faint focus:border-accent focus:outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-ink"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 font-mono text-xs text-red-700 dark:text-red-300">
          {error}
        </div>
      )}

      {loading ? (
        <div className="flex flex-col items-center justify-center space-y-3 py-24 text-muted">
          <Loader2 className="h-6 w-6 animate-spin text-accent" />
          <span className="font-mono text-xs">Scanning download folders and JSON manifests...</span>
        </div>
      ) : !snapshot || snapshot.platforms.length === 0 ? (
        <div className="flex flex-col items-center justify-center space-y-3 rounded-2xl border border-dashed border-hairline bg-surface p-12 text-center">
          <Folder className="h-10 w-10 stroke-1 text-faint" />
          <h3 className="text-sm font-semibold text-ink">Your Download Library is Empty</h3>
          <p className="max-w-md font-mono text-xs text-muted">
            Downloaded media and skipped items recorded in{" "}
            <span className="text-ink/80">xakumedia-library.json</span> inside{" "}
            <span className="text-ink/80">{snapshot?.root_dir || "your download folder"}</span>{" "}
            appear here automatically.
          </p>
          {onOpenScan && (
            <button
              type="button"
              onClick={onOpenScan}
              className="mt-2 rounded-xl bg-accent px-4 py-2 text-xs font-semibold text-on-accent transition-colors hover:bg-accent-vivid"
            >
              Scan Media Sources
            </button>
          )}
        </div>
      ) : !currentPlatform ? (
        /* LEVEL 0: PLATFORM FOLDERS */
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {filteredPlatforms.map((platform) => (
            <button
              key={platform.path}
              type="button"
              onClick={() => {
                setSelectedPlatform(platform.name);
                setSearchQuery("");
              }}
              className="group flex flex-col justify-between space-y-4 rounded-2xl border border-hairline bg-surface p-5 text-left shadow-card transition-all hover:border-accent/40 hover:bg-raised/40"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-3">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-accent/25 bg-accent/10 text-accent transition-transform group-hover:scale-105">
                    <Folder className="h-5 w-5" />
                  </div>
                  <div>
                    <h3 className="text-base font-bold text-ink">{platform.name}</h3>
                    <span className="font-mono text-xs text-muted">
                      {platform.user_count} {platform.user_count === 1 ? "creator" : "creators"}
                    </span>
                  </div>
                </div>
                <ChevronRight className="h-4 w-4 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-accent" />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline pt-3 font-mono text-[11px] text-muted">
                <div className="flex flex-wrap items-center gap-2">
                  <span>{platform.video_count} videos</span>
                  <span>·</span>
                  <span>{platform.image_count} images</span>
                  {platform.skipped_count > 0 && (
                    <>
                      <span>·</span>
                      <span className="text-amber-700 dark:text-amber-300">
                        {platform.skipped_count} skipped
                      </span>
                    </>
                  )}
                </div>
                <span className="font-semibold text-ink/80">{formatBytes(platform.size_bytes)}</span>
              </div>
            </button>
          ))}
        </div>
      ) : !currentUser ? (
        /* LEVEL 1: USER FOLDERS INSIDE PLATFORM */
        <div className="space-y-4">
          {mergeMode && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/35 bg-accent/10 px-4 py-3">
              <div className="flex items-center gap-2 font-mono text-xs text-ink">
                <GitMerge className="h-4 w-4 text-accent" />
                <span>
                  Select 2 or more creator folders to merge into one ({mergeSelectedPaths.length}{" "}
                  selected)
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setMergeMode(false);
                    setMergeSelectedPaths([]);
                  }}
                  className="rounded-lg border border-hairline bg-surface px-3 py-1.5 font-mono text-xs text-muted hover:text-ink"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={mergeSelectedPaths.length < 2}
                  onClick={openMergeModal}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 font-mono text-xs font-semibold text-on-accent hover:bg-accent-vivid disabled:opacity-45"
                >
                  <GitMerge className="h-3.5 w-3.5" />
                  <span>Merge Selected ({mergeSelectedPaths.length})</span>
                </button>
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {filteredUsers.map((user) => {
              const userAvatar =
                userAvatarMap.get(user.path) ??
                resolveLibraryUserAvatar(
                  currentPlatform.name,
                  user,
                  savedSources,
                  window.api?.toMediaLoaderUrl
                );
              const isSelectedForMerge = mergeSelectedPaths.includes(user.path);
              return (
                <div
                  key={user.path}
                  className={`group flex flex-col justify-between space-y-4 rounded-2xl border p-4 text-left shadow-card transition-all ${
                    isSelectedForMerge
                      ? "border-accent bg-accent/10"
                      : "border-hairline bg-surface hover:border-accent/40 hover:bg-raised/40"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => {
                      if (mergeMode) {
                        toggleMergeSelection(user.path);
                        return;
                      }
                      setSelectedUser(user.name);
                      setSearchQuery("");
                      setFilter("all");
                    }}
                    className="flex w-full items-center gap-3 text-left"
                  >
                    <LibraryUserAvatar
                      avatar={userAvatar}
                      onPreview={
                        !mergeMode
                          ? () =>
                              setPreviewAvatarTarget({
                                userName: user.name,
                                platformName: currentPlatform.name,
                                avatar: userAvatar,
                              })
                          : undefined
                      }
                    />
                    <div className="min-w-0 flex-1">
                      <h3 className="truncate text-sm font-bold text-ink" title={user.name}>
                        {user.name}
                      </h3>
                      <p
                        className="truncate font-mono text-[11px] text-muted"
                        title={summarizeLibraryUserFolders(user.folders).title}
                      >
                        {summarizeLibraryUserFolders(user.folders).label}
                      </p>
                    </div>
                    {mergeMode ? (
                      <span
                        className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-md border ${
                          isSelectedForMerge
                            ? "border-accent bg-accent text-on-accent"
                            : "border-hairline bg-page text-transparent"
                        }`}
                      >
                        <Check className="h-3.5 w-3.5" />
                      </span>
                    ) : (
                      <ChevronRight className="h-4 w-4 shrink-0 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-accent" />
                    )}
                  </button>

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline pt-3 font-mono text-[11px] text-muted">
                    <div className="flex items-center gap-2">
                      <span>{user.video_count} vid</span>
                      <span>·</span>
                      <span>{user.image_count} img</span>
                      {user.skipped_count > 0 && (
                        <>
                          <span>·</span>
                          <span className="text-amber-700 dark:text-amber-300">
                            {user.skipped_count} skipped
                          </span>
                        </>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-ink/80">
                        {formatBytes(user.size_bytes)}
                      </span>
                      {!mergeMode && window.api?.deleteLibraryUserFolder && (
                        <button
                          type="button"
                          onClick={() => setDeleteUserTarget(user)}
                          className="rounded-md p-1 text-red-600/80 transition-colors hover:bg-red-500/10 hover:text-red-500 dark:text-red-400"
                          title={`Delete ${user.name} folder completely`}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : (
        /* LEVEL 2 (USER PARENT) & LEVEL 3 (LEAF FOLDER) */
        <div className="space-y-5">
          {/* Creator Avatar & Profile Summary Strip */}
          {currentUserAvatar && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-hairline bg-surface px-4 py-3 shadow-card">
              <div className="flex items-center gap-3 min-w-0">
                <LibraryUserAvatar
                  avatar={currentUserAvatar}
                  sizeClass="h-11 w-11"
                  onPreview={() =>
                    setPreviewAvatarTarget({
                      userName: currentUser.name,
                      platformName: currentPlatform.name,
                      avatar: currentUserAvatar,
                    })
                  }
                />
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <h2 className="truncate text-sm font-bold text-ink">{currentUser.name}</h2>
                    {currentUserAvatar.isSavedAvatar && (
                      <span className="rounded bg-accent/10 border border-accent/25 px-1.5 py-0.2 font-mono text-[10px] font-semibold text-accent">
                        Saved Avatar
                      </span>
                    )}
                  </div>
                  <p className="font-mono text-[11px] text-muted truncate">
                    {currentPlatform.name} · {currentUser.downloaded_count} files
                    {currentUser.skipped_count > 0 ? ` · ${currentUser.skipped_count} skipped` : ""}
                  </p>
                </div>
              </div>
              {currentUserAvatar.candidates.length > 0 && (
                <button
                  type="button"
                  onClick={() =>
                    setPreviewAvatarTarget({
                      userName: currentUser.name,
                      platformName: currentPlatform.name,
                      avatar: currentUserAvatar,
                    })
                  }
                  className="inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-page px-3 py-1.5 font-mono text-xs text-ink/80 transition-colors hover:border-accent/40 hover:text-accent"
                >
                  <ZoomIn className="h-3.5 w-3.5" />
                  <span>Preview Avatar</span>
                </button>
              )}
            </div>
          )}

          {/* Child Subfolder Cards when viewing User Parent Folder */}
          {!currentFolder && sortedUserFolders.length > 0 && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {sortedUserFolders.map((folder) => {
                const Icon =
                  folder.media_type === "video"
                    ? Film
                    : folder.media_type === "audio"
                    ? Music
                    : ImageIcon;
                return (
                  <button
                    key={folder.path}
                    type="button"
                    onClick={() => {
                      setSelectedFolder(folder.name);
                      setFilter("all");
                    }}
                    className="group flex min-w-0 items-center justify-between gap-2 rounded-xl border border-hairline bg-surface p-4 text-left transition-all hover:border-accent/40 hover:bg-raised/40"
                  >
                    <div className="flex min-w-0 flex-1 items-center gap-3">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-hairline bg-raised text-accent">
                        <Icon className="h-5 w-5" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-sm font-bold text-ink" title={`${folder.name}/`}>
                          {folder.name}/
                        </p>
                        <p className="truncate font-mono text-[11px] text-muted">
                          {folder.downloaded_count} files
                          {folder.skipped_count > 0 ? ` · ${folder.skipped_count} skipped` : ""}
                        </p>
                      </div>
                    </div>
                    <ChevronRight className="h-4 w-4 shrink-0 text-faint group-hover:text-accent" />
                  </button>
                );
              })}
            </div>
          )}

          {/* Filter Pills */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  ["all", "All"],
                  ["downloaded", "Downloaded"],
                  ["skipped", "Skipped"],
                  ["video", "Videos"],
                  ["image", "Images"],
                ] as Array<[StatusFilter, string]>
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setFilter(id)}
                  className={`rounded-full border px-3 py-1 font-mono text-[11px] transition-colors ${
                    filter === id
                      ? "border-accent/40 bg-accent/10 font-semibold text-accent"
                      : "border-hairline text-muted hover:bg-raised hover:text-ink"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {activeFolderItems.length > 0 && (
                <>
                  <button
                    type="button"
                    onClick={handleSelectAllItems}
                    className="rounded-full border border-hairline bg-surface px-2.5 py-1 font-mono text-[11px] text-muted transition-colors hover:border-accent/40 hover:text-ink"
                    title="Select all matching items (Click to select, Shift+Click for range)"
                  >
                    {selectedItemKeys.size === activeFolderItems.length && activeFolderItems.length > 0
                      ? "Clear all"
                      : "Select all"}
                  </button>
                  {selectedEntries.length > 0 && (
                    <>
                      <span className="font-mono text-[11px] font-semibold text-accent">
                        {selectedEntries.length} selected
                      </span>
                      <button
                        type="button"
                        onClick={handleClearSelection}
                        className="rounded-full border border-hairline bg-surface px-2.5 py-1 font-mono text-[11px] text-muted transition-colors hover:text-ink"
                      >
                        Clear
                      </button>
                      <button
                        type="button"
                        onClick={() => setBulkDeleteOpen(true)}
                        className="inline-flex items-center gap-1 rounded-full border border-red-500/40 bg-red-600 px-3 py-1 font-mono text-[11px] font-semibold text-white transition-colors hover:bg-red-500"
                      >
                        <Trash2 className="h-3 w-3" />
                        <span>Delete ({selectedEntries.length})</span>
                      </button>
                    </>
                  )}
                </>
              )}
              <span className="font-mono text-xs text-muted">
                {activeFolderItems.length} {activeFolderItems.length === 1 ? "item" : "items"}
                {activeFolderItems.length > 1 && selectedEntries.length === 0 ? " · Shift+Click to select range" : ""}
              </span>
            </div>
          </div>

          {activeFolderItems.length === 0 ? (
            <div className="rounded-xl border border-hairline bg-surface py-16 text-center font-mono text-xs text-muted">
              No items match this filter.
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4">
                {visibleFolderItems.map(({ item, folderPath }) => {
                  const isSkipped = item.status === "skipped";
                  const entryKey = libraryEntryKey(folderPath, item);
                  const isSelected = selectedItemKeys.has(entryKey);
                  const mediaUrl =
                    item.file_path && window.api?.toMediaLoaderUrl
                      ? window.api.toMediaLoaderUrl(item.file_path)
                      : null;
                  const discovered = toDiscoveredItem(item);
                  const busy = busyKey === item.identity || busyKey === "bulk-delete";

                  return (
                    <div
                      key={entryKey}
                      style={{
                        contentVisibility: "auto",
                        containIntrinsicSize: "auto 240px",
                        contain: "layout style paint",
                      }}
                      className={`group flex flex-col justify-between overflow-hidden rounded-xl border bg-surface transition-colors select-none ${
                        isSelected
                          ? "border-accent ring-1 ring-accent/40"
                          : isSkipped
                          ? "border-amber-500/35 bg-amber-500/[0.03]"
                          : "border-hairline hover:border-hairline-strong"
                      }`}
                    >
                      {/* Thumbnail / Preview Area */}
                      <div
                        onMouseDown={(e) => {
                          if (e.shiftKey) e.preventDefault();
                        }}
                        onClick={(e) => {
                          if (e.shiftKey) {
                            e.preventDefault();
                            e.stopPropagation();
                            handleToggleItemSelection(entryKey, true);
                            return;
                          }
                          if (!isSkipped && item.file_path) {
                            onPreviewItem(discovered, item.file_path);
                          }
                        }}
                        className={`relative aspect-video w-full overflow-hidden bg-band ${
                          !isSkipped && item.file_path ? "cursor-pointer" : ""
                        }`}
                      >
                        {!isSkipped && mediaUrl && item.media_type === "image" ? (
                          <img
                            src={mediaUrl}
                            alt={item.title || item.filename || "Image"}
                            loading="lazy"
                            decoding="async"
                            className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-105"
                          />
                        ) : !isSkipped && mediaUrl && item.media_type === "video" ? (
                          <LocalVideoCardThumb
                            assetId={item.identity || item.file_path || item.filename || "lib_vid"}
                            absPath={item.file_path}
                            className="h-full w-full object-cover"
                          />
                        ) : (
                          <div className="flex h-full w-full flex-col items-center justify-center gap-1.5 text-muted">
                            {isSkipped ? (
                              <EyeOff className="h-7 w-7 text-amber-600 dark:text-amber-400" />
                            ) : item.media_type === "video" ? (
                              <Film className="h-7 w-7" />
                            ) : item.media_type === "audio" ? (
                              <Music className="h-7 w-7" />
                            ) : (
                              <ImageIcon className="h-7 w-7" />
                            )}
                            <span className="font-mono text-[10px] uppercase">
                              {isSkipped ? "Skipped Item" : item.extension || item.media_type}
                            </span>
                          </div>
                        )}

                      {!isSkipped && item.file_path && (
                        <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/45 opacity-0 transition-opacity group-hover:opacity-100">
                          <span className="flex h-9 w-9 items-center justify-center rounded-full bg-accent text-on-accent shadow-lg">
                            {item.media_type === "image" ? (
                              <Eye className="h-4 w-4" />
                            ) : (
                              <Play className="ml-0.5 h-4 w-4 fill-current" />
                            )}
                          </span>
                        </div>
                      )}

                      <span
                        className={`absolute left-2 top-2 rounded px-1.5 py-0.5 font-mono text-[9px] font-bold uppercase text-white ${
                          isSkipped ? "bg-amber-600/90" : "bg-black/75"
                        }`}
                      >
                        {isSkipped ? "skipped" : item.extension || item.media_type}
                      </span>
                      <button
                        type="button"
                        onMouseDown={(e) => {
                          if (e.shiftKey) e.preventDefault();
                        }}
                        onClick={(e) => {
                          e.stopPropagation();
                          handleToggleItemSelection(entryKey, e.shiftKey);
                        }}
                        aria-label={isSelected ? "Deselect item" : "Select item"}
                        aria-pressed={isSelected}
                        title="Click to select, Shift+Click for range selection"
                        className={`absolute right-1.5 top-1.5 z-10 rounded p-1 text-white/90 transition-colors ${
                          isSelected
                            ? "bg-accent text-on-accent shadow"
                            : "bg-black/75 hover:bg-accent hover:text-on-accent"
                        }`}
                      >
                        {isSelected ? (
                          <CheckSquare className="h-3.5 w-3.5" />
                        ) : (
                          <Square className="h-3.5 w-3.5" />
                        )}
                      </button>
                      {!isSkipped && item.size_bytes != null && (
                        <span className="absolute bottom-2 right-2 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[9px] text-white/90">
                          {formatBytes(item.size_bytes)}
                        </span>
                      )}
                    </div>

                    {/* Metadata + Actions */}
                    <div className="flex flex-1 flex-col justify-between space-y-2.5 p-3">
                      <div className="space-y-0.5">
                        <p
                          className="truncate font-mono text-xs font-semibold text-ink"
                          title={item.filename || item.title || ""}
                        >
                          {item.filename || item.title || "Untitled"}
                        </p>
                        {item.title && item.filename && item.title !== item.filename && (
                          <p className="truncate text-[11px] text-muted" title={item.title}>
                            {item.title}
                          </p>
                        )}
                      </div>

                      <div className="flex items-center justify-between gap-2 border-t border-hairline pt-2 font-mono text-[11px]">
                        {isSkipped ? (
                          <>
                            <button
                              type="button"
                              onClick={() => void handleUnskip(folderPath, item)}
                              disabled={busy}
                              className="inline-flex items-center gap-1 rounded-md border border-hairline bg-raised px-2 py-1 text-ink transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
                              title="Remove from skip list so future scans detect it as new"
                            >
                              {busy ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <RotateCcw className="h-3 w-3" />
                              )}
                              <span>Unskip</span>
                            </button>
                            <div className="flex items-center gap-1.5">
                              {onDownloadItem && item.original_url && (
                                <button
                                  type="button"
                                  onClick={() => onDownloadItem(discovered)}
                                  className="inline-flex items-center gap-1 rounded-md border border-accent/30 bg-accent/10 px-2 py-1 text-accent transition-colors hover:bg-accent/20"
                                  title="Download this item now"
                                >
                                  <Download className="h-3 w-3" />
                                  <span>Get</span>
                                </button>
                              )}
                              {(item.post_url || item.source_url) && onOpenExternal && (
                                <button
                                  type="button"
                                  onClick={() => onOpenExternal((item.post_url || item.source_url)!)}
                                  className="p-1 text-muted hover:text-ink"
                                  title="Open source URL"
                                >
                                  <ExternalLink className="h-3.5 w-3.5" />
                                </button>
                              )}
                            </div>
                          </>
                        ) : (
                          <>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => onPreviewItem(discovered, item.file_path)}
                                className="inline-flex items-center gap-1 text-ink/80 hover:text-accent"
                              >
                                <Eye className="h-3 w-3" />
                                <span>View</span>
                              </button>
                              {item.file_path && (
                                <button
                                  type="button"
                                  onClick={() => window.api?.openPath?.(item.file_path!)}
                                  className="inline-flex items-center gap-1 text-muted hover:text-ink"
                                  title="Show in File Explorer"
                                >
                                  <FolderOpen className="h-3 w-3" />
                                  <span>Folder</span>
                                </button>
                              )}
                            </div>
                            <button
                              type="button"
                              onClick={() => setDeleteTarget(item)}
                              className="p-1 text-red-600 transition-colors hover:text-red-500 dark:text-red-400"
                              title="Delete file from disk"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
              </div>
              {remainingFolderItems > 0 && (
                <div className="flex flex-wrap items-center justify-center gap-3 pt-2">
                  <button
                    type="button"
                    onClick={() => setVisibleLimit((limit) => limit + LIBRARY_PAGE_SIZE)}
                    className="rounded-lg border border-hairline bg-surface px-4 py-2 font-mono text-xs text-muted transition-colors hover:border-accent/40 hover:text-ink"
                  >
                    Show {Math.min(LIBRARY_PAGE_SIZE, remainingFolderItems)} more items ({remainingFolderItems} remaining)
                  </button>
                  <button
                    type="button"
                    onClick={() => setVisibleLimit(activeFolderItems.length)}
                    className="font-mono text-xs text-accent hover:underline"
                  >
                    Show all ({activeFolderItems.length})
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* Delete File Confirmation Modal */}
      {deleteTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          onClick={() => setDeleteTarget(null)}
        >
          <div
            className="w-full max-w-md space-y-4 rounded-2xl border border-red-500/30 bg-page p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="text-base font-bold text-ink">Delete Downloaded File?</h3>
            <p className="font-mono text-xs text-muted">
              This will permanently remove{" "}
              <span className="font-semibold text-ink">{deleteTarget.filename}</span> from disk and
              update <span className="text-ink">xakumedia-library.json</span>.
            </p>
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setDeleteTarget(null)}
                className="rounded-xl bg-raised px-4 py-2 font-mono text-xs text-ink/80 hover:text-ink"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleConfirmDelete()}
                disabled={busyKey === deleteTarget.identity}
                className="inline-flex items-center gap-1.5 rounded-xl bg-red-600 px-4 py-2 font-mono text-xs font-semibold text-white hover:bg-red-500 disabled:opacity-50"
              >
                {busyKey === deleteTarget.identity && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <span>Delete File</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Bulk Delete Selected Confirmation Modal */}
      {bulkDeleteOpen && selectedEntries.length > 0 && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          onClick={() => {
            if (busyKey !== "bulk-delete") setBulkDeleteOpen(false);
          }}
        >
          <div
            className="w-full max-w-md space-y-4 rounded-2xl border border-red-500/30 bg-page p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="text-base font-bold text-ink">
              Delete {selectedEntries.length} Selected {selectedEntries.length === 1 ? "Item" : "Items"}?
            </h3>
            <div className="space-y-1.5 font-mono text-xs text-muted">
              {selectedDownloadedEntries.length > 0 && (
                <p>
                  <span className="font-semibold text-ink">
                    {selectedDownloadedEntries.length}
                  </span>{" "}
                  downloaded {selectedDownloadedEntries.length === 1 ? "file" : "files"} will be
                  permanently deleted from disk and removed from{" "}
                  <span className="text-ink">xakumedia-library.json</span>.
                </p>
              )}
              {selectedSkippedEntries.length > 0 && (
                <p>
                  <span className="font-semibold text-ink">
                    {selectedSkippedEntries.length}
                  </span>{" "}
                  skipped {selectedSkippedEntries.length === 1 ? "entry" : "entries"} will be
                  removed from <span className="text-ink">xakumedia-library.json</span>.
                </p>
              )}
            </div>
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setBulkDeleteOpen(false)}
                disabled={busyKey === "bulk-delete"}
                className="rounded-xl bg-raised px-4 py-2 font-mono text-xs text-ink/80 hover:text-ink disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleConfirmBulkDelete()}
                disabled={busyKey === "bulk-delete"}
                className="inline-flex items-center gap-1.5 rounded-xl bg-red-600 px-4 py-2 font-mono text-xs font-semibold text-white hover:bg-red-500 disabled:opacity-50"
              >
                {busyKey === "bulk-delete" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <span>Delete ({selectedEntries.length})</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete Whole User Folder Confirmation Modal */}
      {deleteUserTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          onClick={() => setDeleteUserTarget(null)}
        >
          <div
            className="w-full max-w-md space-y-4 rounded-2xl border border-red-500/30 bg-page p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="text-base font-bold text-ink">Delete Entire User Folder?</h3>
            <p className="font-mono text-xs text-muted">
              This will permanently delete the{" "}
              <span className="font-semibold text-ink">{deleteUserTarget.name}</span> folder (
              {deleteUserTarget.downloaded_count} files, {deleteUserTarget.skipped_count} skipped),
              all <span className="text-ink">xakumedia-library.json</span> manifests inside it, and
              matching database download records.
            </p>
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setDeleteUserTarget(null)}
                className="rounded-xl bg-raised px-4 py-2 font-mono text-xs text-ink/80 hover:text-ink"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleConfirmDeleteUser()}
                disabled={busyKey === deleteUserTarget.path}
                className="inline-flex items-center gap-1.5 rounded-xl bg-red-600 px-4 py-2 font-mono text-xs font-semibold text-white hover:bg-red-500 disabled:opacity-50"
              >
                {busyKey === deleteUserTarget.path && (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                )}
                <span>Delete Whole Folder</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Merge User Folders Modal */}
      {mergeModalOpen && selectedMergeUsers.length >= 2 && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          onClick={() => setMergeModalOpen(false)}
        >
          <div
            className="w-full max-w-lg space-y-4 rounded-2xl border border-accent/30 bg-page p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2">
              <GitMerge className="h-5 w-5 text-accent" />
              <h3 className="text-base font-bold text-ink">Merge User Folders</h3>
            </div>
            <p className="font-mono text-xs text-muted">
              Files from {selectedMergeUsers.length} folders will be combined and numbered into one
              folder, their <span className="text-ink">xakumedia-library.json</span> manifests will
              be merged so rescanning detects already-downloaded and skipped items, and older source
              folders will be removed.
            </p>
            <div className="space-y-2">
              <p className="font-mono text-[11px] font-semibold uppercase tracking-wide text-muted">
                Folders to Merge
              </p>
              <div className="flex flex-wrap gap-1.5">
                {selectedMergeUsers.map((u) => (
                  <button
                    key={u.path}
                    type="button"
                    onClick={() => setMergeTargetName(u.name)}
                    className={`rounded-lg border px-2.5 py-1 font-mono text-xs transition-colors ${
                      mergeTargetName.trim() === u.name
                        ? "border-accent bg-accent/15 font-semibold text-accent"
                        : "border-hairline bg-surface text-ink/80 hover:border-accent/40"
                    }`}
                    title="Click to use this folder name as target"
                  >
                    {u.name} ({u.downloaded_count}f)
                  </button>
                ))}
              </div>
            </div>
            <div className="space-y-1.5">
              <label className="block font-mono text-[11px] font-semibold uppercase tracking-wide text-muted">
                Merged Target Folder Name
              </label>
              <input
                type="text"
                value={mergeTargetName}
                onChange={(e) => setMergeTargetName(e.target.value)}
                placeholder="Enter unified username / folder name..."
                className="w-full rounded-xl border border-hairline bg-surface px-3 py-2 font-mono text-xs text-ink placeholder-faint focus:border-accent focus:outline-none"
              />
            </div>
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setMergeModalOpen(false)}
                className="rounded-xl bg-raised px-4 py-2 font-mono text-xs text-ink/80 hover:text-ink"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleConfirmMerge()}
                disabled={!mergeTargetName.trim() || busyKey === "merge-users"}
                className="inline-flex items-center gap-1.5 rounded-xl bg-accent px-4 py-2 font-mono text-xs font-semibold text-on-accent hover:bg-accent-vivid disabled:opacity-50"
              >
                {busyKey === "merge-users" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <span>Merge &amp; Clean Up</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Library Creator Avatar Lightbox Modal */}
      {previewAvatarTarget &&
        previewCandidateIdx < previewAvatarTarget.avatar.candidates.length && (() => {
        const previewSrc = previewAvatarTarget.avatar.candidates[previewCandidateIdx];
        return (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm animate-in fade-in duration-150"
            onClick={() => setPreviewAvatarTarget(null)}
          >
            <div
              className="relative flex max-w-2xl flex-col items-center gap-3 rounded-2xl border border-white/15 bg-zinc-950/90 p-5 text-white shadow-2xl"
              onClick={(e) => e.stopPropagation()}
            >
              <button
                type="button"
                onClick={() => setPreviewAvatarTarget(null)}
                className="absolute right-3 top-3 flex h-8 w-8 items-center justify-center rounded-full border border-white/25 bg-black/60 text-white transition-colors hover:bg-white/20"
                aria-label="Close avatar preview"
                title="Close (Esc)"
              >
                <X className="h-4 w-4" />
              </button>

              <div className="flex items-center justify-center overflow-hidden rounded-xl border border-white/10 bg-black/40">
                {isVideoAvatarSrc(previewSrc) ? (
                  <video
                    key={previewSrc}
                    src={previewSrc}
                    controls
                    autoPlay
                    loop
                    muted
                    playsInline
                    onError={() => setPreviewCandidateIdx((i) => i + 1)}
                    className="max-h-[70vh] max-w-[80vw] rounded-xl object-contain"
                  />
                ) : (
                  <img
                    key={previewSrc}
                    src={previewSrc}
                    alt={previewAvatarTarget.avatar.label}
                    referrerPolicy="no-referrer"
                    onError={() => setPreviewCandidateIdx((i) => i + 1)}
                    className="max-h-[70vh] max-w-[80vw] rounded-xl object-contain"
                  />
                )}
              </div>

              <div className="flex w-full items-center justify-between gap-4 pt-1 font-mono text-xs">
                <div className="min-w-0">
                  <div className="truncate font-sans text-sm font-bold text-white">
                    {previewAvatarTarget.userName}
                  </div>
                  <div className="truncate text-zinc-400">
                    {previewAvatarTarget.platformName} ·{" "}
                    {previewAvatarTarget.avatar.isSavedAvatar
                      ? "Saved Source Avatar"
                      : "Library Media Preview"}
                  </div>
                </div>
              </div>
            </div>
          </div>
        );
      })()}
    </div>
  );
};
