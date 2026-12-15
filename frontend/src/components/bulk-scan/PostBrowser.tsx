import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bookmark,
  CheckSquare,
  Download,
  Eye,
  EyeOff,
  Film,
  Image as ImageIcon,
  Layers,
  Loader2,
  Play,
  RefreshCw,
  Search,
  Square,
  Sparkles,
  Clock,
  HardDrive,
  X,
} from "lucide-react";
import type { DiscoveredMediaItem } from "../../../../desktop/shared/types";
import { itemMatchesReviewFilter } from "./filterUtils";
import { ScanThumbnailImage } from "./ScanThumbnailImage";
import {
  isItemDownloaded,
  isItemHandled,
  isItemSkipped,
  type MediaFilter,
  type PostWithScan,
} from "./types";
import {
  avatarThumbFor,
  chooseFormat,
  decodePercentText,
  formatBytes,
  hostOf,
  partitionImagePosts,
  visibleMedia,
  type ImageEntry,
} from "./utils";

/** Keep DOM footprint compact on large channels while preserving responsive grid density. */
const POST_PAGE_SIZE = 24;
const VIDEO_PAGE_SIZE = 120;
const GROUP_MEDIA_PAGE_SIZE = 12;

function cleanCreatorHandle(raw?: string | null): string | null {
  const trimmed = decodePercentText(raw).trim().replace(/^@/, "");
  if (!trimmed || ["gallery", "unknown", "none", "user"].includes(trimmed.toLowerCase())) {
    return null;
  }
  return trimmed;
}

function mainSourceFor(post: PostWithScan, item?: DiscoveredMediaItem) {
  let url = post.source_url || item?.source_url || post.post_url || item?.original_url || "";
  const extra = (item?.metadata_extra || post.media_items[0]?.metadata_extra || {}) as Record<
    string,
    unknown
  >;
  const profileSlug = typeof extra.profile_slug === "string" ? extra.profile_slug.trim() : "";
  if (url && profileSlug && /(?:facebook|fb)\.(?:com|watch)/i.test(url)) {
    try {
      const parsed = new URL(url);
      const firstSeg = parsed.pathname.split("/").filter(Boolean)[0]?.toLowerCase() || "";
      if (!firstSeg || ["watch", "reel", "reels", "share", "photo", "story.php"].includes(firstSeg)) {
        url = `https://www.facebook.com/${profileSlug}`;
      }
    } catch {
      // keep original url
    }
  }
  let author = cleanCreatorHandle(item?.author) || cleanCreatorHandle(post.author);
  if (!author && url) {
    try {
      const parsedUrl = new URL(url);
      const seg = parsedUrl.pathname.split("/").filter(Boolean)[0];
      if (seg?.toLowerCase() === "profile.php") {
        const pid = parsedUrl.searchParams.get("id")?.trim();
        if (pid) author = cleanCreatorHandle(pid);
      } else if (
        seg &&
        !["watch", "playlist", "shorts", "reel", "reels", "p", "explore", "share", "story.php"].includes(
          seg.toLowerCase()
        )
      ) {
        author = cleanCreatorHandle(seg);
      }
    } catch {
      // ignore invalid url
    }
  }
  const title = author
    ? /^\d+$/.test(author)
      ? author
      : `@${author}`
    : url
      ? hostOf(url)
      : "Saved Source";
  return { url, author, title };
}

interface PostBrowserProps {
  filteredPosts: PostWithScan[];
  counts: { posts: number; media: number; images: number; videos: number; albums: number };
  selected: Set<string>;
  downloaded: Set<string>;
  skipped: Set<string>;
  savedLinks: Set<string>;
  savedAvatars?: Map<string, string>;
  runningCount: number;
  totalProgress: { posts: number; media: number };
  filter: MediaFilter;
  search: string;
  downloading: boolean;
  focusedScanLabel?: string | null;
  preferredResolution?: string;
  onFilterChange: (filter: MediaFilter) => void;
  onSearchChange: (value: string) => void;
  onToggleMedia: (
    itemId: string,
    options?: { shiftKey?: boolean; visualOrderIds?: string[] }
  ) => void;
  onTogglePost: (post: PostWithScan) => void;
  onSaveLink: (
    url: string,
    title: string,
    extra?: { author?: string | null; thumbnail_url?: string | null }
  ) => void;
  onDownloadItems: (items: DiscoveredMediaItem[]) => void;
  onSelectAllVisible: () => void;
  onSelectOnlyNew: () => void;
  onSelectByType: (type: "image" | "video") => void;
  onSelectIds?: (ids: Iterable<string>) => void;
  onInvertSelection: () => void;
  onClearSelection: () => void;
  onDownload: () => void;
  onSkip: () => void;
  onUnskip: () => void;
  skipping: boolean;
  hideSkipped: boolean;
  onToggleHideSkipped: () => void;
  showNewOnly: boolean;
  onToggleShowNewOnly: () => void;
  skippedOnly: boolean;
  onToggleSkippedOnly: () => void;
  longVideosOnly: boolean;
  longVideoMinSeconds: number;
  onToggleLongVideosOnly: () => void;
  onLongVideoMinSecondsChange: (seconds: number) => void;
  largeFilesOnly: boolean;
  largeFileMinMb: number;
  includeUnknownSize: boolean;
  onToggleLargeFilesOnly: () => void;
  onLargeFileMinMbChange: (mb: number) => void;
  onToggleIncludeUnknownSize: () => void;
  onClearFilters: () => void;
  onPreviewItem?: (item: DiscoveredMediaItem) => void;
}

interface VideoEntry {
  item: DiscoveredMediaItem;
  post: PostWithScan;
}

