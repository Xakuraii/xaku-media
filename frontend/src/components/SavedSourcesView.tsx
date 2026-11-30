import React, { useEffect, useState } from "react";
import {
  Bookmark,
  RefreshCw,
  Plus,
  Trash2,
  Download,
  Sparkles,
  Film,
  Image as ImageIcon,
  Clock,
  CheckCircle2,
  AlertCircle,
  Search,
  ArrowRight,
  Filter,
  X,
  ZoomIn,
} from "lucide-react";
import type {
  DiscoveredMediaItem,
  IncrementalScanResult,
  RescanAllSummary,
  SavedSourceRecord,
} from "../../../desktop/shared/types";

interface SavedSourcesViewProps {
  onScanUrl: (url: string) => void;
  onBatchDownload?: (items: DiscoveredMediaItem[]) => void;
  onNavigateToDownloads?: () => void;
}

type PlatformCategory = "all" | "facebook" | "instagram" | "tiktok" | "x" | "youtube" | "others";

const PLATFORM_CATEGORY_TABS: ReadonlyArray<{ id: PlatformCategory; label: string }> = [
  { id: "all", label: "All" },
  { id: "facebook", label: "FB" },
  { id: "instagram", label: "IG" },
  { id: "tiktok", label: "TikTok" },
  { id: "x", label: "X" },
  { id: "youtube", label: "YT" },
  { id: "others", label: "Others" },
];

