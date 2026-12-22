import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, CheckSquare, Layers, Loader2, RefreshCw, Sparkles, Trash2, X } from "lucide-react";
import type {
  DiscoveredMediaItem,
  SavedSourceRecord,
  ScanOptionsPayload,
  ScanPost,
  SourceAlbumRule,
} from "../../../../desktop/shared/types";
import {
  AlbumDestinationModal,
  type AlbumDestinationDecision,
  type AlbumDestinationPromptEntry,
} from "./AlbumDestinationModal";
import { JobStatusList } from "./JobStatusList";
import { PostBrowser } from "./PostBrowser";
import { ScanErrorPanel } from "./ScanErrorPanel";
import { ScanSourceForm } from "./ScanSourceForm";
import { explainDownloadFailure, explainStartFailure } from "./errors";
import type {
  BulkScanViewProps,
  JobEntry,
  MediaFilter,
  ScanErrorInfo,
} from "./types";
import { isItemSkipped, itemKeys } from "./types";
import {
  createInitialScanWorkspaceState,
  type PersistentScanWorkspaceState,
} from "./selectionUtils";
import { useScanSelection } from "./useScanSelection";
import {
  canonicalAlbumKey,
  chooseFormat,
  countPosts,
  decodePercentText,
  filterPosts,
  formatScanSourceLabel,
  isAlbumSourceUrl,
  orderItemsOldestFirst,
  parseUrls,
  platformLabelForUrl,
  suggestAlbumFolderName,
} from "./utils";

/**
 * Bulk-first discovery workspace.
 */
