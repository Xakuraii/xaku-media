import type { DiscoveredMediaItem } from "../../../../desktop/shared/types";
import { isItemHandled, isItemSkipped } from "./types";
import { chooseFormat } from "./utils";

export const DEFAULT_LONG_VIDEO_SECONDS = 120; // 2 minutes
export const DEFAULT_LARGE_FILE_MB = 25; // 25 MB

export interface ReviewFilterOptions {
  showNewOnly: boolean;
  hideSkipped: boolean;
  skippedOnly: boolean;
  longVideosOnly: boolean;
  longVideoMinSeconds: number;
  largeFilesOnly: boolean;
  largeFileMinMb: number;
  includeUnknownSize: boolean;
  preferredResolution?: string;
  downloaded: Set<string>;
  skipped: Set<string>;
}

/** Resolve best known file size (bytes) for display & size filtering, or null if unknown. */
export function resolveItemFileSizeBytes(
  item: DiscoveredMediaItem,
  preferredResolution?: string
): number | null {
  const chosen = chooseFormat(item, preferredResolution);
  const candidate = chosen?.filesize_bytes ?? item.filesize_bytes;
  if (typeof candidate === "number" && Number.isFinite(candidate) && candidate > 0) {
    return candidate;
  }
  return null;
}

/** Check whether a discovered media item matches all active Scan Media review filters. */
export function itemMatchesReviewFilter(
  item: DiscoveredMediaItem,
  opts: ReviewFilterOptions
): boolean {
  const itemSkipped = isItemSkipped(item, opts.skipped);

  if (opts.skippedOnly) {
    if (!itemSkipped) return false;
  } else {
    if (opts.showNewOnly && isItemHandled(item, opts.downloaded, opts.skipped)) {
      return false;
    }
    if (opts.hideSkipped && itemSkipped) {
      return false;
    }
  }

  if (opts.longVideosOnly) {
    if (item.media_type !== "video") return false;
    const minSeconds = Math.max(1, opts.longVideoMinSeconds || DEFAULT_LONG_VIDEO_SECONDS);
    if (
      typeof item.duration_seconds !== "number" ||
      !Number.isFinite(item.duration_seconds) ||
      item.duration_seconds < minSeconds
    ) {
      return false;
    }
  }

  if (opts.largeFilesOnly) {
    const thresholdBytes =
      Math.max(1, opts.largeFileMinMb || DEFAULT_LARGE_FILE_MB) * 1024 * 1024;
    const bytes = resolveItemFileSizeBytes(item, opts.preferredResolution);
    if (bytes === null) {
      if (!opts.includeUnknownSize) return false;
    } else if (bytes < thresholdBytes) {
      return false;
    }
  }

  return true;
}