function classifySourcePlatform(source: SavedSourceRecord): Exclude<PlatformCategory, "all"> {
  const platformText = (source.platform || "").trim().toLowerCase();
  let host = "";
  try {
    host = new URL(source.url).hostname.toLowerCase();
  } catch {
    host = source.url.toLowerCase();
  }

  if (
    platformText === "tiktok" ||
    host === "tiktok.com" ||
    host.endsWith(".tiktok.com")
  ) {
    return "tiktok";
  }
  if (
    platformText === "instagram" ||
    host === "instagram.com" ||
    host.endsWith(".instagram.com") ||
    host === "instagr.am"
  ) {
    return "instagram";
  }
  if (
    platformText === "facebook" ||
    host === "facebook.com" ||
    host.endsWith(".facebook.com") ||
    host === "fb.com" ||
    host.endsWith(".fb.com") ||
    host === "fb.watch"
  ) {
    return "facebook";
  }
  if (
    platformText === "x" ||
    platformText === "twitter" ||
    host === "x.com" ||
    host.endsWith(".x.com") ||
    host === "twitter.com" ||
    host.endsWith(".twitter.com")
  ) {
    return "x";
  }
  if (
    platformText === "youtube" ||
    host === "youtube.com" ||
    host.endsWith(".youtube.com") ||
    host === "youtu.be"
  ) {
    return "youtube";
  }
  return "others";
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

const SourceAvatar: React.FC<{
  sourceId: string;
  thumbnailUrl?: string | null;
  cachedAvatarPath?: string | null;
  author?: string | null;
  title: string;
  onPreview?: () => void;
  onAvatarExpired?: (sourceId: string) => void;
}> = ({
  sourceId,
  thumbnailUrl,
  cachedAvatarPath,
  author,
  title,
  onPreview,
  onAvatarExpired,
}) => {
  const candidates: string[] = [];
  if (cachedAvatarPath && window.api?.toMediaLoaderUrl) {
    candidates.push(window.api.toMediaLoaderUrl(cachedAvatarPath));
  }
  if (thumbnailUrl && !candidates.includes(thumbnailUrl)) {
    candidates.push(thumbnailUrl);
  }
  const [candidateIndex, setCandidateIndex] = useState(0);
  const label = (author || title || "?").replace(/^@/, "").trim();
  const initials = label.slice(0, 2).toUpperCase() || "?";

  useEffect(() => {
    setCandidateIndex(0);
  }, [cachedAvatarPath, thumbnailUrl]);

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
        src={`${activeSrc}#t=0.5`}
        muted
        playsInline
        preload="metadata"
        onError={handleError}
        className="h-11 w-11 shrink-0 rounded-full border border-hairline bg-raised object-cover"
      />
    ) : (
      <img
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
  onScanUrl,
  onBatchDownload,
  onNavigateToDownloads,
}) => {
  const [sources, setSources] = useState<SavedSourceRecord[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [selectedPlatform, setSelectedPlatform] = useState<PlatformCategory>("all");
  const [selectedTag, setSelectedTag] = useState<string>("all");
  const [previewAvatar, setPreviewAvatar] = useState<SavedSourceRecord | null>(null);
  const refreshedAvatarIdsRef = React.useRef<Set<string>>(new Set());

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
      const res = await window.api.getSavedSources();
      setSources(res.sources || []);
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
    if (!previewAvatar) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPreviewAvatar(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [previewAvatar]);

  // Compute unique tags from all sources
  const allTags = Array.from(
    new Set(sources.flatMap((s) => s.tags || []).filter(Boolean))
  ).sort();

  const platformCounts: Record<PlatformCategory, number> = {
    all: sources.length,
    facebook: 0,
    instagram: 0,
    tiktok: 0,
    x: 0,
    youtube: 0,
    others: 0,
  };
  for (const s of sources) {
    platformCounts[classifySourcePlatform(s)] += 1;
  }

  // Filter sources based on platform category, query, and selected tag
  const filteredSources = sources.filter((s) => {
    const matchesPlatform =
      selectedPlatform === "all" || classifySourcePlatform(s) === selectedPlatform;

    const matchesQuery =
      searchQuery.trim() === "" ||
      s.title.toLowerCase().includes(searchQuery.toLowerCase()) ||
      s.url.toLowerCase().includes(searchQuery.toLowerCase()) ||
      (s.author && s.author.toLowerCase().includes(searchQuery.toLowerCase()));

    const matchesTag =
      selectedTag === "all" ||
      (s.tags && s.tags.some((t) => t.toLowerCase() === selectedTag.toLowerCase()));

    return matchesPlatform && matchesQuery && matchesTag;
  });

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

  return (
    <div className="mx-auto w-full max-w-4xl space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-hairline pb-5">
        <div className="flex items-center space-x-3">
          <div className="h-10 w-10 rounded-xl bg-accent/10 border border-accent/25 flex items-center justify-center text-accent shadow-card">
            <Bookmark className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-ink flex items-center space-x-2.5">
              <span>Saved Sources</span>
              <span className="px-2.5 py-0.5 rounded-full text-xs font-mono bg-raised border border-hairline text-accent">
                {sources.length} {sources.length === 1 ? "Source" : "Sources"}
              </span>
            </h1>
            <p className="text-sm text-muted mt-1">
              Bookmark channels, artist portfolios, and galleries. Run 1-click rescans to discover only new items.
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

          <button
            type="button"
            onClick={handleRescanAll}
            disabled={isRescanningAll || sources.length === 0}
            className="whitespace-nowrap px-3.5 py-2 bg-surface hover:bg-raised border border-hairline text-ink/80 rounded-xl text-xs font-mono transition-colors flex items-center space-x-2 disabled:opacity-50"
            title="Rescan all saved sources to discover new uploads"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isRescanningAll ? "animate-spin" : ""}`} />
            <span>{isRescanningAll ? "Rescanning All..." : "Rescan All"}</span>
          </button>

          <button
            type="button"
            onClick={() => setAddModalOpen(true)}
            className="whitespace-nowrap px-4 py-2 bg-accent hover:bg-accent-vivid text-on-accent font-semibold rounded-xl text-xs transition-colors flex items-center space-x-1.5 shadow-sm shadow-accent/25"
          >
            <Plus className="h-4 w-4" />
            <span>Add Source</span>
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
              All ({sources.length})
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
      </div>

      {/* Sources Grid */}
      {loading ? (
        <div className="py-24 text-center text-xs font-mono text-muted flex flex-col items-center space-y-3">
          <RefreshCw className="h-6 w-6 animate-spin text-amber-600 dark:text-amber-400" />
          <span>Loading bookmarked sources...</span>
        </div>
      ) : filteredSources.length === 0 ? (
        <div className="py-24 text-center border border-dashed border-hairline rounded-2xl bg-raised/40 p-8 space-y-3">
          <Bookmark className="h-8 w-8 text-faint mx-auto" />
          <h3 className="text-sm font-bold text-ink/80">No Saved Sources Found</h3>
          <p className="text-xs text-faint font-mono max-w-md mx-auto">
            {searchQuery || selectedTag !== "all" || selectedPlatform !== "all"
              ? "No sources match your active filter. Try resetting your search or category."
              : "Bookmark artist profiles, galleries, and channels to track new uploads and run differential rescans."}
          </p>
          {selectedPlatform !== "all" ? (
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
              + Add Your First Source
            </button>
          )}
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {filteredSources.map((source) => {
            const isRescanning = activeRescanId === source.id;
            return (
              <div
                key={source.id}
                className="bg-surface hover:bg-surface border border-hairline rounded-2xl p-5 space-y-4 shadow-card transition-all flex flex-col justify-between"
              >
                <div className="space-y-3">
                  {/* Top Bar: Platform & Category */}
                  <div className="flex items-center justify-between text-[11px] font-mono">
                    <span className="px-2 py-0.5 rounded bg-page border border-hairline text-amber-700 dark:text-amber-300 font-bold capitalize">
                      {source.platform || "Custom Source"}
                    </span>
                    <span className="text-faint capitalize">
                      {source.category || "Collection"}
                    </span>
                  </div>

                  {/* PFP, Title & Author */}
                  <div className="flex items-center gap-3">
                    <SourceAvatar
                      sourceId={source.id}
                      thumbnailUrl={source.thumbnail_url}
                      cachedAvatarPath={source.cached_avatar_path}
                      author={source.author}
                      title={source.title}
                      onPreview={() => setPreviewAvatar(source)}
                      onAvatarExpired={(sid) => void handleAvatarExpired(sid)}
                    />
                    <div className="min-w-0 flex-1">
                      <h3 className="text-sm font-bold text-ink line-clamp-1" title={source.title}>
                        {source.title}
                      </h3>
                      {source.author && (
                        <span className="block truncate text-xs text-muted font-mono">
                          @{source.author.replace(/^@/, "")}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Target URL */}
                  <div className="bg-raised border border-hairline rounded-xl p-2.5 text-[11px] font-mono text-muted truncate flex items-center justify-between">
                    <span className="truncate pr-2" title={source.url}>
                      {source.url}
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

                  {/* Tags */}
                  {source.tags && source.tags.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {source.tags.map((t) => (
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
                    <span className="text-cyan-700 dark:text-cyan-300 font-bold">
                      {source.last_item_count} {source.last_item_count === 1 ? "item" : "items"}
                    </span>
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
          })}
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
                    {rescanResult.source.url}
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
            window.api?.toMediaLoaderUrl?.(previewAvatar.cached_avatar_path)) ||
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
                    @{previewAvatar.author.replace(/^@/, "")}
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