export function BulkScanView({
  scanJobs,
  prefillUrl,
  onPrefillConsumed,
  onDownloadStarted,
  onOpenSettings,
  onOpenExternal,
  workspaceState,
  onWorkspaceStateChange,
  onPreviewItem,
}: BulkScanViewProps) {
  const {
    allPosts,
    activeJobs,
    runningJobs,
    totalProgress,
    stats,
    autoQueue,
    starting,
    start,
    stopSequentialQueue,
    dismissAutoQueue,
    cancel,
    removeJob,
    refreshStats,
    markItemsStatus,
  } = scanJobs;

  const [fallbackWorkspace, setFallbackWorkspace] = useState<PersistentScanWorkspaceState>(
    createInitialScanWorkspaceState
  );
  const workspace = workspaceState ?? fallbackWorkspace;
  const setWorkspace = onWorkspaceStateChange ?? setFallbackWorkspace;
  const [deletingAll, setDeletingAll] = useState(false);

  const {
    filter,
    search,
    focusedJobId,
    hideSkipped,
    showNewOnly,
    skippedOnly,
    longVideosOnly,
    longVideoMinSeconds,
    largeFilesOnly,
    largeFileMinMb,
    includeUnknownSize,
  } = workspace;

  const setFilter = useCallback(
    (next: MediaFilter) => setWorkspace((prev) => ({ ...prev, filter: next })),
    [setWorkspace]
  );
  const setSearch = useCallback(
    (next: string) => setWorkspace((prev) => ({ ...prev, search: next })),
    [setWorkspace]
  );
  const setFocusedJobId = useCallback(
    (next: string | null | ((prev: string | null) => string | null)) =>
      setWorkspace((prev) => ({
        ...prev,
        focusedJobId: typeof next === "function" ? next(prev.focusedJobId) : next,
      })),
    [setWorkspace]
  );
  const toggleHideSkipped = useCallback(
    () =>
      setWorkspace((prev) => ({
        ...prev,
        hideSkipped: !prev.hideSkipped,
        skippedOnly: !prev.hideSkipped ? false : prev.skippedOnly,
      })),
    [setWorkspace]
  );
  const toggleShowNewOnly = useCallback(
    () =>
      setWorkspace((prev) => ({
        ...prev,
        showNewOnly: !prev.showNewOnly,
        skippedOnly: !prev.showNewOnly ? false : prev.skippedOnly,
      })),
    [setWorkspace]
  );
  const toggleSkippedOnly = useCallback(
    () =>
      setWorkspace((prev) => {
        const next = !prev.skippedOnly;
        return {
          ...prev,
          skippedOnly: next,
          showNewOnly: next ? false : prev.showNewOnly,
          hideSkipped: next ? false : prev.hideSkipped,
        };
      }),
    [setWorkspace]
  );
  const toggleLongVideosOnly = useCallback(
    () =>
      setWorkspace((prev) => ({
        ...prev,
        longVideosOnly: !prev.longVideosOnly,
      })),
    [setWorkspace]
  );
  const setLongVideoMinSeconds = useCallback(
    (seconds: number) =>
      setWorkspace((prev) => ({
        ...prev,
        longVideoMinSeconds: Math.max(1, Math.round(seconds)),
      })),
    [setWorkspace]
  );
  const toggleLargeFilesOnly = useCallback(
    () =>
      setWorkspace((prev) => ({
        ...prev,
        largeFilesOnly: !prev.largeFilesOnly,
      })),
    [setWorkspace]
  );
  const setLargeFileMinMb = useCallback(
    (mb: number) =>
      setWorkspace((prev) => ({
        ...prev,
        largeFileMinMb: Math.max(1, Math.round(mb)),
      })),
    [setWorkspace]
  );
  const toggleIncludeUnknownSize = useCallback(
    () =>
      setWorkspace((prev) => ({
        ...prev,
        includeUnknownSize: !prev.includeUnknownSize,
      })),
    [setWorkspace]
  );
  const clearReviewFilters = useCallback(
    () =>
      setWorkspace((prev) => ({
        ...prev,
        filter: "all",
        search: "",
        hideSkipped: false,
        showNewOnly: false,
        skippedOnly: false,
        longVideosOnly: false,
        largeFilesOnly: false,
        includeUnknownSize: false,
      })),
    [setWorkspace]
  );

  const selectionControl = useMemo(
    () => ({
      selectedById: workspace.selectedById,
      anchorByScope: workspace.anchorByScope,
      onSelectionStateChange: (
        updater: (prev: {
          selectedById: Record<string, string>;
          anchorByScope: Record<string, string | null>;
        }) => {
          selectedById: Record<string, string>;
          anchorByScope: Record<string, string | null>;
        }
      ) => {
        setWorkspace((prev) => {
          const updated = updater({
            selectedById: prev.selectedById,
            anchorByScope: prev.anchorByScope,
          });
          return {
            ...prev,
            selectedById: updated.selectedById,
            anchorByScope: updated.anchorByScope,
          };
        });
      },
    }),
    [workspace.selectedById, workspace.anchorByScope, setWorkspace]
  );

  const [input, setInput] = useState<string>("");
  const [error, setError] = useState<ScanErrorInfo | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [maxPosts, setMaxPosts] = useState<string>("");
  const [maxMedia, setMaxMedia] = useState<string>("");
  const [includeImages, setIncludeImages] = useState<boolean>(true);
  const [includeVideos, setIncludeVideos] = useState<boolean>(true);
  const [onlyNew, setOnlyNew] = useState<boolean>(false);
  const [downloading, setDownloading] = useState<boolean>(false);
  const [showOptions, setShowOptions] = useState<boolean>(false);
  const [dragging, setDragging] = useState<boolean>(false);
  const [completedTaskKeys, setCompletedTaskKeys] = useState<Set<string>>(new Set());
  const [skipping, setSkipping] = useState<boolean>(false);
  const [bookmarking, setBookmarking] = useState<boolean>(false);
  const [savedLinks, setSavedLinks] = useState<Set<string>>(new Set());
  const [savedAvatars, setSavedAvatars] = useState<Map<string, string>>(new Map());
  const [savedTitles, setSavedTitles] = useState<Map<string, string>>(new Map());
  const [preferredResolution, setPreferredResolution] = useState<string>("1080p");
  const [refreshingStats, setRefreshingStats] = useState<boolean>(false);
  const [savingUrls, setSavingUrls] = useState<Set<string>>(new Set());
  const [sourceAlbumRules, setSourceAlbumRules] = useState<Record<string, SourceAlbumRule>>({});
  const [albumPrompt, setAlbumPrompt] = useState<{
    entries: AlbumDestinationPromptEntry[];
    items: DiscoveredMediaItem[];
    skippedExcluded: number;
    clearOnConfirm: boolean;
  } | null>(null);
  const [savingAlbumRules, setSavingAlbumRules] = useState<boolean>(false);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    void (async () => {
      try {
        const res = await window.api?.getSourceAlbumRules?.();
        if (res?.rules && typeof res.rules === "object") {
          setSourceAlbumRules(res.rules);
        }
      } catch {
        // ignore if unavailable
      }
    })();
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        const prefs = await window.api?.getPreferences?.();
        if (prefs && typeof prefs.default_video_resolution === "string") {
          setPreferredResolution(prefs.default_video_resolution);
        }
      } catch {
        // keep default
      }
    })();
  }, []);

  useEffect(() => {
    if (!prefillUrl) return;
    setInput(prefillUrl);
    onPrefillConsumed?.();
    requestAnimationFrame(() => inputRef.current?.focus());
  }, [prefillUrl, onPrefillConsumed]);

  const refreshDownloaded = useCallback(async () => {
    // Live library_status on scanned items is the authoritative source of truth
    // (derived straight from xakumedia-library.json on disk). Clearing the
    // optimistic in-session completion overlay ensures deleted files never stay
    // stuck with a stale "downloaded" badge from historical download_tasks rows.
    setCompletedTaskKeys(new Set());
  }, []);

  useEffect(() => {
    let libraryRefreshTimer: number | null = null;
    const offDownload = window.api?.onDownloadCompleted?.((completedTask) => {
      const item = completedTask?.media_item;
      if (!item) {
        return;
      }
      markItemsStatus([item], "downloaded");
      const keys = itemKeys(item);
      if (keys.length === 0) return;
      setCompletedTaskKeys((prev) => {
        if (keys.every((k) => prev.has(k))) return prev;
        const next = new Set(prev);
        keys.forEach((k) => next.add(k));
        return next;
      });
    });
    const offLibrary = window.api?.onLibraryChanged?.(() => {
      if (libraryRefreshTimer !== null) {
        window.clearTimeout(libraryRefreshTimer);
      }
      libraryRefreshTimer = window.setTimeout(() => {
        libraryRefreshTimer = null;
        void refreshDownloaded();
      }, 650);
    });
    return () => {
      if (libraryRefreshTimer !== null) {
        window.clearTimeout(libraryRefreshTimer);
      }
      offDownload?.();
      offLibrary?.();
    };
  }, [markItemsStatus, refreshDownloaded]);

  // Derive downloaded and skipped badges directly from live library_status + completed tasks
  // so tab switching never loses completed/skipped state and unskipping clears immediately.
  const downloaded = useMemo(() => {
    const next = new Set<string>(completedTaskKeys);
    for (const post of allPosts) {
      for (const item of post.media_items) {
        if (item.library_status === "downloaded") {
          itemKeys(item).forEach((key) => next.add(key));
        }
      }
    }
    return next;
  }, [allPosts, completedTaskKeys]);

  const skipped = useMemo(() => {
    const next = new Set<string>();
    for (const post of allPosts) {
      for (const item of post.media_items) {
        if (item.library_status === "skipped") {
          itemKeys(item).forEach((key) => next.add(key));
        }
      }
    }
    return next;
  }, [allPosts]);

  const refreshSavedLinks = useCallback(async () => {
    try {
      const result = await window.api?.getSavedSources?.();
      if (result) {
        const links = new Set<string>();
        const avatars = new Map<string, string>();
        const titles = new Map<string, string>();
        for (const source of result.sources || []) {
          const cleanUrl = source.url.replace(/\/+$/, "");
          links.add(source.url);
          links.add(cleanUrl);
          if (source.thumbnail_url) {
            avatars.set(source.url, source.thumbnail_url);
            avatars.set(cleanUrl, source.thumbnail_url);
          }
          if (source.title) {
            titles.set(source.url, source.title);
            titles.set(cleanUrl, source.title);
          }
        }
        setSavedLinks(links);
        setSavedAvatars(avatars);
        setSavedTitles(titles);
      }
    } catch {
      // Non-fatal; Save buttons simply start unset.
    }
  }, []);

  useEffect(() => {
    void refreshSavedLinks();
  }, [refreshSavedLinks]);

  const emitSourceUpdated = useCallback((source?: SavedSourceRecord | null) => {
    if (!source) return;
    window.dispatchEvent(new CustomEvent("xakumedia:source-updated", { detail: source }));
  }, []);

  const saveScanLink = async (
    url: string,
    title: string,
    extra?: { author?: string | null; thumbnail_url?: string | null }
  ) => {
    if (!window.api?.saveSource) {
      setError({
        title: "Save link unavailable",
        summary: "The desktop bridge is not available.",
        steps: ["Run the desktop app instead of the browser preview."],
        actions: [],
      });
      return;
    }
    setError(null);
    if (extra?.thumbnail_url) {
      const optimisticThumb = extra.thumbnail_url;
      setSavedAvatars((prev) => {
        const next = new Map(prev);
        next.set(url, optimisticThumb);
        return next;
      });
    }
    try {
      const alreadySaved = savedLinks.has(url);
      const res = await window.api.saveSource({
        url,
        title: title || url,
        author: extra?.author || undefined,
        thumbnail_url: extra?.thumbnail_url || undefined,
      });
      const canonicalUrl = res?.source?.url || url;
      setSavedLinks((prev) => {
        const next = new Set(prev);
        next.add(url);
        next.add(canonicalUrl);
        return next;
      });
      const savedThumb = res?.source?.thumbnail_url || extra?.thumbnail_url;
      if (savedThumb) {
        setSavedAvatars((prev) => {
          const next = new Map(prev);
          next.set(url, savedThumb);
          next.set(canonicalUrl, savedThumb);
          return next;
        });
      }
      const savedTitle = res?.source?.title || title;
      if (savedTitle) {
        setSavedTitles((prev) => {
          const next = new Map(prev);
          next.set(url, savedTitle);
          next.set(canonicalUrl, savedTitle);
          return next;
        });
      }
      emitSourceUpdated(res?.source);
      setNotice(
        alreadySaved && extra?.thumbnail_url
          ? `Updated profile avatar for ${res?.source?.title || title || canonicalUrl} in Saved Sources.`
          : `Saved source link: ${canonicalUrl}`
      );
    } catch (err) {
      setError(explainStartFailure(err));
    }
  };

  const detectedUrls = useMemo(() => parseUrls(input), [input]);
  const filteredPosts = useMemo(
    () => filterPosts(allPosts, filter, search, focusedJobId),
    [allPosts, filter, search, focusedJobId]
  );
  const counts = useMemo(() => countPosts(filteredPosts), [filteredPosts]);
  const focusedScanLabel = useMemo(() => {
    if (!focusedJobId) return null;
    const job = activeJobs.find((entry) => entry.snapshot.job_id === focusedJobId);
    if (!job) return null;
    return formatScanSourceLabel(job.snapshot.url, {
      savedTitle:
        savedTitles.get(job.snapshot.url) ??
        savedTitles.get(job.snapshot.url.replace(/\/+$/, "")),
      classified: job.snapshot.classified_url,
      posts: job.posts,
    });
  }, [activeJobs, focusedJobId, savedTitles]);

  const {
    selected,
    selectedItems,
    toggleMedia,
    togglePost,
    selectAllVisible,
    selectOnlyNew,
    clearSelection,
    selectByType,
    selectIds,
    invertSelection,
    pruneJobSelection,
  } = useScanSelection(
    allPosts,
    filteredPosts,
    filter,
    downloaded,
    skipped,
    showNewOnly,
    hideSkipped,
    focusedJobId,
    selectionControl,
    {
      skippedOnly,
      longVideosOnly,
      longVideoMinSeconds,
      largeFilesOnly,
      largeFileMinMb,
      includeUnknownSize,
      preferredResolution,
    }
  );

  const isUsableAvatarCandidate = (candidate?: string | null): candidate is string => {
    if (!candidate) return false;
    const lower = candidate.trim().toLowerCase();
    if (!lower) return false;
    if (/\/(?:avatar|posts|photos|videos|reels|likes|reposts)\/?$/.test(lower)) return false;
    if (/tiktok\.com\/@[^/]+\/?$/.test(lower)) return false;
    return true;
  };

  const pickSourceDetailsFromPosts = (url: string, posts: ScanPost[]) => {
    const cleanAuthor = (raw?: string | null) => {
      const trimmed = decodePercentText(raw).trim().replace(/^@/, "");
      if (!trimmed || ["gallery", "unknown", "none", "user"].includes(trimmed.toLowerCase())) {
        return null;
      }
      return trimmed;
    };

    const inferredAuthor = (() => {
      for (const post of posts) {
        const a = cleanAuthor(post.author);
        if (a) return a;
        for (const item of post.media_items) {
          const ia = cleanAuthor(item.author);
          if (ia) return ia;
        }
      }
      try {
        const parsedUrl = new URL(url);
        const seg = parsedUrl.pathname.split("/").filter(Boolean)[0];
        if (seg?.toLowerCase() === "profile.php") {
          const pid = parsedUrl.searchParams.get("id")?.trim();
          if (pid) return pid;
        }
        if (
          seg &&
          !["watch", "playlist", "shorts", "reel", "reels", "p", "explore", "profile.php", "story.php"].includes(
            seg.toLowerCase()
          )
        ) {
          return cleanAuthor(seg);
        }
      } catch {
        // ignore invalid url
      }
      return null;
    })();

    let thumbnailUrl: string | undefined;
    // 1. Prefer discovered media thumbnail (video cover or photo thumbnail)
    for (const post of posts) {
      for (const item of post.media_items) {
        if (isUsableAvatarCandidate(item.thumbnail_url)) {
          thumbnailUrl = item.thumbnail_url;
          break;
        }
      }
      if (thumbnailUrl) break;
    }
    // 2. Fallback to image original_url (gallery-dl albums often omit thumbnail_url)
    if (!thumbnailUrl) {
      for (const post of posts) {
        for (const item of post.media_items) {
          if (item.media_type === "image" && isUsableAvatarCandidate(item.original_url)) {
            thumbnailUrl = item.original_url;
            break;
          }
        }
        if (thumbnailUrl) break;
      }
    }
    // 3. Fallback to extractor profile avatar when media items have no thumbnail
    if (!thumbnailUrl) {
      for (const post of posts) {
        for (const item of post.media_items) {
          const extra = (item.metadata_extra || {}) as Record<string, unknown>;
          const authorAvatar =
            typeof extra.author_avatar === "string" ? extra.author_avatar.trim() : "";
          if (isUsableAvatarCandidate(authorAvatar)) {
            thumbnailUrl = authorAvatar;
            break;
          }
        }
        if (thumbnailUrl) break;
      }
    }
    // 4. Fallback to first video's stream URL (SourceAvatar renders a <video> poster)
    if (!thumbnailUrl) {
      for (const post of posts) {
        for (const item of post.media_items) {
          if (item.media_type === "video" && isUsableAvatarCandidate(item.original_url)) {
            thumbnailUrl = item.original_url;
            break;
          }
        }
        if (thumbnailUrl) break;
      }
    }

    let host = url;
    try {
      host = new URL(url).hostname.replace(/^www\./, "");
    } catch {
      // keep raw url
    }
    const title = inferredAuthor
      ? /^\d+$/.test(inferredAuthor)
        ? inferredAuthor
        : `@${inferredAuthor}`
      : host;
    return {
      title,
      author: inferredAuthor || undefined,
      thumbnail_url: thumbnailUrl,
    };
  };

  const saveScanJobSource = async (entry: JobEntry) => {
    const url = entry.snapshot.url;
    if (!window.api?.saveSource) return;
    setSavingUrls((prev) => new Set(prev).add(url));
    try {
      const jobPosts =
        entry.posts.length > 0
          ? entry.posts
          : allPosts.filter((p) => p._job_id === entry.snapshot.job_id || p.source_url === url);
      const details = pickSourceDetailsFromPosts(url, jobPosts);
      await saveScanLink(url, details.title, {
        author: details.author,
        thumbnail_url: details.thumbnail_url,
      });
    } finally {
      setSavingUrls((prev) => {
        const next = new Set(prev);
        next.delete(url);
        return next;
      });
    }
  };

  const bookmarkInput = async () => {
    const urls = parseUrls(input);
    if (urls.length === 0) {
      setError({
        title: "Nothing to bookmark",
        summary: "Paste a valid http(s) URL first.",
        steps: ["Enter a profile, channel, playlist, gallery, or media URL."],
        actions: [],
      });
      return;
    }
    if (!window.api?.saveSource) {
      setError({
        title: "Bookmark unavailable",
        summary: "The desktop bridge is not available.",
        steps: [],
        actions: [],
      });
      return;
    }
    setBookmarking(true);
    setError(null);
    try {
      let saved = 0;
      for (const url of urls) {
        const matchingJob = activeJobs.find((j) => j.snapshot.url === url);
        const relatedPosts = matchingJob?.posts?.length
          ? matchingJob.posts
          : allPosts.filter((p) => p.source_url === url || p.post_url === url);
        const details = pickSourceDetailsFromPosts(url, relatedPosts);
        const res = await window.api.saveSource({
          url,
          title: details.title,
          author: details.author,
          thumbnail_url: details.thumbnail_url,
        });
        const canonicalUrl = res?.source?.url || url;
        setSavedLinks((prev) => {
          const next = new Set(prev);
          next.add(url);
          next.add(canonicalUrl);
          return next;
        });
        const savedThumb = res?.source?.thumbnail_url || details.thumbnail_url;
        if (savedThumb) {
          setSavedAvatars((prev) => {
            const next = new Map(prev);
            next.set(url, savedThumb);
            next.set(canonicalUrl, savedThumb);
            return next;
          });
        }
        emitSourceUpdated(res?.source);
        saved += 1;
      }
      setNotice(`Bookmarked ${saved} link${saved === 1 ? "" : "s"}.`);
    } catch (err) {
      setError(explainStartFailure(err));
    } finally {
      setBookmarking(false);
    }
  };

  const startScans = async () => {
    const urls = parseUrls(input);
    if (urls.length === 0) {
      setError({
        title: "Add at least one URL",
        summary: "Paste one http(s) link per line, or drop links into the box.",
        steps: [
          "Example: https://www.youtube.com/@channel/videos",
          "Direct image/video links must end with .jpg, .png, .mp4, and similar.",
        ],
        actions: [],
      });
      return;
    }

    const options: ScanOptionsPayload = {
      include_images: includeImages,
      include_videos: includeVideos,
      only_new: onlyNew,
    };
    const parsedMaxPosts = Number.parseInt(maxPosts, 10);
    const parsedMaxMedia = Number.parseInt(maxMedia, 10);
    if (!Number.isNaN(parsedMaxPosts) && parsedMaxPosts > 0) options.max_posts = parsedMaxPosts;
    if (!Number.isNaN(parsedMaxMedia) && parsedMaxMedia > 0) options.max_media = parsedMaxMedia;

    setError(null);
    setNotice(null);
    try {
      const { started, failures } = await start(urls, options);
      if (failures.length > 0) {
        const base = explainStartFailure(failures.join("\n"));
        setError({
          ...base,
          title: started > 0 ? "Some sources could not start" : base.title,
          summary: failures.join("\n"),
        });
      }
      if (started > 0) {
        setInput("");
        setNotice(
          `Started ${started} scan${started === 1 ? "" : "s"}. Results stream in as posts are found.`
        );
      }
    } catch (err) {
      setError(explainStartFailure(err));
    }
  };

  const cancelJob = async (jobId: string) => {
    try {
      await cancel(jobId);
    } catch (err) {
      setError(explainStartFailure(err));
    }
  };

  const deleteScan = async (job: JobEntry) => {
    const scanId = job.snapshot.scan_id ?? null;
    const jobId = job.snapshot.job_id;
    try {
      if (window.api?.deleteScan) {
        await window.api.deleteScan({ job_id: jobId, scan_id: scanId });
      } else if (scanId && window.api?.clearScanHistory) {
        await window.api.clearScanHistory(scanId);
      }
      removeJob(jobId);
      pruneJobSelection(jobId);
      if (focusedJobId === jobId) setFocusedJobId(null);
      refreshStats();
      setNotice("Scan removed from Scan Media (entry retained in Scan History).");
    } catch (err) {
      setError(explainStartFailure(err));
    }
  };

  const deleteAllScans = async (jobsToDelete: JobEntry[], dismissQueueAfter = false) => {
    const targets = jobsToDelete.filter(
      (entry) => entry.snapshot.status !== "running" && entry.snapshot.status !== "queued"
    );
    if (targets.length === 0) {
      if (dismissQueueAfter) dismissAutoQueue();
      return;
    }
    setDeletingAll(true);
    setError(null);
    try {
      await Promise.allSettled(
        targets.map(async (job) => {
          const scanId = job.snapshot.scan_id ?? null;
          const jobId = job.snapshot.job_id;
          if (window.api?.deleteScan) {
            await window.api.deleteScan({ job_id: jobId, scan_id: scanId });
          } else if (scanId && window.api?.clearScanHistory) {
            await window.api.clearScanHistory(scanId);
          }
        })
      );
      const removedIds = new Set<string>();
      for (const job of targets) {
        const jobId = job.snapshot.job_id;
        removedIds.add(jobId);
        removeJob(jobId);
        pruneJobSelection(jobId);
      }
      if (focusedJobId && removedIds.has(focusedJobId)) {
        setFocusedJobId(null);
      }
      if (dismissQueueAfter) {
        dismissAutoQueue();
      }
      refreshStats();
      setNotice(
        `Removed ${targets.length} scan${targets.length === 1 ? "" : "s"} from Scan Media (entries retained in Scan History).`
      );
    } catch (err) {
      setError(explainStartFailure(err));
    } finally {
      setDeletingAll(false);
    }
  };

  const scanJobUrlByItemId = useMemo(() => {
    const jobUrls = new Map<string, string>();
    for (const job of activeJobs) {
      if (job.snapshot.job_id && job.snapshot.url) {
        jobUrls.set(job.snapshot.job_id, job.snapshot.url);
      }
    }
    const map = new Map<string, string>();
    for (const post of allPosts) {
      const parentUrl = (jobUrls.get(post._job_id) || post.source_url || "").trim();
      for (const item of post.media_items || []) {
        if (item.id) {
          map.set(item.id, parentUrl || (item.source_url || "").trim());
        }
      }
    }
    return map;
  }, [activeJobs, allPosts]);

  const applyAlbumRulesToItems = useCallback(
    (
      items: DiscoveredMediaItem[],
      rulesOverride?: Record<string, SourceAlbumRule>
    ): DiscoveredMediaItem[] => {
      const rules = rulesOverride ?? sourceAlbumRules;
      return items.map((item) => {
        if (item.metadata_extra?.album_folder) return item;
        const scanUrl = (scanJobUrlByItemId.get(item.id) || item.source_url || "").trim();
        // When scanning a user/profile URL, always route downloads into the creator root
        // (Images/Videos) even if an individual post inside that scan is an album.
        if (!scanUrl || !isAlbumSourceUrl(scanUrl, [item])) {
          if (item.metadata_extra?.album_mode === "direct") return item;
          return {
            ...item,
            metadata_extra: {
              ...(item.metadata_extra || {}),
              album_mode: "direct",
            },
          };
        }
        const key = canonicalAlbumKey(scanUrl);
        const rule = key ? rules[key] : undefined;
        if (rule && rule.mode === "album" && rule.name) {
          return {
            ...item,
            metadata_extra: {
              ...(item.metadata_extra || {}),
              album_folder: rule.name,
            },
          };
        }
        return item;
      });
    },
    [scanJobUrlByItemId, sourceAlbumRules]
  );

  const enqueueResolvedItems = async (
    activeItems: DiscoveredMediaItem[],
    skippedExcluded: number,
    rulesOverride?: Record<string, SourceAlbumRule>
  ): Promise<boolean> => {
    if (!window.api?.startBatchDownload) return false;
    setDownloading(true);
    setError(null);
    setNotice(null);
    try {
      const routedItems = applyAlbumRulesToItems(activeItems, rulesOverride);
      const orderedItems = orderItemsOldestFirst(routedItems);
      const payload = orderedItems.map((item) => ({
        media_item: item,
        selected_format: chooseFormat(item, preferredResolution),
      }));
      const result = await window.api.startBatchDownload(payload);
      setNotice(
        `Queued ${result.tasks.length} download${result.tasks.length === 1 ? "" : "s"}${
          skippedExcluded > 0 ? ` (${skippedExcluded} skipped excluded)` : ""
        }.`
      );
      onDownloadStarted?.();
      return true;
    } catch (err) {
      setError(explainDownloadFailure(err));
      return false;
    } finally {
      setDownloading(false);
    }
  };

  const queueDownloadItems = async (
    items: DiscoveredMediaItem[],
    clearOnConfirm = false
  ): Promise<boolean> => {
    if (!window.api?.startBatchDownload) {
      setError({
        title: "Downloader unavailable",
        summary: "The desktop bridge is not available in this environment.",
        steps: ["Run the desktop app instead of the browser preview."],
        actions: [],
      });
      return false;
    }
    if (items.length === 0) return false;

    const downloadable = items.filter(
      (item) => (item.available_formats?.length ?? 0) > 0 || Boolean(item.original_url)
    );
    if (downloadable.length === 0) {
      setError({
        title: "Nothing to download",
        summary: "The selected items have no media URL or format information.",
        steps: ["Rescan the source to refresh media links."],
        actions: [],
      });
      return false;
    }

    const activeItems = downloadable.filter((item) => !isItemSkipped(item, skipped));
    const skippedExcluded = downloadable.length - activeItems.length;
    if (activeItems.length === 0) {
      setNotice(
        "Skipped items were excluded from download and remain recorded in the folder manifest. Unskip them first if you want to download them."
      );
      return false;
    }

    // Prompt for an album subfolder ONLY when the scan job URL itself is an
    // album/gallery/playlist. User-profile scans always save to the creator root.
    const unconfiguredByKey = new Map<string, AlbumDestinationPromptEntry>();
    if (window.api?.setSourceAlbumRule) {
      const itemsByScanUrl = new Map<string, DiscoveredMediaItem[]>();
      for (const item of activeItems) {
        const scanUrl = (scanJobUrlByItemId.get(item.id) || item.source_url || "").trim();
        if (!scanUrl) continue;
        const list = itemsByScanUrl.get(scanUrl) || [];
        list.push(item);
        itemsByScanUrl.set(scanUrl, list);
      }

      for (const [scanUrl, srcItems] of itemsByScanUrl.entries()) {
        if (srcItems.every((it) => Boolean(it.metadata_extra?.album_folder))) continue;
        if (!isAlbumSourceUrl(scanUrl, srcItems)) continue;
        const key = canonicalAlbumKey(scanUrl);
        if (!key || sourceAlbumRules[key]) continue;
        const existing = unconfiguredByKey.get(key);
        const countToAdd = srcItems.filter((it) => !it.metadata_extra?.album_folder).length;
        if (existing) {
          existing.itemCount += countToAdd;
        } else {
          const postTitle = allPosts.find((p) => p.source_url === scanUrl)?.title;
          unconfiguredByKey.set(key, {
            key,
            sourceUrl: scanUrl,
            platformLabel: platformLabelForUrl(scanUrl),
            userLabel: srcItems[0]?.author || "media",
            suggestedName: suggestAlbumFolderName(scanUrl, postTitle),
            itemCount: countToAdd,
          });
        }
      }
    }

    if (unconfiguredByKey.size > 0) {
      setAlbumPrompt({
        entries: Array.from(unconfiguredByKey.values()),
        items: activeItems,
        skippedExcluded,
        clearOnConfirm,
      });
      return false;
    }

    return enqueueResolvedItems(activeItems, skippedExcluded);
  };

  const handleConfirmAlbumPrompt = async (decisions: AlbumDestinationDecision[]) => {
    if (!albumPrompt) return;
    setSavingAlbumRules(true);
    try {
      const updatedRules: Record<string, SourceAlbumRule> = { ...sourceAlbumRules };
      for (const d of decisions) {
        const res = await window.api?.setSourceAlbumRule?.(
          d.sourceUrl,
          d.mode,
          d.mode === "album" ? d.name : undefined
        );
        const savedKey = res?.key || d.key;
        updatedRules[savedKey] = res?.rule ?? { mode: d.mode, name: d.name };
        updatedRules[d.key] = updatedRules[savedKey];
      }
      setSourceAlbumRules(updatedRules);
      const pending = albumPrompt;
      setAlbumPrompt(null);
      const queued = await enqueueResolvedItems(
        pending.items,
        pending.skippedExcluded,
        updatedRules
      );
      if (queued && pending.clearOnConfirm) {
        clearSelection();
      }
    } catch (err) {
      setError(explainDownloadFailure(err));
    } finally {
      setSavingAlbumRules(false);
    }
  };

  const downloadSelected = async () => {
    if (selectedItems.length === 0) return;
    const queued = await queueDownloadItems(selectedItems, true);
    if (queued) clearSelection();
  };

  const skipSelected = async () => {
    if (selectedItems.length === 0) return;
    if (!window.api?.skipMediaItems) {
      setError({
        title: "Skip unavailable",
        summary: "The desktop bridge is not available in this environment.",
        steps: ["Run the desktop app instead of the browser preview."],
        actions: [],
      });
      return;
    }
    setSkipping(true);
    setError(null);
    setNotice(null);
    try {
      const routedToSkip = applyAlbumRulesToItems(selectedItems);
      const result = await window.api.skipMediaItems(routedToSkip);
      markItemsStatus(selectedItems, "skipped");
      setNotice(
        `Skipped ${result.count} item${result.count === 1 ? "" : "s"}; they will not show as new again.`
      );
      clearSelection();
    } catch (err) {
      setError(explainDownloadFailure(err));
    } finally {
      setSkipping(false);
    }
  };

  const unskipSelected = async () => {
    const toUnskip = selectedItems.filter((item) =>
      itemKeys(item).some((key) => skipped.has(key))
    );
    if (toUnskip.length === 0) return;
    if (!window.api?.unskipMediaItems) return;
    setSkipping(true);
    setError(null);
    setNotice(null);
    try {
      const routedToUnskip = applyAlbumRulesToItems(toUnskip);
      const result = await window.api.unskipMediaItems(routedToUnskip);
      markItemsStatus(toUnskip, null);
      setNotice(
        `Restored ${result.count} item${result.count === 1 ? "" : "s"} as new.`
      );
      clearSelection();
    } catch (err) {
      setError(explainDownloadFailure(err));
    } finally {
      setSkipping(false);
    }
  };

  const toggleSingleSkip = async (item: DiscoveredMediaItem): Promise<boolean> => {
    const currentlySkipped = isItemSkipped(item, skipped);
    const routed = applyAlbumRulesToItems([item]);
    if (currentlySkipped) {
      if (!window.api?.unskipMediaItems) return false;
      await window.api.unskipMediaItems(routed);
      markItemsStatus([item], null);
      setNotice("Restored item as new.");
      return false;
    }
    if (!window.api?.skipMediaItems) return false;
    await window.api.skipMediaItems(routed);
    markItemsStatus([item], "skipped");
    setNotice("Marked item as skipped; it will not show as new again.");
    return true;
  };

  const handleRefreshScanView = async () => {
    setRefreshingStats(true);
    try {
      await Promise.all([refreshStats(), refreshDownloaded(), refreshSavedLinks()]);
    } finally {
      setRefreshingStats(false);
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-ink">Scan Sources</h1>
          <p className="mt-1 text-sm text-muted">
            Paste a profile, channel, playlist, gallery, or direct media URL. Results appear as a
            gallery grid you can select and download in bulk.
          </p>
        </div>
        {stats && (
          <div
            className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-muted"
            title={stats.root_dir ? `Counted from xakumedia-library.json in ${stats.root_dir}` : undefined}
          >
            <span className="rounded-full border border-hairline bg-surface px-2.5 py-1">
              {stats.users ?? 0} {(stats.users ?? 0) === 1 ? "folder" : "folders"}
            </span>
            <span className="rounded-full border border-hairline bg-surface px-2.5 py-1">
              {stats.images} images
            </span>
            <span className="rounded-full border border-hairline bg-surface px-2.5 py-1">
              {stats.videos} videos
            </span>
            {(stats.skipped ?? 0) > 0 && (
              <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-amber-700 dark:text-amber-300">
                {stats.skipped} skipped
              </span>
            )}
            <button
              type="button"
              onClick={() => void handleRefreshScanView()}
              disabled={refreshingStats}
              title="Refresh image & video counts from Settings download folder"
              className="inline-flex items-center gap-1 rounded-full border border-hairline bg-surface px-2.5 py-1 text-muted transition-colors hover:bg-raised hover:text-ink disabled:opacity-50"
            >
              <RefreshCw className={`h-3 w-3 ${refreshingStats ? "animate-spin" : ""}`} />
              <span>Refresh</span>
            </button>
          </div>
        )}
      </div>

      <ScanSourceForm
        input={input}
        onInputChange={setInput}
        inputRef={inputRef}
        detectedCount={detectedUrls.length}
        starting={starting}
        bookmarking={bookmarking}
        dragging={dragging}
        onDragStateChange={setDragging}
        onStart={() => void startScans()}
        onBookmark={() => void bookmarkInput()}
        showOptions={showOptions}
        onToggleOptions={() => setShowOptions((value) => !value)}
        maxPosts={maxPosts}
        maxMedia={maxMedia}
        includeImages={includeImages}
        includeVideos={includeVideos}
        onlyNew={onlyNew}
        onMaxPostsChange={setMaxPosts}
        onMaxMediaChange={setMaxMedia}
        onIncludeImagesChange={setIncludeImages}
        onIncludeVideosChange={setIncludeVideos}
        onOnlyNewChange={setOnlyNew}
      />

      {autoQueue && (
        <div
          className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4 text-xs font-mono ${
            autoQueue.active
              ? "border-accent/40 bg-accent/10 text-ink"
              : autoQueue.stoppedReason === "session_halted" || autoQueue.failures.length > 0
                ? "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200"
                : "border-emerald-500/30 bg-emerald-500/10 text-emerald-800 dark:text-emerald-200"
          }`}
        >
          <div className="flex min-w-0 items-center gap-2.5">
            {autoQueue.active ? (
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-accent" />
            ) : (
              <Sparkles className="h-4 w-4 shrink-0 text-accent" />
            )}
            <div className="min-w-0">
              {autoQueue.active ? (
                <span>
                  <strong className="font-bold">
                    Auto Rescan ({Math.min(autoQueue.currentIndex + 1, autoQueue.total)}/{autoQueue.total})
                  </strong>
                  {" · "}Scanning{" "}
                  <span className="font-semibold text-accent">
                    {autoQueue.currentTarget?.title || autoQueue.currentTarget?.url}
                  </span>
                  {" · "}Only new posts (videos, photos, stories)
                </span>
              ) : (
                <span>
                  <strong className="font-bold">
                    {autoQueue.stoppedReason === "cancelled"
                      ? "Auto Rescan stopped"
                      : autoQueue.stoppedReason === "session_halted"
                        ? "Auto Rescan halted for session safety"
                        : "Auto Rescan completed"}
                  </strong>
                  {" · "}Scanned {autoQueue.completedCount}/{autoQueue.total} favorites (only new items)
                  {autoQueue.failures.length > 0 && ` · ${autoQueue.failures.length} failed`}
                </span>
              )}
            </div>
          </div>
          {autoQueue.active ? (
            <button
              type="button"
              onClick={() => void stopSequentialQueue()}
              className="shrink-0 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-1.5 text-[11px] font-semibold text-red-600 transition-colors hover:bg-red-500/20 dark:text-red-300"
            >
              Stop Queue
            </button>
          ) : (
            <div className="flex shrink-0 items-center gap-2">
              {activeJobs.some(
                (j) => j.snapshot.status !== "running" && j.snapshot.status !== "queued"
              ) && (
                <button
                  type="button"
                  onClick={() => void deleteAllScans(activeJobs, true)}
                  disabled={deletingAll}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-red-500/35 bg-red-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-red-600 transition-colors hover:bg-red-500/20 disabled:opacity-50 dark:text-red-300"
                  title="Delete all finished scan cards from Scan Media (retained in Scan History)"
                >
                  {deletingAll ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                  Delete all scans
                </button>
              )}
              <button
                type="button"
                onClick={dismissAutoQueue}
                aria-label="Dismiss auto rescan summary"
                className="shrink-0 p-1 text-muted hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          )}
        </div>
      )}

      {error && (
        <ScanErrorPanel
          info={error}
          onDismiss={() => setError(null)}
          onOpenSettings={onOpenSettings}
          onOpenExternal={onOpenExternal}
        />
      )}

      {notice && (
        <div className="flex items-start gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-4 text-emerald-700 dark:text-emerald-300">
          <CheckSquare className="mt-0.5 h-4 w-4 shrink-0" />
          <div className="min-w-0 flex-1 text-xs">{notice}</div>
          <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss notice">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      <JobStatusList
        jobs={activeJobs}
        focusedJobId={focusedJobId}
        savedLinks={savedLinks}
        savedTitles={savedTitles}
        savingUrls={savingUrls}
        deletingAll={deletingAll}
        onCancel={(jobId) => void cancelJob(jobId)}
        onFocus={(jobId) => setFocusedJobId((prev) => (prev === jobId ? null : jobId))}
        onShowAll={() => setFocusedJobId(null)}
        onSaveSource={(job) => void saveScanJobSource(job)}
        onDelete={(job) => void deleteScan(job)}
        onDeleteAll={(jobsToDelete) => void deleteAllScans(jobsToDelete)}
        onOpenSettings={onOpenSettings}
        onOpenExternal={onOpenExternal}
      />

      {(allPosts.length > 0 || runningJobs.length > 0) && (
        <PostBrowser
          filteredPosts={filteredPosts}
          counts={counts}
          selected={selected}
          downloaded={downloaded}
          skipped={skipped}
          savedLinks={savedLinks}
          savedAvatars={savedAvatars}
          runningCount={runningJobs.length}
          totalProgress={totalProgress}
          filter={filter}
          search={search}
          downloading={downloading}
          focusedScanLabel={focusedScanLabel}
          preferredResolution={preferredResolution}
          onFilterChange={setFilter}
          onSearchChange={setSearch}
          onToggleMedia={toggleMedia}
          onTogglePost={(post) => togglePost(post, filter)}
          onSaveLink={(url, title, extra) => void saveScanLink(url, title, extra)}
          onDownloadItems={(items) => void queueDownloadItems(items)}
          onSelectAllVisible={selectAllVisible}
          onSelectOnlyNew={selectOnlyNew}
          onSelectByType={selectByType}
          onSelectIds={selectIds}
          onInvertSelection={invertSelection}
          onClearSelection={clearSelection}
          onDownload={() => void downloadSelected()}
          onSkip={() => void skipSelected()}
          onUnskip={() => void unskipSelected()}
          skipping={skipping}
          hideSkipped={hideSkipped}
          onToggleHideSkipped={toggleHideSkipped}
          showNewOnly={showNewOnly}
          onToggleShowNewOnly={toggleShowNewOnly}
          skippedOnly={skippedOnly}
          onToggleSkippedOnly={toggleSkippedOnly}
          longVideosOnly={longVideosOnly}
          longVideoMinSeconds={longVideoMinSeconds}
          onToggleLongVideosOnly={toggleLongVideosOnly}
          onLongVideoMinSecondsChange={setLongVideoMinSeconds}
          largeFilesOnly={largeFilesOnly}
          largeFileMinMb={largeFileMinMb}
          includeUnknownSize={includeUnknownSize}
          onToggleLargeFilesOnly={toggleLargeFilesOnly}
          onLargeFileMinMbChange={setLargeFileMinMb}
          onToggleIncludeUnknownSize={toggleIncludeUnknownSize}
          onClearFilters={clearReviewFilters}
          onPreviewItem={(item) =>
            onPreviewItem?.(item, {
              isSkipped: isItemSkipped(item, skipped),
              onToggleSkip: () => toggleSingleSkip(item),
            })
          }
        />
      )}

      {allPosts.length === 0 && runningJobs.length === 0 && !starting && (
        <div className="rounded-xl border border-hairline bg-surface py-16 text-center">
          <Layers className="mx-auto h-10 w-10 stroke-1 text-muted" />
          <h3 className="mt-3 text-sm font-semibold text-ink">No media discovered yet</h3>
          <p className="mx-auto mt-1 max-w-md text-xs text-muted">
            Start with a channel, playlist, or profile URL. Results stream in and show as a gallery
            you can filter, select (all or only new), and download.
          </p>
          <p className="mx-auto mt-3 flex max-w-md items-center justify-center gap-1.5 text-[11px] text-muted">
            <AlertCircle className="h-3 w-3" />
            If a site returns nothing, the error card explains whether cookies are required.
          </p>
        </div>
      )}
      {albumPrompt && (
        <AlbumDestinationModal
          entries={albumPrompt.entries}
          busy={savingAlbumRules}
          onCancel={() => setAlbumPrompt(null)}
          onConfirm={(decisions) => void handleConfirmAlbumPrompt(decisions)}
        />
      )}
    </div>
  );
}
