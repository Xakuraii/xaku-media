import React, { useEffect, useMemo, useState } from "react";
import {
  Bookmark,
  Heart,
  RefreshCw,
  Plus,
  Trash2,
  Download,
  Sparkles,
  Film,
  Image as ImageIcon,
  Clock,
  CheckCircle2,
  CheckSquare,
  Square,
  AlertCircle,
  Search,
  ArrowRight,
  Filter,
  X,
  ZoomIn,
  Play,
  RotateCcw,
  Folder,
  FolderOpen,
  FolderPlus,
  FolderMinus,
  Pencil,
  ChevronDown,
  ChevronRight,
} from "lucide-react";
import type {
  DiscoveredMediaItem,
  IncrementalScanResult,
  RescanAllSummary,
  SavedSourceRecord,
  SourceCollectionRecord,
} from "../../../desktop/shared/types";
import {
  PLATFORM_CATEGORY_LABELS,
  PLATFORM_CATEGORY_TABS,
  COLLECTION_COLOR_PRESETS,
  buildCollectionTree,
  classifySourcePlatform,
  formatSourceAuthorHandle,
  getCollectionBreadcrumb,
  getCollectionColorPreset,
  getEligibleSubfolderOptions,
  groupSourcesByPlatform,
  type CollectionTreeNode,
  type PlatformCategory,
} from "./savedSourcesUtils";
import { decodeNonAsciiUri, decodePercentText } from "./bulk-scan/utils";

interface SavedSourcesViewProps {
  mode?: "saved" | "favorites";
  onScanUrl: (url: string) => void;
  onAutoRescanFavorites?: (sources: SavedSourceRecord[]) => void;
  onBatchDownload?: (items: DiscoveredMediaItem[]) => void;
  onNavigateToDownloads?: () => void;
}