export function PostBrowser({
  filteredPosts,
  counts,
  selected,
  downloaded,
  skipped,
  savedLinks,
  savedAvatars,
  runningCount,
  totalProgress,
  filter,
  search,
  downloading,
  focusedScanLabel,
  preferredResolution,
  onFilterChange,
  onSearchChange,
  onToggleMedia,
  onTogglePost,
  onSaveLink,
  onDownloadItems,
  onSelectAllVisible,
  onSelectOnlyNew,
  onSelectByType,
  onSelectIds,
  onInvertSelection,
  onClearSelection,
  onDownload,
  onSkip,
  onUnskip,
  skipping,
  hideSkipped,
  onToggleHideSkipped,
  showNewOnly,
  onToggleShowNewOnly,
  skippedOnly,
  onToggleSkippedOnly,
  longVideosOnly,
  longVideoMinSeconds,
  onToggleLongVideosOnly,
  onLongVideoMinSecondsChange,
  largeFilesOnly,
  largeFileMinMb,
  includeUnknownSize,
  onToggleLargeFilesOnly,
  onLargeFileMinMbChange,
  onToggleIncludeUnknownSize,
  onClearFilters,
  onPreviewItem,
}: PostBrowserProps) {
  const baseItems = useMemo(
    () => filteredPosts.flatMap((post) => visibleMedia(post, filter)),
    [filteredPosts, filter]
  );
  const reviewFilterOptions = useMemo(
    () => ({
      showNewOnly,
      hideSkipped,
      skippedOnly,
      longVideosOnly,
      longVideoMinSeconds,
      largeFilesOnly,
      largeFileMinMb,
      includeUnknownSize,
      preferredResolution,
      downloaded,
      skipped,
    }),
    [
      showNewOnly,
      hideSkipped,
      skippedOnly,
      longVideosOnly,
      longVideoMinSeconds,
      largeFilesOnly,
      largeFileMinMb,
      includeUnknownSize,
      preferredResolution,
      downloaded,
      skipped,
    ]
  );
  const itemMatchesView = useCallback(
    (item: DiscoveredMediaItem) => itemMatchesReviewFilter(item, reviewFilterOptions),
    [reviewFilterOptions]
  );

  const visibleItems = useMemo(
    () => baseItems.filter(itemMatchesView),
    [baseItems, itemMatchesView]
  );
  const skippedCount = useMemo(
    () => baseItems.filter((item) => isItemSkipped(item, skipped)).length,
    [baseItems, skipped]
  );
  const longVideoCount = useMemo(
    () =>
      baseItems.filter((item) =>
        itemMatchesReviewFilter(item, {
          ...reviewFilterOptions,
          showNewOnly: false,
          hideSkipped: false,
          skippedOnly: false,
          longVideosOnly: true,
          largeFilesOnly: false,
        })
      ).length,
    [baseItems, reviewFilterOptions]
  );
  const largeFileCount = useMemo(
    () =>
      baseItems.filter((item) =>
        itemMatchesReviewFilter(item, {
          ...reviewFilterOptions,
          showNewOnly: false,
          hideSkipped: false,
          skippedOnly: false,
          longVideosOnly: false,
          largeFilesOnly: true,
        })
      ).length,
    [baseItems, reviewFilterOptions]
  );
  const selectedSkippedCount = useMemo(
    () =>
      visibleItems.filter(
        (item) => selected.has(item.id) && isItemSkipped(item, skipped)
      ).length,
    [visibleItems, selected, skipped]
  );
  const newCount = useMemo(
    () => baseItems.filter((item) => !isItemHandled(item, downloaded, skipped)).length,
    [baseItems, downloaded, skipped]
  );

  const hasActiveReviewFilter =
    filter !== "all" ||
    search.trim().length > 0 ||
    showNewOnly ||
    hideSkipped ||
    skippedOnly ||
    longVideosOnly ||
    largeFilesOnly;

  const [renderLimit, setRenderLimit] = useState(POST_PAGE_SIZE);
  const [expandedPostIds, setExpandedPostIds] = useState<Set<string>>(() => new Set());
  const [thumbRefreshEpoch, setThumbRefreshEpoch] = useState(0);
  const [brokenThumbIds, setBrokenThumbIds] = useState<Set<string>>(() => new Set());
  const loadMorePostsRef = useRef<HTMLDivElement>(null);

  const handleThumbStatusChange = useCallback((itemId: string, isBroken: boolean) => {
    setBrokenThumbIds((prev) => {
      const currentlyHas = prev.has(itemId);
      if (currentlyHas === isBroken) return prev;
      const next = new Set(prev);
      if (isBroken) next.add(itemId);
      else next.delete(itemId);
      return next;
    });
  }, []);
  useEffect(() => {
    setRenderLimit(POST_PAGE_SIZE);
  }, [
    filter,
    search,
    focusedScanLabel,
    showNewOnly,
    skippedOnly,
    longVideosOnly,
    longVideoMinSeconds,
    largeFilesOnly,
    largeFileMinMb,
    includeUnknownSize,
  ]);

  const toggleGroupExpanded = useCallback((postId: string) => {
    setExpandedPostIds((prev) => {
      const next = new Set(prev);
      if (next.has(postId)) next.delete(postId);
      else next.add(postId);
      return next;
    });
  }, []);

  // Every video in the current result set lives in one virtualized shelf.
  const allVideoEntries = useMemo<VideoEntry[]>(() => {
    if (filter === "image") return [];
    return filteredPosts.flatMap((post) =>
      post.media_items
        .filter((item) => item.media_type === "video" && itemMatchesView(item))
        .map((item) => ({ item, post }))
    );
  }, [filteredPosts, filter, itemMatchesView]);

  // Standalone photos across all platforms live in one shared grid; multi-image
  // albums/carousels stay grouped in their own blocks below.
  const { standalonePhotos, albumGroups: allAlbumGroups } = useMemo(
    () => partitionImagePosts(filteredPosts, filter, itemMatchesView),
    [filteredPosts, filter, itemMatchesView]
  );
  const albumGroups = useMemo(
    () => allAlbumGroups.slice(0, renderLimit),
    [allAlbumGroups, renderLimit]
  );
  const remainingCount = Math.max(0, allAlbumGroups.length - albumGroups.length);

  useEffect(() => {
    if (remainingCount <= 0) return;
    const sentinel = loadMorePostsRef.current;
    if (!sentinel || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setRenderLimit((limit) => Math.min(allAlbumGroups.length, limit + POST_PAGE_SIZE));
        }
      },
      { rootMargin: "400px" }
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [remainingCount, allAlbumGroups.length]);

  // Visual left-to-right, top-to-bottom order of rendered media cards for Shift+Click ranges.
  const visualOrderIds = useMemo(() => {
    const ids: string[] = [];
    for (const entry of allVideoEntries) {
      ids.push(entry.item.id);
    }
    for (const entry of standalonePhotos) {
      ids.push(entry.item.id);
    }
    for (const group of albumGroups) {
      const shown = expandedPostIds.has(group.post.id)
        ? group.items
        : group.items.slice(0, GROUP_MEDIA_PAGE_SIZE);
      for (const item of shown) {
        ids.push(item.id);
      }
    }
    return ids;
  }, [allVideoEntries, standalonePhotos, albumGroups, expandedPostIds]);

  const handleToggleMedia = useCallback(
    (itemId: string, shiftKey = false) => {
      onToggleMedia(itemId, { shiftKey, visualOrderIds });
    },
    [onToggleMedia, visualOrderIds]
  );

  const hasResults =
    allVideoEntries.length > 0 || standalonePhotos.length > 0 || albumGroups.length > 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-hairline bg-surface px-4 py-3">
        <div className="mr-auto flex flex-wrap items-center gap-2">
          {(
            [
              ["all", `All ${counts.media}`],
              ["image", `Images ${counts.images}`],
              ["video", `Videos ${counts.videos}`],
              ["album", `Albums ${counts.albums}`],
            ] as Array<[MediaFilter, string]>
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              onClick={() => onFilterChange(value)}
              className={`rounded-full border px-3 py-1 text-[11px] font-mono transition-colors ${
                filter === value
                  ? "border-accent/40 bg-accent/10 text-accent"
                  : "border-hairline text-muted hover:bg-raised hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
          <button
            type="button"
            onClick={onToggleShowNewOnly}
            aria-pressed={showNewOnly}
            className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[11px] font-mono transition-colors ${
              showNewOnly
                ? "border-accent/50 bg-accent/15 text-accent font-semibold"
                : "border-hairline text-muted hover:bg-raised hover:text-ink"
            }`}
            title={
              showNewOnly
                ? "Show all discovered media"
                : "Show only new items (hides already downloaded & skipped)"
            }
          >
            <Sparkles className="h-3 w-3" />
            <span>New only ({newCount})</span>
          </button>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-muted" />
            <input
              value={search}
              onChange={(event) => onSearchChange(event.target.value)}
              placeholder="Filter posts…"
              className="w-44 rounded-full border border-hairline bg-page py-1 pl-7 pr-3 font-mono text-[11px] text-ink placeholder-faint focus:border-accent focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={onToggleSkippedOnly}
            aria-pressed={skippedOnly}
            className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[11px] font-mono transition-colors ${
              skippedOnly
                ? "border-amber-500/50 bg-amber-500/15 text-amber-700 font-semibold dark:text-amber-300"
                : "border-hairline text-muted hover:bg-raised hover:text-ink"
            }`}
            title={
              skippedOnly
                ? "Showing only skipped items (click to show all)"
                : "Show only skipped media items"
            }
          >
            <EyeOff className="h-3 w-3" />
            <span>Skipped only ({skippedCount})</span>
          </button>
          {skippedCount > 0 && !skippedOnly && (
            <button
              type="button"
              onClick={onToggleHideSkipped}
              className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[11px] font-mono transition-colors ${
                hideSkipped
                  ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300"
                  : "border-hairline text-muted hover:bg-raised hover:text-ink"
              }`}
              title={hideSkipped ? "Show skipped items" : "Hide skipped items"}
            >
              <EyeOff className="h-3 w-3" />
              <span>{hideSkipped ? `Hidden skipped (${skippedCount})` : `Hide skipped`}</span>
            </button>
          )}
          <div className="inline-flex items-center gap-1">
            <button
              type="button"
              onClick={onToggleLongVideosOnly}
              aria-pressed={longVideosOnly}
              className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[11px] font-mono transition-colors ${
                longVideosOnly
                  ? "border-accent/50 bg-accent/15 text-accent font-semibold"
                  : "border-hairline text-muted hover:bg-raised hover:text-ink"
              }`}
              title={`Show only videos at least ${Math.round(longVideoMinSeconds / 60)} min long`}
            >
              <Clock className="h-3 w-3" />
              <span>Long videos ({longVideoCount})</span>
            </button>
            {longVideosOnly && (
              <select
                value={longVideoMinSeconds}
                onChange={(e) => onLongVideoMinSecondsChange(Number(e.target.value))}
                aria-label="Minimum video duration"
                className="rounded-full border border-accent/40 bg-page px-2 py-1 font-mono text-[10px] text-ink focus:border-accent focus:outline-none"
              >
                <option value={60}>&ge; 1m</option>
                <option value={120}>&ge; 2m</option>
                <option value={300}>&ge; 5m</option>
                <option value={600}>&ge; 10m</option>
                <option value={1200}>&ge; 20m</option>
              </select>
            )}
          </div>
          <div className="inline-flex items-center gap-1">
            <button
              type="button"
              onClick={onToggleLargeFilesOnly}
              aria-pressed={largeFilesOnly}
              className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[11px] font-mono transition-colors ${
                largeFilesOnly
                  ? "border-accent/50 bg-accent/15 text-accent font-semibold"
                  : "border-hairline text-muted hover:bg-raised hover:text-ink"
              }`}
              title={`Show only media at least ${largeFileMinMb} MB`}
            >
              <HardDrive className="h-3 w-3" />
              <span>Large files ({largeFileCount})</span>
            </button>
            {largeFilesOnly && (
              <>
                <select
                  value={largeFileMinMb}
                  onChange={(e) => onLargeFileMinMbChange(Number(e.target.value))}
                  aria-label="Minimum file size"
                  className="rounded-full border border-accent/40 bg-page px-2 py-1 font-mono text-[10px] text-ink focus:border-accent focus:outline-none"
                >
                  <option value={10}>&ge; 10 MB</option>
                  <option value={25}>&ge; 25 MB</option>
                  <option value={50}>&ge; 50 MB</option>
                  <option value={100}>&ge; 100 MB</option>
                  <option value={250}>&ge; 250 MB</option>
                </select>
                <button
                  type="button"
                  onClick={onToggleIncludeUnknownSize}
                  aria-pressed={includeUnknownSize}
                  className={`rounded-full border px-2.5 py-1 font-mono text-[10px] transition-colors ${
                    includeUnknownSize
                      ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300"
                      : "border-hairline text-muted hover:bg-raised hover:text-ink"
                  }`}
                  title="Include or exclude items whose file size is unknown"
                >
                  {includeUnknownSize ? "+ Unknown size" : "Exclude unknown size"}
                </button>
              </>
            )}
          </div>
          {hasActiveReviewFilter && (
            <button
              type="button"
              onClick={onClearFilters}
              className="inline-flex items-center gap-1 rounded-full border border-hairline bg-raised px-2.5 py-1 font-mono text-[10px] text-muted transition-colors hover:border-accent/40 hover:text-ink"
              title="Reset all active Scan Media filters"
            >
              <X className="h-3 w-3" />
              <span>Clear filters</span>
            </button>
          )}
          {focusedScanLabel && (
            <span className="rounded-full border border-accent/30 bg-accent/10 px-2.5 py-1 font-mono text-[10px] text-accent">
              showing: {focusedScanLabel}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
          <button type="button" onClick={onSelectAllVisible} className="text-ink/80 hover:text-accent">
            Select all
          </button>
          <button type="button" onClick={onSelectOnlyNew} className="inline-flex items-center gap-1 text-ink/80 hover:text-accent">
            <Sparkles className="h-3 w-3" />
            Select new ({newCount})
          </button>
          <span className="text-hairline">|</span>
          <button type="button" onClick={() => onSelectByType("image")} className="text-ink/80 hover:text-accent">
            Images
          </button>
          <button type="button" onClick={() => onSelectByType("video")} className="text-ink/80 hover:text-accent">
            Videos
          </button>
          <button type="button" onClick={onInvertSelection} className="text-ink/80 hover:text-accent">
            Invert
          </button>
          <button type="button" onClick={onClearSelection} className="text-ink/80 hover:text-accent">
            Clear
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/25 bg-accent/5 px-4 py-3">
        <div className="font-mono text-xs text-ink/80">
          <span className="text-accent font-semibold">{selected.size}</span> selected
          <span className="text-muted">
            {" "}
            · {visibleItems.length} showing
            {visibleItems.length !== counts.media ? ` of ${counts.media}` : ""} · {counts.posts} posts · {newCount} new
          </span>
          {runningCount > 0 && (
            <span className="ml-3 text-muted">
              discovering… {totalProgress.posts} posts / {totalProgress.media} media
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setThumbRefreshEpoch((e) => e + 1)}
            title="Retry and reload broken/unloaded thumbnails only without changing selections, skips, or filters"
            className={`flex cursor-pointer items-center gap-1.5 rounded-lg border px-3 py-2 text-sm font-medium transition-colors ${
              brokenThumbIds.size > 0
                ? "border-sky-500/40 bg-sky-500/10 text-sky-600 hover:bg-sky-500/20 dark:text-sky-400"
                : "border-hairline bg-surface text-ink hover:bg-raised"
            }`}
          >
            <RefreshCw className="h-4 w-4" />
            <span>
              {brokenThumbIds.size > 0
                ? `Reload Thumbnails (${brokenThumbIds.size})`
                : "Reload Thumbnails"}
            </span>
          </button>
          {selectedSkippedCount > 0 && (
            <button
              type="button"
              onClick={onUnskip}
              disabled={skipping}
              title="Remove skipped mark from selected items so they count as new again"
              className="flex cursor-pointer items-center gap-2 rounded-lg border border-hairline bg-surface px-3 py-2 text-sm font-medium text-ink transition-colors hover:bg-raised disabled:opacity-50"
            >
              <span>Unskip ({selectedSkippedCount})</span>
            </button>
          )}
          <button
            type="button"
            onClick={onSkip}
            disabled={selected.size === 0 || skipping}
            title="Skip selected items and record them in the folder library manifest"
            className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-sm font-medium transition-colors ${
              selected.size > 0 && !skipping
                ? "cursor-pointer border-amber-500/40 bg-amber-500/10 text-amber-700 hover:bg-amber-500/20 dark:text-amber-300"
                : "cursor-not-allowed border-hairline bg-raised text-faint"
            }`}
          >
            {skipping ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <EyeOff className="h-4 w-4" />
            )}
            <span>{skipping ? "Skipping…" : `Skip selected (${selected.size})`}</span>
          </button>
          <button
            type="button"
            onClick={onDownload}
            disabled={selected.size === 0 || downloading}
            className={`flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition-all ${
              selected.size > 0 && !downloading
                ? "cursor-pointer bg-accent text-on-accent shadow-md shadow-accent/25 hover:bg-accent-vivid"
                : "cursor-not-allowed border border-hairline bg-raised text-faint"
            }`}
          >
            {downloading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
            <span>{downloading ? "Queueing…" : `Download selected (${selected.size})`}</span>
          </button>
        </div>
      </div>

      {!hasResults && runningCount === 0 ? (
        <div className="rounded-xl border border-hairline bg-surface py-16 text-center">
          <Layers className="mx-auto h-8 w-8 stroke-1 text-muted" />
          <p className="mt-2 text-xs text-muted">
            {skippedOnly
              ? "No skipped items match your current filters."
              : longVideosOnly || largeFilesOnly
              ? "No discovered media match your duration/size review filters."
              : showNewOnly
              ? "All items in this scan are already downloaded or skipped."
              : "No media match this view yet."}
          </p>
          {hasActiveReviewFilter && (
            <button
              type="button"
              onClick={onClearFilters}
              className="mt-3 rounded-lg border border-hairline bg-raised px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-accent/40 hover:text-accent"
            >
              Clear filters
            </button>
          )}
        </div>
      ) : (
        <div className="space-y-3">
          {allVideoEntries.length > 0 && (
            <VideoShelf
              entries={allVideoEntries}
              totalCount={allVideoEntries.length}
              selected={selected}
              downloaded={downloaded}
              skipped={skipped}
              savedLinks={savedLinks}
              savedAvatars={savedAvatars}
              preferredResolution={preferredResolution}
              downloading={downloading}
              onToggleMedia={handleToggleMedia}
              onSaveLink={onSaveLink}
              onSelectVideos={() => onSelectByType("video")}
              onPreviewItem={onPreviewItem}
              thumbRefreshEpoch={thumbRefreshEpoch}
              onThumbStatusChange={handleThumbStatusChange}
            />
          )}

          {standalonePhotos.length > 0 && (
            <PhotoShelf
              entries={standalonePhotos}
              totalCount={standalonePhotos.length}
              selected={selected}
              downloaded={downloaded}
              skipped={skipped}
              savedLinks={savedLinks}
              savedAvatars={savedAvatars}
              preferredResolution={preferredResolution}
              downloading={downloading}
              onToggleMedia={handleToggleMedia}
              onSaveLink={onSaveLink}
              onSelectPhotos={() =>
                onSelectIds
                  ? onSelectIds(standalonePhotos.map((entry) => entry.item.id))
                  : onSelectByType("image")
              }
              onDownloadAll={() => onDownloadItems(standalonePhotos.map((entry) => entry.item))}
              onPreviewItem={onPreviewItem}
              thumbRefreshEpoch={thumbRefreshEpoch}
              onThumbStatusChange={handleThumbStatusChange}
            />
          )}

          {albumGroups.map(({ post, items }) => (
            <PostGroup
              key={post.id}
              post={post}
              visibleItems={items}
              filter="image"
              expanded={expandedPostIds.has(post.id)}
              onToggleExpand={toggleGroupExpanded}
              selected={selected}
              downloaded={downloaded}
              skipped={skipped}
              savedLinks={savedLinks}
              savedAvatars={savedAvatars}
              preferredResolution={preferredResolution}
              downloading={downloading}
              onToggleMedia={handleToggleMedia}
              onTogglePost={onTogglePost}
              onSaveLink={onSaveLink}
              onDownloadItems={onDownloadItems}
              onPreviewItem={onPreviewItem}
              thumbRefreshEpoch={thumbRefreshEpoch}
              onThumbStatusChange={handleThumbStatusChange}
            />
          ))}
        </div>
      )}

      {remainingCount > 0 && (
        <div ref={loadMorePostsRef} className="flex justify-center pt-2">
          <button
            type="button"
            onClick={() => setRenderLimit((limit) => limit + POST_PAGE_SIZE)}
            className="rounded-lg border border-hairline bg-surface px-4 py-2 text-xs font-medium text-muted transition-colors hover:border-accent/40 hover:text-ink"
          >
            Show {Math.min(POST_PAGE_SIZE, remainingCount)} more posts
            <span className="ml-1 text-faint">({remainingCount} remaining)</span>
          </button>
        </div>
      )}
    </div>
  );
}

const VideoShelf = memo(function VideoShelf({
  entries,
  totalCount,
  selected,
  downloaded,
  skipped,
  savedLinks,
  savedAvatars,
  preferredResolution,
  downloading,
  onToggleMedia,
  onSaveLink,
  onSelectVideos,
  onPreviewItem,
  thumbRefreshEpoch,
  onThumbStatusChange,
}: {
  entries: VideoEntry[];
  totalCount: number;
  selected: Set<string>;
  downloaded: Set<string>;
  skipped: Set<string>;
  savedLinks: Set<string>;
  savedAvatars?: Map<string, string>;
  preferredResolution?: string;
  downloading: boolean;
  onToggleMedia: (itemId: string, shiftKey?: boolean) => void;
  onSaveLink: (
    url: string,
    title: string,
    extra?: { author?: string | null; thumbnail_url?: string | null }
  ) => void;
  onSelectVideos: () => void;
  onPreviewItem?: (item: DiscoveredMediaItem) => void;
  thumbRefreshEpoch: number;
  onThumbStatusChange?: (itemId: string, broken: boolean) => void;
}) {
  const [videoLimit, setVideoLimit] = useState(VIDEO_PAGE_SIZE);

  useEffect(() => {
    if (entries.length === 0) {
      setVideoLimit(VIDEO_PAGE_SIZE);
    }
  }, [entries.length]);

  const shownVideos = useMemo(
    () => (entries.length > videoLimit ? entries.slice(0, videoLimit) : entries),
    [entries, videoLimit]
  );
  const remainingVideos = Math.max(0, entries.length - shownVideos.length);

  return (
    <section
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 240px" }}
      className="overflow-hidden rounded-xl border border-hairline bg-surface"
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-hairline px-3 py-2">
        <Film className="h-4 w-4 text-accent" />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-semibold text-ink">Videos</p>
          <p className="font-mono text-[10px] text-muted">
            {totalCount} video{totalCount === 1 ? "" : "s"} in one grid
          </p>
        </div>
        <button
          type="button"
          onClick={onSelectVideos}
          className="rounded border border-hairline px-2 py-1 font-mono text-[10px] text-muted transition-colors hover:bg-raised hover:text-ink"
        >
          Select all videos
        </button>
      </header>
      <div className="grid grid-cols-1 gap-3 p-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {shownVideos.map(({ item, post }, index) => {
          const chosen = chooseFormat(item, preferredResolution);
          const source = mainSourceFor(post, item);
          const thumb = avatarThumbFor(item);
          const isAvatarMatch = Boolean(
            source.url &&
              thumb &&
              savedLinks.has(source.url) &&
              savedAvatars?.get(source.url) === thumb
          );
          return (
            <MediaCard
              key={item.id}
              item={item}
              index={index}
              variant="video"
              caption={source.author || post.author || post.title}
              isSelected={selected.has(item.id)}
              wasDownloaded={isItemDownloaded(item, downloaded)}
              isSkipped={isItemSkipped(item, skipped)}
              chosenFormat={chosen}
              isLinkSaved={isAvatarMatch}
              sourceUrl={source.url || undefined}
              sourceTitle={source.title}
              sourceAuthor={source.author}
              avatarThumb={thumb}
              onToggleItem={onToggleMedia}
              onPreviewItem={onPreviewItem}
              onSaveLink={onSaveLink}
              thumbRefreshEpoch={thumbRefreshEpoch}
              onThumbStatusChange={onThumbStatusChange}
            />
          );
        })}
      </div>
      {remainingVideos > 0 && (
        <div className="flex flex-wrap items-center justify-center gap-3 border-t border-hairline px-3 py-2">
          <button
            type="button"
            onClick={() => setVideoLimit((limit) => limit + VIDEO_PAGE_SIZE)}
            className="font-mono text-[10px] text-muted transition-colors hover:text-accent"
          >
            Show {Math.min(VIDEO_PAGE_SIZE, remainingVideos)} more videos ({remainingVideos} remaining)
          </button>
          <button
            type="button"
            onClick={() => setVideoLimit(entries.length)}
            className="font-mono text-[10px] text-accent/80 transition-colors hover:text-accent"
          >
            Show all
          </button>
        </div>
      )}
      {downloading && (
        <div className="border-t border-hairline px-3 py-1.5 text-center font-mono text-[10px] text-muted">
          Queueing downloads…
        </div>
      )}
    </section>
  );
});

const PHOTO_PAGE_SIZE = 120;

const PhotoShelf = memo(function PhotoShelf({
  entries,
  totalCount,
  selected,
  downloaded,
  skipped,
  savedLinks,
  savedAvatars,
  preferredResolution,
  downloading,
  onToggleMedia,
  onSaveLink,
  onSelectPhotos,
  onDownloadAll,
  onPreviewItem,
  thumbRefreshEpoch,
  onThumbStatusChange,
}: {
  entries: ImageEntry[];
  totalCount: number;
  selected: Set<string>;
  downloaded: Set<string>;
  skipped: Set<string>;
  savedLinks: Set<string>;
  savedAvatars?: Map<string, string>;
  preferredResolution?: string;
  downloading: boolean;
  onToggleMedia: (itemId: string, shiftKey?: boolean) => void;
  onSaveLink: (
    url: string,
    title: string,
    extra?: { author?: string | null; thumbnail_url?: string | null }
  ) => void;
  onSelectPhotos: () => void;
  onDownloadAll: () => void;
  onPreviewItem?: (item: DiscoveredMediaItem) => void;
  thumbRefreshEpoch: number;
  onThumbStatusChange?: (itemId: string, broken: boolean) => void;
}) {
  const [photoLimit, setPhotoLimit] = useState(PHOTO_PAGE_SIZE);
  const shownPhotos = useMemo(
    () => (entries.length > photoLimit ? entries.slice(0, photoLimit) : entries),
    [entries, photoLimit]
  );
  const remainingPhotos = Math.max(0, entries.length - shownPhotos.length);

  return (
    <section
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 240px" }}
      className="overflow-hidden rounded-xl border border-hairline bg-surface"
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-hairline px-3 py-2">
        <ImageIcon className="h-4 w-4 text-accent" />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-semibold text-ink">Photos</p>
          <p className="font-mono text-[10px] text-muted">
            {totalCount} standalone photo{totalCount === 1 ? "" : "s"} in one grid
          </p>
        </div>
        <button
          type="button"
          onClick={onSelectPhotos}
          className="rounded border border-hairline px-2 py-1 font-mono text-[10px] text-muted transition-colors hover:bg-raised hover:text-ink"
        >
          Select all photos
        </button>
        <button
          type="button"
          onClick={onDownloadAll}
          disabled={downloading}
          className="rounded border border-hairline px-2 py-1 font-mono text-[10px] text-ink transition-colors hover:bg-raised disabled:opacity-50"
        >
          Download ({totalCount})
        </button>
      </header>
      <div className="grid grid-cols-2 gap-3 p-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
        {shownPhotos.map(({ item, post }, index) => {
          const chosen = chooseFormat(item, preferredResolution);
          const source = mainSourceFor(post, item);
          const thumb = avatarThumbFor(item);
          const isAvatarMatch = Boolean(
            source.url &&
              thumb &&
              savedLinks.has(source.url) &&
              savedAvatars?.get(source.url) === thumb
          );
          return (
            <MediaCard
              key={item.id}
              item={item}
              index={index}
              variant="image"
              caption={item.title || source.author || post.author || post.title}
              isSelected={selected.has(item.id)}
              wasDownloaded={isItemDownloaded(item, downloaded)}
              isSkipped={isItemSkipped(item, skipped)}
              chosenFormat={chosen}
              isLinkSaved={isAvatarMatch}
              sourceUrl={source.url || undefined}
              sourceTitle={source.title}
              sourceAuthor={source.author}
              avatarThumb={thumb}
              onToggleItem={onToggleMedia}
              onPreviewItem={onPreviewItem}
              onSaveLink={onSaveLink}
              thumbRefreshEpoch={thumbRefreshEpoch}
              onThumbStatusChange={onThumbStatusChange}
            />
          );
        })}
      </div>
      {remainingPhotos > 0 && (
        <div className="flex flex-wrap items-center justify-center gap-3 border-t border-hairline px-3 py-2">
          <button
            type="button"
            onClick={() => setPhotoLimit((limit) => limit + PHOTO_PAGE_SIZE)}
            className="font-mono text-[10px] text-muted transition-colors hover:text-accent"
          >
            Show {Math.min(PHOTO_PAGE_SIZE, remainingPhotos)} more photos ({remainingPhotos} remaining)
          </button>
          <button
            type="button"
            onClick={() => setPhotoLimit(entries.length)}
            className="font-mono text-[10px] text-accent/80 transition-colors hover:text-accent"
          >
            Show all
          </button>
        </div>
      )}
      {downloading && (
        <div className="border-t border-hairline px-3 py-1.5 text-center font-mono text-[10px] text-muted">
          Queueing downloads…
        </div>
      )}
    </section>
  );
});

const PostGroup = memo(function PostGroup({
  post,
  visibleItems,
  filter,
  expanded,
  onToggleExpand,
  selected,
  downloaded,
  skipped,
  savedLinks,
  savedAvatars,
  preferredResolution,
  downloading,
  onToggleMedia,
  onTogglePost,
  onSaveLink,
  onDownloadItems,
  onPreviewItem,
  thumbRefreshEpoch,
  onThumbStatusChange,
}: {
  post: PostWithScan;
  visibleItems?: DiscoveredMediaItem[];
  filter: MediaFilter;
  expanded: boolean;
  onToggleExpand: (postId: string) => void;
  selected: Set<string>;
  downloaded: Set<string>;
  skipped: Set<string>;
  savedLinks: Set<string>;
  savedAvatars?: Map<string, string>;
  preferredResolution?: string;
  downloading: boolean;
  onToggleMedia: (itemId: string, shiftKey?: boolean) => void;
  onTogglePost: (post: PostWithScan) => void;
  onSaveLink: (
    url: string,
    title: string,
    extra?: { author?: string | null; thumbnail_url?: string | null }
  ) => void;
  onDownloadItems: (items: DiscoveredMediaItem[]) => void;
  onPreviewItem?: (item: DiscoveredMediaItem) => void;
  thumbRefreshEpoch: number;
  onThumbStatusChange?: (itemId: string, broken: boolean) => void;
}) {
  const items = useMemo(
    () => visibleItems ?? visibleMedia(post, filter),
    [visibleItems, post, filter]
  );
  if (items.length === 0) return null;

  const shownItems = expanded ? items : items.slice(0, GROUP_MEDIA_PAGE_SIZE);
  const hiddenCount = Math.max(0, items.length - shownItems.length);
  const allSelected = items.every((item) => selected.has(item.id));
  const downloadableItems = items.filter((item) => !isItemSkipped(item, skipped));
  const images = items.filter((item) => item.media_type === "image").length;
  const videos = items.filter((item) => item.media_type === "video").length;
  const label = items.length > 1 ? "album" : "post";
  const heading = post.title || post.provider_post_id || `Untitled ${label}`;
  const source = mainSourceFor(post);
  const linkSaved = Boolean(source.url && savedLinks.has(source.url));
  const groupThumb =
    items.find((item) => item.thumbnail_url)?.thumbnail_url ||
    items.find((item) => item.media_type === "image")?.original_url ||
    items[0]?.original_url ||
    items
      .map((item) => {
        const extra = (item.metadata_extra || {}) as Record<string, unknown>;
        return typeof extra.author_avatar === "string" ? extra.author_avatar.trim() : "";
      })
      .find(Boolean) ||
    null;

  return (
    <section
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 240px" }}
      className="overflow-hidden rounded-xl border border-hairline bg-surface"
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-hairline px-3 py-2">
        <button
          type="button"
          onClick={() => onTogglePost(post)}
          aria-pressed={allSelected}
          aria-label={allSelected ? `Deselect this ${label}` : `Select this ${label}`}
          className={`rounded p-1 transition-colors ${
            allSelected ? "text-accent" : "text-muted hover:text-ink"
          }`}
        >
          {allSelected ? <CheckSquare className="h-4 w-4" /> : <Square className="h-4 w-4" />}
        </button>
        <div className="min-w-0 flex-1">
          <p className="truncate text-xs font-medium text-ink" title={heading}>
            {heading}
          </p>
          <p className="truncate font-mono text-[10px] text-muted">
            {source.author || post.author || "unknown"}
            {post.post_url ? ` · ${post.post_url}` : ""}
          </p>
        </div>
        <span className="rounded-full border border-hairline px-2 py-0.5 font-mono text-[10px] text-muted">
          {label} · {items.length}
          {images > 0 ? ` · ${images} img` : ""}
          {videos > 0 ? ` · ${videos} vid` : ""}
        </span>
        {source.url && (
          <button
            type="button"
            onClick={() =>
              onSaveLink(source.url, source.title, {
                author: source.author,
                thumbnail_url: groupThumb,
              })
            }
            title={
              linkSaved
                ? "Update Saved Source avatar using this post's thumbnail"
                : "Save main user/source URL to Saved Sources"
            }
            className={`inline-flex items-center gap-1 rounded border px-2 py-1 font-mono text-[10px] transition-colors ${
              linkSaved
                ? "border-accent/40 bg-accent/10 text-accent"
                : "border-hairline text-muted hover:bg-raised hover:text-ink"
            }`}
          >
            <Bookmark className={`h-3 w-3 ${linkSaved ? "fill-current" : ""}`} />
            {linkSaved ? "Saved source" : "Save source"}
          </button>
        )}
        <button
          type="button"
          onClick={() => onDownloadItems(downloadableItems)}
          disabled={downloading || downloadableItems.length === 0}
          className="inline-flex items-center gap-1 rounded border border-accent/30 bg-accent/10 px-2 py-1 font-mono text-[10px] text-accent transition-colors hover:bg-accent/20 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Download className="h-3 w-3" />
          {downloadableItems.length > 1
            ? `Download ${label} (${downloadableItems.length})`
            : downloadableItems.length === 1
            ? "Download"
            : "All skipped"}
        </button>
      </header>

      <div className="grid grid-cols-2 gap-3 p-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
        {shownItems.map((item, index) => {
          const chosen = chooseFormat(item, preferredResolution);
          const itemSource = mainSourceFor(post, item);
          const itemThumb = avatarThumbFor(item);
          const isAvatarMatch = Boolean(
            itemSource.url &&
              itemThumb &&
              savedLinks.has(itemSource.url) &&
              savedAvatars?.get(itemSource.url) === itemThumb
          );
          return (
            <MediaCard
              key={item.id}
              item={item}
              index={index}
              isSelected={selected.has(item.id)}
              wasDownloaded={isItemDownloaded(item, downloaded)}
              isSkipped={isItemSkipped(item, skipped)}
              chosenFormat={chosen}
              isLinkSaved={isAvatarMatch}
              sourceUrl={itemSource.url || undefined}
              sourceTitle={itemSource.title}
              sourceAuthor={itemSource.author}
              avatarThumb={itemThumb}
              onToggleItem={onToggleMedia}
              onPreviewItem={onPreviewItem}
              onSaveLink={itemSource.url && itemThumb ? onSaveLink : undefined}
              thumbRefreshEpoch={thumbRefreshEpoch}
              onThumbStatusChange={onThumbStatusChange}
            />
          );
        })}
      </div>

      {hiddenCount > 0 && (
        <div className="border-t border-hairline px-3 py-2 text-center">
          <button
            type="button"
            onClick={() => onToggleExpand(post.id)}
            className="font-mono text-[10px] text-muted hover:text-accent"
          >
            Show {hiddenCount} more in this {label}
          </button>
        </div>
      )}
      {expanded && items.length > GROUP_MEDIA_PAGE_SIZE && (
        <div className="border-t border-hairline px-3 py-2 text-center">
          <button
            type="button"
            onClick={() => onToggleExpand(post.id)}
            className="font-mono text-[10px] text-muted hover:text-accent"
          >
            Collapse to {GROUP_MEDIA_PAGE_SIZE}
          </button>
        </div>
      )}
    </section>
  );
});

function formatDuration(seconds?: number | null): string | null {
  if (!seconds || seconds <= 0) return null;
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return minutes > 0 ? `${minutes}:${String(rest).padStart(2, "0")}` : `0:${String(rest).padStart(2, "0")}`;
}

const MediaCard = memo(function MediaCard({
  item,
  index,
  variant = "image",
  caption,
  isSelected,
  wasDownloaded,
  isSkipped,
  chosenFormat,
  isLinkSaved = false,
  sourceUrl,
  sourceTitle,
  sourceAuthor,
  avatarThumb,
  onToggleItem,
  onPreviewItem,
  onSaveLink,
  thumbRefreshEpoch = 0,
  onThumbStatusChange,
}: {
  item: DiscoveredMediaItem;
  index: number;
  variant?: "video" | "image";
  caption?: string | null;
  isSelected: boolean;
  wasDownloaded: boolean;
  isSkipped: boolean;
  chosenFormat: ReturnType<typeof chooseFormat>;
  isLinkSaved?: boolean;
  sourceUrl?: string;
  sourceTitle?: string;
  sourceAuthor?: string | null;
  avatarThumb?: string | null;
  onToggleItem: (itemId: string, shiftKey?: boolean) => void;
  onPreviewItem?: (item: DiscoveredMediaItem) => void;
  onSaveLink?: (
    url: string,
    title: string,
    extra?: { author?: string | null; thumbnail_url?: string | null }
  ) => void;
  thumbRefreshEpoch?: number;
  onThumbStatusChange?: (itemId: string, broken: boolean) => void;
}) {
  const displaySize = chosenFormat?.filesize_bytes ?? item.filesize_bytes;
  const displayRes = chosenFormat?.resolution || null;
  const duration = formatDuration(item.duration_seconds);
  return (
    <div
      style={{ contain: "layout style paint" }}
      className={`group overflow-hidden rounded-lg border bg-surface transition-colors select-none ${
        isSelected ? "border-accent ring-1 ring-accent/40" : "border-hairline"
      }`}
    >
      <div
        onMouseDown={(e) => {
          if (e.shiftKey) e.preventDefault();
        }}
        onClick={(e) => {
          if (e.shiftKey) {
            e.preventDefault();
            e.stopPropagation();
            onToggleItem(item.id, true);
            return;
          }
          onPreviewItem?.(item);
        }}
        className={`relative bg-raised ${variant === "video" ? "aspect-video" : "aspect-square"} ${
          onPreviewItem ? "cursor-pointer" : ""
        }`}
      >
        <ScanThumbnailImage
          item={item}
          refreshEpoch={thumbRefreshEpoch}
          onStatusChange={onThumbStatusChange}
        />
        {onPreviewItem && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/35 opacity-0 transition-opacity group-hover:opacity-100">
            <span className="flex h-9 w-9 items-center justify-center rounded-full bg-accent text-on-accent shadow-lg">
              {item.media_type === "video" ? (
                <Play className="ml-0.5 h-4 w-4 fill-current" />
              ) : (
                <Eye className="h-4 w-4" />
              )}
            </span>
          </div>
        )}
        <button
          type="button"
          onMouseDown={(e) => {
            if (e.shiftKey) e.preventDefault();
          }}
          onClick={(e) => {
            e.stopPropagation();
            onToggleItem(item.id, e.shiftKey);
          }}
          className="absolute left-1.5 top-1.5 z-10 rounded bg-black/75 p-1 text-white/90 transition-colors hover:bg-accent hover:text-on-accent"
          aria-label={isSelected ? "Deselect item" : "Select item"}
          aria-pressed={isSelected}
          title="Click to select, Shift+Click for range selection"
        >
          {isSelected ? <CheckSquare className="h-3.5 w-3.5" /> : <Square className="h-3.5 w-3.5" />}
        </button>
        {onSaveLink && sourceUrl && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onSaveLink(sourceUrl, sourceTitle || sourceUrl, {
                author: sourceAuthor,
                thumbnail_url: avatarThumb,
              });
            }}
            className={`absolute right-1.5 top-1.5 z-10 rounded p-1 transition-colors ${
              isLinkSaved
                ? "bg-accent text-on-accent"
                : "bg-black/70 text-white/75 hover:bg-accent hover:text-on-accent"
            }`}
            aria-label={isLinkSaved ? "Selected as Saved Source avatar" : "Save main user URL with this pic as avatar"}
            title={
              isLinkSaved
                ? "Currently used as this source's Saved Source avatar"
                : "Save user source and set this pic as its avatar"
            }
          >
            <Bookmark className={`h-3.5 w-3.5 ${isLinkSaved ? "fill-current" : ""}`} />
          </button>
        )}
        <span className="absolute bottom-1.5 right-1.5 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[9px] uppercase text-white/85">
          {item.media_type}
          {displayRes ? ` · ${displayRes}` : ""}
          {duration ? ` · ${duration}` : ""}
        </span>
        {(wasDownloaded || isSkipped) && (
          <span
            className={`absolute bottom-1.5 left-1.5 rounded px-1.5 py-0.5 font-mono text-[9px] text-white ${
              isSkipped ? "bg-amber-600/90" : "bg-emerald-600/90"
            }`}
          >
            {isSkipped ? "skipped" : "downloaded"}
          </span>
        )}
      </div>
      <div className="space-y-1 px-2 py-1.5">
        <p className="truncate font-mono text-[10px] text-ink" title={item.title || item.original_url}>
          {variant === "video" ? "" : `#${index + 1} `}
          {item.title || item.extension?.toUpperCase() || `Item ${index + 1}`}
        </p>
        <div className="flex items-center justify-between font-mono text-[10px] text-muted">
          <span className="truncate pr-1">{caption || ""}</span>
          <span
            className="shrink-0"
            title={
              displaySize
                ? chosenFormat
                  ? "Size for selected quality setting"
                  : undefined
                : "File size metadata unavailable from source"
            }
          >
            {displaySize ? formatBytes(displaySize) : "Size unknown"}
          </span>
        </div>
      </div>
    </div>
  );
});
