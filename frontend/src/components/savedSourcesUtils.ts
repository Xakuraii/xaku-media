import type { SavedSourceRecord, SourceCollectionRecord } from "../../../desktop/shared/types";
import { decodePercentText } from "./bulk-scan/utils";

export interface CollectionColorPreset {
  id: string;
  label: string;
  badgeClass: string;
  dotClass: string;
  borderClass: string;
}

export const COLLECTION_COLOR_PRESETS: ReadonlyArray<CollectionColorPreset> = [
  {
    id: "amber",
    label: "Amber",
    badgeClass: "bg-amber-500/15 border-amber-500/35 text-amber-700 dark:text-amber-300",
    dotClass: "bg-amber-500",
    borderClass: "border-l-amber-500",
  },
  {
    id: "emerald",
    label: "Emerald",
    badgeClass: "bg-emerald-500/15 border-emerald-500/35 text-emerald-700 dark:text-emerald-300",
    dotClass: "bg-emerald-500",
    borderClass: "border-l-emerald-500",
  },
  {
    id: "cyan",
    label: "Cyan",
    badgeClass: "bg-cyan-500/15 border-cyan-500/35 text-cyan-700 dark:text-cyan-300",
    dotClass: "bg-cyan-500",
    borderClass: "border-l-cyan-500",
  },
  {
    id: "violet",
    label: "Violet",
    badgeClass: "bg-violet-500/15 border-violet-500/35 text-violet-700 dark:text-violet-300",
    dotClass: "bg-violet-500",
    borderClass: "border-l-violet-500",
  },
  {
    id: "rose",
    label: "Rose",
    badgeClass: "bg-rose-500/15 border-rose-500/35 text-rose-700 dark:text-rose-300",
    dotClass: "bg-rose-500",
    borderClass: "border-l-rose-500",
  },
  {
    id: "blue",
    label: "Blue",
    badgeClass: "bg-blue-500/15 border-blue-500/35 text-blue-700 dark:text-blue-300",
    dotClass: "bg-blue-500",
    borderClass: "border-l-blue-500",
  },
];

export function getCollectionColorPreset(color?: string | null): CollectionColorPreset {
  const normalized = (color || "").trim().toLowerCase();
  return (
    COLLECTION_COLOR_PRESETS.find((preset) => preset.id === normalized) ??
    COLLECTION_COLOR_PRESETS[0]
  );
}

export interface CollectionFolderView {
  collection: SourceCollectionRecord;
  members: SavedSourceRecord[];
  favoriteMembers: SavedSourceRecord[];
  platforms: ConcretePlatformCategory[];
}

export function buildCollectionViews(
  collections: SourceCollectionRecord[],
  sources: SavedSourceRecord[],
  options?: { favoritesOnly?: boolean; searchQuery?: string }
): CollectionFolderView[] {
  const byId = new Map<string, SavedSourceRecord>();
  for (const s of sources) {
    byId.set(s.id, s);
  }
  const favoritesOnly = Boolean(options?.favoritesOnly);
  const query = (options?.searchQuery || "").trim().toLowerCase();

  const views: CollectionFolderView[] = [];
  for (const col of collections) {
    const resolved: SavedSourceRecord[] = [];
    const seen = new Set<string>();
    for (const sid of col.source_ids || []) {
      if (seen.has(sid)) continue;
      seen.add(sid);
      const src = byId.get(sid);
      if (src) resolved.push(src);
    }

    const modeMembers = favoritesOnly ? resolved.filter((s) => Boolean(s.is_favorite)) : resolved;
    const nameMatches = query !== "" && col.name.toLowerCase().includes(query);
    const matchedMembers =
      query === "" || nameMatches
        ? modeMembers
        : modeMembers.filter(
            (s) =>
              s.title.toLowerCase().includes(query) ||
              s.url.toLowerCase().includes(query) ||
              Boolean(s.author && s.author.toLowerCase().includes(query))
          );

    if (favoritesOnly && matchedMembers.length === 0 && (col.source_ids?.length || 0) > 0) {
      continue;
    }
    if (query !== "" && !nameMatches && matchedMembers.length === 0) {
      continue;
    }

    const platformSet = new Set<ConcretePlatformCategory>();
    for (const m of matchedMembers) {
      platformSet.add(classifySourcePlatform(m));
    }

    views.push({
      collection: col,
      members: matchedMembers,
      favoriteMembers: matchedMembers.filter((m) => Boolean(m.is_favorite)),
      platforms: PLATFORM_CATEGORY_ORDER.filter((p) => platformSet.has(p)),
    });
  }
  return views;
}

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
