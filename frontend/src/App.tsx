import React, { useEffect, useMemo, useState, useRef } from "react";
import {
  Search,
  FolderArchive,
  Download,
  Bookmark,
  Heart,
  History,
  Settings,
  ExternalLink,
  Film,
  Image as ImageIcon,
  AlertCircle,
  CheckCircle2,
  Loader2,
  Sparkles,
  Layers,
  Trash2,
  RefreshCw,
  Eye,
  EyeOff,
  FolderOpen,
  XCircle,
  RotateCcw,
  Play,
  ZoomIn,
  ZoomOut,
  RotateCw,
  X,
  FileJson,
  Copy,
  Check,
  Music,
  Pause,
  CheckSquare,
  Square,
  SlidersHorizontal,
  Gauge,
  ChevronLeft,
  ChevronRight,
  Sun,
  Moon,
} from "lucide-react";
import type {
  AppUpdateCheckResult,
  ClassifyUrlResult,
  DiscoveredMediaItem,
  DownloadQueueStateResult,
  DownloadTaskRecord,
  FFmpegInfoResult,
  MediaFormatInfoPayload,
  ProgressUpdatePayload,
  PythonBridgeStatus,
  PythonPingResult,
  ScanHistoryRecord,
  SystemInfo,
  ExportMetadataResult,
  RecoverySummary,
} from "../../desktop/shared/types";
import { SettingsView } from "./components/SettingsView";
import { SavedSourcesView } from "./components/SavedSourcesView";
import { DownloadLibraryView } from "./components/DownloadLibraryView";
import { SmartCollectionsView } from "./components/smart-collections/SmartCollectionsView";
import { BulkScanView } from "./components/bulk-scan/BulkScanView";
import { useScanJobs } from "./components/bulk-scan/useScanJobs";
import {
  createInitialScanWorkspaceState,
  type PersistentScanWorkspaceState,
} from "./components/bulk-scan/selectionUtils";
import { chooseFormat, orderItemsOldestFirst } from "./components/bulk-scan/utils";
import { useDesktopTheme } from "./desktop/theme";
import { shouldShowUpdateButton } from "./desktop/updateUtils";
import { RELEASE_CONFIG } from "./landing/downloadConfig";

const ACTIVE_TASK_STATUSES = new Set<string>([
  "queued",
  "scanning",
  "connecting",
  "waiting_for_response",
  "downloading",
  "retry_scheduled",
  "stalled",
  "verifying",
  "finalizing",
  "merging",
]);

function isTaskActive(status: string): boolean {
  return ACTIVE_TASK_STATUSES.has(status);
}

