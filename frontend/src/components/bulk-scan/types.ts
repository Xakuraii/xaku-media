import type { Dispatch, SetStateAction } from "react";
import type {
  DiscoveredMediaItem,
  ScanJobSnapshot,
  ScanPost,
} from "../../../../desktop/shared/types";
import type { PersistentScanWorkspaceState } from "./selectionUtils";
import type { useScanJobs } from "./useScanJobs";

export type MediaFilter = "all" | "image" | "video" | "album";

export interface JobEntry {
  snapshot: ScanJobSnapshot;
  posts: PostWithScan[];
}

export interface PostWithScan extends ScanPost {
  /** Client-side association used for scan filtering/deletion. */
  _job_id: string;
  _scan_id?: string | null;
}

export type ErrorAction =
  | { label: string; kind: "settings"; section: "cookies" }
  | { label: string; kind: "external"; url: string };

export interface ScanErrorInfo {
  title: string;
  summary: string;
  steps: string[];
  actions: ErrorAction[];
  code?: string | null;
}

export interface AutoRescanTarget {
  id?: string;
  url: string;
  title?: string;
  platform?: string | null;
}

export interface AutoRescanQueueStatus {
  active: boolean;
  total: number;
  completedCount: number;
  currentIndex: number;
  currentTarget: AutoRescanTarget | null;
  currentJobId: string | null;
  failures: Array<{ title: string; url: string; reason: string }>;
  stoppedReason?: string | null;
}

export type ScanJobsController = ReturnType<typeof useScanJobs>;

export interface BulkScanViewProps {
  scanJobs: ScanJobsController;
  prefillUrl?: string;
  onPrefillConsumed?: () => void;
  onDownloadStarted?: () => void;
  onOpenSettings?: (section?: "cookies") => void;
  onOpenExternal?: (url: string) => void;
  workspaceState?: PersistentScanWorkspaceState;
  onWorkspaceStateChange?: Dispatch<SetStateAction<PersistentScanWorkspaceState>>;
  onPreviewItem?: (
    item: DiscoveredMediaItem,
    options?: {
      isSkipped?: boolean;
      onToggleSkip?: () => Promise<boolean>;
    }
  ) => void;
}

export function isItemDownloaded(
  item: DiscoveredMediaItem,
  downloaded: Set<string>
): boolean {
  return itemKeys(item).some((key) => downloaded.has(key));
}

export function isItemSkipped(item: DiscoveredMediaItem, skipped: Set<string>): boolean {
  return itemKeys(item).some((key) => skipped.has(key));
}

/** True when a scan item was downloaded or explicitly skipped before. */
export function isItemHandled(
  item: DiscoveredMediaItem,
  downloaded: Set<string>,
  skipped: Set<string> = new Set()
): boolean {
  return isItemDownloaded(item, downloaded) || isItemSkipped(item, skipped);
}

/** Stable per-attachment keys used to remember a handled item locally. */
export function itemKeys(item: DiscoveredMediaItem): string[] {
  const pidKey = item.provider_media_id
    ? `${item.provider_media_id}#${item.attachment_index ?? 0}`
    : "";
  return [item.id, pidKey, item.original_url ?? ""].filter(Boolean);
}
