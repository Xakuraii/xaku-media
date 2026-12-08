import type { SavedSourceRecord } from "../../../desktop/shared/types";
import { decodePercentText } from "./bulk-scan/utils";

export type PlatformCategory =
  | "all"
  | "facebook"
  | "instagram"
  | "tiktok"
  | "x"
  | "youtube"
  | "others";

export type ConcretePlatformCategory = Exclude<PlatformCategory, "all">;

export const PLATFORM_CATEGORY_ORDER: ReadonlyArray<ConcretePlatformCategory> = [
  "facebook",
  "instagram",
  "tiktok",
  "x",
  "youtube",
  "others",
];

export const PLATFORM_CATEGORY_TABS: ReadonlyArray<{ id: PlatformCategory; label: string }> = [
  { id: "all", label: "All" },
  { id: "facebook", label: "FB" },
  { id: "instagram", label: "IG" },
  { id: "tiktok", label: "TikTok" },
  { id: "x", label: "X" },
  { id: "youtube", label: "YT" },
  { id: "others", label: "Others" },
];

export const PLATFORM_CATEGORY_LABELS: Record<ConcretePlatformCategory, string> = {
  facebook: "Facebook",
  instagram: "Instagram",
  tiktok: "TikTok",
  x: "X (Twitter)",
  youtube: "YouTube",
  others: "Others",
};

export function classifySourcePlatform(source: SavedSourceRecord): ConcretePlatformCategory {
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

export interface SourcePlatformGroup {
  platform: ConcretePlatformCategory;
  label: string;
  sources: SavedSourceRecord[];
}

export function groupSourcesByPlatform(sources: SavedSourceRecord[]): SourcePlatformGroup[] {
  const buckets = new Map<ConcretePlatformCategory, SavedSourceRecord[]>();
  for (const key of PLATFORM_CATEGORY_ORDER) {
    buckets.set(key, []);
  }
  for (const source of sources) {
    const key = classifySourcePlatform(source);
    buckets.get(key)!.push(source);
  }
  const groups: SourcePlatformGroup[] = [];
  for (const key of PLATFORM_CATEGORY_ORDER) {
    const list = buckets.get(key) || [];
    if (list.length > 0) {
      groups.push({
        platform: key,
        label: PLATFORM_CATEGORY_LABELS[key],
        sources: list,
      });
    }
  }
  return groups;
}

export function formatSourceAuthorHandle(author?: string | null): string | null {
  if (!author) return null;
  const cleaned = decodePercentText(author).trim().replace(/^@/, "");
  if (!cleaned) return null;
  if (/^\d+$/.test(cleaned)) {
    return `ID: ${cleaned}`;
  }
  return `@${cleaned}`;
}