function formatTaskStatusLabel(status: string): string {
  switch (status) {
    case "waiting_for_response":
      return "Waiting";
    case "retry_scheduled":
      return "Retrying";
    default:
      return status.replace(/_/g, " ");
  }
}

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<string>("scan");
  const [settingsSection, setSettingsSection] = useState<"cookies" | undefined>(undefined);
  const [scanPrefillUrl, setScanPrefillUrl] = useState<string>("");
  const scanJobs = useScanJobs();
  const [scanWorkspaceState, setScanWorkspaceState] = useState<PersistentScanWorkspaceState>(
    createInitialScanWorkspaceState
  );
  const mainScrollRef = useRef<HTMLDivElement>(null);
  const scanScrollTopRef = useRef<number>(0);

  const openExternal = (url: string) => {
    if (window.api?.openExternalUrl) {
      void window.api.openExternalUrl(url);
      return;
    }
    window.open(url, "_blank", "noopener,noreferrer");
  };

  useEffect(() => {
    if (activeTab !== "settings") setSettingsSection(undefined);
    if (activeTab === "scan") {
      const targetTop = scanScrollTopRef.current;
      requestAnimationFrame(() => {
        if (mainScrollRef.current) {
          mainScrollRef.current.scrollTop = targetTop;
        }
      });
    }
  }, [activeTab]);
  const { preference: themePreference, resolved: resolvedTheme, setPreference: setThemePreference } =
    useDesktopTheme();
  const [ipcStatus, setIpcStatus] = useState<string>("Checking IPC...");
  const [systemInfo, setSystemInfo] = useState<SystemInfo | null>(null);
  const [updateInfo, setUpdateInfo] = useState<AppUpdateCheckResult | null>(null);
  const [checkingUpdates, setCheckingUpdates] = useState<boolean>(false);
  const [updateModalOpen, setUpdateModalOpen] = useState<boolean>(false);
  const [dismissedUpdateVersion, setDismissedUpdateVersion] = useState<string | null>(null);
  const [pythonStatus, setPythonStatus] = useState<PythonBridgeStatus | null>(null);
  const [pythonPing, setPythonPing] = useState<PythonPingResult | null>(null);
  const [pythonLatency, setPythonLatency] = useState<number | null>(null);
  const [ffmpegInfo, setFfmpegInfo] = useState<FFmpegInfoResult | null>(null);
  const [preferredResolution, setPreferredResolution] = useState<string>("1080p");
  const [isPinging, setIsPinging] = useState<boolean>(false);
  const [urlInput, setUrlInput] = useState<string>("");
  const [isScanning, setIsScanning] = useState<boolean>(false);
  const [scanResult, setScanResult] = useState<ClassifyUrlResult | null>(null);
  const [selectedFormat, setSelectedFormat] = useState<MediaFormatInfoPayload | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);
  const [savedSourceStatus, setSavedSourceStatus] = useState<{ message: string; isError?: boolean } | null>(null);

  // SQLite Persistence State (Scan History)

  // Media Preview & Lightbox State
  const [previewModal, setPreviewModal] = useState<{
    isOpen: boolean;
    mediaItem: DiscoveredMediaItem | null;
    localPath?: string | null;
    streamUrl: string | null;
    previewError: string | null;
    fallbackCandidates?: Array<{ url: string; headers?: Record<string, string> }>;
    candidateIndex?: number;
    preparingFallback?: boolean;
    fallbackTriedLocal?: boolean;
    isSkipped?: boolean;
    skipBusy?: boolean;
    onToggleSkip?: () => Promise<boolean>;
    mode: "player" | "lightbox";
    zoom: number;
    rotation: number;
  }>({
    isOpen: false,
    mediaItem: null,
    localPath: null,
    streamUrl: null,
    previewError: null,
    fallbackCandidates: [],
    candidateIndex: 0,
    preparingFallback: false,
    fallbackTriedLocal: false,
    mode: "lightbox",
    zoom: 1,
    rotation: 0,
  });
  const previewRequestSeqRef = useRef<number>(0);
  const mediaPlayerRef = useRef<HTMLVideoElement | HTMLAudioElement | null>(null);
  const fetchTasksInFlightRef = useRef<boolean>(false);
  const [playbackSpeed, setPlaybackSpeed] = useState<number>(1.0);

  // Metadata Export Modal State
  const [exportModal, setExportModal] = useState<{
    isOpen: boolean;
    mediaItem: DiscoveredMediaItem | null;
    metadata: ExportMetadataResult | null;
    loading: boolean;
    copied: boolean;
  }>({
    isOpen: false,
    mediaItem: null,
    metadata: null,
    loading: false,
    copied: false,
  });

  // Safe Deletion Confirmation State
  const [deleteConfirm, setDeleteConfirm] = useState<{
    isOpen: boolean;
    mediaItem: DiscoveredMediaItem | null;
    localPath?: string | null;
    deleteDiskFile: boolean;
    loading: boolean;
  }>({
    isOpen: false,
    mediaItem: null,
    localPath: null,
    deleteDiskFile: true,
    loading: false,
  });

  const [scanHistory, setScanHistory] = useState<ScanHistoryRecord[]>([]);
  const [scanHistoryLoading, setScanHistoryLoading] = useState<boolean>(false);
  const [selectedScanDetail, setSelectedScanDetail] = useState<{
    scan: ScanHistoryRecord;
    items: DiscoveredMediaItem[];
    loading: boolean;
  } | null>(null);

  // Download Manager State
  const [downloadTasks, setDownloadTasks] = useState<DownloadTaskRecord[]>([]);
  const [downloadTasksLoading, setDownloadTasksLoading] = useState<boolean>(false);
  const [downloadFilter, setDownloadFilter] = useState<"all" | "active" | "paused" | "completed" | "failed">("all");
  const [downloadingIds, setDownloadingIds] = useState<Set<string>>(new Set());
  const [activeTaskCount, setActiveTaskCount] = useState<number>(0);
  const [concurrency, setConcurrency] = useState<number>(3);
  const [speedLimitKbps, setSpeedLimitKbps] = useState<number>(0);
  const [queueState, setQueueState] = useState<DownloadQueueStateResult | null>(null);
  const [batchDownloading, setBatchDownloading] = useState<boolean>(false);
  const [selectedGalleryIds, setSelectedGalleryIds] = useState<Set<string>>(new Set());
  const [recoveryBanner, setRecoveryBanner] = useState<RecoverySummary | null>(null);
  const [isRecovering, setIsRecovering] = useState<boolean>(false);
  const [retryingAll, setRetryingAll] = useState<boolean>(false);
  const strictFailedCount = useMemo(
    () => downloadTasks.filter((t) => t.status === "failed").length,
    [downloadTasks]
  );

  // Performance & Windowing State (Milestone 21)
  const [galleryPage, setGalleryPage] = useState<number>(1);
  const [queuePage, setQueuePage] = useState<number>(1);

  const formatBytes = (bytes?: number | null): string => {
    if (!bytes) return "Unknown size";
    const units = ["B", "KB", "MB", "GB"];
    let size = bytes;
    let unitIndex = 0;
    while (size >= 1024 && unitIndex < units.length - 1) {
      size /= 1024;
      unitIndex++;
    }
    return `${size.toFixed(1)} ${units[unitIndex]}`;
  };

  const formatSpeed = (bytesSec?: number | null): string => {
    if (!bytesSec || bytesSec <= 0) return "0 B/s";
    return `${formatBytes(bytesSec)}/s`;
  };

  const formatEta = (seconds?: number | null): string => {
    if (seconds === undefined || seconds === null || seconds < 0) return "—";
    if (seconds < 60) return `${Math.round(seconds)}s`;
    const mins = Math.floor(seconds / 60);
    const secs = Math.round(seconds % 60);
    return `${mins}m ${secs}s`;
  };

  const pickPlayableRemoteCandidates = (
    item: DiscoveredMediaItem
  ): Array<{ url: string; headers?: Record<string, string> }> => {
    const formats = item.available_formats || [];
    const defaultHeaders = formats.find((f) => f.http_headers)?.http_headers;
    const dedupe = (list: Array<{ url: string; headers?: Record<string, string> }>) => {
      const seen = new Set<string>();
      const out: Array<{ url: string; headers?: Record<string, string> }> = [];
      for (const entry of list) {
        const clean = (entry.url || "").trim();
        if (!clean || seen.has(clean)) continue;
        seen.add(clean);
        out.push({ url: clean, headers: entry.headers || defaultHeaders });
      }
      return out;
    };

    if (item.media_type === "image") {
      return dedupe([
        { url: item.original_url || "", headers: defaultHeaders },
        ...formats.filter((f) => f.url).map((f) => ({ url: f.url!, headers: f.http_headers })),
        ...(item.thumbnail_url ? [{ url: item.thumbnail_url, headers: defaultHeaders }] : []),
      ]);
    }

    const withUrls = formats.filter((f) => Boolean(f.url));
    const chosen = chooseFormat(item, preferredResolution);

    if (withUrls.length > 0) {
      const isProgressiveVideoFallback = (f: typeof withUrls[number]): boolean => {
        if (f.requires_merge) return false;
        const container = (f.container || "").toLowerCase();
        if (!["mp4", "webm", "mov", "m4v", "ogv"].includes(container)) return false;
        if (/audio/i.test(f.format_id || "") || /audio\s*only/i.test(f.resolution || "")) {
          return false;
        }
        const vc = (f.video_codec || "").trim().toLowerCase();
        const ac = (f.audio_codec || "").trim().toLowerCase();
        return !vc && (!ac || ac !== "none");
      };
      const hasVideoCodec = (f: typeof withUrls[number]): boolean => {
        const vc = (f.video_codec || "").trim().toLowerCase();
        return Boolean(vc && vc !== "none") || isProgressiveVideoFallback(f);
      };
      const isDirectVideoUrl = (f: typeof withUrls[number]): boolean =>
        !/\.m3u8(?:$|\?)|\/hls_playlist\//i.test(f.url || "");
      const videoCandidates = withUrls.filter(
        (f) =>
          hasVideoCodec(f) &&
          !/audio/i.test(f.format_id || "") &&
          !/audio\s*only/i.test(f.resolution || "") &&
          isDirectVideoUrl(f)
      );
      const fallbackVideoCandidates =
        videoCandidates.length > 0
          ? videoCandidates
          : withUrls.filter((f) => hasVideoCodec(f));
      const pool =
        fallbackVideoCandidates.length > 0
          ? fallbackVideoCandidates
          : withUrls.filter((f) => !/audio/i.test(f.format_id || "") && !/audio\s*only/i.test(f.resolution || ""));

      const parseHeight = (res?: string | null): number => {
        if (!res) return 0;
        const pMatch = res.match(/(\d+)p/i);
        if (pMatch) return Number.parseInt(pMatch[1], 10) || 0;
        const xMatch = res.match(/(?:\d+|\?)\s*[xX×]\s*(\d+)/);
        return xMatch ? Number.parseInt(xMatch[1], 10) || 0 : 0;
      };
      const targetHeight = preferredResolution === "best" ? 2160 : parseHeight(preferredResolution) || 1080;

      const scoreFormat = (f: typeof withUrls[number]): number => {
        const codecText = `${f.video_codec || ""} ${f.format_id || ""}`;
        const isHevc = /h265|hevc|bytevc|hvc1|hev1/i.test(codecText);
        const isWebVideo = /h264|avc|vp8|vp9|vp09|av1|av01/i.test(codecText);
        const hasAudioTrack = Boolean(f.audio_codec && f.audio_codec.toLowerCase() !== "none");
        const container = (f.container || "").toLowerCase();
        const isWebContainer = container === "mp4" || container === "webm";
        const height = f.height || parseHeight(f.resolution);
        const cappedHeight = height > 0 ? Math.min(height, targetHeight) : 0;

        let score = 0;
        if (hasVideoCodec(f)) score += 2000;
        if (hasAudioTrack) score += 1000;
        if (!f.requires_merge) score += 500;
        if (isHevc) score -= 1000;
        else if (isWebVideo) score += 200;
        if (isWebContainer) score += 50;
        if (chosen && chosen.format_id === f.format_id) score += 25;
        score += cappedHeight * 0.1;
        return score;
      };

      const ranked = [...pool].sort((a, b) => scoreFormat(b) - scoreFormat(a));
      return dedupe([
        ...ranked.map((f) => ({
          url: f.url || "",
          headers: f.http_headers || defaultHeaders,
        })),
        ...(item.original_url ? [{ url: item.original_url, headers: defaultHeaders }] : []),
      ]);
    }

    return dedupe([
      ...(chosen?.url ? [{ url: chosen.url, headers: chosen.http_headers || defaultHeaders }] : []),
      ...(item.original_url ? [{ url: item.original_url, headers: defaultHeaders }] : []),
    ]);
  };

  const resolveProxiedRemoteUrl = async (
    candidate: { url: string; headers?: Record<string, string> },
    sourceUrl?: string | null
  ): Promise<string> => {
    if (candidate.url && /^https?:\/\//i.test(candidate.url) && window.api?.registerPreviewStream) {
      try {
        const proxied = await window.api.registerPreviewStream(
          candidate.url,
          candidate.headers,
          sourceUrl
        );
        if (proxied) return proxied;
      } catch {
        // Fall back to direct URL if proxy registration fails
      }
    }
    return candidate.url;
  };

  const handleOpenPreview = async (
    item: DiscoveredMediaItem,
    localPath?: string | null,
    options?: {
      isSkipped?: boolean;
      onToggleSkip?: () => Promise<boolean>;
    }
  ) => {
    const seq = ++previewRequestSeqRef.current;
    // If no localPath passed, check completed download tasks
    const matchingTask = downloadTasks.find(
      (t) => (t.media_item.id === item.id || t.id === item.id) && t.destination_path
    );
    const resolvedPath = localPath || matchingTask?.destination_path || null;
    const isImage = item.media_type === "image";

    let streamUrl: string | null = null;
    let fallbackCandidates: Array<{ url: string; headers?: Record<string, string> }> = [];
    if (resolvedPath && window.api?.toMediaLoaderUrl) {
      streamUrl = window.api.toMediaLoaderUrl(resolvedPath);
    } else {
      fallbackCandidates = pickPlayableRemoteCandidates(item);
      const firstCandidate = fallbackCandidates[0];
      if (firstCandidate?.url) {
        streamUrl = await resolveProxiedRemoteUrl(firstCandidate, item.source_url);
      }
    }
    if (previewRequestSeqRef.current !== seq) return;

    setPreviewModal({
      isOpen: true,
      mediaItem: item,
      localPath: resolvedPath,
      streamUrl,
      previewError: null,
      fallbackCandidates,
      candidateIndex: 0,
      preparingFallback: false,
      fallbackTriedLocal: false,
      isSkipped: options?.isSkipped ?? item.library_status === "skipped",
      skipBusy: false,
      onToggleSkip: options?.onToggleSkip,
      mode: isImage ? "lightbox" : "player",
      zoom: 1,
      rotation: 0,
    });
    setPlaybackSpeed(1.0);
  };

  const handleVideoPlaybackError = async () => {
    const seq = previewRequestSeqRef.current;
    const current = previewModal;
    if (!current.isOpen || !current.mediaItem) return;

    if (current.localPath) {
      if (current.preparingFallback || current.fallbackTriedLocal || !window.api?.preparePlayablePreview) {
        setPreviewModal((prev) => ({
          ...prev,
          preparingFallback: false,
          previewError:
            "This video uses a codec (such as HEVC/H.265) that the built-in preview player cannot decode. Click 'Open in Player' below to watch it externally.",
        }));
        return;
      }

      setPreviewModal((prev) => ({
        ...prev,
        preparingFallback: true,
        fallbackTriedLocal: true,
        previewError: null,
      }));
      try {
        const res = await window.api.preparePlayablePreview(current.localPath);
        if (previewRequestSeqRef.current !== seq) return;
        const toLoader = window.api?.toMediaLoaderUrl;
        if (res?.preview_path && toLoader) {
          setPreviewModal((prev) => ({
            ...prev,
            preparingFallback: false,
            streamUrl: toLoader(res.preview_path!),
            previewError: null,
          }));
          return;
        }
      } catch {
        // Fall through to helpful external player error
      }
      if (previewRequestSeqRef.current !== seq) return;
      setPreviewModal((prev) => ({
        ...prev,
        preparingFallback: false,
        previewError:
          "This video uses a codec (such as HEVC/H.265) or format that the built-in preview player cannot decode. Click 'Open in Player' below to watch it externally.",
      }));
      return;
    }

    const candidates = current.fallbackCandidates || [];
    const nextIdx = (current.candidateIndex ?? 0) + 1;
    if (nextIdx < candidates.length) {
      const nextUrl = await resolveProxiedRemoteUrl(
        candidates[nextIdx],
        current.mediaItem.source_url
      );
      if (previewRequestSeqRef.current !== seq) return;
      setPreviewModal((prev) => ({
        ...prev,
        candidateIndex: nextIdx,
        streamUrl: nextUrl,
        previewError: null,
      }));
      return;
    }

    setPreviewModal((prev) => ({
      ...prev,
      previewError:
        "Direct stream preview could not play in the player (site CDN or codec restriction). You can still download or skip it.",
    }));
  };

  const handleToggleSkipInPreview = async () => {
    if (!previewModal.mediaItem || previewModal.skipBusy) return;
    setPreviewModal((prev) => ({ ...prev, skipBusy: true }));
    try {
      let nextSkipped = !previewModal.isSkipped;
      if (previewModal.onToggleSkip) {
        nextSkipped = await previewModal.onToggleSkip();
      } else if (previewModal.isSkipped && window.api?.unskipMediaItems) {
        await window.api.unskipMediaItems([previewModal.mediaItem]);
        nextSkipped = false;
      } else if (!previewModal.isSkipped && window.api?.skipMediaItems) {
        await window.api.skipMediaItems([previewModal.mediaItem]);
        nextSkipped = true;
      }
      setPreviewModal((prev) => ({ ...prev, isSkipped: nextSkipped, skipBusy: false }));
    } catch (err) {
      console.error("Failed to toggle skip in preview:", err);
      setPreviewModal((prev) => ({ ...prev, skipBusy: false }));
    }
  };

  const handleSetPlaybackRate = (rate: number) => {
    setPlaybackSpeed(rate);
    if (mediaPlayerRef.current) {
      mediaPlayerRef.current.playbackRate = rate;
    }
  };

  const handleOpenExportModal = async (item: DiscoveredMediaItem) => {
    const fallbackMetadata = (note?: string) => ({
      media_item: item,
      download_task:
        downloadTasks.find(
          (t) => t.media_item.id === item.id || t.id === item.id
        ) ?? null,
      exported_at: new Date().toISOString(),
      ...(note ? { note } : {}),
    });

    setExportModal({
      isOpen: true,
      mediaItem: item,
      metadata: null,
      loading: true,
      copied: false,
    });
    try {
      if (window.api?.exportMediaMetadata) {
        try {
          const res = await window.api.exportMediaMetadata(item.id);
          setExportModal((prev) => ({
            ...prev,
            metadata: res,
            loading: false,
          }));
          return;
        } catch (err) {
          // Library-only rows live in SQLite; download-task snapshots may not be
          // saved to the library yet, so fall back to what the renderer already
          // knows instead of showing an empty JSON viewer.
          console.warn(
            "Full metadata export unavailable, using task snapshot:",
            err
          );
        }
      }
      setExportModal((prev) => ({
        ...prev,
        metadata: fallbackMetadata(
          window.api?.exportMediaMetadata
            ? "Media item is not stored in the library; exported from the in-memory task snapshot."
            : undefined
        ),
        loading: false,
      }));
    } catch (err) {
      console.error("Failed to export metadata:", err);
      setExportModal((prev) => ({ ...prev, loading: false }));
    }
  };

  const handlePromptDelete = (
    item: DiscoveredMediaItem,
    localPath?: string | null
  ) => {
    const matchingTask = downloadTasks.find(
      (t) => (t.media_item.id === item.id || t.id === item.id) && t.destination_path
    );
    const resolvedPath = localPath || matchingTask?.destination_path || null;
    setDeleteConfirm({
      isOpen: true,
      mediaItem: item,
      localPath: resolvedPath,
      deleteDiskFile: Boolean(resolvedPath),
      loading: false,
    });
  };

  const handleConfirmDelete = async () => {
    if (!deleteConfirm.mediaItem) return;
    setDeleteConfirm((prev) => ({ ...prev, loading: true }));
    const itemId = deleteConfirm.mediaItem.id;
    const matchingTask = downloadTasks.find(
      (t) => t.id === itemId || t.media_item?.id === itemId
    );
    try {
      // The task-scoped delete is the only way to remove the downloaded file,
      // but it fails for library-only items. Run it only when a task exists,
      // then always drop the media row so the card disappears from the library.
      if (matchingTask && window.api?.deleteDownloadedMedia) {
        await window.api.deleteDownloadedMedia(
          matchingTask.id,
          deleteConfirm.deleteDiskFile
        );
      }
      if (window.api?.deleteMediaItem) {
        await window.api.deleteMediaItem(itemId);
      }
      setDownloadTasks((prev) =>
        prev.filter((t) => t.media_item.id !== itemId && t.id !== itemId)
      );
      setDeleteConfirm({
        isOpen: false,
        mediaItem: null,
        localPath: null,
        deleteDiskFile: true,
        loading: false,
      });
    } catch (err) {
      console.error("Failed to delete media item:", err);
      setDeleteConfirm((prev) => ({ ...prev, loading: false }));
    }
  };

  const fetchScanHistory = async () => {
    if (!window.api?.getScanHistory) return;
    setScanHistoryLoading(true);
    try {
      const res = await window.api.getScanHistory(50, 0);
      setScanHistory(res.items || []);
    } catch (err) {
      console.error("Failed to load scan history:", err);
    } finally {
      setScanHistoryLoading(false);
    }
  };

  const handleSaveCurrentScanAsSource = async () => {
    if (!window.api?.saveSource || !scanResult) return;
    try {
      const url = scanResult.classified_url.normalized_url || urlInput.trim();
      const title =
        scanResult.classified_url.title_hint ||
        scanResult.media_item?.title ||
        scanResult.media_items?.[0]?.title ||
        scanResult.classified_url.domain ||
        "Saved Source";
      const author =
        scanResult.classified_url.author_hint ||
        scanResult.media_item?.author ||
        scanResult.media_items?.[0]?.author ||
        undefined;
      const platform =
        scanResult.classified_url.platform ||
        scanResult.classified_url.domain ||
        undefined;
      const thumbnail_url =
        scanResult.media_item?.thumbnail_url ||
        scanResult.media_items?.find((m) => m.thumbnail_url)?.thumbnail_url ||
        undefined;

      const tags = [platform, "bookmarked"].filter(Boolean) as string[];

      await window.api.saveSource({
        url,
        title,
        author,
        platform,
        thumbnail_url,
        tags,
      });
      setSavedSourceStatus({ message: `Source "${title}" saved to Saved Sources!` });
      setTimeout(() => setSavedSourceStatus(null), 3500);
    } catch (err) {
      console.error("Failed to save source:", err);
      setSavedSourceStatus({ message: `Failed to save source: ${String(err)}`, isError: true });
      setTimeout(() => setSavedSourceStatus(null), 4000);
    }
  };

  const handleClearHistory = async (scanId?: string) => {
    if (!window.api?.clearScanHistory) return;
    try {
      await window.api.clearScanHistory(scanId);
      if (scanId) {
        setScanHistory((prev) => prev.filter((item) => item.id !== scanId));
        setSelectedScanDetail((prev) => (prev?.scan.id === scanId ? null : prev));
      } else {
        setScanHistory([]);
        setSelectedScanDetail(null);
      }
    } catch (err) {
      console.error("Failed to clear scan history:", err);
    }
  };

  const handleInspectScan = async (scan: ScanHistoryRecord) => {
    if (!window.api?.getScanItems) return;
    setSelectedScanDetail({ scan, items: [], loading: true });
    try {
      const res = await window.api.getScanItems(scan.id);
      setSelectedScanDetail({ scan, items: res.items || [], loading: false });
    } catch (err) {
      console.error("Failed to fetch scan items:", err);
      setSelectedScanDetail(null);
    }
  };

  useEffect(() => {
    void (async () => {
      try {
        const prefs = await window.api?.getPreferences?.();
        if (prefs && typeof prefs.default_video_resolution === "string") {
          setPreferredResolution(prefs.default_video_resolution);
        }
      } catch {
        // Keep the 1080p default.
      }
    })();
  }, []);

  const handleScanUrlWith = async (urlToScan: string) => {
    if (!urlToScan.trim() || isScanning) return;

    setIsScanning(true);
    setScanError(null);
    setScanResult(null);

    if (!window.api?.classifyUrl) {
      setScanError("Desktop API bridge is not available in browser mode.");
      setIsScanning(false);
      return;
    }

    try {
      const res = await window.api.classifyUrl(urlToScan.trim());
      setScanResult(res);
      setGalleryPage(1);
      if (res.media_item) {
        setSelectedFormat(chooseFormat(res.media_item, preferredResolution));
      } else {
        setSelectedFormat(null);
      }
      if (!res.classified_url.is_supported) {
        setScanError(
          `The target URL (${res.classified_url.category}) could not be resolved by direct detection, yt-dlp, or gallery-dl.`
        );
      }
      // Scan event is automatically saved in SQLite repository
      fetchScanHistory();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setScanError(msg);
    } finally {
      setIsScanning(false);
    }
  };

  const handleScanUrl = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    await handleScanUrlWith(urlInput);
  };

  const handleReScan = (url: string) => {
    setActiveTab("scan");
    if (window.api?.startScan) {
      setScanPrefillUrl(url);
      return;
    }
    setUrlInput(url);
    handleScanUrlWith(url);
  };

  const fetchDownloadTasks = async () => {
    if (!window.api?.getDownloadTasks || fetchTasksInFlightRef.current) return;
    fetchTasksInFlightRef.current = true;
    setDownloadTasksLoading(true);
    try {
      const res = await window.api.getDownloadTasks();
      setDownloadTasks(res.tasks || []);
    } catch (err) {
      console.error("Failed to load download tasks:", err);
    } finally {
      fetchTasksInFlightRef.current = false;
      setDownloadTasksLoading(false);
    }
  };

  const handleStartDownload = async (
    item: DiscoveredMediaItem,
    format?: MediaFormatInfoPayload | null
  ) => {
    if (!window.api?.startDownload) return;
    setDownloadingIds((prev) => new Set(prev).add(item.id));
    try {
      const res = await window.api.startDownload(item, format);
      setDownloadTasks((prev) => {
        const filtered = prev.filter((t) => t.id !== res.task.id);
        return [res.task, ...filtered];
      });
      setActiveTab("downloads");
    } catch (err) {
      console.error("Failed to start download:", err);
    } finally {
      setDownloadingIds((prev) => {
        const next = new Set(prev);
        next.delete(item.id);
        return next;
      });
    }
  };

  const handleCancelDownload = async (taskId: string) => {
    if (!window.api?.cancelDownload) return;
    try {
      await window.api.cancelDownload(taskId);
      setDownloadTasks((prev) =>
        prev.map((t) => (t.id === taskId ? { ...t, status: "cancelled" } : t))
      );
      fetchQueueState();
    } catch (err) {
      console.error("Failed to cancel download:", err);
    }
  };

  const handleDeleteDownloadTask = async (taskId: string) => {
    if (!window.api?.deleteDownloadedMedia) return;
    try {
      // Remove the queue row without touching the file: cancelled/failed
      // tasks usually have no completed file, and completed tasks already
      // have a separate delete-file action.
      await window.api.deleteDownloadedMedia(taskId, false);
      setDownloadTasks((prev) => prev.filter((task) => task.id !== taskId));
      fetchQueueState();
    } catch (err) {
      console.error("Failed to delete download task:", err);
    }
  };

  const fetchQueueState = async () => {
    if (!window.api?.getDownloadQueueState) return;
    try {
      const res = await window.api.getDownloadQueueState();
      setQueueState(res);
      setConcurrency(res.max_concurrent);
    } catch (err) {
      console.warn("Failed to fetch queue state:", err);
    }
  };

  const handleStartBatchDownload = async (
    items: DiscoveredMediaItem[],
    targetDir?: string
  ) => {
    if (!window.api?.startBatchDownload || items.length === 0) return;
    setBatchDownloading(true);
    try {
      const orderedItems = orderItemsOldestFirst(items);
      const payload = orderedItems.map((item) => ({
        media_item: item,
        selected_format: chooseFormat(item, preferredResolution),
      }));
      const res = await window.api.startBatchDownload(payload, targetDir);
      setDownloadTasks((prev) => {
        const newIds = new Set(res.tasks.map((t) => t.id));
        const kept = prev.filter((t) => !newIds.has(t.id));
        return [...res.tasks, ...kept];
      });
      fetchQueueState();
      setActiveTab("downloads");
    } catch (err) {
      console.error("Failed to start batch download:", err);
    } finally {
      setBatchDownloading(false);
    }
  };

  const handlePauseDownload = async (taskId: string) => {
    if (!window.api?.pauseDownload) return;
    try {
      await window.api.pauseDownload(taskId);
      setDownloadTasks((prev) =>
        prev.map((t) => (t.id === taskId ? { ...t, status: "paused" } : t))
      );
      fetchQueueState();
    } catch (err) {
      console.error("Failed to pause download:", err);
    }
  };

  const handleResumeDownload = async (taskId: string) => {
    if (!window.api?.resumeDownload) return;
    try {
      await window.api.resumeDownload(taskId);
      setDownloadTasks((prev) =>
        prev.map((t) => (t.id === taskId ? { ...t, status: "queued" } : t))
      );
      fetchQueueState();
    } catch (err) {
      console.error("Failed to resume download:", err);
    }
  };

  const handlePauseAll = async () => {
    if (!window.api?.pauseAllDownloads) return;
    try {
      await window.api.pauseAllDownloads();
      fetchDownloadTasks();
      fetchQueueState();
    } catch (err) {
      console.error("Failed to pause all downloads:", err);
    }
  };

  const handleResumeAll = async () => {
    if (!window.api?.resumeAllDownloads) return;
    try {
      await window.api.resumeAllDownloads();
      fetchDownloadTasks();
      fetchQueueState();
    } catch (err) {
      console.error("Failed to resume all downloads:", err);
    }
  };

  const handleRetryDownload = async (taskId: string) => {
    if (!window.api?.retryDownload) return;
    try {
      const res = await window.api.retryDownload(taskId);
      if (res.retried) {
        setDownloadTasks((prev) =>
          prev.map((t) =>
            t.id === taskId
              ? {
                  ...t,
                  status: "queued",
                  error_message: undefined,
                  last_error: undefined,
                  current_operation: "Queued for retry...",
                }
              : t
          )
        );
      }
      fetchDownloadTasks();
      fetchQueueState();
    } catch (err) {
      console.error("Failed to retry download:", err);
    }
  };

  const handleRetryAll = async () => {
    if (!window.api?.retryAllDownloads || retryingAll) return;
    setRetryingAll(true);
    try {
      const res = await window.api.retryAllDownloads(false);
      if (res.tasks && res.tasks.length > 0) {
        const updatedMap = new Map(res.tasks.map((t) => [t.id, t]));
        setDownloadTasks((prev) => prev.map((t) => updatedMap.get(t.id) ?? t));
      }
      await fetchDownloadTasks();
      await fetchQueueState();
    } catch (err) {
      console.error("Failed to retry all downloads:", err);
    } finally {
      setRetryingAll(false);
    }
  };

  const handleRecoverTasks = async (autoResume: boolean = true) => {
    if (!window.api?.recoverInterruptedTasks) return;
    setIsRecovering(true);
    try {
      const summary = await window.api.recoverInterruptedTasks(autoResume);
      setRecoveryBanner(summary);
      await fetchDownloadTasks();
      await fetchQueueState();
    } catch (err) {
      console.error("Failed to recover tasks:", err);
    } finally {
      setIsRecovering(false);
    }
  };

  const handleCancelAll = async () => {
    if (!window.api?.cancelAllDownloads) return;
    try {
      await window.api.cancelAllDownloads();
      fetchDownloadTasks();
      fetchQueueState();
    } catch (err) {
      console.error("Failed to cancel all downloads:", err);
    }
  };

  const handleClearCompleted = async () => {
    if (!window.api?.clearCompletedDownloads) return;
    try {
      await window.api.clearCompletedDownloads();
      setDownloadTasks((prev) =>
        prev.filter(
          (t) =>
            t.status !== "completed" &&
            t.status !== "failed" &&
            t.status !== "cancelled"
        )
      );
      fetchQueueState();
    } catch (err) {
      console.error("Failed to clear completed downloads:", err);
    }
  };

  const handleSetConcurrency = async (newVal: number) => {
    if (!window.api?.setDownloadConcurrency) return;
    try {
      const res = await window.api.setDownloadConcurrency(newVal);
      setConcurrency(res.max_concurrent);
      fetchQueueState();
    } catch (err) {
      console.error("Failed to set concurrency:", err);
    }
  };

  const handleSetSpeedLimit = async (newVal: number) => {
    if (!window.api?.setSpeedLimit) return;
    try {
      const res = await window.api.setSpeedLimit(newVal);
      setSpeedLimitKbps(res.speed_limit_kbps);
    } catch (err) {
      console.error("Failed to set speed limit:", err);
    }
  };

  const handleOpenFileOrFolder = async (targetPath?: string | null) => {
    if (!targetPath || !window.api?.openPath) return;
    try {
      await window.api.openPath(targetPath);
    } catch (err) {
      console.error("Failed to open target path:", err);
    }
  };

  const pingPythonEngine = async () => {
    if (!window.api?.pingPython) return;
    setIsPinging(true);
    const start = performance.now();
    try {
      const res = await window.api.pingPython();
      const elapsed = Math.round(performance.now() - start);
      setPythonPing(res);
      setPythonLatency(elapsed);
    } catch (err) {
      console.error("Python ping failed:", err);
    } finally {
      setIsPinging(false);
    }
  };

  const handleCheckUpdates = async (autoPopup = false) => {
    if (!window.api?.checkForUpdates) return;
    setCheckingUpdates(true);
    try {
      const res = await window.api.checkForUpdates();
      setUpdateInfo(res);
      if (
        autoPopup &&
        res.hasUpdate &&
        res.latestVersion &&
        res.latestVersion !== dismissedUpdateVersion
      ) {
        setUpdateModalOpen(true);
      }
    } catch (err) {
      console.warn("Update check failed:", err);
    } finally {
      setCheckingUpdates(false);
    }
  };

  useEffect(() => {
    async function checkDesktopBridge() {
      if (window.api) {
        try {
          const pong = await window.api.ping();
          const info = await window.api.getSystemInfo();
          setIpcStatus(`IPC Connected (${pong})`);
          setSystemInfo(info);
          void handleCheckUpdates(true);

          if (window.api.getPythonStatus) {
            const pyStatus = await window.api.getPythonStatus();
            setPythonStatus(pyStatus);
          }

          if (window.api.getFFmpegInfo) {
            try {
              const ffInfo = await window.api.getFFmpegInfo();
              setFfmpegInfo(ffInfo);
            } catch (err) {
              console.warn("Could not load initial FFmpeg info:", err);
            }
          }

          // Initialize downloads list
          if (window.api.getDownloadTasks) {
            try {
              const dls = await window.api.getDownloadTasks();
              setDownloadTasks(dls.tasks || []);
            } catch (err) {
              console.warn("Could not load initial download tasks:", err);
            }
          }

          // Initialize speed limit
          if (window.api.getSpeedLimit) {
            try {
              const sp = await window.api.getSpeedLimit();
              setSpeedLimitKbps(sp.speed_limit_kbps);
            } catch (err) {
              console.warn("Could not load initial speed limit:", err);
            }
          }

          await pingPythonEngine();
        } catch (err) {
          setIpcStatus(`IPC Error: ${String(err)}`);
        }
      } else {
        setIpcStatus("Browser Dev Mode (window.api unavailable)");
      }
    }

    checkDesktopBridge();
  }, []);

  // Update active task count
  const queueFilterCounts = useMemo(() => {
    let active = 0;
    let paused = 0;
    let completed = 0;
    let failed = 0;
    for (const t of downloadTasks) {
      if (isTaskActive(t.status)) active += 1;
      else if (t.status === "paused") paused += 1;
      else if (t.status === "completed") completed += 1;
      else if (t.status === "failed" || t.status === "cancelled") failed += 1;
    }
    return { all: downloadTasks.length, active, paused, completed, failed };
  }, [downloadTasks]);

  useEffect(() => {
    setActiveTaskCount(queueFilterCounts.active);
  }, [queueFilterCounts.active]);

  // Real-time JSON-RPC Progress & Completion Event Listeners
  useEffect(() => {
    if (!window.api?.onDownloadProgress) return;

    const unsubProgress = window.api.onDownloadProgress((payload: ProgressUpdatePayload) => {
      setDownloadTasks((prev) => {
        const idx = prev.findIndex((t) => t.id === payload.task_id);
        if (idx === -1) {
          void fetchDownloadTasks();
          return prev;
        }
        const cur = prev[idx];
        const next = prev.slice();
        next[idx] = {
          ...cur,
          status: payload.status,
          bytes_downloaded: payload.bytes_downloaded,
          total_bytes: payload.total_bytes ?? cur.total_bytes,
          progress_percent: payload.progress_percent,
          speed_bytes_sec: payload.speed_bytes_sec,
          avg_speed_bytes_sec: payload.avg_speed_bytes_sec ?? cur.avg_speed_bytes_sec,
          eta_seconds: payload.eta_seconds,
          retry_count: payload.retry_count ?? cur.retry_count,
          current_operation:
            payload.current_operation ?? payload.detail_message ?? cur.current_operation,
          last_error: payload.last_error ?? cur.last_error,
          host: payload.host ?? cur.host,
          last_byte_at: payload.last_byte_at ?? cur.last_byte_at,
          state_entered_at: payload.state_entered_at ?? cur.state_entered_at,
        };
        return next;
      });
    });

    const unsubCompleted = window.api.onDownloadCompleted?.((completedTask: DownloadTaskRecord) => {
      setDownloadTasks((prev) => {
        const exists = prev.some((t) => t.id === completedTask.id);
        if (exists) {
          return prev.map((t) => (t.id === completedTask.id ? completedTask : t));
        }
        return [completedTask, ...prev];
      });
    });

    const unsubPaused = window.api.onDownloadPaused?.((data) => {
      setDownloadTasks((prev) =>
        prev.map((t) => (t.id === data.task_id ? { ...t, status: "paused" } : t))
      );
      fetchQueueState();
    });

    const unsubResumed = window.api.onDownloadResumed?.((data) => {
      setDownloadTasks((prev) =>
        prev.map((t) =>
          t.id === data.task_id
            ? {
                ...(data.task ?? t),
                status: data.task?.status ?? "queued",
                error_message: data.task?.error_message,
                last_error: data.task?.last_error,
              }
            : t
        )
      );
      fetchQueueState();
    });

    const unsubCleared = window.api.onQueueCleared?.(() => {
      setDownloadTasks((prev) =>
        prev.filter(
          (t) =>
            t.status !== "completed" &&
            t.status !== "failed" &&
            t.status !== "cancelled"
        )
      );
      fetchQueueState();
    });

    const unsubRecovery = window.api.onRecoveryCompleted?.((summary) => {
      if (summary.recovered_count > 0 || summary.completed_count > 0) {
        setRecoveryBanner(summary);
        fetchDownloadTasks();
        fetchQueueState();
      }
    });

    return () => {
      unsubProgress?.();
      unsubCompleted?.();
      unsubPaused?.();
      unsubResumed?.();
      unsubCleared?.();
      unsubRecovery?.();
    };
  }, []);

  // Sync gallery selection when scanResult changes
  useEffect(() => {
    if (scanResult?.media_items && scanResult.media_items.length > 0) {
      setSelectedGalleryIds(new Set(scanResult.media_items.map((i) => i.id)));
    } else {
      setSelectedGalleryIds(new Set());
    }
  }, [scanResult]);

  // Fetch queue state when switching to downloads tab
  useEffect(() => {
    if (activeTab === "downloads") {
      fetchQueueState();
    }
  }, [activeTab]);

  // Keyboard shortcut listener for Modals & Lightbox
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (previewModal.isOpen) {
        if (e.key === "Escape") {
          setPreviewModal((prev) => ({ ...prev, isOpen: false }));
        } else if (previewModal.mode === "lightbox") {
          if (e.key === "+" || e.key === "=") {
            e.preventDefault();
            setPreviewModal((prev) => ({
              ...prev,
              zoom: Math.min(4, Number((prev.zoom + 0.25).toFixed(2))),
            }));
          } else if (e.key === "-" || e.key === "_") {
            e.preventDefault();
            setPreviewModal((prev) => ({
              ...prev,
              zoom: Math.max(0.25, Number((prev.zoom - 0.25).toFixed(2))),
            }));
          } else if (e.key === "0") {
            e.preventDefault();
            setPreviewModal((prev) => ({ ...prev, zoom: 1, rotation: 0 }));
          } else if (e.key === "r" || e.key === "R") {
            e.preventDefault();
            setPreviewModal((prev) => ({
              ...prev,
              rotation: (prev.rotation + 90) % 360,
            }));
          }
        }
      } else if (exportModal.isOpen && e.key === "Escape") {
        setExportModal((prev) => ({ ...prev, isOpen: false }));
      } else if (deleteConfirm.isOpen && e.key === "Escape") {
        setDeleteConfirm((prev) => ({ ...prev, isOpen: false }));
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    previewModal.isOpen,
    previewModal.mode,
    exportModal.isOpen,
    deleteConfirm.isOpen,
  ]);

  useEffect(() => {
    if (activeTab === "history") {
      fetchScanHistory();
    } else if (activeTab === "downloads") {
      fetchDownloadTasks();
    }
  }, [activeTab]);

  const navGroups = [
    {
      label: "Workspace",
      items: [
        { id: "scan", label: "Scan Media", icon: Search },
        { id: "library", label: "Download Library", icon: FolderArchive },
        { id: "smart-collections", label: "Smart Collections", icon: Sparkles },
        { id: "downloads", label: "Downloads", icon: Download },
      ],
    },
    {
      label: "Sources",
      items: [
        { id: "favorites", label: "Favorites", icon: Heart },
        { id: "saved", label: "Saved Sources", icon: Bookmark },
        { id: "history", label: "Scan History", icon: History },
      ],
    },
    {
      label: "System",
      items: [{ id: "settings", label: "Settings", icon: Settings }],
    },
  ];
  const currentTabLabel =
    navGroups.flatMap((group) => group.items).find((item) => item.id === activeTab)?.label ??
    "Workspace";

  return (
    <div className="d-app flex h-screen w-screen select-none overflow-hidden bg-page font-sans text-ink">
      {/* Persistent Left Sidebar */}
      <aside className="d-sidebar flex w-60 shrink-0 flex-col justify-between p-3">
        <div>
          {/* Brand */}
          <div className="-mx-1 mb-5 overflow-hidden rounded-2xl border border-hairline bg-surface/80 px-3 py-3 shadow-sm">
            <div className="flex items-center gap-2.5">
              <img
                src="./XakuMedia.svg"
                alt="XakuMedia logo"
                className="h-9 w-9 shrink-0 rounded-lg object-contain"
                draggable={false}
              />
              <div className="min-w-0">
                <span className="block truncate text-[15px] font-bold tracking-tight text-ink">
                  Xaku<span className="text-accent">Media</span>
                </span>
                <span className="mt-0.5 inline-block rounded-md border border-hairline bg-raised px-2 py-0.5 font-mono text-[10px] font-semibold tracking-tight text-muted">
                  V{RELEASE_CONFIG.version || "2.3.0"}
                </span>
              </div>
            </div>
          </div>

          {/* Navigation Links */}
          <nav className="space-y-5">
            {navGroups.map((group) => (
              <div key={group.label} className="space-y-1">
                <p className="d-label px-3 pb-1">{group.label}</p>
                {group.items.map((item) => {
                  const Icon = item.icon;
                  const isActive = activeTab === item.id;
                  return (
                    <button
                      key={item.id}
                      onClick={() => setActiveTab(item.id)}
                      aria-current={isActive ? "page" : undefined}
                      className={`group flex w-full items-center justify-between gap-2 rounded-xl border px-3 py-2 text-[13px] font-medium transition-colors ${
                        isActive
                          ? "border-hairline bg-surface text-ink shadow-sm"
                          : "border-transparent text-muted hover:bg-surface/60 hover:text-ink"
                      }`}
                    >
                      <span className="flex min-w-0 items-center gap-2.5">
                        <Icon
                          className={`h-4 w-4 shrink-0 ${
                            isActive ? "text-accent" : "text-faint group-hover:text-muted"
                          }`}
                        />
                        <span className="truncate">{item.label}</span>
                      </span>
                      {item.id === "downloads" && activeTaskCount > 0 && (
                        <span className="rounded-full bg-accent px-1.5 py-0.5 font-mono text-[10px] font-bold text-on-accent">
                          {activeTaskCount}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
          </nav>
        </div>
      </aside>

      {/* Main Workspace Area */}
      <main className="flex flex-1 flex-col overflow-hidden">
        {/* Top App Header */}
        <header className="flex h-14 shrink-0 items-center justify-between gap-4 border-b border-hairline bg-band/70 px-6 backdrop-blur">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="font-mono text-[10px] uppercase tracking-[0.16em] text-faint">
              Workspace
            </span>
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-faint/60" />
            <span className="truncate text-[13px] font-semibold text-ink">{currentTabLabel}</span>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={(e) =>
                setThemePreference(resolvedTheme === "dark" ? "light" : "dark", {
                  origin: e.currentTarget,
                })
              }
              aria-label={
                resolvedTheme === "dark" ? "Switch to light theme" : "Switch to dark theme"
              }
              title={
                resolvedTheme === "dark" ? "Switch to light theme" : "Switch to dark theme"
              }
              className="grid h-8 w-8 place-items-center rounded-lg text-muted transition-colors duration-150 hover:bg-raised hover:text-ink"
            >
              {resolvedTheme === "dark" ? (
                <Sun className="h-4 w-4" />
              ) : (
                <Moon className="h-4 w-4" />
              )}
            </button>
            {activeTaskCount > 0 && (
              <button
                type="button"
                onClick={() => setActiveTab("downloads")}
                className="flex items-center gap-2 rounded-full border border-red-500/30 bg-red-500/10 px-3 py-1 text-[11px] text-red-700 transition-colors hover:bg-red-500/20 dark:text-red-300"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-accent animate-pulse" />
                <span className="font-mono font-medium">
                  {activeTaskCount} active
                </span>
              </button>
            )}
            {shouldShowUpdateButton(updateInfo) && (
              <button
                type="button"
                onClick={() => setUpdateModalOpen(true)}
                disabled={checkingUpdates}
                title={`Update available: ${updateInfo?.latestVersion ?? ""}`}
                className="flex items-center gap-1.5 rounded-full border border-accent/45 bg-accent px-3 py-1 font-mono text-[11px] font-semibold text-on-accent shadow-sm shadow-accent/25 transition-colors hover:bg-accent-vivid disabled:opacity-60"
              >
                {checkingUpdates ? (
                  <RefreshCw className="h-3 w-3 animate-spin" />
                ) : (
                  <Download className="h-3 w-3" />
                )}
                <span>Update {updateInfo?.latestVersion}</span>
              </button>
            )}
          </div>
        </header>

        {/* Main View Content */}
        <div
          ref={mainScrollRef}
          data-scroll-container="main"
          onScroll={(e) => {
            if (activeTab === "scan") {
              scanScrollTopRef.current = e.currentTarget.scrollTop;
            }
          }}
          className="flex-1 overflow-y-auto px-8 py-7"
        >
          {window.api?.startScan ? (
            <div className={activeTab === "scan" ? "" : "hidden"}>
              <BulkScanView
                scanJobs={scanJobs}
                prefillUrl={scanPrefillUrl}
                onPrefillConsumed={() => setScanPrefillUrl("")}
                onDownloadStarted={() => setActiveTab("downloads")}
                onOpenSettings={(section) => {
                  setSettingsSection(section ?? "cookies");
                  setActiveTab("settings");
                }}
                onOpenExternal={openExternal}
                workspaceState={scanWorkspaceState}
                onWorkspaceStateChange={setScanWorkspaceState}
                onPreviewItem={(item, opts) => void handleOpenPreview(item, null, opts)}
              />
            </div>
          ) : activeTab === "scan" ? (
            <div className="max-w-4xl mx-auto space-y-6">
              <div>
                <h1 className="text-2xl font-bold tracking-tight text-ink">
                  Scan Media
                </h1>
                <p className="text-sm text-muted mt-1">
                  Discover, preview, and classify direct images and video streams from URLs.
                </p>
              </div>

              {/* URL Input Form */}
              <div className="bg-surface border border-hairline p-5 rounded-xl shadow-lg space-y-4">
                <form onSubmit={handleScanUrl} className="flex gap-2">
                  <div className="relative flex-1">
                    <input
                      type="text"
                      value={urlInput}
                      onChange={(e) => setUrlInput(e.target.value)}
                      placeholder="Paste a direct media, video, or gallery URL…"
                      className="w-full bg-page border border-hairline rounded-lg px-4 py-3 text-sm text-ink placeholder-faint focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent font-mono"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={!urlInput.trim() || isScanning}
                    className={`px-6 py-3 rounded-lg text-sm font-medium flex items-center space-x-2 transition-all ${
                      urlInput.trim() && !isScanning
                        ? "bg-accent text-on-accent hover:bg-accent-vivid shadow-md shadow-accent/25 cursor-pointer"
                        : "bg-raised text-faint border border-hairline cursor-not-allowed"
                    }`}
                  >
                    {isScanning ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Search className="h-4 w-4" />
                    )}
                    <span>{isScanning ? "Scanning..." : "Scan URL"}</span>
                  </button>
                </form>

                <div className="flex items-center justify-between text-xs text-muted border-t border-hairline pt-3">
                  <div className="flex items-center space-x-3 text-[11px]">
                    <span className="text-muted">Supported:</span>
                    <span className="text-emerald-600 dark:text-emerald-400 font-medium">Direct Files</span>
                    <span>·</span>
                    <span className="text-emerald-600 dark:text-emerald-400 font-medium">Video Platforms (yt-dlp)</span>
                    <span>·</span>
                    <span className="text-emerald-600 dark:text-emerald-400 font-medium">Image Galleries (gallery-dl)</span>
                  </div>
                  <span className="text-muted font-mono text-[11px]">
                    SSRF & Path Traversal Guards Active
                  </span>
                </div>
              </div>

              {/* Error Message Card */}
              {scanError && (
                <div className="bg-red-500/10 border border-red-500/30 rounded-xl p-4 flex items-start space-x-3 text-red-700 dark:text-red-300">
                  <AlertCircle className="h-5 w-5 text-red-600 dark:text-red-400 shrink-0 mt-0.5" />
                  <div className="text-xs space-y-1">
                    <div className="font-semibold text-red-700 dark:text-red-300">Scan Rejected or Failed</div>
                    <div className="font-mono text-[11px] leading-relaxed text-red-700 dark:text-red-300">
                      {scanError}
                    </div>
                  </div>
                </div>
              )}

              {/* Saved Source Notification Banner */}
              {savedSourceStatus && (
                <div
                  className={`p-3 rounded-xl border text-xs font-mono flex items-center justify-between transition-all shadow-md ${
                    savedSourceStatus.isError
                      ? "bg-red-500/10 border-red-500/30 text-red-700 dark:text-red-300"
                      : "bg-emerald-500/10 border-emerald-500/30 text-emerald-700 dark:text-emerald-300"
                  }`}
                >
                  <div className="flex items-center space-x-2">
                    {savedSourceStatus.isError ? (
                      <AlertCircle className="h-4 w-4 text-red-600 dark:text-red-400 shrink-0" />
                    ) : (
                      <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
                    )}
                    <span>{savedSourceStatus.message}</span>
                  </div>
                  <button
                    type="button"
                    onClick={() => setActiveTab("saved")}
                    className="px-2.5 py-1 bg-raised hover:bg-hairline/70 rounded border border-hairline text-[11px] text-ink flex items-center space-x-1"
                  >
                    <span>View Saved Sources</span>
                    <span>→</span>
                  </button>
                </div>
              )}

              {/* Discovered Multi-Item Gallery Card */}
              {scanResult && scanResult.media_items && scanResult.media_items.length > 1 && (
                <div className="bg-surface border border-hairline rounded-xl p-5 shadow-xl space-y-4">
                  <div className="flex items-center justify-between border-b border-hairline pb-3">
                    <div className="flex items-center space-x-2.5">
                      <span className="px-2.5 py-1 bg-sky-500/10 border border-sky-500/30 text-sky-700 dark:text-sky-300 text-xs font-mono font-semibold rounded-md flex items-center space-x-1.5">
                        <Layers className="h-3.5 w-3.5" />
                        <span>GALLERY ALBUM ({scanResult.media_items.length} ITEMS)</span>
                      </span>
                      <span className="text-xs font-mono text-muted">
                        {scanResult.classified_url.platform || scanResult.classified_url.domain}
                      </span>
                    </div>

                    <div className="flex items-center space-x-2">
                      <span className="px-2 py-0.5 rounded bg-raised border border-hairline text-xs font-mono text-ink/80">
                        <span className="text-accent font-semibold">{selectedGalleryIds.size}</span> / {scanResult.media_items.length} Selected
                      </span>
                      <button
                        type="button"
                        onClick={handleSaveCurrentScanAsSource}
                        className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 text-ink/80 hover:text-ink border border-hairline text-xs font-mono font-medium rounded-md flex items-center space-x-1.5 transition-all"
                        title="Bookmark this gallery source to track uploads and run incremental rescans"
                      >
                        <Bookmark className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
                        <span>Bookmark Source</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          const selected = scanResult.media_items!.filter((i) =>
                            selectedGalleryIds.has(i.id)
                          );
                          handleStartBatchDownload(selected);
                        }}
                        disabled={batchDownloading || selectedGalleryIds.size === 0}
                        className="px-3 py-1.5 bg-accent hover:bg-accent-vivid disabled:opacity-50 disabled:cursor-not-allowed text-on-accent text-xs font-mono font-semibold rounded-md flex items-center space-x-1.5 transition-all shadow-sm shadow-accent/30"
                      >
                        {batchDownloading ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Download className="h-3.5 w-3.5" />
                        )}
                        <span>
                          {batchDownloading
                            ? "Queuing..."
                            : `Download Selected (${selectedGalleryIds.size})`}
                        </span>
                      </button>
                    </div>
                  </div>

                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                    <div className="space-y-0.5">
                      <h3 className="text-base font-bold text-ink font-sans truncate">
                        {scanResult.classified_url.title_hint ||
                          scanResult.media_items[0]?.title ||
                          "Gallery Collection"}
                      </h3>
                      <p className="text-xs font-mono text-muted">
                        Author:{" "}
                        <span className="text-ink/90">
                          {scanResult.classified_url.author_hint || "gallery"}
                        </span>{" "}
                        · Source: {scanResult.classified_url.domain}
                      </p>
                    </div>

                    {/* Selection Controls */}
                    <div className="flex items-center space-x-1.5 self-start sm:self-auto">
                      <button
                        type="button"
                        onClick={() =>
                          setSelectedGalleryIds(
                            new Set(scanResult.media_items!.map((i) => i.id))
                          )
                        }
                        className="px-2 py-1 bg-raised hover:bg-hairline/70 border border-hairline rounded text-[11px] font-mono text-ink/80 transition-colors"
                      >
                        Select All
                      </button>
                      <button
                        type="button"
                        onClick={() => setSelectedGalleryIds(new Set())}
                        className="px-2 py-1 bg-raised hover:bg-hairline/70 border border-hairline rounded text-[11px] font-mono text-ink/80 transition-colors"
                      >
                        Deselect All
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          const next = new Set<string>();
                          scanResult.media_items!.forEach((i) => {
                            if (!selectedGalleryIds.has(i.id)) next.add(i.id);
                          });
                          setSelectedGalleryIds(next);
                        }}
                        className="px-2 py-1 bg-raised hover:bg-hairline/70 border border-hairline rounded text-[11px] font-mono text-ink/80 transition-colors"
                      >
                        Invert
                      </button>
                    </div>
                  </div>

                  {/* Grid of gallery items (paginated for high performance) */}
                  {(() => {
                    const GALLERY_PAGE_SIZE = 48;
                    const totalGalleryPages = Math.ceil(
                      (scanResult.media_items.length || 0) / GALLERY_PAGE_SIZE
                    );
                    const pagedGalleryItems = scanResult.media_items.slice(
                      (galleryPage - 1) * GALLERY_PAGE_SIZE,
                      galleryPage * GALLERY_PAGE_SIZE
                    );

                    return (
                      <>
                        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3 max-h-96 overflow-y-auto pr-1">
                          {pagedGalleryItems.map((item, pageIdx) => {
                            const globalIdx =
                              (galleryPage - 1) * GALLERY_PAGE_SIZE + pageIdx;
                            const isSelected = selectedGalleryIds.has(item.id);
                            return (
                              <div
                                key={item.id || globalIdx}
                                onClick={() => {
                                  setSelectedGalleryIds((prev) => {
                                    const next = new Set(prev);
                                    if (next.has(item.id)) next.delete(item.id);
                                    else next.add(item.id);
                                    return next;
                                  });
                                }}
                                className={`rounded-lg p-2 flex flex-col space-y-2 cursor-pointer transition-all ${
                                  isSelected
                                    ? "bg-accent/10 border border-accent/40 ring-1 ring-accent/40"
                                    : "bg-raised border border-hairline hover:border-hairline-strong"
                                }`}
                              >
                                <div className="w-full h-24 rounded bg-band border border-hairline overflow-hidden flex items-center justify-center relative">
                                  {item.thumbnail_url ? (
                                    <img
                                      src={item.thumbnail_url}
                                      alt={item.title || `Item ${globalIdx + 1}`}
                                      loading="lazy"
                                      className="w-full h-full object-cover"
                                    />
                                  ) : item.media_type === "video" ? (
                                    <Film className="h-6 w-6 text-muted" />
                                  ) : (
                                    <ImageIcon className="h-6 w-6 text-muted" />
                                  )}
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setSelectedGalleryIds((prev) => {
                                        const next = new Set(prev);
                                        if (next.has(item.id)) next.delete(item.id);
                                        else next.add(item.id);
                                        return next;
                                      });
                                    }}
                                    className={`absolute top-1 left-1 p-1 rounded-md transition-all ${
                                      isSelected
                                        ? "bg-accent text-on-accent"
                                        : "bg-black/60 text-white/70 hover:text-white"
                                    }`}
                                    title={isSelected ? "Deselect item" : "Select item"}
                                  >
                                    {isSelected ? (
                                      <CheckSquare className="h-3 w-3" />
                                    ) : (
                                      <Square className="h-3 w-3" />
                                    )}
                                  </button>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      handleOpenPreview(item);
                                    }}
                                    className="absolute top-1 right-1 p-1 rounded-md bg-black/60 hover:bg-black/90 text-white/80 hover:text-white transition-all shadow-sm"
                                    title="Preview item"
                                  >
                                    <Eye className="h-3 w-3" />
                                  </button>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      handleStartDownload(item);
                                    }}
                                    disabled={downloadingIds.has(item.id)}
                                    className="absolute bottom-1 left-1 p-1 rounded-md bg-black/70 hover:bg-accent-vivid text-white/80 hover:text-white transition-all shadow-sm"
                                    title="Download single item"
                                  >
                                    {downloadingIds.has(item.id) ? (
                                      <Loader2 className="h-3 w-3 animate-spin text-white" />
                                    ) : (
                                      <Download className="h-3 w-3" />
                                    )}
                                  </button>
                                  <span className="absolute bottom-1 right-1 px-1.5 py-0.5 bg-black/80 rounded text-[9px] font-mono text-white/80">
                                    #{globalIdx + 1}
                                  </span>
                                </div>
                                <div className="text-[11px] font-mono space-y-0.5">
                                  <p className="truncate text-ink font-medium">
                                    {item.title || `Item ${globalIdx + 1}`}
                                  </p>
                                  <div className="flex items-center justify-between text-[11px] text-muted">
                                    <span className="uppercase">
                                      {item.available_formats[0]?.container || "IMG"}
                                    </span>
                                    <span>{formatBytes(item.filesize_bytes)}</span>
                                  </div>
                                </div>
                              </div>
                            );
                          })}
                        </div>

                        {totalGalleryPages > 1 && (
                          <div className="flex items-center justify-between border-t border-hairline pt-3 text-xs font-mono">
                            <span className="text-muted">
                              Showing {(galleryPage - 1) * GALLERY_PAGE_SIZE + 1}–
                              {Math.min(
                                galleryPage * GALLERY_PAGE_SIZE,
                                scanResult.media_items.length
                              )}{" "}
                              of {scanResult.media_items.length} items
                            </span>
                            <div className="flex items-center space-x-1.5">
                              <button
                                type="button"
                                disabled={galleryPage <= 1}
                                onClick={() => setGalleryPage((p) => Math.max(1, p - 1))}
                                className="px-2.5 py-1 bg-raised hover:bg-hairline/70 disabled:opacity-40 disabled:cursor-not-allowed border border-hairline rounded text-ink/80 flex items-center space-x-1 transition-all"
                              >
                                <ChevronLeft className="h-3.5 w-3.5" />
                                <span>Prev</span>
                              </button>
                              <span className="px-2.5 py-1 bg-page border border-hairline rounded text-ink/90">
                                Page {galleryPage} / {totalGalleryPages}
                              </span>
                              <button
                                type="button"
                                disabled={galleryPage >= totalGalleryPages}
                                onClick={() =>
                                  setGalleryPage((p) =>
                                    Math.min(totalGalleryPages, p + 1)
                                  )
                                }
                                className="px-2.5 py-1 bg-raised hover:bg-hairline/70 disabled:opacity-40 disabled:cursor-not-allowed border border-hairline rounded text-ink/80 flex items-center space-x-1 transition-all"
                              >
                                <span>Next</span>
                                <ChevronRight className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          </div>
                        )}
                      </>
                    );
                  })()}

                  <div className="flex items-center justify-between border-t border-hairline pt-2 text-[11px] font-mono">
                    <span className="text-muted">
                      Total {scanResult.media_items.length} items enumerated without downloading
                    </span>
                    <span className="text-emerald-600 dark:text-emerald-400 font-medium">
                      Multi-item batch queue active
                    </span>
                  </div>
                </div>
              )}

              {/* Discovered Single Media Card */}
              {scanResult?.media_item &&
                (!scanResult.media_items || scanResult.media_items.length <= 1) && (
                  <div className="bg-surface border border-hairline rounded-xl p-5 shadow-xl space-y-4">
                    <div className="flex items-center justify-between border-b border-hairline pb-3">
                    <div className="flex items-center space-x-2.5">
                      {scanResult.media_item.media_type === "image" ? (
                        <span className="px-2.5 py-1 bg-emerald-500/10 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 text-xs font-mono font-semibold rounded-md flex items-center space-x-1.5">
                          <ImageIcon className="h-3.5 w-3.5" />
                          <span>DIRECT IMAGE</span>
                        </span>
                      ) : scanResult.classified_url.category === "direct_video" ? (
                        <span className="px-2.5 py-1 bg-purple-500/10 border border-purple-500/30 text-purple-700 dark:text-purple-300 text-xs font-mono font-semibold rounded-md flex items-center space-x-1.5">
                          <Film className="h-3.5 w-3.5" />
                          <span>DIRECT VIDEO</span>
                        </span>
                      ) : (
                        <span className="px-2.5 py-1 bg-indigo-500/10 border border-indigo-500/30 text-indigo-700 dark:text-indigo-300 text-xs font-mono font-semibold rounded-md flex items-center space-x-1.5">
                          <Film className="h-3.5 w-3.5" />
                          <span>PLATFORM VIDEO (yt-dlp)</span>
                        </span>
                      )}
                      <span className="text-xs font-mono text-muted">
                        {scanResult.classified_url.domain}
                      </span>
                    </div>

                    <div className="flex items-center space-x-3">
                      <button
                        type="button"
                        onClick={handleSaveCurrentScanAsSource}
                        className="px-2.5 py-1 rounded text-xs font-mono font-medium flex items-center space-x-1.5 transition-all bg-page hover:bg-hairline/70 text-ink/80 border border-hairline"
                        title="Bookmark this source URL to track uploads and run incremental rescans"
                      >
                        <Bookmark className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
                        <span>Bookmark Source</span>
                      </button>
                      <div className="flex items-center space-x-1 text-xs text-emerald-600 dark:text-emerald-400 font-mono">
                        <CheckCircle2 className="h-4 w-4" />
                        <span>Classified Successfully</span>
                      </div>
                    </div>
                  </div>

                  <div className="flex gap-5">
                    {/* Visual Preview / Thumbnail */}
                    <div className="w-48 h-32 rounded-lg bg-page border border-hairline overflow-hidden flex items-center justify-center shrink-0">
                      {scanResult.media_item.thumbnail_url ? (
                        <img
                          src={scanResult.media_item.thumbnail_url}
                          alt={scanResult.media_item.title || "Discovered media"}
                          className="w-full h-full object-cover"
                        />
                      ) : (
                        <div className="flex flex-col items-center justify-center text-muted space-y-2">
                          <Film className="h-8 w-8 text-muted" />
                          <span className="text-[11px] font-mono">Video Stream</span>
                        </div>
                      )}
                    </div>

                    {/* Metadata Column */}
                    <div className="flex-1 flex flex-col justify-between text-xs font-mono space-y-2">
                      <div>
                        <h3 className="text-base font-bold text-ink font-sans truncate">
                          {scanResult.media_item.title || "Untitled Media"}
                        </h3>
                        <p className="text-[11px] text-muted truncate mt-0.5">
                          {scanResult.media_item.original_url}
                        </p>
                      </div>

                      <div className="grid grid-cols-3 gap-2 bg-raised p-2.5 rounded-lg border border-hairline text-[11px]">
                        <div>
                          <span className="text-muted block">File Size:</span>
                          <span className="text-ink font-semibold">
                            {formatBytes(scanResult.media_item.filesize_bytes)}
                          </span>
                        </div>
                        <div>
                          <span className="text-muted block">Container:</span>
                          <span className="text-ink uppercase font-semibold">
                            {scanResult.media_item.available_formats[0]?.container || "Unknown"}
                          </span>
                        </div>
                        <div>
                          <span className="text-muted block">Stream Type:</span>
                          <span className="text-emerald-600 dark:text-emerald-400 font-semibold">
                            {scanResult.classified_url.category === "direct_video" ||
                            scanResult.classified_url.category === "direct_image"
                              ? "Direct Source"
                              : "Extracted Stream"}
                          </span>
                        </div>
                      </div>

                      {/* Detected Formats Chips */}
                      {scanResult.media_item.available_formats.length > 1 && (
                        <div className="space-y-1">
                          <div className="flex items-center justify-between text-[11px] text-muted">
                            <span>Available Streams ({scanResult.media_item.available_formats.length} formats):</span>
                            {selectedFormat && (
                              <span className="text-purple-700 dark:text-purple-300 font-semibold">
                                Selected: {selectedFormat.resolution || selectedFormat.format_id} ({selectedFormat.container})
                                {selectedFormat.requires_merge && " [FFmpeg Merge]"}
                              </span>
                            )}
                          </div>
                          <div className="flex flex-wrap gap-1.5 max-h-20 overflow-y-auto">
                            {scanResult.media_item.available_formats.slice(0, 10).map((fmt) => {
                              const isSelected = selectedFormat?.format_id === fmt.format_id;
                              return (
                                <button
                                  type="button"
                                  key={fmt.format_id}
                                  onClick={() => setSelectedFormat(fmt)}
                                  className={`px-2 py-0.5 rounded text-[11px] flex items-center space-x-1 font-mono transition-all ${
                                    isSelected
                                      ? "bg-purple-500/15 border border-purple-500 text-ink shadow-sm shadow-purple-900/40"
                                      : "bg-page hover:bg-hairline/70 border border-hairline text-ink/80"
                                  }`}
                                >
                                  <span className="font-medium">{fmt.resolution || fmt.format_id}</span>
                                  {fmt.container && (
                                    <span className="text-muted text-[9px]">({fmt.container})</span>
                                  )}
                                  {fmt.requires_merge && (
                                    <span className="text-purple-700 dark:text-purple-300 text-[9px] px-1 bg-purple-500/10 rounded border border-purple-500/30 flex items-center space-x-0.5">
                                      <Sparkles className="h-2 w-2 text-purple-600 dark:text-purple-400" />
                                      <span>merge</span>
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}

                      <div className="flex items-center justify-between text-[11px] pt-2 border-t border-hairline">
                        <span className="text-muted font-mono">
                          Discovered at: {new Date(scanResult.media_item.created_at).toLocaleTimeString()}
                        </span>
                        <div className="flex items-center space-x-2">
                          <button
                            type="button"
                            onClick={() => handleOpenPreview(scanResult.media_item!)}
                            className="px-3.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline text-ink rounded-lg text-xs font-mono font-medium flex items-center space-x-1.5 transition-all cursor-pointer"
                          >
                            <Eye className="h-3.5 w-3.5" />
                            <span>Preview</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => handleStartDownload(scanResult.media_item!, selectedFormat)}
                            disabled={downloadingIds.has(scanResult.media_item.id)}
                            className="px-4 py-1.5 bg-accent hover:bg-accent-vivid text-on-accent rounded-lg text-xs font-mono font-medium flex items-center space-x-2 transition-all shadow-md shadow-accent/30 cursor-pointer"
                          >
                            {downloadingIds.has(scanResult.media_item.id) ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <Download className="h-3.5 w-3.5" />
                            )}
                            <span>
                              {selectedFormat?.requires_merge
                                ? "Download & Merge (FFmpeg)"
                                : "Download Now"}
                            </span>
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* Verification & Architecture Status Grid */}
              <div className="border border-hairline bg-surface rounded-xl p-6 space-y-4">
                <div className="flex items-center justify-between">
                  <div className="flex items-center space-x-2 text-ink font-semibold text-sm">
                    <ExternalLink className="h-4 w-4 text-accent" />
                    <span>3-Tier Architecture Verification Status</span>
                  </div>
                  <button
                    onClick={pingPythonEngine}
                    disabled={isPinging}
                    className="px-3 py-1 bg-raised hover:bg-hairline/70 border border-hairline text-xs text-ink rounded-md transition-colors font-mono"
                  >
                    {isPinging ? "Pinging..." : "Ping Python Engine"}
                  </button>
                </div>

                <div className="grid grid-cols-2 md:grid-cols-5 gap-3 text-xs font-mono">
                  <div className="bg-raised p-3 rounded-lg border border-hairline">
                    <span className="text-muted block mb-1">Desktop Shell:</span>
                    <span className="text-emerald-600 dark:text-emerald-400">Electron 33 (Isolated)</span>
                  </div>
                  <div className="bg-raised p-3 rounded-lg border border-hairline">
                    <span className="text-muted block mb-1">Renderer:</span>
                    <span className="text-emerald-600 dark:text-emerald-400">React 18 + Vite 5 + Tailwind</span>
                  </div>
                  <div className="bg-raised p-3 rounded-lg border border-hairline">
                    <span className="text-muted block mb-1">Preload Bridge:</span>
                    <span className="text-emerald-600 dark:text-emerald-400">{ipcStatus}</span>
                  </div>
                  <div className="bg-raised p-3 rounded-lg border border-hairline">
                    <span className="text-muted block mb-1">Python Engine:</span>
                    <span className={pythonStatus?.connected ? "text-emerald-600 dark:text-emerald-400" : "text-amber-600 dark:text-amber-400"}>
                      {pythonStatus?.connected
                        ? `Connected (${pythonLatency ?? 0}ms)`
                        : "Disconnected"}
                    </span>
                  </div>
                  <div className="bg-raised p-3 rounded-lg border border-hairline">
                    <span className="text-muted block mb-1">FFmpeg Processor:</span>
                    <span className={ffmpegInfo?.installed ? "text-purple-600 dark:text-purple-400" : "text-amber-600 dark:text-amber-400"}>
                      {ffmpegInfo?.installed
                        ? `Ready (${ffmpegInfo.version?.split("-")[0] || "Active"})`
                        : "Not Installed"}
                    </span>
                  </div>
                </div>

                {/* Python Child-Process Engine Diagnostics */}
                {pythonStatus?.info && (
                  <div className="bg-raised/60 border border-hairline rounded-lg p-3 text-xs font-mono space-y-1.5 text-ink/80">
                    <div className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-2">
                      Python Engine Runtime (JSON-RPC over Stdio)
                    </div>
                    <div className="grid grid-cols-2 gap-2 text-[11px]">
                      <div>
                        <span className="text-muted">Engine Version: </span>
                        <span className="text-ink font-medium">
                          v{pythonPing?.version || pythonStatus.info.engine_version}
                        </span>
                      </div>
                      <div>
                        <span className="text-muted">Python Runtime: </span>
                        <span className="text-ink font-medium">{pythonStatus.info.python_version}</span>
                      </div>
                      <div>
                        <span className="text-muted">Process PID: </span>
                        <span className="text-emerald-600 dark:text-emerald-400 font-medium">{pythonStatus.pid}</span>
                      </div>
                      <div>
                        <span className="text-muted">Round-trip Ping: </span>
                        <span className="text-emerald-600 dark:text-emerald-400 font-medium">
                          {pythonLatency !== null ? `${pythonLatency}ms (${pythonPing?.message || "pong"})` : "—"}
                        </span>
                      </div>
                      <div className="col-span-2 truncate">
                        <span className="text-muted">Download Dir: </span>
                        <span className="text-ink/80">{pythonStatus.info.download_dir}</span>
                      </div>
                      <div className="col-span-2 truncate">
                        <span className="text-muted">Data Dir: </span>
                        <span className="text-ink/80">{pythonStatus.info.data_dir}</span>
                      </div>
                      <div className="col-span-2 truncate">
                        <span className="text-muted">FFmpeg Binary: </span>
                        <span className="text-purple-700 dark:text-purple-300 font-mono text-[11px]">
                          {ffmpegInfo?.ffmpeg_path || "Not detected in PATH"}
                        </span>
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </div>
          ) : null}

          {/* Scan History View */}
          {activeTab === "history" && (
            <div className="max-w-4xl mx-auto space-y-6">
              <div className="flex items-center justify-between">
                <div>
                  <h1 className="text-2xl font-bold tracking-tight text-ink">
                    Scan History
                  </h1>
                  <p className="text-sm text-muted mt-1">
                    Local audit log of all URL scans and discovered media sources stored in SQLite.
                  </p>
                </div>
                <div className="flex items-center space-x-2">
                  <button
                    onClick={fetchScanHistory}
                    disabled={scanHistoryLoading}
                    className="px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-ink/80 flex items-center space-x-1.5 transition-colors"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${scanHistoryLoading ? "animate-spin" : ""}`} />
                    <span>Refresh</span>
                  </button>
                  {scanHistory.length > 0 && (
                    <button
                      onClick={() => handleClearHistory()}
                      className="px-3 py-1.5 bg-red-500/10 hover:bg-red-500/20 border border-red-500/30 rounded-md text-xs font-mono text-red-700 dark:text-red-300 flex items-center space-x-1.5 transition-colors"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      <span>Clear History</span>
                    </button>
                  )}
                </div>
              </div>

              {scanHistoryLoading && scanHistory.length === 0 ? (
                <div className="py-20 flex flex-col items-center justify-center space-y-3 text-muted">
                  <Loader2 className="h-6 w-6 animate-spin text-accent" />
                  <span className="text-xs font-mono">Loading scan history from SQLite...</span>
                </div>
              ) : scanHistory.length === 0 ? (
                <div className="py-20 flex flex-col items-center justify-center space-y-3 bg-surface border border-hairline rounded-xl text-center p-8">
                  <History className="h-10 w-10 text-muted stroke-1" />
                  <h3 className="text-sm font-semibold text-ink">No Scan History</h3>
                  <p className="text-xs text-muted max-w-sm">
                    Scanned URLs and discovered media collections are automatically recorded here.
                  </p>
                  <button
                    onClick={() => setActiveTab("scan")}
                    className="mt-2 px-4 py-2 bg-accent hover:bg-accent-vivid text-on-accent rounded-lg text-xs font-medium transition-colors"
                  >
                    Scan a URL
                  </button>
                </div>
              ) : (
                <div className="space-y-3">
                  {scanHistory.map((scan) => (
                    <div
                      key={scan.id}
                      className="bg-surface border border-hairline rounded-xl p-4 flex flex-col space-y-3 hover:border-hairline-strong transition-all"
                    >
                      <div className="flex items-center justify-between">
                        <div className="flex items-center space-x-3 min-w-0">
                          {/* Thumbnail / Category Icon */}
                          <div className="w-12 h-12 rounded-lg bg-band border border-hairline overflow-hidden flex items-center justify-center shrink-0">
                            {scan.preview_thumbnail ? (
                              <img
                                src={scan.preview_thumbnail}
                                alt={scan.title_hint || "Preview"}
                                className="w-full h-full object-cover"
                              />
                            ) : scan.category === "direct_video" || scan.category === "channel" ? (
                              <Film className="h-5 w-5 text-purple-600 dark:text-purple-400" />
                            ) : (
                              <ImageIcon className="h-5 w-5 text-emerald-600 dark:text-emerald-400" />
                            )}
                          </div>

                          <div className="space-y-0.5 min-w-0">
                            <div className="flex items-center space-x-2">
                              <span className="font-semibold text-sm text-ink truncate max-w-md">
                                {scan.title_hint || scan.domain || scan.raw_url}
                              </span>
                              <span className="px-2 py-0.5 rounded text-[11px] font-mono uppercase bg-page border border-hairline text-ink/80 shrink-0">
                                {scan.category.replace("_", " ")}
                              </span>
                              {scan.item_count > 0 && (
                                <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-sky-500/10 border border-sky-500/30 text-sky-700 dark:text-sky-300 shrink-0">
                                  {scan.item_count} items
                                </span>
                              )}
                            </div>
                            <div className="flex items-center space-x-3 text-xs font-mono text-muted">
                              <span className="truncate max-w-sm">{scan.raw_url}</span>
                              <span>·</span>
                              <span>{new Date(scan.scanned_at).toLocaleString()}</span>
                            </div>
                          </div>
                        </div>

                        <div className="flex items-center space-x-2 shrink-0">
                          <button
                            onClick={() => handleInspectScan(scan)}
                            className="px-3 py-1.5 bg-page hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-ink/80 flex items-center space-x-1.5 transition-colors"
                          >
                            <Eye className="h-3.5 w-3.5" />
                            <span>Inspect</span>
                          </button>
                          <button
                            onClick={() => handleReScan(scan.raw_url)}
                            className="px-3 py-1.5 bg-accent/90 hover:bg-accent-vivid rounded-md text-xs font-mono text-on-accent flex items-center space-x-1.5 transition-colors shadow-sm shadow-accent/20"
                          >
                            <RefreshCw className="h-3 w-3" />
                            <span>Rescan</span>
                          </button>
                          <button
                            onClick={() => handleClearHistory(scan.id)}
                            className="px-2.5 py-1.5 bg-page hover:bg-red-500/10 border border-hairline hover:border-red-500/30 rounded-md text-xs font-mono text-muted hover:text-red-600 dark:hover:text-red-300 flex items-center space-x-1 transition-colors"
                            title="Clear this scan entry"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            <span>Clear</span>
                          </button>
                        </div>
                      </div>

                      {/* Expanded items list if this scan is inspected */}
                      {selectedScanDetail?.scan.id === scan.id && (
                        <div className="border-t border-hairline pt-3 space-y-3">
                          <div className="flex items-center justify-between text-xs font-mono text-muted">
                            <span>Discovered Items in this Scan ({selectedScanDetail.items.length})</span>
                            <button
                              onClick={() => setSelectedScanDetail(null)}
                              className="text-muted hover:text-ink"
                            >
                              Close
                            </button>
                          </div>
                          {selectedScanDetail.loading ? (
                            <div className="py-6 flex items-center justify-center space-x-2 text-xs font-mono text-muted">
                              <Loader2 className="h-4 w-4 animate-spin text-accent" />
                              <span>Loading scan items from database...</span>
                            </div>
                          ) : (
                            <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3 max-h-60 overflow-y-auto pr-1">
                              {selectedScanDetail.items.map((it, idx) => (
                                <div
                                  key={it.id || idx}
                                  className="bg-page border border-hairline rounded-lg p-2 flex flex-col space-y-2 relative"
                                >
                                  <div className="w-full h-20 rounded bg-page border border-hairline overflow-hidden flex items-center justify-center relative">
                                    {it.thumbnail_url ? (
                                      <img
                                        src={it.thumbnail_url}
                                        alt={it.title || `Item ${idx + 1}`}
                                        className="w-full h-full object-cover"
                                      />
                                    ) : it.media_type === "video" ? (
                                      <Film className="h-5 w-5 text-muted" />
                                    ) : (
                                      <ImageIcon className="h-5 w-5 text-muted" />
                                    )}
                                  </div>
                                  <div className="text-[11px] font-mono truncate text-ink">
                                    {it.title || `Item #${idx + 1}`}
                                  </div>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Download Library View (Folder-Structured from download_dir + JSON manifests) */}
          {activeTab === "library" && (
            <DownloadLibraryView
              onPreviewItem={(item, localPath) => handleOpenPreview(item, localPath)}
              onDownloadItem={(item) => void handleStartDownload(item)}
              onOpenScan={() => setActiveTab("scan")}
              onOpenExternal={openExternal}
            />
          )}

          {activeTab === "smart-collections" && (
            <SmartCollectionsView
              onOpenPreview={(item, localPath) => void handleOpenPreview(item, localPath)}
            />
          )}

          {/* Download Manager View */}
          {activeTab === "downloads" && (
            <div className="max-w-4xl mx-auto space-y-6">
              <div className="space-y-4">
                <div>
                  <h1 className="text-2xl font-bold tracking-tight text-ink">
                    Download Manager
                  </h1>
                  <p className="text-sm text-muted mt-1">
                    Chunked HTTP/HTTPS streaming, atomic .part renaming, real-time speed &amp; ETA telemetry.
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {/* Concurrency Selector */}
                  <div className="flex items-center space-x-1.5 bg-raised border border-hairline px-2.5 py-1 rounded-md text-xs font-mono">
                    <SlidersHorizontal className="h-3.5 w-3.5 text-muted" />
                    <span className="text-muted">Slots:</span>
                    {[1, 2, 3, 5, 8].map((num) => (
                      <button
                        key={num}
                        onClick={() => handleSetConcurrency(num)}
                        className={`px-1.5 py-0.5 rounded text-[11px] transition-colors ${
                          concurrency === num
                            ? "bg-accent text-on-accent font-bold"
                            : "text-muted hover:text-ink"
                        }`}
                        title={`Set max concurrent active downloads to ${num}`}
                      >
                        {num}
                      </button>
                    ))}
                    {queueState && (
                      <span className="text-[11px] text-muted border-l border-hairline pl-1.5">
                        {queueState.active_count} active / {queueState.pending_count} queued
                      </span>
                    )}
                  </div>

                  {/* Quick Bandwidth Speed Limit Selector */}
                  <div className="flex items-center space-x-1.5 bg-raised border border-hairline px-2.5 py-1 rounded-md text-xs font-mono">
                    <Gauge className="h-3.5 w-3.5 text-cyan-600 dark:text-cyan-400" />
                    <span className="text-muted">Limit:</span>
                    {[
                      { label: "∞", val: 0, title: "Unlimited speed" },
                      { label: "500K", val: 500, title: "500 KB/s limit" },
                      { label: "1M", val: 1024, title: "1 MB/s limit" },
                      { label: "2M", val: 2048, title: "2 MB/s limit" },
                      { label: "5M", val: 5120, title: "5 MB/s limit" },
                      { label: "10M", val: 10240, title: "10 MB/s limit" },
                    ].map((item) => (
                      <button
                        key={item.val}
                        onClick={() => handleSetSpeedLimit(item.val)}
                        className={`px-1.5 py-0.5 rounded text-[11px] transition-colors ${
                          speedLimitKbps === item.val
                            ? "bg-cyan-700 text-white font-bold"
                            : "text-muted hover:text-ink"
                        }`}
                        title={item.title}
                      >
                        {item.label}
                      </button>
                    ))}
                    {speedLimitKbps > 0 &&
                      ![500, 1024, 2048, 5120, 10240].includes(speedLimitKbps) && (
                        <span className="px-1.5 py-0.5 rounded text-[11px] bg-cyan-700 text-white font-bold">
                          {speedLimitKbps >= 1024
                            ? `${(speedLimitKbps / 1024).toFixed(1)}M`
                            : `${speedLimitKbps}K`}
                        </span>
                      )}
                  </div>

                  {/* Batch Global Actions */}
                  <div className="flex items-center space-x-1.5">
                    <button
                      onClick={handlePauseAll}
                      className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-blue-700 dark:text-blue-300 flex items-center space-x-1 transition-colors"
                      title="Pause all running & queued downloads"
                    >
                      <Pause className="h-3 w-3" />
                      <span>Pause All</span>
                    </button>
                    <button
                      onClick={handleResumeAll}
                      className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-emerald-700 dark:text-emerald-300 flex items-center space-x-1 transition-colors"
                      title="Resume all paused downloads"
                    >
                      <Play className="h-3 w-3" />
                      <span>Resume All</span>
                    </button>
                    {strictFailedCount > 0 && (
                      <button
                        type="button"
                        onClick={handleRetryAll}
                        disabled={retryingAll}
                        className="px-2.5 py-1.5 bg-red-500/10 hover:bg-red-500/20 border border-red-500/35 rounded-md text-xs font-mono text-red-700 dark:text-red-300 flex items-center space-x-1 transition-colors disabled:opacity-50"
                        title="Retry all failed downloads safely"
                      >
                        <RotateCcw className={`h-3 w-3 ${retryingAll ? "animate-spin" : ""}`} />
                        <span>{retryingAll ? "Retrying..." : `Retry All (${strictFailedCount})`}</span>
                      </button>
                    )}
                    <button
                      onClick={handleCancelAll}
                      className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-amber-700 dark:text-amber-300 flex items-center space-x-1 transition-colors"
                      title="Cancel all active & queued downloads"
                    >
                      <XCircle className="h-3 w-3" />
                      <span>Cancel All</span>
                    </button>
                    <button
                      onClick={handleClearCompleted}
                      className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-muted hover:text-red-600 dark:hover:text-red-300 flex items-center space-x-1 transition-colors"
                      title="Clear completed, failed & cancelled tasks from list"
                    >
                      <Trash2 className="h-3 w-3" />
                      <span>Clear Finished</span>
                    </button>
                  </div>

                  {pythonStatus?.info?.download_dir && (
                    <button
                      onClick={() => handleOpenFileOrFolder(pythonStatus.info?.download_dir)}
                      className="px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-ink/80 flex items-center space-x-1.5 transition-colors"
                      title={`Open ${pythonStatus.info.download_dir}`}
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      <span>Folder</span>
                    </button>
                  )}
                  <button
                    onClick={() => {
                      void Promise.all([fetchDownloadTasks(), fetchQueueState()]);
                    }}
                    disabled={downloadTasksLoading}
                    className="px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-ink/80 flex items-center space-x-1.5 transition-colors disabled:opacity-50"
                    title="Refresh download queue"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${downloadTasksLoading ? "animate-spin" : ""}`} />
                    <span>Refresh</span>
                  </button>
                  <button
                    onClick={() => handleRecoverTasks(true)}
                    disabled={isRecovering}
                    className="px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-amber-700 dark:text-amber-300 flex items-center space-x-1.5 transition-colors"
                    title="Scan and recover interrupted download tasks from disk & database"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${isRecovering ? "animate-spin text-amber-600 dark:text-amber-400" : ""}`} />
                    <span>Recover</span>
                  </button>
                </div>
              </div>

              {/* Interrupted Tasks Crash Recovery Banner */}
              {recoveryBanner && (
                <div className="bg-amber-500/10 border border-amber-500/30 rounded-xl p-4 flex items-center justify-between gap-4 text-amber-700 dark:text-amber-300">
                  <div className="flex items-center gap-3">
                    <RefreshCw className="w-5 h-5 text-amber-600 dark:text-amber-400 flex-shrink-0 animate-pulse" />
                    <div>
                      <p className="text-sm font-semibold text-ink">Session Recovery</p>
                      <p className="text-xs text-amber-700 dark:text-amber-300 mt-0.5">{recoveryBanner.message}</p>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {recoveryBanner.paused_count > 0 && (
                      <button
                        onClick={handleResumeAll}
                        className="px-3 py-1.5 bg-amber-600 hover:bg-amber-500 text-white rounded-lg text-xs font-semibold shadow-md transition"
                      >
                        Resume All ({recoveryBanner.paused_count})
                      </button>
                    )}
                    <button
                      onClick={() => setRecoveryBanner(null)}
                      className="px-2.5 py-1.5 text-muted hover:text-ink rounded-lg text-xs transition"
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              )}

              {/* Filter Pills */}
              <div className="flex items-center space-x-2 border-b border-hairline pb-3">
                {[
                  { id: "all", label: "All Tasks", count: queueFilterCounts.all },
                  { id: "active", label: "Active", count: queueFilterCounts.active },
                  { id: "paused", label: "Paused", count: queueFilterCounts.paused },
                  { id: "completed", label: "Completed", count: queueFilterCounts.completed },
                  { id: "failed", label: "Failed / Cancelled", count: queueFilterCounts.failed },
                ].map((tab) => (
                  <button
                    key={tab.id}
                    onClick={() => {
                      setDownloadFilter(tab.id as typeof downloadFilter);
                      setQueuePage(1);
                    }}
                    className={`px-3 py-1 rounded-md text-xs font-mono uppercase tracking-wider transition-all flex items-center space-x-1.5 ${
                      downloadFilter === tab.id
                        ? "bg-accent text-on-accent font-semibold shadow-sm shadow-accent/30"
                        : "bg-surface text-muted hover:text-ink hover:bg-raised"
                    }`}
                  >
                    <span>{tab.label}</span>
                    <span className="text-[11px] opacity-75">({tab.count})</span>
                  </button>
                ))}
              </div>

              {/* Task List */}
              {downloadTasksLoading && downloadTasks.length === 0 ? (
                <div className="py-20 flex flex-col items-center justify-center space-y-3 text-muted">
                  <Loader2 className="h-6 w-6 animate-spin text-accent" />
                  <span className="text-xs font-mono">Loading download tasks from SQLite...</span>
                </div>
              ) : (() => {
                const filtered = downloadTasks.filter((t) => {
                  if (downloadFilter === "active") {
                    return isTaskActive(t.status);
                  }
                  if (downloadFilter === "paused") {
                    return t.status === "paused";
                  }
                  if (downloadFilter === "completed") {
                    return t.status === "completed";
                  }
                  if (downloadFilter === "failed") {
                    return t.status === "failed" || t.status === "cancelled";
                  }
                  return true;
                });

                if (filtered.length === 0) {
                  return (
                    <div className="py-20 flex flex-col items-center justify-center space-y-3 bg-surface border border-hairline rounded-xl text-center p-8">
                      <Download className="h-10 w-10 text-muted stroke-1" />
                      <h3 className="text-sm font-semibold text-ink">
                        {downloadFilter === "all"
                          ? "No Downloads Queued"
                          : `No ${downloadFilter} downloads`}
                      </h3>
                      <p className="text-xs text-muted max-w-sm">
                        Scan media from any supported URL or pick an item from your library to start streaming to disk.
                      </p>
                      <button
                        onClick={() => setActiveTab("scan")}
                        className="mt-2 px-4 py-2 bg-accent hover:bg-accent-vivid text-on-accent rounded-lg text-xs font-medium transition-colors"
                      >
                        Go to Scanner
                      </button>
                    </div>
                  );
                }

                const QUEUE_PAGE_SIZE = 30;
                const totalQueuePages = Math.ceil(filtered.length / QUEUE_PAGE_SIZE);
                const pagedTasks = filtered.slice(
                  (queuePage - 1) * QUEUE_PAGE_SIZE,
                  queuePage * QUEUE_PAGE_SIZE
                );

                return (
                  <div className="space-y-3">
                    {pagedTasks.map((task) => {
                      const isRunning = isTaskActive(task.status);
                      const isCompleted = task.status === "completed";
                      const isFailed = task.status === "failed";
                      const isCancelled = task.status === "cancelled";

                      return (
                        <div
                          key={task.id}
                          className="bg-surface border border-hairline rounded-xl p-4 flex flex-col space-y-3 hover:border-hairline-strong transition-all"
                        >
                          <div className="flex items-center justify-between">
                            <div className="flex items-center space-x-3 min-w-0">
                              {/* Media Thumbnail */}
                              <div className="w-14 h-14 rounded-lg bg-band border border-hairline overflow-hidden flex items-center justify-center shrink-0">
                                {task.media_item?.thumbnail_url ? (
                                  <img
                                    src={task.media_item.thumbnail_url}
                                    alt={task.media_item.title || "Download"}
                                    loading="lazy"
                                    className="w-full h-full object-cover"
                                  />
                                ) : task.media_item?.media_type === "video" ? (
                                  <Film className="h-6 w-6 text-purple-600 dark:text-purple-400" />
                                ) : (
                                  <ImageIcon className="h-6 w-6 text-emerald-600 dark:text-emerald-400" />
                                )}
                              </div>

                              {/* Meta info */}
                              <div className="space-y-0.5 min-w-0">
                                <div className="flex items-center space-x-2">
                                  <span className="font-semibold text-sm text-ink truncate max-w-md font-sans">
                                    {task.media_item?.title || "Untitled Media"}
                                  </span>
                                  <span className="px-2 py-0.5 rounded text-[11px] font-mono uppercase bg-page border border-hairline text-ink/80 shrink-0">
                                    {task.selected_format?.container ||
                                      task.media_item?.available_formats?.[0]?.container ||
                                      task.media_item?.media_type ||
                                      "file"}
                                  </span>
                                  {task.selected_format?.resolution && (
                                    <span className="px-1.5 py-0.5 rounded text-[11px] font-mono bg-purple-500/10 border border-purple-500/30 text-purple-700 dark:text-purple-300 shrink-0">
                                      {task.selected_format.resolution}
                                    </span>
                                  )}
                                </div>
                                <div className="flex items-center space-x-3 text-xs font-mono text-muted">
                                  <span>Author: {task.media_item?.author || "Unknown"}</span>
                                  <span>·</span>
                                  <span className="truncate max-w-xs">
                                    {task.media_item?.original_url}
                                  </span>
                                </div>
                              </div>
                            </div>

                            {/* Status Badge & Actions */}
                            <div className="flex items-center space-x-2 shrink-0">
                              {task.status === "merging" && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-purple-500/10 border border-purple-500/30 text-purple-700 dark:text-purple-300 flex items-center space-x-1.5 animate-pulse shadow-sm shadow-purple-900/40">
                                  <Sparkles className="h-3 w-3 animate-spin text-purple-600 dark:text-purple-400" />
                                  <span>FFmpeg Merging</span>
                                </span>
                              )}
                              {(task.status === "stalled" || task.status === "retry_scheduled") && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-orange-500/10 border border-orange-500/30 text-orange-700 dark:text-orange-300 flex items-center space-x-1.5">
                                  <Loader2 className="h-3 w-3 animate-spin text-orange-600 dark:text-orange-400" />
                                  <span>{formatTaskStatusLabel(task.status)}</span>
                                </span>
                              )}
                              {(task.status === "downloading" ||
                                task.status === "queued" ||
                                task.status === "scanning" ||
                                task.status === "connecting" ||
                                task.status === "waiting_for_response" ||
                                task.status === "verifying" ||
                                task.status === "finalizing") && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-amber-500/10 border border-amber-500/30 text-amber-700 dark:text-amber-300 flex items-center space-x-1.5">
                                  <Loader2 className="h-3 w-3 animate-spin text-amber-600 dark:text-amber-400" />
                                  <span>{formatTaskStatusLabel(task.status)}</span>
                                </span>
                              )}
                              {task.status === "paused" && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-blue-500/10 border border-blue-500/30 text-blue-700 dark:text-blue-300 flex items-center space-x-1.5 shadow-sm shadow-blue-900/40">
                                  <Pause className="h-3.5 w-3.5 text-blue-600 dark:text-blue-400" />
                                  <span>Paused</span>
                                </span>
                              )}
                              {isCompleted && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-emerald-500/10 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 flex items-center space-x-1.5">
                                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                                  <span>Completed</span>
                                </span>
                              )}
                              {isFailed && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-red-500/10 border border-red-500/30 text-red-700 dark:text-red-300 flex items-center space-x-1.5">
                                  <AlertCircle className="h-3.5 w-3.5 text-red-600 dark:text-red-400" />
                                  <span>Failed</span>
                                </span>
                              )}
                              {isCancelled && (
                                <span className="px-2.5 py-1 rounded-md text-xs font-mono uppercase bg-raised border border-hairline-strong text-muted flex items-center space-x-1.5">
                                  <XCircle className="h-3.5 w-3.5 text-muted" />
                                  <span>Cancelled</span>
                                </span>
                              )}

                              {/* Action Buttons */}
                              {isRunning && (
                                <div className="flex items-center space-x-1.5">
                                  <button
                                    onClick={() => handlePauseDownload(task.id)}
                                    className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline-strong rounded-md text-xs font-mono text-blue-700 dark:text-blue-300 flex items-center space-x-1 transition-colors"
                                    title="Pause active download"
                                  >
                                    <Pause className="h-3.5 w-3.5" />
                                    <span>Pause</span>
                                  </button>
                                  <button
                                    onClick={() => handleCancelDownload(task.id)}
                                    className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline-strong rounded-md text-xs font-mono text-red-700 dark:text-red-300 flex items-center space-x-1 transition-colors"
                                    title="Cancel active download"
                                  >
                                    <XCircle className="h-3.5 w-3.5" />
                                    <span>Cancel</span>
                                  </button>
                                </div>
                              )}
                              {task.status === "paused" && (
                                <div className="flex items-center space-x-1.5">
                                  <button
                                    onClick={() => handleResumeDownload(task.id)}
                                    className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline-strong rounded-md text-xs font-mono text-emerald-700 dark:text-emerald-300 flex items-center space-x-1 transition-colors"
                                    title="Resume paused download"
                                  >
                                    <Play className="h-3.5 w-3.5" />
                                    <span>Resume</span>
                                  </button>
                                  <button
                                    onClick={() => handleCancelDownload(task.id)}
                                    className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline-strong rounded-md text-xs font-mono text-red-700 dark:text-red-300 flex items-center space-x-1 transition-colors"
                                    title="Cancel paused download"
                                  >
                                    <XCircle className="h-3.5 w-3.5" />
                                    <span>Cancel</span>
                                  </button>
                                </div>
                              )}
                              {isCompleted && task.destination_path && task.media_item && (
                                <div className="flex items-center space-x-1.5">
                                  <button
                                    onClick={() =>
                                      handleOpenPreview(
                                        task.media_item,
                                        task.destination_path
                                      )
                                    }
                                    className="px-2.5 py-1.5 bg-sky-500/10 hover:bg-sky-500/20 border border-sky-500/30 rounded-md text-xs font-mono text-sky-700 dark:text-sky-300 flex items-center space-x-1.5 transition-colors cursor-pointer"
                                    title="Preview downloaded file"
                                  >
                                    <Eye className="h-3.5 w-3.5" />
                                    <span>Preview</span>
                                  </button>
                                  <button
                                    onClick={() => handleOpenFileOrFolder(task.destination_path)}
                                    className="px-2.5 py-1.5 bg-emerald-500/10 hover:bg-emerald-500/20 border border-emerald-500/30 rounded-md text-xs font-mono text-emerald-700 dark:text-emerald-300 flex items-center space-x-1.5 transition-colors cursor-pointer"
                                    title={`Show in folder: ${task.destination_path}`}
                                  >
                                    <FolderOpen className="h-3.5 w-3.5" />
                                    <span>Show File</span>
                                  </button>
                                  <button
                                    onClick={() =>
                                      handlePromptDelete(task.media_item, task.destination_path)
                                    }
                                    className="p-1.5 bg-red-500/10 hover:bg-red-500/20 border border-red-500/30 rounded-md text-red-700 dark:text-red-300 flex items-center justify-center transition-colors cursor-pointer"
                                    title="Delete task and downloaded file"
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                  </button>
                                </div>
                              )}
                              {(isFailed || isCancelled) && (
                                <>
                                  <button
                                    onClick={() =>
                                      isFailed && window.api?.retryDownload
                                        ? void handleRetryDownload(task.id)
                                        : void handleStartDownload(
                                            task.media_item,
                                            task.selected_format
                                          )
                                    }
                                    className="px-2.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-xs font-mono text-ink flex items-center space-x-1.5 transition-colors"
                                    title="Retry download"
                                  >
                                    <RotateCcw className="h-3.5 w-3.5" />
                                    <span>Retry</span>
                                  </button>
                                  <button
                                    onClick={() => void handleDeleteDownloadTask(task.id)}
                                    className="px-2.5 py-1.5 bg-red-500/10 hover:bg-red-500/20 border border-red-500/30 rounded-md text-xs font-mono text-red-700 dark:text-red-300 flex items-center space-x-1.5 transition-colors"
                                    title="Remove this task from the download list"
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                    <span>Delete</span>
                                  </button>
                                </>
                              )}
                            </div>
                          </div>

                          {/* Progress bar */}
                          <div className="space-y-1.5">
                            <div className="w-full h-2 rounded-full bg-band overflow-hidden border border-hairline">
                              <div
                                className={`h-full transition-all duration-300 ${
                                  isCompleted
                                    ? "bg-emerald-500"
                                    : isFailed
                                    ? "bg-red-500"
                                    : isCancelled
                                    ? "bg-faint"
                                    : "bg-gradient-to-r from-accent via-purple-600 to-indigo-500"
                                }`}
                                style={{
                                  width: `${Math.min(
                                    100,
                                    Math.max(0, task.progress_percent)
                                  )}%`,
                                }}
                              />
                            </div>

                            {/* Telemetry line */}
                            <div className="flex items-center justify-between text-[11px] font-mono text-muted">
                              <div className="flex items-center space-x-3">
                                <span>
                                  {formatBytes(task.bytes_downloaded)}
                                  {task.total_bytes
                                    ? ` / ${formatBytes(task.total_bytes)}`
                                    : ""}
                                </span>
                                <span>·</span>
                                <span className="font-semibold text-ink">
                                  {task.progress_percent.toFixed(1)}%
                                </span>
                                {isRunning &&
                                  task.speed_bytes_sec !== undefined &&
                                  task.speed_bytes_sec > 0 && (
                                    <>
                                      <span>·</span>
                                      <span className="text-emerald-600 dark:text-emerald-400">
                                        {formatSpeed(task.speed_bytes_sec)}
                                      </span>
                                    </>
                                  )}
                                {isRunning &&
                                  task.total_bytes &&
                                  task.speed_bytes_sec &&
                                  task.speed_bytes_sec > 0 && (
                                    <>
                                      <span>·</span>
                                      <span>
                                        ETA:{" "}
                                        {formatEta(
                                          (task.total_bytes - task.bytes_downloaded) /
                                            task.speed_bytes_sec
                                        )}
                                      </span>
                                    </>
                                  )}
                              </div>

                              <div className="truncate max-w-sm text-right">
                                {task.destination_path ? (
                                  <span
                                    className="text-ink/80"
                                    title={task.destination_path}
                                  >
                                    {task.destination_path.split(/[\\/]/).pop()}
                                  </span>
                                ) : (
                                  <span>
                                    {new Date(task.created_at).toLocaleTimeString()}
                                  </span>
                                )}
                              </div>
                            </div>

                            {/* Merging detail status */}
                            {task.status === "merging" && (
                              <div className="text-[11px] font-mono text-purple-700 dark:text-purple-300 bg-purple-500/10 p-2.5 rounded-lg border border-purple-500/30 flex items-center space-x-2">
                                <Sparkles className="h-3.5 w-3.5 text-purple-600 dark:text-purple-400 shrink-0 animate-spin" />
                                <span>{task.current_operation || task.error_message || "Multiplexing separate video & audio streams using FFmpeg..."}</span>
                              </div>
                            )}

                            {/* Active stall / retry / waiting operation notice */}
                            {(task.status === "stalled" ||
                              task.status === "retry_scheduled" ||
                              task.status === "connecting" ||
                              task.status === "waiting_for_response" ||
                              task.status === "verifying" ||
                              task.status === "finalizing") &&
                              task.current_operation && (
                                <div className="text-[11px] font-mono text-amber-700 dark:text-amber-300 bg-amber-500/10 p-2 rounded-lg border border-amber-500/30 flex items-center justify-between gap-2">
                                  <span className="truncate">{task.current_operation}</span>
                                  {task.retry_count > 0 && (
                                    <span className="shrink-0 opacity-80">
                                      Retry #{task.retry_count}
                                    </span>
                                  )}
                                </div>
                              )}

                            {/* Error message detail if failed */}
                            {task.status === "failed" && task.error_message && (
                              <div className="text-[11px] font-mono text-red-700 dark:text-red-300 bg-red-500/10 p-2.5 rounded-lg border border-red-500/30">
                                Error: {task.error_message}
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })}

                    {totalQueuePages > 1 && (
                      <div className="flex items-center justify-between border-t border-hairline pt-3 text-xs font-mono">
                        <span className="text-muted">
                          Showing {(queuePage - 1) * QUEUE_PAGE_SIZE + 1}–
                          {Math.min(
                            queuePage * QUEUE_PAGE_SIZE,
                            filtered.length
                          )}{" "}
                          of {filtered.length} tasks
                        </span>
                        <div className="flex items-center space-x-1.5">
                          <button
                            type="button"
                            disabled={queuePage <= 1}
                            onClick={() => setQueuePage((p) => Math.max(1, p - 1))}
                            className="px-2.5 py-1 bg-raised hover:bg-hairline/70 disabled:opacity-40 disabled:cursor-not-allowed border border-hairline rounded text-ink/80 flex items-center space-x-1 transition-all"
                          >
                            <ChevronLeft className="h-3.5 w-3.5" />
                            <span>Prev</span>
                          </button>
                          <span className="px-2.5 py-1 bg-page border border-hairline rounded text-ink/90">
                            Page {queuePage} / {totalQueuePages}
                          </span>
                          <button
                            type="button"
                            disabled={queuePage >= totalQueuePages}
                            onClick={() =>
                              setQueuePage((p) => Math.min(totalQueuePages, p + 1))
                            }
                            className="px-2.5 py-1 bg-raised hover:bg-hairline/70 disabled:opacity-40 disabled:cursor-not-allowed border border-hairline rounded text-ink/80 flex items-center space-x-1 transition-all"
                          >
                            <span>Next</span>
                            <ChevronRight className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })()}
            </div>
          )}

          {/* TAB 5: FAVORITES & SAVED SOURCES */}
          {(activeTab === "favorites" || activeTab === "saved") && (
            <SavedSourcesView
              key={activeTab}
              mode={activeTab === "favorites" ? "favorites" : "saved"}
              onScanUrl={(url) => {
                handleReScan(url);
              }}
              onAutoRescanFavorites={(selectedSources) => {
                if (selectedSources.length === 0) return;
                setScanWorkspaceState((prev) => ({ ...prev, focusedJobId: null }));
                setActiveTab("scan");
                void scanJobs.startSequentialQueue(
                  selectedSources.map((s) => ({
                    id: s.id,
                    url: s.url,
                    title: s.title,
                    platform: s.platform,
                  })),
                  {
                    include_images: true,
                    include_videos: true,
                    only_new: true,
                    use_favorite_cache: true,
                  }
                );
              }}
              onBatchDownload={(items) => {
                handleStartBatchDownload(items);
              }}
              onNavigateToDownloads={() => setActiveTab("downloads")}
            />
          )}

          {/* TAB 6: APPLICATION SETTINGS */}
          {activeTab === "settings" && (
            <SettingsView
              systemInfo={systemInfo}
              pythonStatus={pythonStatus}
              ffmpegInfo={ffmpegInfo}
              initialSection={settingsSection}
              onConcurrencyChange={(val) => setConcurrency(val)}
              onSpeedLimitChange={(val) => setSpeedLimitKbps(val)}
              onThemeChange={(theme, origin) =>
                setThemePreference(theme, { persist: false, origin })
              }
              onPreferencesUpdated={(updated) => {
                if (typeof updated.default_video_resolution === "string") {
                  setPreferredResolution(updated.default_video_resolution);
                }
              }}
              theme={themePreference}
              updateInfo={updateInfo}
              checkingUpdates={checkingUpdates}
              onCheckUpdates={() => void handleCheckUpdates()}
              onOpenExternal={openExternal}
            />
          )}

          {activeTab !== "scan" &&
            activeTab !== "history" &&
            activeTab !== "library" &&
            activeTab !== "smart-collections" &&
            activeTab !== "favorites" &&
            activeTab !== "saved" &&
            activeTab !== "downloads" &&
            activeTab !== "settings" && (
            <div className="max-w-2xl mx-auto text-center py-24 space-y-3">
              <h2 className="text-lg font-bold text-ink capitalize">
                {activeTab.replace("-", " ")}
              </h2>
              <p className="text-sm text-muted">
                This subsystem view will be connected in its designated roadmap milestone.
              </p>
              <button
                onClick={() => setActiveTab("scan")}
                className="mt-4 px-4 py-2 bg-raised text-xs text-ink rounded-md hover:bg-raised"
              >
                Return to Scan Media
              </button>
            </div>
          )}
        </div>
      </main>

      {/* ========================================================= */}
      {/* MODAL 1: MEDIA PREVIEW (IMAGE LIGHTBOX & AUDIO/VIDEO PLAYER) */}
      {/* ========================================================= */}
      {previewModal.isOpen && previewModal.mediaItem && (
        <>
          {previewModal.mode === "lightbox" ? (
            /* High-Resolution Image Lightbox Modal */
            <div
              className="fixed inset-0 z-50 bg-black/95 backdrop-blur-md flex flex-col justify-between p-6 select-none animate-in fade-in duration-200"
              onClick={() => setPreviewModal((prev) => ({ ...prev, isOpen: false }))}
            >
              {/* Lightbox Header Bar */}
              <div
                className="flex items-center justify-between z-10"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="space-y-0.5 max-w-xl">
                  <h3 className="text-sm font-bold text-white truncate">
                    {previewModal.mediaItem.title || "Image Preview"}
                  </h3>
                  <div className="flex items-center space-x-2 text-xs font-mono text-white/70">
                    <span>Author: {previewModal.mediaItem.author || "Unknown"}</span>
                    <span>·</span>
                    <span className="uppercase text-emerald-400">
                      {previewModal.mediaItem.available_formats[0]?.container || "IMAGE"}
                    </span>
                    {previewModal.localPath && (
                      <span className="px-1.5 py-0.5 bg-emerald-500/20 border border-emerald-500/40 rounded text-[11px] text-emerald-300">
                        Local File
                      </span>
                    )}
                  </div>
                </div>

                {/* Toolbar Controls */}
                <div className="flex items-center space-x-2 bg-page border border-hairline rounded-xl px-3 py-1.5 shadow-xl">
                  <button
                    type="button"
                    onClick={() =>
                      setPreviewModal((prev) => ({
                        ...prev,
                        zoom: Math.max(0.25, Number((prev.zoom - 0.25).toFixed(2))),
                      }))
                    }
                    className="p-1.5 text-ink/80 hover:text-ink rounded hover:bg-raised transition-colors"
                    title="Zoom Out (-)"
                  >
                    <ZoomOut className="h-4 w-4" />
                  </button>

                  <span className="text-xs font-mono font-medium text-ink/90 min-w-12 text-center">
                    {Math.round(previewModal.zoom * 100)}%
                  </span>

                  <button
                    type="button"
                    onClick={() =>
                      setPreviewModal((prev) => ({
                        ...prev,
                        zoom: Math.min(4, Number((prev.zoom + 0.25).toFixed(2))),
                      }))
                    }
                    className="p-1.5 text-ink/80 hover:text-ink rounded hover:bg-raised transition-colors"
                    title="Zoom In (+)"
                  >
                    <ZoomIn className="h-4 w-4" />
                  </button>

                  <button
                    type="button"
                    onClick={() =>
                      setPreviewModal((prev) => ({ ...prev, zoom: 1, rotation: 0 }))
                    }
                    className="p-1.5 text-ink/80 hover:text-ink rounded hover:bg-raised transition-colors"
                    title="Reset Zoom (0)"
                  >
                    <RotateCcw className="h-4 w-4" />
                  </button>

                  <button
                    type="button"
                    onClick={() =>
                      setPreviewModal((prev) => ({
                        ...prev,
                        rotation: (prev.rotation + 90) % 360,
                      }))
                    }
                    className="p-1.5 text-ink/80 hover:text-ink rounded hover:bg-raised transition-colors"
                    title="Rotate 90° (R)"
                  >
                    <RotateCw className="h-4 w-4" />
                  </button>

                  <div className="h-4 w-px bg-raised mx-1" />

                  <button
                    type="button"
                    onClick={() => setPreviewModal((prev) => ({ ...prev, isOpen: false }))}
                    className="p-1.5 text-ink/80 hover:text-red-500 rounded hover:bg-raised transition-colors"
                    title="Close (Escape)"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
              </div>

              {/* Lightbox Center Image Viewport */}
              <div
                className="flex-1 flex items-center justify-center overflow-hidden p-4 cursor-grab"
                onClick={(e) => e.stopPropagation()}
              >
                <img
                  src={
                    previewModal.streamUrl ||
                    (previewModal.localPath && window.api?.toMediaLoaderUrl
                      ? window.api.toMediaLoaderUrl(previewModal.localPath)
                      : previewModal.mediaItem.original_url ||
                        previewModal.mediaItem.thumbnail_url ||
                        "")
                  }
                  alt={previewModal.mediaItem.title || "Preview"}
                  referrerPolicy="no-referrer"
                  onError={() => {
                    if (
                      previewModal.mediaItem?.thumbnail_url &&
                      previewModal.streamUrl !== previewModal.mediaItem.thumbnail_url
                    ) {
                      setPreviewModal((prev) => ({
                        ...prev,
                        streamUrl: prev.mediaItem?.thumbnail_url || null,
                      }));
                    }
                  }}
                  style={{
                    transform: `scale(${previewModal.zoom}) rotate(${previewModal.rotation}deg)`,
                    transition: "transform 0.15s ease-out",
                  }}
                  className="max-w-full max-h-[75vh] object-contain shadow-2xl rounded-md pointer-events-auto"
                />
              </div>

              {/* Lightbox Footer Bar */}
              <div
                className="flex items-center justify-between z-10 text-xs font-mono text-white/60 border-t border-white/10 pt-3"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-center space-x-3">
                  <span>Size: {formatBytes(previewModal.mediaItem.filesize_bytes)}</span>
                  <span>·</span>
                  <span>
                    Resolution:{" "}
                    {previewModal.mediaItem.available_formats[0]?.resolution ||
                      "Original Quality"}
                  </span>
                  <span>·</span>
                  <span className="truncate max-w-sm text-white/60">
                    {previewModal.localPath || previewModal.mediaItem.source_url}
                  </span>
                </div>

                <div className="flex items-center space-x-2">
                  {!previewModal.localPath && (
                    <button
                      type="button"
                      onClick={() => void handleToggleSkipInPreview()}
                      disabled={Boolean(previewModal.skipBusy)}
                      className={`px-3 py-1.5 rounded-md border flex items-center space-x-1.5 transition-colors disabled:opacity-50 ${
                        previewModal.isSkipped
                          ? "bg-amber-500/20 border-amber-500/40 text-amber-300 hover:bg-amber-500/30"
                          : "bg-raised border-hairline text-ink hover:border-amber-500/40"
                      }`}
                    >
                      <EyeOff className="h-3.5 w-3.5" />
                      <span>{previewModal.isSkipped ? "Skipped (Unskip)" : "Skip"}</span>
                    </button>
                  )}
                  {previewModal.localPath ? (
                    <button
                      type="button"
                      onClick={() => handleOpenFileOrFolder(previewModal.localPath)}
                      className="px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-ink flex items-center space-x-1.5 transition-colors"
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      <span>Show in Folder</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => handleStartDownload(previewModal.mediaItem!)}
                      className="px-3 py-1.5 bg-accent hover:bg-accent-vivid text-on-accent rounded-md flex items-center space-x-1.5 transition-colors shadow-md shadow-accent/30"
                    >
                      <Download className="h-3.5 w-3.5" />
                      <span>Download Image</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => handleOpenExportModal(previewModal.mediaItem!)}
                    className="px-3 py-1.5 bg-page hover:bg-raised border border-hairline rounded-md text-purple-700 dark:text-purple-300 flex items-center space-x-1.5 transition-colors"
                  >
                    <FileJson className="h-3.5 w-3.5" />
                    <span>Export JSON</span>
                  </button>
                </div>
              </div>
            </div>
          ) : (
            /* Video / Audio In-App Media Player Modal */
            <div
              className="fixed inset-0 z-50 bg-black/85 backdrop-blur-md flex items-center justify-center p-6 select-none animate-in fade-in duration-200"
              onClick={() => {
                previewRequestSeqRef.current++;
                setPreviewModal((prev) => ({ ...prev, isOpen: false, preparingFallback: false }));
              }}
            >
              <div
                className="bg-page border border-hairline rounded-2xl w-full max-w-4xl p-6 shadow-2xl space-y-4"
                onClick={(e) => e.stopPropagation()}
              >
                {/* Player Header */}
                <div className="flex items-center justify-between border-b border-hairline pb-3">
                  <div className="space-y-0.5 min-w-0 pr-4">
                    <div className="flex items-center space-x-2">
                      <span className="font-bold text-sm text-ink truncate">
                        {previewModal.mediaItem.title || "Media Player"}
                      </span>
                      <span className="px-2 py-0.5 rounded text-[11px] font-mono uppercase bg-raised border border-hairline text-ink/80 shrink-0">
                        {previewModal.mediaItem.available_formats[0]?.container ||
                          previewModal.mediaItem.media_type}
                      </span>
                      {previewModal.localPath && (
                        <span className="px-1.5 py-0.5 bg-emerald-500/10 border border-emerald-500/30 rounded text-[11px] font-mono text-emerald-700 dark:text-emerald-300 shrink-0">
                          Direct Local Stream
                        </span>
                      )}
                    </div>
                    <p className="text-xs font-mono text-muted truncate">
                      Author: {previewModal.mediaItem.author || "Unknown"} · Source:{" "}
                      {previewModal.mediaItem.source_url}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => {
                      previewRequestSeqRef.current++;
                      setPreviewModal((prev) => ({
                        ...prev,
                        isOpen: false,
                        preparingFallback: false,
                      }));
                    }}
                    className="p-1.5 text-muted hover:text-ink rounded-lg hover:bg-raised transition-colors"
                    title="Close Player (Escape)"
                  >
                    <X className="h-5 w-5" />
                  </button>
                </div>

                {/* Player Body */}
                <div className="flex flex-col items-center justify-center bg-black/90 rounded-xl overflow-hidden border border-hairline min-h-64 relative">
                  {previewModal.mediaItem.media_type === "audio" ? (
                    /* Audio Player Layout */
                    <div className="py-12 px-8 w-full max-w-lg flex flex-col items-center space-y-6">
                      <div className="w-24 h-24 rounded-full bg-gradient-to-tr from-pink-600 to-purple-600 flex items-center justify-center shadow-xl shadow-pink-900/30 animate-pulse">
                        <Music className="h-10 w-10 text-ink" />
                      </div>
                      <div className="text-center space-y-1">
                        <h4 className="font-bold text-sm text-ink">
                          {previewModal.mediaItem.title || "Audio Track"}
                        </h4>
                        <p className="text-xs font-mono text-muted">
                          {previewModal.mediaItem.author}
                        </p>
                      </div>
                      <audio
                        ref={mediaPlayerRef as React.RefObject<HTMLAudioElement>}
                        controls
                        autoPlay
                        src={
                          previewModal.streamUrl ||
                          (previewModal.localPath && window.api?.toMediaLoaderUrl
                            ? window.api.toMediaLoaderUrl(previewModal.localPath)
                            : previewModal.mediaItem.available_formats.find((f) => f.url)?.url ||
                              previewModal.mediaItem.original_url)
                        }
                        className="w-full"
                      />
                    </div>
                  ) : previewModal.preparingFallback ? (
                    <div className="py-12 px-6 max-w-md text-center space-y-3">
                      <Loader2 className="h-8 w-8 animate-spin text-accent mx-auto" />
                      <p className="text-xs font-mono text-ink">
                        Preparing compatible H.264 preview copy (original file untouched)...
                      </p>
                    </div>
                  ) : previewModal.previewError ? (
                    <div className="py-12 px-6 max-w-md text-center space-y-3">
                      {previewModal.mediaItem.thumbnail_url && (
                        <img
                          src={previewModal.mediaItem.thumbnail_url}
                          alt={previewModal.mediaItem.title || "Video thumbnail"}
                          referrerPolicy="no-referrer"
                          onError={(e) => {
                            e.currentTarget.style.display = "none";
                          }}
                          className="mx-auto max-h-48 rounded-lg object-contain border border-white/10"
                        />
                      )}
                      <p className="text-xs font-mono text-amber-300">
                        {previewModal.previewError}
                      </p>
                      {previewModal.localPath && window.api?.openMediaExternally && (
                        <button
                          type="button"
                          onClick={() => void window.api?.openMediaExternally?.(previewModal.localPath!)}
                          className="mx-auto px-3 py-1.5 bg-accent hover:bg-accent-vivid text-on-accent rounded-md inline-flex items-center space-x-1.5 text-xs font-mono transition-colors"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                          <span>Open in Player</span>
                        </button>
                      )}
                    </div>
                  ) : (
                    /* Video Player Layout */
                    <video
                      ref={mediaPlayerRef as React.RefObject<HTMLVideoElement>}
                      controls
                      autoPlay
                      playsInline
                      poster={previewModal.mediaItem.thumbnail_url || undefined}
                      src={
                        previewModal.streamUrl ||
                        (previewModal.localPath && window.api?.toMediaLoaderUrl
                          ? window.api.toMediaLoaderUrl(previewModal.localPath)
                          : previewModal.mediaItem.available_formats?.find(
                              (f) =>
                                f.url &&
                                ((f.video_codec && f.video_codec.toLowerCase() !== "none") ||
                                  (!f.requires_merge &&
                                    ["mp4", "webm", "mov", "m4v", "ogv"].includes(
                                      (f.container || "").toLowerCase()
                                    ) &&
                                    !/audio/i.test(f.format_id || ""))) &&
                                !/\.m3u8(?:$|\?)|\/hls_playlist\//i.test(f.url)
                            )?.url ||
                            previewModal.mediaItem.original_url)
                      }
                      onLoadedMetadata={(e) => {
                        if (
                          e.currentTarget.videoWidth === 0 &&
                          previewModal.localPath &&
                          !previewModal.fallbackTriedLocal
                        ) {
                          void handleVideoPlaybackError();
                        }
                      }}
                      onError={() => void handleVideoPlaybackError()}
                      className="w-full max-h-[62vh] rounded-xl bg-black object-contain shadow-2xl"
                    />
                  )}
                </div>

                {/* Player Controls & Diagnostics Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono text-muted pt-1">
                  <div className="flex items-center space-x-2">
                    <span className="text-[11px] text-muted">Speed:</span>
                    {[0.5, 0.75, 1.0, 1.25, 1.5, 2.0].map((rate) => (
                      <button
                        type="button"
                        key={rate}
                        onClick={() => handleSetPlaybackRate(rate)}
                        className={`px-2 py-0.5 rounded text-[11px] font-mono transition-colors ${
                          playbackSpeed === rate
                            ? "bg-accent text-on-accent font-semibold"
                            : "bg-raised text-muted hover:text-ink"
                        }`}
                      >
                        {rate}x
                      </button>
                    ))}
                  </div>

                  <div className="flex items-center space-x-2">
                    {!previewModal.localPath && (
                      <button
                        type="button"
                        onClick={() => void handleToggleSkipInPreview()}
                        disabled={Boolean(previewModal.skipBusy)}
                        className={`px-3 py-1.5 rounded-md border flex items-center space-x-1.5 transition-colors disabled:opacity-50 ${
                          previewModal.isSkipped
                            ? "bg-amber-500/15 border-amber-500/40 text-amber-700 dark:text-amber-300"
                            : "bg-raised border-hairline text-ink hover:border-amber-500/40"
                        }`}
                      >
                        <EyeOff className="h-3.5 w-3.5" />
                        <span>{previewModal.isSkipped ? "Skipped (Unskip)" : "Skip"}</span>
                      </button>
                    )}
                    {previewModal.localPath ? (
                      <>
                        {window.api?.openMediaExternally && (
                          <button
                            type="button"
                            onClick={() =>
                              void window.api?.openMediaExternally?.(previewModal.localPath!)
                            }
                            className="px-3 py-1.5 bg-accent hover:bg-accent-vivid text-on-accent rounded-md flex items-center space-x-1.5 transition-colors"
                          >
                            <ExternalLink className="h-3.5 w-3.5" />
                            <span>Open in Player</span>
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => handleOpenFileOrFolder(previewModal.localPath)}
                          className="px-3 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline rounded-md text-ink flex items-center space-x-1.5 transition-colors"
                        >
                          <FolderOpen className="h-3.5 w-3.5" />
                          <span>Show File</span>
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={() => handleStartDownload(previewModal.mediaItem!)}
                        className="px-3 py-1.5 bg-accent hover:bg-accent-vivid text-on-accent rounded-md flex items-center space-x-1.5 transition-colors shadow-md shadow-accent/30"
                      >
                        <Download className="h-3.5 w-3.5" />
                        <span>Download Stream</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => handleOpenExportModal(previewModal.mediaItem!)}
                      className="px-3 py-1.5 bg-page hover:bg-raised border border-hairline rounded-md text-purple-700 dark:text-purple-300 flex items-center space-x-1.5 transition-colors"
                    >
                      <FileJson className="h-3.5 w-3.5" />
                      <span>Export JSON</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}
        </>
      )}

      {/* ========================================================= */}
      {/* MODAL 2: METADATA EXPORT MODAL */}
      {/* ========================================================= */}
      {exportModal.isOpen && exportModal.mediaItem && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-6 select-none animate-in fade-in duration-200"
          onClick={() => setExportModal((prev) => ({ ...prev, isOpen: false }))}
        >
          <div
            className="bg-page border border-hairline rounded-2xl w-full max-w-2xl p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Modal Header */}
            <div className="flex items-center justify-between border-b border-hairline pb-3">
              <div className="flex items-center space-x-2.5">
                <div className="p-2 rounded-lg bg-purple-500/10 border border-purple-500/30 text-purple-700 dark:text-purple-300">
                  <FileJson className="h-5 w-5" />
                </div>
                <div>
                  <h3 className="text-sm font-bold text-ink">Media Metadata Export</h3>
                  <p className="text-xs font-mono text-muted">
                    Comprehensive JSON export of media discovery details and download task state.
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setExportModal((prev) => ({ ...prev, isOpen: false }))}
                className="p-1.5 text-muted hover:text-ink rounded-lg hover:bg-raised transition-colors"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            {/* JSON Code Viewer */}
            {exportModal.loading ? (
              <div className="py-20 flex flex-col items-center justify-center space-y-3 text-muted">
                <Loader2 className="h-6 w-6 animate-spin text-purple-600 dark:text-purple-400" />
                <span className="text-xs font-mono">Generating formatted metadata JSON...</span>
              </div>
            ) : (
              <pre className="bg-surface border border-hairline rounded-xl p-4 text-xs font-mono text-emerald-700 dark:text-emerald-300 max-h-96 overflow-y-auto whitespace-pre-wrap select-text leading-relaxed">
                {JSON.stringify(exportModal.metadata, null, 2)}
              </pre>
            )}

            {/* Actions Footer */}
            <div className="flex items-center justify-between pt-2 border-t border-hairline">
              <span className="text-[11px] font-mono text-muted">
                Item ID: {exportModal.mediaItem.id}
              </span>
              <div className="flex items-center space-x-2">
                <button
                  type="button"
                  onClick={async () => {
                    if (!exportModal.metadata) return;
                    await navigator.clipboard.writeText(
                      JSON.stringify(exportModal.metadata, null, 2)
                    );
                    setExportModal((prev) => ({ ...prev, copied: true }));
                    setTimeout(() => {
                      setExportModal((prev) => ({ ...prev, copied: false }));
                    }, 2000);
                  }}
                  className="px-3.5 py-1.5 bg-raised hover:bg-hairline/70 border border-hairline text-xs font-mono text-ink rounded-lg flex items-center space-x-1.5 transition-colors"
                >
                  {exportModal.copied ? (
                    <>
                      <Check className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                      <span className="text-emerald-600 dark:text-emerald-400 font-semibold">Copied!</span>
                    </>
                  ) : (
                    <>
                      <Copy className="h-3.5 w-3.5" />
                      <span>Copy JSON</span>
                    </>
                  )}
                </button>

                <button
                  type="button"
                  onClick={() => {
                    if (!exportModal.metadata) return;
                    const jsonStr = JSON.stringify(exportModal.metadata, null, 2);
                    const blob = new Blob([jsonStr], { type: "application/json" });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    const safeTitle = (exportModal.mediaItem?.title || "media").replace(
                      /[^a-zA-Z0-9_-]/g,
                      "_"
                    );
                    a.download = `${safeTitle}_metadata.json`;
                    a.click();
                    URL.revokeObjectURL(url);
                  }}
                  className="px-4 py-1.5 bg-purple-700 hover:bg-purple-600 text-xs font-mono text-white font-medium rounded-lg flex items-center space-x-1.5 transition-colors shadow-md shadow-purple-900/30"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span>Download .json</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ========================================================= */}
      {/* MODAL 3: SAFE DELETION CONFIRMATION MODAL */}
      {/* ========================================================= */}
      {deleteConfirm.isOpen && deleteConfirm.mediaItem && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-6 select-none animate-in fade-in duration-200"
          onClick={() => setDeleteConfirm((prev) => ({ ...prev, isOpen: false }))}
        >
          <div
            className="bg-page border border-red-500/30 rounded-2xl w-full max-w-md p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Modal Header */}
            <div className="flex items-center space-x-3 text-red-600 dark:text-red-400">
              <div className="p-2 rounded-lg bg-red-500/10 border border-red-500/30">
                <AlertCircle className="h-5 w-5" />
              </div>
              <h3 className="text-base font-bold text-ink">Delete Media Item</h3>
            </div>

            {/* Modal Details */}
            <div className="space-y-3 text-xs text-ink/80">
              <p>
                Are you sure you want to remove this media item from your local SQLite library?
              </p>
              <div className="bg-surface border border-hairline rounded-xl p-3 space-y-1">
                <p className="font-semibold text-ink truncate">
                  {deleteConfirm.mediaItem.title || "Untitled Media"}
                </p>
                <p className="text-[11px] font-mono text-muted truncate">
                  Author: {deleteConfirm.mediaItem.author || "Unknown"} ·{" "}
                  {formatBytes(deleteConfirm.mediaItem.filesize_bytes)}
                </p>
              </div>

              {/* Disk deletion toggle if file exists */}
              {deleteConfirm.localPath && (
                <label className="flex items-start space-x-2.5 text-xs text-ink/80 bg-red-500/10 border border-red-500/30 p-3 rounded-xl cursor-pointer">
                  <input
                    type="checkbox"
                    checked={deleteConfirm.deleteDiskFile}
                    onChange={(e) =>
                      setDeleteConfirm((prev) => ({
                        ...prev,
                        deleteDiskFile: e.target.checked,
                      }))
                    }
                    className="mt-0.5 rounded border-red-500/40 text-accent focus:ring-accent"
                  />
                  <div className="space-y-0.5 min-w-0">
                    <span className="font-medium text-red-700 dark:text-red-300 block">
                      Also permanently delete file from disk
                    </span>
                    <span className="text-[11px] font-mono text-muted block truncate" title={deleteConfirm.localPath}>
                      {deleteConfirm.localPath}
                    </span>
                  </div>
                </label>
              )}
            </div>

            {/* Modal Actions */}
            <div className="flex items-center justify-end space-x-2 pt-2 border-t border-hairline">
              <button
                type="button"
                onClick={() => setDeleteConfirm((prev) => ({ ...prev, isOpen: false }))}
                disabled={deleteConfirm.loading}
                className="px-4 py-2 bg-raised hover:bg-hairline/70 border border-hairline text-xs font-mono text-ink/80 rounded-lg transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleConfirmDelete}
                disabled={deleteConfirm.loading}
                className="px-4 py-2 bg-red-600 hover:bg-red-500 text-xs font-mono font-medium text-white rounded-lg flex items-center space-x-1.5 transition-colors shadow-md shadow-red-900/30"
              >
                {deleteConfirm.loading ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Trash2 className="h-3.5 w-3.5" />
                )}
                <span>Delete Permanently</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ========================================================= */}
      {/* MODAL 4: SOFTWARE UPDATE POPUP */}
      {/* ========================================================= */}
      {updateModalOpen && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4 animate-in fade-in duration-150"
          onClick={() => {
            if (updateInfo?.latestVersion) {
              setDismissedUpdateVersion(updateInfo.latestVersion);
            }
            setUpdateModalOpen(false);
          }}
        >
          <div
            className="bg-page border border-hairline rounded-2xl w-full max-w-md p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-accent/30 bg-accent/10 text-accent">
                  <Download className="h-5 w-5" />
                </div>
                <div>
                  <h3 className="text-base font-bold text-ink">
                    {updateInfo?.hasUpdate
                      ? `New Update Available (${updateInfo.latestVersion})`
                      : "XakuMedia Updates"}
                  </h3>
                  <p className="text-xs font-mono text-muted">
                    Installed version: v{updateInfo?.currentVersion || systemInfo?.version || "2.3.0"}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  if (updateInfo?.latestVersion) {
                    setDismissedUpdateVersion(updateInfo.latestVersion);
                  }
                  setUpdateModalOpen(false);
                }}
                className="p-1 text-muted hover:text-ink rounded-lg hover:bg-raised"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {checkingUpdates ? (
              <div className="flex items-center gap-2 rounded-xl border border-hairline bg-surface p-4 text-xs font-mono text-muted">
                <Loader2 className="h-4 w-4 animate-spin text-accent" />
                <span>Checking GitHub Releases...</span>
              </div>
            ) : updateInfo?.hasUpdate ? (
              <div className="space-y-3">
                <p className="text-xs text-muted leading-relaxed">
                  A newer release (<span className="font-mono font-semibold text-ink">{updateInfo.latestVersion}</span>) is ready. Click Download Update to open the installer — your settings, cookies, and JSON progress will stay intact.
                </p>
                {updateInfo.notes && (
                  <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded-xl border border-hairline bg-surface p-3 font-mono text-[11px] text-ink/85">
                    {updateInfo.notes}
                  </pre>
                )}
              </div>
            ) : updateInfo?.status === "error" ? (
              <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs font-mono text-amber-700 dark:text-amber-300">
                {updateInfo.error || "Could not reach GitHub Releases."}
              </p>
            ) : (
              <p className="rounded-xl border border-hairline bg-surface p-3.5 text-xs font-mono text-emerald-700 dark:text-emerald-300">
                {updateInfo?.status === "up_to_date"
                  ? `You are up to date (${updateInfo.latestVersion || `v${updateInfo.currentVersion}`}).`
                  : "No newer GitHub release found yet."}
              </p>
            )}

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-hairline">
              <button
                type="button"
                onClick={() => {
                  if (updateInfo?.latestVersion) {
                    setDismissedUpdateVersion(updateInfo.latestVersion);
                  }
                  setUpdateModalOpen(false);
                }}
                className="px-3.5 py-2 rounded-lg border border-hairline bg-raised text-xs font-mono text-ink/80 hover:text-ink transition-colors"
              >
                {updateInfo?.hasUpdate ? "Later" : "Close"}
              </button>
              {!updateInfo?.hasUpdate && (
                <button
                  type="button"
                  onClick={() => void handleCheckUpdates(false)}
                  disabled={checkingUpdates}
                  className="px-3.5 py-2 rounded-lg border border-hairline bg-surface text-xs font-mono text-ink hover:bg-raised transition-colors flex items-center gap-1.5 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${checkingUpdates ? "animate-spin" : ""}`} />
                  <span>Check Again</span>
                </button>
              )}
              {updateInfo?.hasUpdate && (
                <button
                  type="button"
                  onClick={() => {
                    openExternal(updateInfo.downloadUrl || updateInfo.releaseUrl);
                    setUpdateModalOpen(false);
                  }}
                  className="px-4 py-2 rounded-lg bg-accent hover:bg-accent-vivid text-on-accent text-xs font-semibold flex items-center gap-1.5 shadow-sm shadow-accent/25 transition-colors"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span>Download Update</span>
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default App;