function isVideoAvatarUrl(url: string): boolean {
  const lower = url.toLowerCase();
  if (/\.(?:jpg|jpeg|png|webp|gif|avif|bmp|svg)(?:$|[?#])/i.test(lower)) {
    return false;
  }
  return (
    /\.(?:mp4|webm|mov|m4v|mkv)(?:$|[?#])/i.test(lower) ||
    lower.includes("video.") && lower.includes("fbcdn.net")
  );
}

function appendCacheBuster(url: string, version?: string | number | null): string {
  if (!url || !version || !url.startsWith("media-loader://")) {
    return url;
  }
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}v=${encodeURIComponent(String(version))}`;
}

const SourceAvatar: React.FC<{
  sourceId: string;
  thumbnailUrl?: string | null;
  cachedAvatarPath?: string | null;
  avatarVersion?: string | number | null;
  author?: string | null;
  title: string;
  onPreview?: () => void;
  onAvatarExpired?: (sourceId: string) => void;
}> = ({
  sourceId,
  thumbnailUrl,
  cachedAvatarPath,
  avatarVersion,
  author,
  title,
  onPreview,
  onAvatarExpired,
}) => {
  const candidates: string[] = [];
  if (cachedAvatarPath && window.api?.toMediaLoaderUrl) {
    candidates.push(
      appendCacheBuster(window.api.toMediaLoaderUrl(cachedAvatarPath), avatarVersion)
    );
  }
  if (thumbnailUrl && !candidates.includes(thumbnailUrl)) {
    candidates.push(thumbnailUrl);
  }
  const [candidateIndex, setCandidateIndex] = useState(0);
  const label = (author || title || "?").replace(/^@/, "").trim();
  const initials = label.slice(0, 2).toUpperCase() || "?";

  useEffect(() => {
    setCandidateIndex(0);
  }, [cachedAvatarPath, thumbnailUrl, avatarVersion]);

  const activeSrc = candidateIndex < candidates.length ? candidates[candidateIndex] : null;
  const canPreview = Boolean(activeSrc && onPreview);

  const handleError = () => {
    const nextIdx = candidateIndex + 1;
    setCandidateIndex(nextIdx);
    if (nextIdx >= candidates.length) {
      onAvatarExpired?.(sourceId);
    }
  };

  const mediaElement = activeSrc ? (
    isVideoAvatarUrl(activeSrc) ? (
      <video
        key={activeSrc}
        src={`${activeSrc}#t=0.5`}
        muted
        playsInline
        preload="metadata"
        onError={handleError}
        className="h-11 w-11 shrink-0 rounded-full border border-hairline bg-raised object-cover"
      />
    ) : (
      <img
        key={activeSrc}
        src={activeSrc}
        alt={label}
        decoding="async"
        referrerPolicy="no-referrer"
        onError={handleError}
        className="h-11 w-11 shrink-0 rounded-full border border-hairline bg-raised object-cover"
      />
    )
  ) : (
    <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-accent/30 bg-accent/10 font-mono text-xs font-bold text-accent">
      {initials}
    </div>
  );

  if (!canPreview) {
    return mediaElement;
  }

  return (
    <button
      type="button"
      onClick={onPreview}
      className="group relative h-11 w-11 shrink-0 rounded-full focus:outline-none focus:ring-2 focus:ring-accent/50"
      title={`Preview avatar for ${label}`}
    >
      {mediaElement}
      <span className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-full bg-black/45 text-white opacity-0 transition-opacity group-hover:opacity-100">
        <ZoomIn className="h-4 w-4" />
      </span>
    </button>
  );
};

export const SavedSourcesView: React.FC<SavedSourcesViewProps> = ({
  mode = "saved",
  onScanUrl,
  onAutoRescanFavorites,
  onBatchDownload,
  onNavigateToDownloads,
}) => {
  const isFavoritesMode = mode === "favorites";
  const [sources, setSources] = useState<SavedSourceRecord[]>([]);
  const [collections, setCollections] = useState<SourceCollectionRecord[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [selectedPlatform, setSelectedPlatform] = useState<PlatformCategory>("all");
  const [selectedTag, setSelectedTag] = useState<string>("all");
  const [selectedCollectionId, setSelectedCollectionId] = useState<string>("all");
  const [expandedCollectionIds, setExpandedCollectionIds] = useState<Set<string>>(new Set());
  const [confirmDeleteCollectionId, setConfirmDeleteCollectionId] = useState<string | null>(null);
  const [selectedSourceIds, setSelectedSourceIds] = useState<Set<string>>(new Set());
  const [togglingFavoriteId, setTogglingFavoriteId] = useState<string | null>(null);
  const [previewAvatar, setPreviewAvatar] = useState<SavedSourceRecord | null>(null);
  const refreshedAvatarIdsRef = React.useRef<Set<string>>(new Set());

  // Collection Create / Wrap / Rename Modal State
  const [collectionModalMode, setCollectionModalMode] = useState<"create" | "edit" | null>(null);
  const [editingCollection, setEditingCollection] = useState<SourceCollectionRecord | null>(null);
  const [collectionTargetId, setCollectionTargetId] = useState<string>("__new__");
  const [collectionNameInput, setCollectionNameInput] = useState<string>("");
  const [collectionColorInput, setCollectionColorInput] = useState<string>("amber");
  const [collectionParentInput, setCollectionParentInput] = useState<string>("");
  const [collectionChildIdsInput, setCollectionChildIdsInput] = useState<Set<string>>(new Set());
  const [collectionSubfolderSearch, setCollectionSubfolderSearch] = useState<string>("");
  const [collectionSaving, setCollectionSaving] = useState<boolean>(false);

  const handleAvatarExpired = async (sourceId: string) => {
    if (!window.api?.refreshSourceAvatar) return;
    if (refreshedAvatarIdsRef.current.has(sourceId)) return;
    refreshedAvatarIdsRef.current.add(sourceId);
    try {
      const res = await window.api.refreshSourceAvatar(sourceId);
      const updated = res?.source;
      if (updated) {
        setSources((prev) => prev.map((s) => (s.id === sourceId ? updated : s)));
      }
    } catch {
      // Non-fatal: initials fallback remains cleanly visible.
    }
  };
  const [activeRescanId, setActiveRescanId] = useState<string | null>(null);
  const [isRescanningAll, setIsRescanningAll] = useState<boolean>(false);
  const [rescanResult, setRescanResult] = useState<IncrementalScanResult | null>(null);
  const [rescanSummary, setRescanSummary] = useState<RescanAllSummary | null>(null);
  const [rescanModalOpen, setRescanModalOpen] = useState<boolean>(false);
  const [rescanItemTab, setRescanItemTab] = useState<"new" | "all">("new");

  // Add Source Modal State
  const [addModalOpen, setAddModalOpen] = useState<boolean>(false);
  const [addUrl, setAddUrl] = useState<string>("");
  const [addTitle, setAddTitle] = useState<string>("");
  const [addTags, setAddTags] = useState<string>("");
  const [addSaving, setAddSaving] = useState<boolean>(false);

  // Feedback toast
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string } | null>(null);

  const showFeedback = (message: string, type: "success" | "error" = "success") => {
    setFeedback({ type, message });
    setTimeout(() => {
      setFeedback(null);
    }, 3500);
  };

  const loadSources = async (silent = false) => {
    if (!window.api?.getSavedSources) {
      setLoading(false);
      return;
    }
    try {
      if (silent) setRefreshing(true);
      else setLoading(true);
      const [sourcesRes, collectionsRes] = await Promise.all([
        window.api.getSavedSources(),
        window.api.listSourceCollections
          ? window.api.listSourceCollections()
          : Promise.resolve({ collections: [], count: 0 }),
      ]);
      setSources(sourcesRes.sources || []);
      setCollections(collectionsRes.collections || []);
    } catch (err) {
      console.error("Failed to load saved sources:", err);
      showFeedback("Failed to load saved sources from database", "error");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    loadSources();
  }, []);

  useEffect(() => {
    const upsertSource = (incoming?: SavedSourceRecord | null) => {
      if (!incoming || !incoming.id) return;
      refreshedAvatarIdsRef.current.delete(incoming.id);
      setSources((prev) => {
        const idx = prev.findIndex(
          (item) => item.id === incoming.id || item.url === incoming.url
        );
        if (idx === -1) {
          return [incoming, ...prev];
        }
        const next = prev.slice();
        next[idx] = incoming;
        return next;
      });
      setPreviewAvatar((prev) =>
        prev && (prev.id === incoming.id || prev.url === incoming.url) ? incoming : prev
      );
    };

    const unsubIpc = window.api?.onSourceUpdated?.((payload) => {
      upsertSource(payload?.source);
    });
    const handleWindowEvent = (event: Event) => {
      const custom = event as CustomEvent<SavedSourceRecord | undefined>;
      upsertSource(custom.detail);
    };
    window.addEventListener("xakumedia:source-updated", handleWindowEvent);
    return () => {
      unsubIpc?.();
      window.removeEventListener("xakumedia:source-updated", handleWindowEvent);
    };
  }, []);

  useEffect(() => {
    if (!previewAvatar) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPreviewAvatar(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [previewAvatar]);

  const baseSources = useMemo(
    () => (isFavoritesMode ? sources.filter((s) => Boolean(s.is_favorite)) : sources),
    [isFavoritesMode, sources]
  );

  // Prune stale selection IDs if sources change or unfavorite occurs.
  useEffect(() => {
    const validIds = new Set(baseSources.map((s) => s.id));
    setSelectedSourceIds((prev) => {
      if (prev.size === 0) return prev;
      let changed = false;
      const next = new Set<string>();
      for (const id of prev) {
        if (validIds.has(id)) next.add(id);
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [baseSources]);

  // Compute unique tags from current view sources
  const allTags = Array.from(
    new Set(baseSources.flatMap((s) => s.tags || []).filter(Boolean))
  ).sort();

  const platformCounts: Record<PlatformCategory, number> = {
    all: baseSources.length,
    facebook: 0,
    instagram: 0,
    tiktok: 0,
    x: 0,
    youtube: 0,
    others: 0,
  };
  for (const s of baseSources) {
    platformCounts[classifySourcePlatform(s)] += 1;
  }

  // Map collection ID -> collection record for fast card badge lookup
  const collectionById = useMemo(() => {
    const map = new Map<string, SourceCollectionRecord>();
    for (const col of collections) {
      map.set(col.id, col);
    }
    return map;
  }, [collections]);

  // Filter sources based on platform category, collection filter, query, and selected tag
  const filteredSources = baseSources.filter((s) => {
    const matchesPlatform =
      selectedPlatform === "all" || classifySourcePlatform(s) === selectedPlatform;

    const matchesCollection =
      selectedCollectionId === "all" ||
      (s.collection_ids && s.collection_ids.includes(selectedCollectionId)) ||
      (collectionById.get(selectedCollectionId)?.source_ids?.includes(s.id) ?? false);

    const matchesQuery =
      searchQuery.trim() === "" ||
      s.title.toLowerCase().includes(searchQuery.toLowerCase()) ||
      s.url.toLowerCase().includes(searchQuery.toLowerCase()) ||
      (s.author && s.author.toLowerCase().includes(searchQuery.toLowerCase()));

    const matchesTag =
      selectedTag === "all" ||
      (s.tags && s.tags.some((t) => t.toLowerCase() === selectedTag.toLowerCase()));

    return matchesPlatform && matchesCollection && matchesQuery && matchesTag;
  });

  const collectionTree = useMemo(
    () =>
      buildCollectionTree(collections, baseSources, {
        favoritesOnly: isFavoritesMode,
        searchQuery,
        platformFilter: selectedPlatform,
        tagFilter: selectedTag,
      }),
    [collections, baseSources, isFavoritesMode, searchQuery, selectedPlatform, selectedTag]
  );

  const displayedCollectionNodes = useMemo(() => {
    if (selectedCollectionId !== "all") {
      const focused = collectionTree.nodeById.get(selectedCollectionId);
      return focused ? [focused] : [];
    }
    return collectionTree.roots;
  }, [collectionTree, selectedCollectionId]);

  const rootFilterNodes = useMemo(
    () => collectionTree.roots,
    [collectionTree]
  );

  const selectedBreadcrumb = useMemo(() => {
    if (selectedCollectionId === "all") return [];
    return getCollectionBreadcrumb(selectedCollectionId, collectionById);
  }, [selectedCollectionId, collectionById]);

  const eligibleSubfolderOptions = useMemo(() => {
    const base = getEligibleSubfolderOptions(collections, {
      editingId: collectionModalMode === "edit" ? editingCollection?.id ?? null : null,
      parentId: collectionParentInput || null,
    });
    const q = collectionSubfolderSearch.trim().toLowerCase();
    if (!q) return base;
    return base.filter((opt) => opt.collection.name.toLowerCase().includes(q));
  }, [
    collections,
    collectionModalMode,
    editingCollection,
    collectionParentInput,
    collectionSubfolderSearch,
  ]);

  const groupedSources = useMemo(
    () => groupSourcesByPlatform(filteredSources),
    [filteredSources]
  );

  const selectedVisibleSources = useMemo(
    () => baseSources.filter((s) => selectedSourceIds.has(s.id)),
    [baseSources, selectedSourceIds]
  );

  const toggleCollectionExpanded = (collectionId: string) => {
    setExpandedCollectionIds((prev) => {
      const next = new Set(prev);
      if (next.has(collectionId)) next.delete(collectionId);
      else next.add(collectionId);
      return next;
    });
  };

  const focusCollectionFolder = (collectionId: string) => {
    setSelectedCollectionId(collectionId);
    const trail = getCollectionBreadcrumb(collectionId, collectionById);
    setExpandedCollectionIds((prev) => {
      const next = new Set(prev);
      for (const crumb of trail) next.add(crumb.id);
      return next;
    });
  };

  const openCreateCollectionModal = (defaultParentId = "") => {
    setCollectionModalMode("create");
    setEditingCollection(null);
    setCollectionTargetId("__new__");
    setCollectionNameInput("");
    setCollectionColorInput("amber");
    setCollectionParentInput(defaultParentId);
    setCollectionChildIdsInput(new Set());
    setCollectionSubfolderSearch("");
  };

  const openEditCollectionModal = (col: SourceCollectionRecord) => {
    setCollectionModalMode("edit");
    setEditingCollection(col);
    setCollectionTargetId(col.id);
    setCollectionNameInput(col.name);
    setCollectionColorInput(col.color || "amber");
    setCollectionParentInput(col.parent_id || "");
    const directChildren = collections
      .filter((c) => c.parent_id === col.id)
      .map((c) => c.id);
    setCollectionChildIdsInput(new Set(directChildren));
    setCollectionSubfolderSearch("");
  };

  const closeCollectionModal = () => {
    setCollectionModalMode(null);
    setEditingCollection(null);
    setCollectionNameInput("");
    setCollectionParentInput("");
    setCollectionChildIdsInput(new Set());
    setCollectionSubfolderSearch("");
  };

  const toggleSubfolderSelection = (folderId: string) => {
    setCollectionChildIdsInput((prev) => {
      const next = new Set(prev);
      if (next.has(folderId)) next.delete(folderId);
      else next.add(folderId);
      return next;
    });
  };

  const handleSubmitCollectionModal = async () => {
    setCollectionSaving(true);
    try {
      const selectedChildIds = Array.from(collectionChildIdsInput);
      if (collectionModalMode === "edit" && editingCollection) {
        if (!window.api?.updateSourceCollection) return;
        const trimmed = collectionNameInput.trim();
        if (!trimmed) {
          showFeedback("Collection name cannot be empty", "error");
          return;
        }
        const res = await window.api.updateSourceCollection({
          collection_id: editingCollection.id,
          name: trimmed,
          color: collectionColorInput,
          parent_id: collectionParentInput || null,
          child_ids: selectedChildIds,
        });
        if (res?.collection) {
          showFeedback(
            selectedChildIds.length > 0
              ? `Updated '${res.collection.name}' with ${selectedChildIds.length} subfolder(s)`
              : `Updated collection '${res.collection.name}'`
          );
          if (selectedChildIds.length > 0) {
            setExpandedCollectionIds((prev) => new Set(prev).add(res.collection!.id));
          }
        }
      } else if (collectionTargetId !== "__new__") {
        if (!window.api?.addSourcesToCollection) return;
        const ids = Array.from(selectedSourceIds);
        if (ids.length === 0) {
          showFeedback("Select at least one creator first", "error");
          return;
        }
        const res = await window.api.addSourcesToCollection(collectionTargetId, ids);
        if (res?.collection) {
          showFeedback(`Wrapped ${ids.length} creator(s) into '${res.collection.name}'`);
          focusCollectionFolder(res.collection.id);
          setSelectedSourceIds(new Set());
        }
      } else {
        if (!window.api?.createSourceCollection) return;
        const trimmed = collectionNameInput.trim();
        if (!trimmed) {
          showFeedback("Enter a name for the collection folder", "error");
          return;
        }
        const ids = Array.from(selectedSourceIds);
        const res = await window.api.createSourceCollection({
          name: trimmed,
          source_ids: ids,
          color: collectionColorInput,
          parent_id: collectionParentInput || null,
          child_ids: selectedChildIds,
          merge_if_exists: true,
        });
        if (res?.collection) {
          const parts: string[] = [];
          if (selectedChildIds.length > 0) {
            parts.push(`${selectedChildIds.length} subfolder(s)`);
          }
          if (ids.length > 0) {
            parts.push(`${ids.length} creator(s)`);
          }
          showFeedback(
            parts.length > 0
              ? `Created '${res.collection.name}' wrapping ${parts.join(" & ")}`
              : `Created collection '${res.collection.name}'`
          );
          setExpandedCollectionIds((prev) => {
            const next = new Set(prev);
            if (res.collection.parent_id) next.add(res.collection.parent_id);
            next.add(res.collection.id);
            return next;
          });
          setSelectedSourceIds(new Set());
        }
      }
      closeCollectionModal();
      await loadSources(true);
    } catch (err: any) {
      showFeedback(err?.message || "Failed to save collection", "error");
    } finally {
      setCollectionSaving(false);
    }
  };

  const handleAddSelectedToCollection = async (col: SourceCollectionRecord) => {
    if (!window.api?.addSourcesToCollection) return;
    const ids = Array.from(selectedSourceIds);
    if (ids.length === 0) return;
    try {
      const res = await window.api.addSourcesToCollection(col.id, ids);
      if (res?.collection) {
        showFeedback(`Added ${ids.length} creator(s) to '${res.collection.name}'`);
        setExpandedCollectionIds((prev) => new Set(prev).add(col.id));
        setSelectedSourceIds(new Set());
        await loadSources(true);
      }
    } catch (err: any) {
      showFeedback(err?.message || "Failed to add creators to collection", "error");
    }
  };

  const handleRemoveFromCollection = async (
    collectionId: string,
    collectionName: string,
    source: SavedSourceRecord
  ) => {
    if (!window.api?.removeSourcesFromCollection) return;
    try {
      await window.api.removeSourcesFromCollection(collectionId, [source.id]);
      showFeedback(`Removed '${source.title}' from '${collectionName}'`);
      await loadSources(true);
    } catch (err: any) {
      showFeedback(err?.message || "Failed to remove creator from collection", "error");
    }
  };

  const handleDeleteCollection = async (col: SourceCollectionRecord) => {
    if (!window.api?.deleteSourceCollection) return;
    try {
      await window.api.deleteSourceCollection(col.id);
      setConfirmDeleteCollectionId(null);
      if (selectedCollectionId === col.id) {
        setSelectedCollectionId("all");
      }
      showFeedback(`Removed folder '${col.name}' (creators inside were kept)`);
      await loadSources(true);
    } catch (err: any) {
      showFeedback(err?.message || "Failed to delete collection folder", "error");
    }
  };

  const toggleSelectSource = (sourceId: string) => {
    setSelectedSourceIds((prev) => {
      const next = new Set(prev);
      if (next.has(sourceId)) next.delete(sourceId);
      else next.add(sourceId);
      return next;
    });
  };

  const toggleSelectGroup = (groupSources: SavedSourceRecord[]) => {
    const groupIds = groupSources.map((s) => s.id);
    const allSelected = groupIds.length > 0 && groupIds.every((id) => selectedSourceIds.has(id));
    setSelectedSourceIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        for (const id of groupIds) next.delete(id);
      } else {
        for (const id of groupIds) next.add(id);
      }
      return next;
    });
  };

  const handleToggleFavorite = async (source: SavedSourceRecord) => {
    const nextFavorite = !source.is_favorite;
    if (!window.api?.setSourceFavorite) {
      if (!window.api?.saveSource) return;
    }
    setTogglingFavoriteId(source.id);
    // Optimistic update for snappy feedback across Saved Sources & Favorites
    setSources((prev) =>
      prev.map((s) => (s.id === source.id ? { ...s, is_favorite: nextFavorite } : s))
    );
    try {
      const res = window.api?.setSourceFavorite
        ? await window.api.setSourceFavorite(source.id, nextFavorite)
        : await window.api?.saveSource?.({
            id: source.id,
            url: source.url,
            title: source.title,
            is_favorite: nextFavorite,
          });
      if (res?.source) {
        setSources((prev) => prev.map((s) => (s.id === source.id ? res.source! : s)));
      }
      showFeedback(
        nextFavorite
          ? `Added '${source.title}' to Favorites`
          : `Removed '${source.title}' from Favorites`
      );
    } catch (err: any) {
      setSources((prev) =>
        prev.map((s) => (s.id === source.id ? { ...s, is_favorite: source.is_favorite } : s))
      );
      showFeedback(err?.message || "Failed to update favorite status", "error");
    } finally {
      setTogglingFavoriteId(null);
    }
  };

  const handleAddSource = async () => {
    if (!addUrl.trim()) {
      showFeedback("Source URL is required", "error");
      return;
    }
    if (!window.api?.saveSource) return;

    setAddSaving(true);
    try {
      const parsedTags = addTags
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);

      const title = addTitle.trim() || addUrl.trim();
      const res = await window.api.saveSource({
        url: addUrl.trim(),
        title,
        tags: parsedTags,
        is_favorite: isFavoritesMode,
      });

      showFeedback(`Source '${res.source.title}' bookmarked successfully!`);
      setAddModalOpen(false);
      setAddUrl("");
      setAddTitle("");
      setAddTags("");
      await loadSources();
    } catch (err: any) {
      showFeedback(err?.message || "Failed to save source", "error");
    } finally {
      setAddSaving(false);
    }
  };

  const handleDeleteSource = async (sourceId: string, title: string) => {
    if (!window.api?.deleteSavedSource) return;
    try {
      await window.api.deleteSavedSource(sourceId);
      showFeedback(`Deleted source '${title}'`);
      await loadSources();
    } catch (err: any) {
      showFeedback(err?.message || "Failed to delete source", "error");
    }
  };

  const handleRescanSingle = async (sourceId: string) => {
    if (!window.api?.rescanSource) return;
    setActiveRescanId(sourceId);
    try {
      const res = await window.api.rescanSource(sourceId);
      setRescanResult(res.result);
      setRescanItemTab(res.result.new_item_count > 0 ? "new" : "all");
      setRescanModalOpen(true);
      await loadSources();
    } catch (err: any) {
      showFeedback(err?.message || "Incremental rescan failed", "error");
    } finally {
      setActiveRescanId(null);
    }
  };

  const handleRescanAll = async () => {
    if (!window.api?.rescanAllSources) return;
    setIsRescanningAll(true);
    try {
      const res = await window.api.rescanAllSources(selectedTag !== "all" ? selectedTag : undefined);
      setRescanSummary(res.summary);
      showFeedback(
        `Rescanned ${res.summary.sources_checked} sources: ${res.summary.total_new_items} NEW items found!`
      );
      await loadSources();
    } catch (err: any) {
      showFeedback(err?.message || "Rescan all failed", "error");
    } finally {
      setIsRescanningAll(false);
    }
  };

  const handleDownloadAllNew = (items: DiscoveredMediaItem[]) => {
    if (onBatchDownload) {
      onBatchDownload(items);
      setRescanModalOpen(false);
      if (onNavigateToDownloads) {
        onNavigateToDownloads();
      }
    }
  };

  const handleClearFavoriteCache = async (source: SavedSourceRecord) => {
    if (!window.api?.clearFavoriteCache) return;
    try {
      await window.api.clearFavoriteCache(source.url);
      setSources((prev) =>
        prev.map((item) =>
          item.id === source.id
            ? { ...item, favorite_cache_count: 0, last_favorite_scan_at: null }
            : item
        )
      );
      showFeedback(
        `Cleared Favorites cache for '${source.title}'. Next Auto Rescan will run a full baseline scan.`
      );
    } catch (err: any) {
      showFeedback(err?.message || "Failed to clear Favorites cache", "error");
    }
  };

  const formatDate = (isoStr?: string | null): string => {
    if (!isoStr) return "Never scanned";
    try {
      const d = new Date(isoStr);
      return d.toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return isoStr;
    }
  };

  const renderSourceCard = (
    source: SavedSourceRecord,
    options?: { collectionContext?: { id: string; name: string } }
  ) => {
    const isRescanning = activeRescanId === source.id;
    const isSelected = selectedSourceIds.has(source.id);
    const isFav = Boolean(source.is_favorite);
    const authorHandle = formatSourceAuthorHandle(source.author);
    const memberCollections = (source.collection_ids || [])
      .map((cid) => collectionById.get(cid))
      .filter((c): c is SourceCollectionRecord => Boolean(c));

    return (
      <div
        key={options?.collectionContext ? `${options.collectionContext.id}-${source.id}` : source.id}
        className={`bg-surface hover:bg-surface border rounded-2xl p-5 space-y-4 shadow-card transition-all flex flex-col justify-between ${
          isSelected ? "border-accent ring-1 ring-accent/30" : "border-hairline"
        }`}
      >
        <div className="space-y-3">
          {/* Top Bar: Select + Platform + Category + Heart */}
          <div className="flex items-center justify-between gap-2 text-[11px] font-mono">
            <div className="flex items-center gap-2 min-w-0">
              <button
                type="button"
                onClick={() => toggleSelectSource(source.id)}
                aria-label={isSelected ? `Deselect ${source.title}` : `Select ${source.title}`}
                className="shrink-0 text-muted hover:text-accent transition-colors"
                title={
                  isSelected
                    ? "Deselect user"
                    : isFavoritesMode
                      ? "Select user to wrap in collection or Auto Rescan"
                      : "Select user to wrap into a collection folder"
                }
              >
                {isSelected ? (
                  <CheckSquare className="h-4 w-4 text-accent" />
                ) : (
                  <Square className="h-4 w-4" />
                )}
              </button>
              <span className="px-2 py-0.5 rounded bg-page border border-hairline text-amber-700 dark:text-amber-300 font-bold capitalize truncate">
                {source.platform || "Custom Source"}
              </span>
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              <span className="text-faint capitalize">{source.category || "Collection"}</span>
              <button
                type="button"
                onClick={() => void handleToggleFavorite(source)}
                disabled={togglingFavoriteId === source.id}
                aria-label={
                  isFav
                    ? `Remove ${source.title} from Favorites`
                    : `Add ${source.title} to Favorites`
                }
                title={isFav ? "Remove from Favorites" : "Add to Favorites"}
                className={`p-1 rounded-lg border transition-colors ${
                  isFav
                    ? "border-rose-500/40 bg-rose-500/10 text-rose-500 hover:bg-rose-500/20"
                    : "border-hairline bg-page text-faint hover:border-rose-500/30 hover:text-rose-500"
                }`}
              >
                <Heart className={`h-3.5 w-3.5 ${isFav ? "fill-current" : ""}`} />
              </button>
            </div>
          </div>

          {/* PFP, Title & Author */}
          <div className="flex items-center gap-3">
            <SourceAvatar
              sourceId={source.id}
              thumbnailUrl={source.thumbnail_url}
              cachedAvatarPath={source.cached_avatar_path}
              avatarVersion={source.updated_at}
              author={source.author}
              title={source.title}
              onPreview={() => setPreviewAvatar(source)}
              onAvatarExpired={(sid) => void handleAvatarExpired(sid)}
            />
            <div className="min-w-0 flex-1">
              <h3
                className="text-sm font-bold text-ink line-clamp-1"
                title={decodePercentText(source.title)}
              >
                {decodePercentText(source.title)}
              </h3>
              {authorHandle && (
                <span className="block truncate text-xs text-muted font-mono">
                  {authorHandle}
                </span>
              )}
            </div>
          </div>

          {/* Target URL */}
          <div className="bg-raised border border-hairline rounded-xl p-2.5 text-[11px] font-mono text-muted truncate flex items-center justify-between">
            <span className="truncate pr-2" title={decodeNonAsciiUri(source.url)}>
              {decodeNonAsciiUri(source.url)}
            </span>
            <button
              type="button"
              onClick={() => onScanUrl(source.url)}
              className="text-cyan-600 dark:text-cyan-400 hover:text-cyan-600 dark:hover:text-cyan-300 p-1 hover:bg-cyan-500/10 rounded transition-colors shrink-0"
              title="Load in Scan Media view"
            >
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>

          {/* Collection Badges & Tags */}
          {(memberCollections.length > 0 || (source.tags && source.tags.length > 0)) && (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {memberCollections.map((col) => {
                const preset = getCollectionColorPreset(col.color);
                return (
                  <button
                    key={col.id}
                    type="button"
                    onClick={() => focusCollectionFolder(col.id)}
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-mono border transition-opacity hover:opacity-85 ${preset.badgeClass}`}
                    title={`Filter by collection '${col.name}'`}
                  >
                    <Folder className="h-3 w-3 shrink-0" />
                    <span>{col.name}</span>
                  </button>
                );
              })}
              {source.tags &&
                source.tags.map((t) => (
                  <span
                    key={t}
                    className="px-2 py-0.5 rounded text-[11px] font-mono bg-amber-500/10 border border-amber-500/30 text-amber-700 dark:text-amber-300"
                  >
                    #{t}
                  </span>
                ))}
            </div>
          )}
        </div>

        {/* Bottom Metadata & Actions */}
        <div className="space-y-3 pt-3 border-t border-hairline">
          <div className="flex items-center justify-between text-[11px] font-mono text-muted">
            <div className="flex items-center space-x-1.5">
              <Clock className="h-3 w-3 text-faint" />
              <span>{formatDate(source.last_scanned_at)}</span>
            </div>
            {isFavoritesMode ? (
              <span
                className={`font-bold ${
                  source.last_favorite_scan_at || (source.favorite_cache_count ?? 0) > 0
                    ? "text-emerald-600 dark:text-emerald-400"
                    : "text-amber-600 dark:text-amber-400"
                }`}
                title={
                  source.last_favorite_scan_at
                    ? `Last Favorites cache check: ${formatDate(source.last_favorite_scan_at)}`
                    : "First Auto Rescan will run a full baseline scan and cache downloaded/skipped items in SQLite."
                }
              >
                {source.last_favorite_scan_at || (source.favorite_cache_count ?? 0) > 0
                  ? `Cached (${source.favorite_cache_count ?? 0})`
                  : "Uncached · Full 1st scan"}
              </span>
            ) : (
              <span className="text-cyan-700 dark:text-cyan-300 font-bold">
                {source.last_item_count} {source.last_item_count === 1 ? "item" : "items"}
              </span>
            )}
          </div>

          <div className="flex items-center space-x-2 pt-1">
            <button
              type="button"
              onClick={() => handleRescanSingle(source.id)}
              disabled={isRescanning}
              className="flex-1 py-1.5 bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/30 text-cyan-700 dark:text-cyan-300 rounded-xl text-xs font-mono transition-colors flex items-center justify-center space-x-1.5 shadow-sm"
            >
              <RefreshCw className={`h-3 w-3 ${isRescanning ? "animate-spin" : ""}`} />
              <span>{isRescanning ? "Rescanning..." : "Rescan Now"}</span>
            </button>
            {options?.collectionContext && (
              <button
                type="button"
                onClick={() =>
                  void handleRemoveFromCollection(
                    options.collectionContext!.id,
                    options.collectionContext!.name,
                    source
                  )
                }
                className="p-1.5 bg-page hover:bg-amber-500/10 border border-hairline hover:border-amber-500/30 text-muted hover:text-amber-600 dark:hover:text-amber-300 rounded-xl transition-colors"
                title={`Remove from folder '${options.collectionContext.name}'`}
                aria-label={`Remove ${source.title} from ${options.collectionContext.name}`}
              >
                <FolderMinus className="h-3.5 w-3.5" />
              </button>
            )}
            {isFavoritesMode &&
              (source.last_favorite_scan_at || (source.favorite_cache_count ?? 0) > 0) && (
                <button
                  type="button"
                  onClick={() => void handleClearFavoriteCache(source)}
                  className="p-1.5 bg-page hover:bg-amber-500/10 border border-hairline hover:border-amber-500/30 text-muted hover:text-amber-600 dark:hover:text-amber-300 rounded-xl transition-colors"
                  title="Clear Favorites SQLite cache (next Auto Rescan will do a full scan)"
                  aria-label={`Reset cache for ${source.title}`}
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
              )}
            <button
              type="button"
              onClick={() => handleDeleteSource(source.id, source.title)}
              className="p-1.5 bg-page hover:bg-red-500/10 border border-hairline hover:border-red-500/30 text-muted hover:text-red-600 dark:hover:text-red-300 rounded-xl transition-colors"
              title="Delete saved source"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="mx-auto w-full max-w-4xl space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-hairline pb-5">
        <div className="flex items-center space-x-3">
          <div className="h-10 w-10 rounded-xl bg-accent/10 border border-accent/25 flex items-center justify-center text-accent shadow-card">
            {isFavoritesMode ? (
              <Heart className="h-5 w-5 fill-current" />
            ) : (
              <Bookmark className="h-5 w-5" />
            )}
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-ink flex items-center space-x-2.5">
              <span>{isFavoritesMode ? "Favorites" : "Saved Sources"}</span>
              <span className="px-2.5 py-0.5 rounded-full text-xs font-mono bg-raised border border-hairline text-accent">
                {baseSources.length} {baseSources.length === 1 ? "Source" : "Sources"}
              </span>
            </h1>
            <p className="text-sm text-muted mt-1">
              {isFavoritesMode
                ? "Group favorite creators into folders across platforms and run Auto Rescan on any collection or selection in Scan Media."
                : "Bookmark channels and profiles, or select creators to wrap them into named collection folders across platforms."}
            </p>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-2.5">
          <button
            type="button"
            onClick={() => void loadSources(true)}
            disabled={refreshing}
            className="whitespace-nowrap px-3.5 py-2 bg-surface hover:bg-raised border border-hairline text-ink/80 rounded-xl text-xs font-mono transition-colors flex items-center space-x-2 disabled:opacity-50"
            title="Refresh saved sources list and profile pictures"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>

          {!isFavoritesMode && (
            <button
              type="button"
              onClick={handleRescanAll}
              disabled={isRescanningAll || baseSources.length === 0}
              className="whitespace-nowrap px-3.5 py-2 bg-surface hover:bg-raised border border-hairline text-ink/80 rounded-xl text-xs font-mono transition-colors flex items-center space-x-2 disabled:opacity-50"
              title="Rescan all saved sources to discover new uploads"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isRescanningAll ? "animate-spin" : ""}`} />
              <span>{isRescanningAll ? "Rescanning All..." : "Rescan All"}</span>
            </button>
          )}

          <button
            type="button"
            onClick={() => openCreateCollectionModal("")}
            className="whitespace-nowrap px-3.5 py-2 bg-surface hover:bg-raised border border-hairline text-ink/80 rounded-xl text-xs font-mono transition-colors flex items-center space-x-1.5"
            title="Create a collection folder to wrap creators together"
          >
            <FolderPlus className="h-3.5 w-3.5 text-accent" />
            <span>New Collection</span>
          </button>

          <button
            type="button"
            onClick={() => setAddModalOpen(true)}
            className="whitespace-nowrap px-4 py-2 bg-accent hover:bg-accent-vivid text-on-accent font-semibold rounded-xl text-xs transition-colors flex items-center space-x-1.5 shadow-sm shadow-accent/25"
          >
            <Plus className="h-4 w-4" />
            <span>{isFavoritesMode ? "Add Favorite" : "Add Source"}</span>
          </button>
        </div>
      </div>

      {/* Feedback Toast */}
      {feedback && (
        <div
          className={`p-3 rounded-xl border text-xs font-mono flex items-center justify-between animate-in fade-in duration-150 ${
            feedback.type === "success"
              ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-700 dark:text-emerald-300"
              : "bg-red-500/10 border-red-500/30 text-red-700 dark:text-red-300"
          }`}
        >
          <div className="flex items-center space-x-2">
            {feedback.type === "success" ? (
              <CheckCircle2 className="h-4 w-4 shrink-0" />
            ) : (
              <AlertCircle className="h-4 w-4 shrink-0" />
            )}
            <span>{feedback.message}</span>
          </div>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            className="text-muted hover:text-ink ml-2 text-xs"
          >
            ✕
          </button>
        </div>
      )}

      {/* Rescan All Summary Banner */}
      {rescanSummary && (
        <div className="p-3.5 rounded-xl border border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs font-mono flex items-center justify-between shadow-lg">
          <div className="flex items-center space-x-3">
            <Sparkles className="h-4 w-4 text-amber-600 dark:text-amber-400 shrink-0" />
            <div>
              <span className="font-bold text-amber-700 dark:text-amber-300">Rescan All Completed:</span>{" "}
              Checked {rescanSummary.sources_checked} sources ·{" "}
              <span className="text-emerald-600 dark:text-emerald-400 font-bold">{rescanSummary.total_new_items} new items discovered</span> ·{" "}
              {rescanSummary.total_items_found} total items · {Object.keys(rescanSummary.errors).length} errors
            </div>
          </div>
          <button
            type="button"
            onClick={() => setRescanSummary(null)}
            className="text-amber-600 dark:text-amber-400 hover:text-ink p-1"
            title="Dismiss summary"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Platform Category Tabs + Filter and Search Bar */}
      <div className="space-y-3 bg-surface border border-hairline rounded-2xl p-4 shadow-card">
        <div className="flex flex-wrap items-center gap-1.5 pb-2 border-b border-hairline text-xs font-mono">
          {PLATFORM_CATEGORY_TABS.map((tab) => {
            const active = selectedPlatform === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setSelectedPlatform(tab.id)}
                className={`px-3 py-1.5 rounded-xl transition-colors flex items-center space-x-1.5 ${
                  active
                    ? "bg-accent text-on-accent font-bold shadow-sm shadow-accent/20"
                    : "bg-page border border-hairline text-muted hover:text-ink hover:bg-raised"
                }`}
              >
                <span>{tab.label}</span>
                <span
                  className={`px-1.5 py-0.2 rounded-full text-[10px] ${
                    active ? "bg-black/15 text-on-accent" : "bg-raised text-muted"
                  }`}
                >
                  {platformCounts[tab.id]}
                </span>
              </button>
            );
          })}
        </div>

        <div className="flex flex-col md:flex-row items-stretch md:items-center justify-between gap-3">
          <div className="flex-1 relative">
            <Search className="absolute left-3.5 top-1/2 -translate-y-1/2 h-4 w-4 text-muted" />
            <input
              type="text"
              placeholder="Search by title, author, or URL..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-full bg-page border border-hairline rounded-xl pl-9 pr-3.5 py-2 text-xs text-ink/90 placeholder-faint font-mono focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20"
            />
          </div>

          {/* Tag Pills */}
          <div className="flex items-center space-x-1.5 overflow-x-auto pb-1 md:pb-0 text-xs font-mono">
            <Filter className="h-3.5 w-3.5 text-muted shrink-0 ml-1" />
            <button
              type="button"
              onClick={() => setSelectedTag("all")}
              className={`px-2.5 py-1 rounded-lg transition-colors ${
                selectedTag === "all"
                  ? "bg-accent/10 text-accent font-bold border border-accent/30"
                  : "bg-page border border-hairline text-muted hover:text-ink"
              }`}
            >
              All ({baseSources.length})
            </button>
            {allTags.map((tag) => (
              <button
                key={tag}
                type="button"
                onClick={() => setSelectedTag(tag)}
                className={`px-2.5 py-1 rounded-lg transition-colors capitalize ${
                  selectedTag === tag
                    ? "bg-accent/10 text-accent font-bold border border-accent/30"
                    : "bg-page border border-hairline text-muted hover:text-ink"
                }`}
              >
                #{tag}
              </button>
            ))}
          </div>
        </div>

        {/* Collection Filter Strip (root folders only + active subfolder breadcrumb) */}
        {collections.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 pt-2 border-t border-hairline text-xs font-mono">
            <Folder className="h-3.5 w-3.5 text-muted shrink-0 mr-0.5" />
            <span className="text-[11px] text-muted mr-1">Collections:</span>
            <button
              type="button"
              onClick={() => setSelectedCollectionId("all")}
              className={`px-2.5 py-1 rounded-lg transition-colors ${
                selectedCollectionId === "all"
                  ? "bg-accent/10 text-accent font-bold border border-accent/30"
                  : "bg-page border border-hairline text-muted hover:text-ink"
              }`}
            >
              All Folders ({rootFilterNodes.length})
            </button>
            {selectedBreadcrumb.length > 0 ? (
              <div className="flex flex-wrap items-center gap-1">
                {selectedBreadcrumb.map((crumb, idx) => {
                  const preset = getCollectionColorPreset(crumb.color);
                  const isCurrent = idx === selectedBreadcrumb.length - 1;
                  return (
                    <React.Fragment key={crumb.id}>
                      <ChevronRight className="h-3 w-3 text-faint" />
                      <button
                        type="button"
                        onClick={() => focusCollectionFolder(crumb.id)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-colors ${
                          isCurrent
                            ? preset.badgeClass + " font-bold"
                            : "bg-page border-hairline text-muted hover:text-ink"
                        }`}
                      >
                        <span className={`h-2 w-2 rounded-full ${preset.dotClass}`} />
                        <span>{crumb.name}</span>
                      </button>
                    </React.Fragment>
                  );
                })}
              </div>
            ) : (
              rootFilterNodes.map((node) => {
                const col = node.view.collection;
                const active = selectedCollectionId === col.id;
                const preset = getCollectionColorPreset(col.color);
                const count = isFavoritesMode
                  ? node.treeFavoriteMembers.length
                  : node.treeMembers.length;
                return (
                  <button
                    key={col.id}
                    type="button"
                    onClick={() => {
                      if (active) setSelectedCollectionId("all");
                      else focusCollectionFolder(col.id);
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-colors ${
                      active
                        ? preset.badgeClass + " font-bold"
                        : "bg-page border-hairline text-muted hover:text-ink"
                    }`}
                  >
                    <span className={`h-2 w-2 rounded-full ${preset.dotClass}`} />
                    <span>{col.name}</span>
                    {node.subfolderCount > 0 && (
                      <span className="text-[10px] opacity-65">+{node.subfolderCount}f</span>
                    )}
                    <span className="text-[10px] opacity-80">({count})</span>
                  </button>
                );
              })
            )}
          </div>
        )}
      </div>

      {/* Multi-select Sticky Action Bar */}
      {selectedSourceIds.size > 0 && (
        <div className="sticky top-2 z-20 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-accent/40 bg-surface/95 px-4 py-3 shadow-lg backdrop-blur-md">
          <div className="flex items-center gap-2.5 font-mono text-xs">
            <span className="px-2.5 py-1 rounded-lg bg-accent/15 text-accent font-bold">
              {selectedSourceIds.size} creator{selectedSourceIds.size === 1 ? "" : "s"} selected
            </span>
            <button
              type="button"
              onClick={() => setSelectedSourceIds(new Set())}
              className="px-2 py-1 rounded-lg border border-hairline bg-page text-[11px] text-muted hover:text-ink transition-colors"
            >
              Clear
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
            <button
              type="button"
              onClick={() =>
                openCreateCollectionModal(
                  selectedCollectionId !== "all" ? selectedCollectionId : ""
                )
              }
              className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/40 px-3 py-1.5 text-[11px] font-bold text-amber-700 dark:text-amber-300 transition-colors"
            >
              <FolderPlus className="h-3.5 w-3.5" />
              <span>Wrap in Collection</span>
            </button>

            {isFavoritesMode && onAutoRescanFavorites && (
              <button
                type="button"
                onClick={() => onAutoRescanFavorites(selectedVisibleSources)}
                disabled={selectedVisibleSources.length === 0}
                className="inline-flex items-center gap-1.5 rounded-xl bg-accent hover:bg-accent-vivid px-3.5 py-1.5 text-[11px] font-bold text-on-accent shadow-sm shadow-accent/25 transition-colors disabled:opacity-50"
              >
                <Play className="h-3 w-3 fill-current" />
                <span>Auto Rescan Selected ({selectedVisibleSources.length})</span>
              </button>
            )}
          </div>
        </div>
      )}

      {/* Sources Grid Grouped by Collections & Platform Category */}
      {loading ? (
        <div className="py-24 text-center text-xs font-mono text-muted flex flex-col items-center space-y-3">
          <RefreshCw className="h-6 w-6 animate-spin text-amber-600 dark:text-amber-400" />
          <span>{isFavoritesMode ? "Loading favorite sources..." : "Loading bookmarked sources..."}</span>
        </div>
      ) : groupedSources.length === 0 && displayedCollectionNodes.length === 0 ? (
        <div className="py-24 text-center border border-dashed border-hairline rounded-2xl bg-raised/40 p-8 space-y-3">
          {isFavoritesMode ? (
            <Heart className="h-8 w-8 text-faint mx-auto" />
          ) : (
            <Bookmark className="h-8 w-8 text-faint mx-auto" />
          )}
          <h3 className="text-sm font-bold text-ink/80">
            {isFavoritesMode ? "No Favorite Sources Yet" : "No Saved Sources Found"}
          </h3>
          <p className="text-xs text-faint font-mono max-w-md mx-auto">
            {searchQuery || selectedTag !== "all" || selectedPlatform !== "all" || selectedCollectionId !== "all"
              ? "No sources match your active filter. Try resetting your search, collection, or category."
              : isFavoritesMode
                ? "Click the heart icon on any card in Saved Sources to pin it here for batch Auto Rescan."
                : "Bookmark artist profiles, galleries, and channels to track new uploads and run differential rescans."}
          </p>
          {selectedCollectionId !== "all" ? (
            <button
              type="button"
              onClick={() => setSelectedCollectionId("all")}
              className="mt-2 px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline text-accent text-xs font-mono rounded-lg transition-colors"
            >
              Show All Collections
            </button>
          ) : selectedPlatform !== "all" ? (
            <button
              type="button"
              onClick={() => setSelectedPlatform("all")}
              className="mt-2 px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline text-accent text-xs font-mono rounded-lg transition-colors"
            >
              Show All Platforms
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setAddModalOpen(true)}
              className="mt-2 px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline text-accent text-xs font-mono rounded-lg transition-colors"
            >
              {isFavoritesMode ? "+ Add a Favorite Source" : "+ Add Your First Source"}
            </button>
          )}
        </div>
      ) : (
        <div className="space-y-6">
          {/* Collections (Hierarchical Nested User Folders) */}
          {displayedCollectionNodes.length > 0 && (() => {
            const renderCollectionNode = (node: CollectionTreeNode, depth = 0): React.ReactNode => {
              const col = node.view.collection;
              const directMembers = node.view.members;
              const treeMembers = node.treeMembers;
              const treeFavorites = node.treeFavoriteMembers;
              const preset = getCollectionColorPreset(col.color);
              const isExpanded =
                expandedCollectionIds.has(col.id) ||
                selectedCollectionId === col.id ||
                searchQuery.trim() !== "";
              const allFolderSelected =
                treeMembers.length > 0 && treeMembers.every((m) => selectedSourceIds.has(m.id));
              const previewNames = treeMembers
                .slice(0, 3)
                .map((m) => decodePercentText(m.title))
                .join(" · ");
              const extraNamesCount = Math.max(0, treeMembers.length - 3);

              return (
                <div
                  key={col.id}
                  className={`rounded-2xl border border-hairline border-l-4 ${preset.borderClass} ${
                    depth > 0 ? "bg-surface/85" : "bg-surface shadow-card"
                  } overflow-hidden`}
                >
                  {/* Folder Header */}
                  <div
                    className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 cursor-pointer hover:bg-raised/40 transition-colors"
                    onClick={() => toggleCollectionExpanded(col.id)}
                  >
                    <div className="flex items-center gap-3 min-w-0 flex-1">
                      <span className="text-muted shrink-0">
                        {isExpanded ? (
                          <ChevronDown className="h-4 w-4" />
                        ) : (
                          <ChevronRight className="h-4 w-4" />
                        )}
                      </span>
                      <div
                        className={`h-8 w-8 rounded-xl border flex items-center justify-center shrink-0 ${preset.badgeClass}`}
                      >
                        {isExpanded ? (
                          <FolderOpen className="h-4 w-4" />
                        ) : (
                          <Folder className="h-4 w-4" />
                        )}
                      </div>

                      {/* Mini Stacked Member Avatars */}
                      {treeMembers.length > 0 && (
                        <div className="hidden sm:flex -space-x-2 shrink-0">
                          {treeMembers.slice(0, 4).map((m) => {
                            const thumb =
                              (m.cached_avatar_path &&
                                window.api?.toMediaLoaderUrl?.(m.cached_avatar_path)) ||
                              m.thumbnail_url;
                            const init = (m.author || m.title || "?")
                              .replace(/^@/, "")
                              .slice(0, 2)
                              .toUpperCase();
                            return thumb && !isVideoAvatarUrl(thumb) ? (
                              <img
                                key={m.id}
                                src={appendCacheBuster(thumb, m.updated_at)}
                                alt={m.title}
                                referrerPolicy="no-referrer"
                                className="h-7 w-7 rounded-full border-2 border-surface bg-raised object-cover"
                              />
                            ) : (
                              <div
                                key={m.id}
                                className="flex h-7 w-7 items-center justify-center rounded-full border-2 border-surface bg-raised font-mono text-[9px] font-bold text-accent"
                              >
                                {init}
                              </div>
                            );
                          })}
                        </div>
                      )}

                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="text-sm font-bold text-ink truncate">{col.name}</h3>
                          {node.children.length > 0 && (
                            <span className="rounded-full border border-hairline bg-raised px-2 py-0.5 font-mono text-[11px] text-ink/80">
                              {node.children.length}{" "}
                              {node.children.length === 1 ? "subfolder" : "subfolders"}
                            </span>
                          )}
                          <span className="rounded-full border border-hairline bg-page px-2 py-0.5 font-mono text-[11px] text-muted">
                            {treeMembers.length} {treeMembers.length === 1 ? "creator" : "creators"}
                          </span>
                          {node.platforms.map((plat) => (
                            <span
                              key={plat}
                              className="rounded px-1.5 py-0.2 border border-hairline bg-page font-mono text-[10px] text-muted"
                            >
                              {PLATFORM_CATEGORY_LABELS[plat]}
                            </span>
                          ))}
                        </div>
                        <p className="text-[11px] font-mono text-muted truncate mt-0.5">
                          {treeMembers.length === 0 && node.children.length === 0
                            ? "Empty folder — add subfolders or check creators and click '+ Add Selected'."
                            : treeMembers.length === 0
                              ? `${node.children.map((c) => c.view.collection.name).join(" · ")}`
                              : `${previewNames}${extraNamesCount > 0 ? ` · +${extraNamesCount} more` : ""}`}
                        </p>
                      </div>
                    </div>

                    {/* Folder Actions */}
                    <div
                      className="flex flex-wrap items-center gap-1.5 font-mono text-xs shrink-0"
                      onClick={(e) => e.stopPropagation()}
                    >
                      {selectedSourceIds.size > 0 && (
                        <button
                          type="button"
                          onClick={() => void handleAddSelectedToCollection(col)}
                          className="inline-flex items-center gap-1 rounded-lg border border-amber-500/40 bg-amber-500/15 px-2.5 py-1.5 text-[11px] font-bold text-amber-700 dark:text-amber-300 hover:bg-amber-500/25 transition-colors"
                          title={`Add ${selectedSourceIds.size} selected creator(s) into '${col.name}'`}
                        >
                          <Plus className="h-3 w-3" />
                          <span>Add Selected</span>
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={() => openCreateCollectionModal(col.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-hairline bg-page px-2.5 py-1.5 text-[11px] text-muted hover:text-accent hover:bg-raised transition-colors"
                        title={`Create a subfolder inside '${col.name}'`}
                      >
                        <FolderPlus className="h-3.5 w-3.5" />
                        <span>Subfolder</span>
                      </button>

                      {treeMembers.length > 0 && (
                        <button
                          type="button"
                          onClick={() => toggleSelectGroup(treeMembers)}
                          className="inline-flex items-center gap-1 rounded-lg border border-hairline bg-page px-2.5 py-1.5 text-[11px] text-ink/80 hover:bg-raised transition-colors"
                          title={
                            allFolderSelected
                              ? "Deselect folder creators"
                              : "Select all creators inside folder & subfolders"
                          }
                        >
                          {allFolderSelected ? (
                            <CheckSquare className="h-3.5 w-3.5 text-accent" />
                          ) : (
                            <Square className="h-3.5 w-3.5 text-muted" />
                          )}
                          <span>{allFolderSelected ? "Deselect" : "Select"}</span>
                        </button>
                      )}

                      {isFavoritesMode && treeFavorites.length > 0 && onAutoRescanFavorites && (
                        <button
                          type="button"
                          onClick={() => onAutoRescanFavorites(treeFavorites)}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-accent hover:bg-accent-vivid px-3 py-1.5 text-[11px] font-bold text-on-accent shadow-sm shadow-accent/25 transition-colors"
                          title={`Auto rescan all ${treeFavorites.length} favorite creator(s) in '${col.name}'${node.children.length > 0 ? " and its subfolders" : ""} (New Only)`}
                        >
                          <Play className="h-3 w-3 fill-current" />
                          <span>Auto Rescan ({treeFavorites.length})</span>
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={() => openEditCollectionModal(col)}
                        className="p-1.5 rounded-lg border border-hairline bg-page text-muted hover:text-ink hover:bg-raised transition-colors"
                        title={`Rename, recolor, or move '${col.name}'`}
                        aria-label={`Edit collection ${col.name}`}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>

                      {confirmDeleteCollectionId === col.id ? (
                        <div className="inline-flex items-center gap-1 rounded-lg border border-red-500/40 bg-red-500/10 px-2 py-1 text-[10px]">
                          <span className="text-red-600 dark:text-red-300 font-bold">
                            Delete folder?
                          </span>
                          <button
                            type="button"
                            onClick={() => void handleDeleteCollection(col)}
                            className="px-1.5 py-0.5 rounded bg-red-600 text-white font-bold hover:bg-red-500"
                          >
                            Yes
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmDeleteCollectionId(null)}
                            className="px-1.5 py-0.5 rounded bg-page text-muted hover:text-ink"
                          >
                            No
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteCollectionId(col.id)}
                          className="p-1.5 rounded-lg border border-hairline bg-page text-muted hover:text-red-600 dark:hover:text-red-300 hover:border-red-500/30 transition-colors"
                          title="Delete folder (creators and child subfolders are preserved)"
                          aria-label={`Delete collection ${col.name}`}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>

                  {/* Expanded Folder Contents (Subfolders + Direct Creators) */}
                  {isExpanded && (
                    <div className="border-t border-hairline bg-page/50 p-4 space-y-4">
                      {node.children.length > 0 && (
                        <div className="space-y-2.5 pl-2 sm:pl-4 border-l-2 border-hairline">
                          {node.children.map((child) => renderCollectionNode(child, depth + 1))}
                        </div>
                      )}

                      {directMembers.length > 0 ? (
                        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                          {directMembers.map((member) =>
                            renderSourceCard(member, {
                              collectionContext: { id: col.id, name: col.name },
                            })
                          )}
                        </div>
                      ) : node.children.length === 0 ? (
                        <div className="py-6 text-center text-xs font-mono text-muted">
                          No creators wrapped in this collection yet. Check any user card and click
                          &quot;Wrap in Collection&quot; or create a subfolder inside it.
                        </div>
                      ) : null}
                    </div>
                  )}
                </div>
              );
            };

            return (
              <section className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 font-mono">
                    <FolderOpen className="h-4 w-4 text-accent" />
                    <h2 className="text-xs font-bold uppercase tracking-wide text-ink">
                      Collections
                    </h2>
                    <span className="rounded-full border border-hairline bg-surface px-2 py-0.5 text-[11px] text-muted">
                      {displayedCollectionNodes.length}{" "}
                      {displayedCollectionNodes.length === 1 ? "root folder" : "root folders"}
                    </span>
                  </div>
                  {displayedCollectionNodes.length > 0 && (
                    <button
                      type="button"
                      onClick={() => {
                        const allRootIds = Array.from(collectionTree.nodeById.keys());
                        const allExpanded = displayedCollectionNodes.every((n) =>
                          expandedCollectionIds.has(n.view.collection.id)
                        );
                        setExpandedCollectionIds(allExpanded ? new Set() : new Set(allRootIds));
                      }}
                      className="text-[11px] font-mono text-muted hover:text-ink transition-colors"
                    >
                      {displayedCollectionNodes.every((n) =>
                        expandedCollectionIds.has(n.view.collection.id)
                      )
                        ? "Collapse All Folders"
                        : "Expand All Folders"}
                    </button>
                  )}
                </div>

                <div className="space-y-3">
                  {displayedCollectionNodes.map((node) => renderCollectionNode(node, 0))}
                </div>
              </section>
            );
          })()}

          {/* Platform Category Sections (hidden when inspecting a single isolated collection) */}
          {selectedCollectionId === "all" && groupedSources.map((group) => {
            const selectedInGroup = group.sources.filter((s) => selectedSourceIds.has(s.id));
            const allGroupSelected =
              group.sources.length > 0 && selectedInGroup.length === group.sources.length;
            return (
              <section key={group.platform} className="space-y-3">
                {/* Platform Category Header */}
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-hairline bg-surface/80 px-4 py-2.5">
                  <div className="flex items-center gap-2.5 font-mono">
                    <span className="text-xs font-bold uppercase tracking-wide text-ink">
                      {group.label}
                    </span>
                    <span className="rounded-full border border-hairline bg-page px-2 py-0.5 text-[11px] text-muted">
                      {group.sources.length}
                    </span>
                    {selectedInGroup.length > 0 && (
                      <span className="rounded-full border border-accent/30 bg-accent/10 px-2 py-0.5 text-[11px] font-bold text-accent">
                        {selectedInGroup.length} selected
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-2 font-mono text-xs">
                    <button
                      type="button"
                      onClick={() => toggleSelectGroup(group.sources)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-hairline bg-page px-2.5 py-1.5 text-[11px] text-ink/80 transition-colors hover:bg-raised hover:text-ink"
                    >
                      {allGroupSelected ? (
                        <CheckSquare className="h-3.5 w-3.5 text-accent" />
                      ) : (
                        <Square className="h-3.5 w-3.5 text-muted" />
                      )}
                      <span>{allGroupSelected ? "Deselect All" : "Select All"}</span>
                    </button>

                    {isFavoritesMode && (
                      <button
                        type="button"
                        disabled={selectedInGroup.length === 0 || !onAutoRescanFavorites}
                        onClick={() => onAutoRescanFavorites?.(selectedInGroup)}
                        title={
                          selectedInGroup.length === 0
                            ? `Select users in ${group.label} first`
                            : `Auto rescan ${selectedInGroup.length} selected ${group.label} user${selectedInGroup.length === 1 ? "" : "s"} in Scan Media (New Only)`
                        }
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-bold transition-colors ${
                          selectedInGroup.length > 0 && onAutoRescanFavorites
                            ? "bg-accent text-on-accent shadow-sm shadow-accent/25 hover:bg-accent-vivid"
                            : "cursor-not-allowed border border-hairline bg-raised text-faint"
                        }`}
                      >
                        <Play className="h-3 w-3 fill-current" />
                        <span>
                          Auto Rescan{selectedInGroup.length > 0 ? ` (${selectedInGroup.length})` : ""}
                        </span>
                      </button>
                    )}
                  </div>
                </div>

                {/* Cards Grid */}
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                  {group.sources.map((source) => renderSourceCard(source))}
                </div>
              </section>
            );
          })}
        </div>
      )}

      {/* Create / Wrap / Rename Collection Modal */}
      {collectionModalMode && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4 animate-in fade-in duration-150"
          onClick={closeCollectionModal}
        >
          <div
            className="bg-page border border-hairline rounded-2xl w-full max-w-lg p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center space-x-2.5 text-amber-600 dark:text-amber-400">
                <FolderPlus className="h-5 w-5 shrink-0" />
                <h3 className="text-sm font-bold text-ink">
                  {collectionModalMode === "edit"
                    ? `Edit Collection '${editingCollection?.name}'`
                    : selectedSourceIds.size > 0
                      ? `Wrap ${selectedSourceIds.size} Creator${selectedSourceIds.size === 1 ? "" : "s"} in Collection`
                      : "Create Collection Folder"}
                </h3>
              </div>
              <button
                type="button"
                onClick={closeCollectionModal}
                className="text-muted hover:text-ink p-1"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {collectionModalMode === "create" && collections.length > 0 && selectedSourceIds.size > 0 && (
              <div className="space-y-1.5 font-mono">
                <label className="text-[11px] text-muted uppercase">Destination Folder</label>
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  <button
                    type="button"
                    onClick={() => setCollectionTargetId("__new__")}
                    className={`px-2.5 py-1 rounded-lg border text-xs transition-colors ${
                      collectionTargetId === "__new__"
                        ? "bg-accent/15 border-accent/40 text-accent font-bold"
                        : "bg-surface border-hairline text-muted hover:text-ink"
                    }`}
                  >
                    + New Folder
                  </button>
                  {collections.map((col) => {
                    const preset = getCollectionColorPreset(col.color);
                    const active = collectionTargetId === col.id;
                    return (
                      <button
                        key={col.id}
                        type="button"
                        onClick={() => setCollectionTargetId(col.id)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs transition-colors ${
                          active
                            ? preset.badgeClass + " font-bold"
                            : "bg-surface border-hairline text-muted hover:text-ink"
                        }`}
                      >
                        <span className={`h-2 w-2 rounded-full ${preset.dotClass}`} />
                        <span>{col.name}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {(collectionModalMode === "edit" || collectionTargetId === "__new__") && (
              <div className="space-y-3 font-mono">
                {collectionParentInput && collectionById.get(collectionParentInput) && (
                  <div className="flex items-center justify-between rounded-lg border border-hairline bg-surface px-3 py-2 text-[11px]">
                    <span className="text-muted">
                      Inside:{" "}
                      <span className="font-bold text-ink">
                        {collectionById.get(collectionParentInput)?.name}
                      </span>
                    </span>
                    <button
                      type="button"
                      onClick={() => setCollectionParentInput("")}
                      className="text-accent hover:underline"
                    >
                      Move to Root
                    </button>
                  </div>
                )}

                <div>
                  <label className="text-[11px] text-muted uppercase">Collection Name *</label>
                  <input
                    type="text"
                    autoFocus
                    placeholder="e.g., Gaming Creators, 3D Artists, Cosplay..."
                    value={collectionNameInput}
                    onChange={(e) => setCollectionNameInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        void handleSubmitCollectionModal();
                      }
                    }}
                    className="w-full mt-1 bg-surface border border-hairline rounded-lg px-3 py-2 text-xs text-ink/90 placeholder-faint focus:border-accent focus:outline-none"
                  />
                </div>

                {collections.length > 0 && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <label className="text-[11px] text-muted uppercase">
                        Wrap Folders Inside (Multi-select)
                      </label>
                      <div className="flex items-center gap-2 text-[10px]">
                        {collectionChildIdsInput.size > 0 && (
                          <span className="font-bold text-accent">
                            {collectionChildIdsInput.size} picked
                          </span>
                        )}
                        {eligibleSubfolderOptions.length > 0 && (
                          <button
                            type="button"
                            onClick={() => {
                              const visibleIds = eligibleSubfolderOptions.map(
                                (o) => o.collection.id
                              );
                              const allSelected = visibleIds.every((id) =>
                                collectionChildIdsInput.has(id)
                              );
                              setCollectionChildIdsInput((prev) => {
                                const next = new Set(prev);
                                if (allSelected) {
                                  for (const id of visibleIds) next.delete(id);
                                } else {
                                  for (const id of visibleIds) next.add(id);
                                }
                                return next;
                              });
                            }}
                            className="text-muted hover:text-ink underline"
                          >
                            {eligibleSubfolderOptions.every((o) =>
                              collectionChildIdsInput.has(o.collection.id)
                            )
                              ? "Clear"
                              : "Select All"}
                          </button>
                        )}
                      </div>
                    </div>

                    {collections.length > 6 && (
                      <input
                        type="text"
                        placeholder="Filter folders to put inside..."
                        value={collectionSubfolderSearch}
                        onChange={(e) => setCollectionSubfolderSearch(e.target.value)}
                        className="w-full bg-surface border border-hairline rounded-lg px-2.5 py-1.5 text-[11px] text-ink/90 placeholder-faint focus:border-accent focus:outline-none"
                      />
                    )}

                    {eligibleSubfolderOptions.length === 0 ? (
                      <p className="text-[11px] text-faint py-1">
                        No other eligible folders to wrap inside.
                      </p>
                    ) : (
                      <div className="max-h-44 overflow-y-auto rounded-xl border border-hairline bg-surface/60 p-2 grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                        {eligibleSubfolderOptions.map(({ collection: sub, currentParentName }) => {
                          const checked = collectionChildIdsInput.has(sub.id);
                          const preset = getCollectionColorPreset(sub.color);
                          const count = isFavoritesMode
                            ? sub.favorite_count
                            : sub.member_count;
                          return (
                            <button
                              key={sub.id}
                              type="button"
                              onClick={() => toggleSubfolderSelection(sub.id)}
                              className={`flex items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-left text-[11px] transition-colors ${
                                checked
                                  ? "border-accent bg-accent/15 text-ink font-semibold"
                                  : "border-hairline bg-page text-muted hover:text-ink hover:bg-raised"
                              }`}
                            >
                              <div className="flex items-center gap-1.5 min-w-0">
                                {checked ? (
                                  <CheckSquare className="h-3.5 w-3.5 shrink-0 text-accent" />
                                ) : (
                                  <Square className="h-3.5 w-3.5 shrink-0 opacity-60" />
                                )}
                                <span className={`h-2 w-2 rounded-full shrink-0 ${preset.dotClass}`} />
                                <span className="truncate">{sub.name}</span>
                              </div>
                              <span className="shrink-0 text-[10px] opacity-75">
                                {currentParentName ? `in ${currentParentName}` : `${count}`}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                <div>
                  <label className="text-[11px] text-muted uppercase">Folder Color</label>
                  <div className="flex flex-wrap gap-2 mt-1.5">
                    {COLLECTION_COLOR_PRESETS.map((preset) => (
                      <button
                        key={preset.id}
                        type="button"
                        onClick={() => setCollectionColorInput(preset.id)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[11px] transition-colors ${
                          collectionColorInput === preset.id
                            ? preset.badgeClass + " font-bold ring-1 ring-current/30"
                            : "bg-surface border-hairline text-muted hover:text-ink"
                        }`}
                      >
                        <span className={`h-2.5 w-2.5 rounded-full ${preset.dotClass}`} />
                        <span>{preset.label}</span>
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}

            <div className="flex items-center justify-end space-x-2 pt-2">
              <button
                type="button"
                onClick={closeCollectionModal}
                className="px-4 py-2 bg-raised hover:bg-hairline/70 text-ink/80 hover:text-ink rounded-xl text-xs font-mono transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleSubmitCollectionModal()}
                disabled={collectionSaving}
                className="whitespace-nowrap px-4 py-2 bg-accent hover:bg-accent-vivid text-on-accent font-semibold rounded-xl text-xs transition-colors flex items-center space-x-1.5 shadow-sm shadow-accent/25 disabled:opacity-50"
              >
                {collectionSaving && <RefreshCw className="h-3.5 w-3.5 animate-spin" />}
                <span>
                  {collectionModalMode === "edit"
                    ? "Save Changes"
                    : collectionTargetId !== "__new__"
                      ? "Add to Collection"
                      : selectedSourceIds.size > 0
                        ? "Create & Wrap"
                        : "Create Folder"}
                </span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Add Source Modal */}
      {addModalOpen && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4 animate-in fade-in duration-150"
          onClick={() => setAddModalOpen(false)}
        >
          <div
            className="bg-page border border-hairline rounded-2xl w-full max-w-lg p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center space-x-3 text-amber-600 dark:text-amber-400">
              <Bookmark className="h-5 w-5 shrink-0" />
              <h3 className="text-sm font-bold text-ink">Bookmark Media Source</h3>
            </div>
            <p className="text-xs text-muted font-mono">
              Save a gallery, profile, channel, or direct collection URL for differential monitoring.
            </p>
            <div className="space-y-3 font-mono">
              <div>
                <label className="text-[11px] text-muted uppercase">Source URL *</label>
                <input
                  type="text"
                  placeholder="https://artstation.com/artist/projects or https://youtube.com/@channel"
                  value={addUrl}
                  onChange={(e) => setAddUrl(e.target.value)}
                  onPaste={(e) => {
                    const pasted = e.clipboardData?.getData("text/plain");
                    if (!pasted) return;
                    const decoded = decodeNonAsciiUri(pasted);
                    if (decoded === pasted) return;
                    e.preventDefault();
                    const el = e.currentTarget;
                    const start = el.selectionStart ?? addUrl.length;
                    const end = el.selectionEnd ?? start;
                    setAddUrl(addUrl.slice(0, start) + decoded + addUrl.slice(end));
                  }}
                  className="w-full mt-1 bg-surface border border-hairline rounded-lg px-3 py-1.5 text-xs text-ink/90 placeholder-faint focus:border-amber-500"
                />
              </div>
              <div>
                <label className="text-[11px] text-muted uppercase">Title / Name (Optional)</label>
                <input
                  type="text"
                  placeholder="Artist Portfolio or Channel Name"
                  value={addTitle}
                  onChange={(e) => setAddTitle(e.target.value)}
                  className="w-full mt-1 bg-surface border border-hairline rounded-lg px-3 py-1.5 text-xs text-ink/90 placeholder-faint focus:border-amber-500"
                />
              </div>
              <div>
                <label className="text-[11px] text-muted uppercase">Tags (Optional, comma-separated)</label>
                <input
                  type="text"
                  placeholder="concept-art, 3d, illustrations, favorites"
                  value={addTags}
                  onChange={(e) => setAddTags(e.target.value)}
                  className="w-full mt-1 bg-surface border border-hairline rounded-lg px-3 py-1.5 text-xs text-ink/90 placeholder-faint focus:border-amber-500"
                />
              </div>
            </div>
            <div className="flex items-center justify-end space-x-2 pt-2">
              <button
                type="button"
                onClick={() => setAddModalOpen(false)}
                className="px-4 py-2 bg-raised hover:bg-hairline/70 text-ink/80 hover:text-ink rounded-xl text-xs font-mono transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleAddSource}
                disabled={addSaving}
                className="whitespace-nowrap px-4 py-2 bg-accent hover:bg-accent-vivid text-on-accent font-semibold rounded-xl text-xs transition-colors flex items-center space-x-1.5 shadow-sm shadow-accent/25"
              >
                {addSaving && <RefreshCw className="h-3.5 w-3.5 animate-spin" />}
                <span>Save Source</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Incremental Rescan Results Modal */}
      {rescanModalOpen && rescanResult && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4 animate-in fade-in duration-150"
          onClick={() => setRescanModalOpen(false)}
        >
          <div
            className="bg-page border border-hairline rounded-2xl w-full max-w-3xl max-h-[85vh] p-6 shadow-2xl space-y-4 flex flex-col"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Modal Header */}
            <div className="flex items-center justify-between border-b border-hairline pb-3">
              <div className="flex items-center space-x-2.5">
                <Sparkles className="h-5 w-5 text-amber-600 dark:text-amber-400" />
                <div>
                  <h3 className="text-sm font-bold text-ink flex items-center space-x-2">
                    <span>Rescan Results: {rescanResult.source.title}</span>
                    <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-emerald-500/10 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 font-bold">
                      +{rescanResult.new_item_count} NEW
                    </span>
                  </h3>
                  <p className="text-[11px] text-muted font-mono truncate max-w-lg">
                    {decodeNonAsciiUri(rescanResult.source.url)}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setRescanModalOpen(false)}
                className="text-muted hover:text-ink text-xs p-1"
              >
                ✕
              </button>
            </div>

            {/* Differential Summary Metrics */}
            <div className="grid grid-cols-3 gap-3 text-xs font-mono">
              <div className="bg-surface border border-hairline rounded-xl p-3 text-center">
                <span className="text-[11px] text-muted uppercase">Total Found</span>
                <div className="text-base font-bold text-ink mt-0.5">
                  {rescanResult.total_found}
                </div>
              </div>
              <div className="bg-emerald-500/10 border border-emerald-500/30 rounded-xl p-3 text-center">
                <span className="text-[11px] text-emerald-600 dark:text-emerald-400 uppercase">New Since Last Visit</span>
                <div className="text-base font-bold text-emerald-700 dark:text-emerald-300 mt-0.5">
                  +{rescanResult.new_item_count}
                </div>
              </div>
              <div className="bg-surface border border-hairline rounded-xl p-3 text-center">
                <span className="text-[11px] text-muted uppercase">Previously Known</span>
                <div className="text-base font-bold text-ink/80 mt-0.5">
                  {rescanResult.existing_items.length}
                </div>
              </div>
            </div>

            {/* View Tabs & Batch Download CTA */}
            <div className="flex items-center justify-between border-b border-hairline pb-2">
              <div className="flex space-x-2 text-xs font-mono">
                <button
                  type="button"
                  onClick={() => setRescanItemTab("new")}
                  className={`px-3 py-1 rounded-lg transition-colors ${
                    rescanItemTab === "new"
                      ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 font-bold border border-emerald-500/30"
                      : "text-muted hover:text-ink"
                  }`}
                >
                  New Items Only ({rescanResult.new_item_count})
                </button>
                <button
                  type="button"
                  onClick={() => setRescanItemTab("all")}
                  className={`px-3 py-1 rounded-lg transition-colors ${
                    rescanItemTab === "all"
                      ? "bg-accent/10 text-accent font-bold border border-accent/30"
                      : "text-muted hover:text-ink"
                  }`}
                >
                  All Discovered Items ({rescanResult.total_found})
                </button>
              </div>

              {rescanResult.new_item_count > 0 && (
                <button
                  type="button"
                  onClick={() => handleDownloadAllNew(rescanResult.new_items)}
                  className="px-3 py-1 bg-emerald-600 hover:bg-emerald-500 text-white font-bold rounded-lg text-xs font-mono transition-colors flex items-center space-x-1.5 shadow-sm"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span>Download {rescanResult.new_item_count} New</span>
                </button>
              )}
            </div>

            {/* Items List */}
            <div className="flex-1 overflow-y-auto space-y-2 pr-1 font-mono text-xs">
              {(() => {
                const displayItems =
                  rescanItemTab === "new" ? rescanResult.new_items : [...rescanResult.new_items, ...rescanResult.existing_items];

                if (displayItems.length === 0) {
                  return (
                    <div className="py-12 text-center text-faint">
                      No new items discovered since last scan. Everything is up to date!
                    </div>
                  );
                }

                return (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {displayItems.map((item) => {
                      const isNew = rescanResult.new_items.some((n) => n.id === item.id);
                      return (
                        <div
                          key={item.id}
                          className={`p-3 rounded-xl border flex items-center space-x-3 transition-colors ${
                            isNew
                              ? "bg-emerald-500/10 border-emerald-500/30 text-ink"
                              : "bg-surface border-hairline text-ink/80"
                          }`}
                        >
                          {item.thumbnail_url ? (
                            <img
                              src={item.thumbnail_url}
                              alt={item.title || "thumbnail"}
                              className="h-12 w-12 object-cover rounded-lg shrink-0 border border-hairline"
                            />
                          ) : (
                            <div className="h-12 w-12 rounded-lg bg-raised flex items-center justify-center shrink-0 text-muted">
                              {item.media_type === "video" ? (
                                <Film className="h-5 w-5" />
                              ) : (
                                <ImageIcon className="h-5 w-5" />
                              )}
                            </div>
                          )}

                          <div className="flex-1 min-w-0 space-y-1">
                            <div className="flex items-center space-x-1.5">
                              {isNew ? (
                                <span className="px-1.5 py-0.2 rounded text-[9px] font-bold bg-emerald-500/15 border border-emerald-500/40 text-emerald-700 dark:text-emerald-300 uppercase">
                                  NEW
                                </span>
                              ) : (
                                <span className="px-1.5 py-0.2 rounded text-[9px] bg-raised text-muted uppercase">
                                  KNOWN
                                </span>
                              )}
                              <span className="text-xs font-bold truncate block" title={item.title || item.id}>
                                {item.title || "Untitled Media"}
                              </span>
                            </div>
                            <div className="text-[11px] text-muted truncate" title={item.original_url}>
                              {item.original_url}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                );
              })()}
            </div>

            {/* Modal Footer */}
            <div className="flex items-center justify-end space-x-2 pt-2 border-t border-hairline">
              <button
                type="button"
                onClick={() => setRescanModalOpen(false)}
                className="px-4 py-1.5 bg-raised hover:bg-hairline/70 text-ink/80 hover:text-ink rounded-xl text-xs font-mono transition-colors"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Avatar Preview Lightbox Modal */}
      {previewAvatar && (previewAvatar.cached_avatar_path || previewAvatar.thumbnail_url) && (() => {
        const previewSrc =
          (previewAvatar.cached_avatar_path &&
            appendCacheBuster(
              window.api?.toMediaLoaderUrl?.(previewAvatar.cached_avatar_path) || "",
              previewAvatar.updated_at
            )) ||
          previewAvatar.thumbnail_url ||
          "";
        return (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm animate-in fade-in duration-150"
          onClick={() => setPreviewAvatar(null)}
        >
          <div
            className="relative flex max-w-2xl flex-col items-center gap-3 rounded-2xl border border-white/15 bg-zinc-950/90 p-5 text-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              onClick={() => setPreviewAvatar(null)}
              className="absolute right-3 top-3 flex h-8 w-8 items-center justify-center rounded-full border border-white/25 bg-black/60 text-white transition-colors hover:bg-white/20"
              aria-label="Close avatar preview"
              title="Close (Esc)"
            >
              <X className="h-4 w-4" />
            </button>

            <div className="flex items-center justify-center overflow-hidden rounded-xl border border-white/10 bg-black/40">
              {isVideoAvatarUrl(previewSrc) ? (
                <video
                  src={previewSrc}
                  controls
                  autoPlay
                  loop
                  muted
                  playsInline
                  className="max-h-[70vh] max-w-[80vw] rounded-xl object-contain"
                />
              ) : (
                <img
                  src={previewSrc}
                  alt={previewAvatar.title}
                  referrerPolicy="no-referrer"
                  className="max-h-[70vh] max-w-[80vw] rounded-xl object-contain"
                />
              )}
            </div>

            <div className="flex w-full items-center justify-between gap-4 pt-1 font-mono text-xs">
              <div className="min-w-0">
                <div className="truncate font-sans text-sm font-bold text-white">
                  {previewAvatar.title}
                </div>
                {previewAvatar.author && (
                  <div className="truncate text-zinc-400">
                    {formatSourceAuthorHandle(previewAvatar.author)}
                  </div>
                )}
              </div>
              <button
                type="button"
                onClick={() => {
                  const target = previewAvatar.url;
                  setPreviewAvatar(null);
                  onScanUrl(target);
                }}
                className="shrink-0 flex items-center gap-1.5 rounded-xl bg-accent px-3 py-1.5 font-sans text-xs font-semibold text-on-accent transition-colors hover:bg-accent-vivid"
              >
                <span>Open in Scan</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>
        );
      })()}
    </div>
  );
};
