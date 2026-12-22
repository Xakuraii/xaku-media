import type {
  LibraryEntryItem,
  LibraryKindFolder,
  LibraryPlatformFolder,
  LibraryUserFolder,
  SavedSourceRecord,
} from "../../../desktop/shared/types";
import { decodePercentText } from "./bulk-scan/utils";
import { classifySourcePlatform, type ConcretePlatformCategory } from "./savedSourcesUtils";

export type LibrarySortField = "date" | "name";
export type LibrarySortOrder = "desc" | "asc";

const NAME_COLLATOR = new Intl.Collator(undefined, {
  numeric: true,
  sensitivity: "base",
});

export function parseTimestampMs(iso?: string | null): number {
  if (!iso) return 0;
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? parsed : 0;
}

export function getFolderLatestTimestamp(folder: LibraryKindFolder): number {
  let latest = 0;
  for (const item of folder.items || []) {
    const ts = parseTimestampMs(item.updated_at);
    if (ts > latest) latest = ts;
  }
  return latest;
}

export function getUserLatestTimestamp(user: LibraryUserFolder): number {
  let latest = 0;
  for (const folder of user.folders || []) {
    const ts = getFolderLatestTimestamp(folder);
    if (ts > latest) latest = ts;
  }
  return latest;
}

export function getPlatformLatestTimestamp(platform: LibraryPlatformFolder): number {
  let latest = 0;
  for (const user of platform.users || []) {
    const ts = getUserLatestTimestamp(user);
    if (ts > latest) latest = ts;
  }
  return latest;
}

function compareValues(
  nameA: string,
  nameB: string,
  timeA: number,
  timeB: number,
  field: LibrarySortField,
  order: LibrarySortOrder
): number {
  const dir = order === "asc" ? 1 : -1;
  if (field === "date") {
    if (timeA !== timeB) {
      return (timeA - timeB) * dir;
    }
    return NAME_COLLATOR.compare(nameA, nameB);
  }
  return NAME_COLLATOR.compare(nameA, nameB) * dir;
}

export function sortLibraryPlatforms(
  platforms: LibraryPlatformFolder[],
  field: LibrarySortField,
  order: LibrarySortOrder
): LibraryPlatformFolder[] {
  return platforms
    .slice()
    .sort((a, b) =>
      compareValues(
        a.name,
        b.name,
        getPlatformLatestTimestamp(a),
        getPlatformLatestTimestamp(b),
        field,
        order
      )
    );
}

export function sortLibraryUsers(
  users: LibraryUserFolder[],
  field: LibrarySortField,
  order: LibrarySortOrder
): LibraryUserFolder[] {
  return users
    .slice()
    .sort((a, b) =>
      compareValues(
        a.name,
        b.name,
        getUserLatestTimestamp(a),
        getUserLatestTimestamp(b),
        field,
        order
      )
    );
}

export function sortLibraryFolders(
  folders: LibraryKindFolder[],
  field: LibrarySortField,
  order: LibrarySortOrder
): LibraryKindFolder[] {
  return folders
    .slice()
    .sort((a, b) =>
      compareValues(
        a.name,
        b.name,
        getFolderLatestTimestamp(a),
        getFolderLatestTimestamp(b),
        field,
        order
      )
    );
}

/**
 * Summarize a creator's subfolders as a compact single line so creator cards
 * stay uniform in height even when they contain many album subfolders.
 */
export function summarizeLibraryUserFolders(folders: LibraryKindFolder[]): {
  label: string;
  title: string;
} {
  if (!folders || folders.length === 0) {
    return { label: "Empty", title: "No subfolders" };
  }
  const fullTitle = folders.map((f) => f.name).join(" · ");
  const albumNames = new Set<string>();
  const rootKinds = new Set<string>();
  for (const folder of folders) {
    const slashIdx = folder.name.indexOf("/");
    if (slashIdx > 0) {
      albumNames.add(folder.name.slice(0, slashIdx));
    } else {
      rootKinds.add(folder.name);
    }
  }
  if (albumNames.size > 0) {
    const parts: string[] = [
      `${albumNames.size} ${albumNames.size === 1 ? "album" : "albums"}`,
    ];
    for (const kind of rootKinds) {
      parts.push(kind);
    }
    return { label: parts.join(" · "), title: fullTitle };
  }
  if (folders.length > 3) {
    return { label: `${folders.length} subfolders`, title: fullTitle };
  }
  return { label: fullTitle, title: fullTitle };
}

export function sortLibraryItems<T extends { item: LibraryEntryItem }>(
  entries: T[],
  field: LibrarySortField,
  order: LibrarySortOrder
): T[] {
  return entries
    .slice()
    .sort((a, b) =>
      compareValues(
        a.item.filename || a.item.title || a.item.identity,
        b.item.filename || b.item.title || b.item.identity,
        parseTimestampMs(a.item.updated_at),
        parseTimestampMs(b.item.updated_at),
        field,
        order
      )
    );
}

function canonicalSourceUrl(raw?: string | null): string {
  if (!raw) return "";
  try {
    const u = new URL(raw.trim());
    let host = u.hostname.toLowerCase();
    for (const prefix of ["www.", "m.", "mobile."]) {
      if (host.startsWith(prefix)) {
        host = host.slice(prefix.length);
      }
    }
    if (host === "twitter.com") host = "x.com";
    const path = u.pathname.replace(/\/+$/, "").toLowerCase();
    const idParam = u.searchParams.get("id");
    return idParam ? `${host}${path}?id=${idParam}` : `${host}${path}`;
  } catch {
    return raw.trim().replace(/\/+$/, "").toLowerCase();
  }
}

function classifyPlatformFolderName(name: string): ConcretePlatformCategory {
  const lower = name.trim().toLowerCase();
  if (lower.includes("facebook") || lower === "fb") return "facebook";
  if (lower.includes("instagram") || lower === "ig") return "instagram";
  if (lower.includes("tiktok")) return "tiktok";
  if (lower === "x" || lower.includes("twitter") || lower.includes("x (")) return "x";
  if (lower.includes("youtube") || lower === "yt") return "youtube";
  return "others";
}

function normalizeToken(value?: string | null): string {
  if (!value) return "";
  return decodePercentText(value)
    .trim()
    .replace(/^@+/, "")
    .replace(/^ID:\s*/i, "")
    .replace(/\s+/g, " ")
    .toLowerCase();
}

function normalizeSanitizedToken(value?: string | null): string {
  return normalizeToken(value).replace(/[<>:"/\\|?*._\-\s]+/g, "");
}

function extractUrlHandleToken(rawUrl: string): string {
  try {
    const u = new URL(rawUrl);
    const idParam = u.searchParams.get("id");
    if (idParam && /^\d+$/.test(idParam)) return idParam;
    const parts = u.pathname
      .split("/")
      .map((p) => decodePercentText(p).trim())
      .filter(Boolean);
    if (parts.length === 0) return "";
    const first = parts[0];
    if (first.startsWith("@")) return normalizeToken(first);
    if (parts[0] === "channel" && parts[1]) return normalizeToken(parts[1]);
    return normalizeToken(first);
  } catch {
    return "";
  }
}

export function isVideoAvatarSrc(url: string): boolean {
  const lower = url.toLowerCase();
  if (/\.(?:jpg|jpeg|png|webp|gif|avif|bmp|svg)(?:$|[?#])/i.test(lower)) {
    return false;
  }
  return (
    /\.(?:mp4|webm|mov|m4v|mkv)(?:$|[?#])/i.test(lower) ||
    (lower.includes("video.") && lower.includes("fbcdn.net"))
  );
}

function appendAvatarVersion(url: string, version?: string | null): string {
  if (!url || !version || !url.startsWith("media-loader://")) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}v=${encodeURIComponent(version)}`;
}

export interface ResolvedLibraryAvatar {
  candidates: string[];
  matchedSource: SavedSourceRecord | null;
  isSavedAvatar: boolean;
  label: string;
}

export function resolveLibraryUserAvatar(
  platformName: string,
  user: LibraryUserFolder,
  savedSources: SavedSourceRecord[],
  toMediaLoaderUrl?: (localPath: string) => string
): ResolvedLibraryAvatar {
  const hasAvatar = (s: SavedSourceRecord): boolean =>
    Boolean(s.cached_avatar_path || s.thumbnail_url);

  // 1. Exact canonical source_url match against any manifest item in user's folders
  const folderUrls = new Set<string>();
  for (const folder of user.folders || []) {
    for (const item of folder.items || []) {
      const ck = canonicalSourceUrl(item.source_url);
      if (ck) folderUrls.add(ck);
    }
  }

  let matched: SavedSourceRecord | null = null;
  if (folderUrls.size > 0) {
    for (const s of savedSources) {
      if (!hasAvatar(s)) continue;
      if (folderUrls.has(canonicalSourceUrl(s.url))) {
        matched = s;
        break;
      }
    }
  }

  // 2. Fallback: same platform + handle / title / URL segment match
  if (!matched) {
    const platKey = classifyPlatformFolderName(platformName);
    const exactUserToken = normalizeToken(user.name);
    const looseUserToken = normalizeSanitizedToken(user.name);

    const samePlatformWithAvatar = savedSources.filter(
      (s) => hasAvatar(s) && classifySourcePlatform(s) === platKey
    );

    const scoreSource = (s: SavedSourceRecord): number => {
      const fields = [s.author, s.title, extractUrlHandleToken(s.url)];
      for (const f of fields) {
        if (!f) continue;
        if (exactUserToken && normalizeToken(f) === exactUserToken) {
          return s.cached_avatar_path ? 4 : 3;
        }
      }
      if (looseUserToken) {
        for (const f of fields) {
          if (!f) continue;
          if (normalizeSanitizedToken(f) === looseUserToken) {
            return s.cached_avatar_path ? 2 : 1;
          }
        }
      }
      return 0;
    };

    let bestScore = 0;
    for (const s of samePlatformWithAvatar) {
      const sc = scoreSource(s);
      if (sc > bestScore) {
        bestScore = sc;
        matched = s;
      }
    }
  }

  const candidates: string[] = [];
  if (matched) {
    if (matched.cached_avatar_path && toMediaLoaderUrl) {
      candidates.push(
        appendAvatarVersion(toMediaLoaderUrl(matched.cached_avatar_path), matched.updated_at)
      );
    }
    if (matched.thumbnail_url && !candidates.includes(matched.thumbnail_url)) {
      candidates.push(matched.thumbnail_url);
    }
  }
  const hasSavedCandidate = candidates.length > 0;
  if (user.preview_path && toMediaLoaderUrl) {
    const previewUrl = toMediaLoaderUrl(user.preview_path);
    if (previewUrl && !candidates.includes(previewUrl)) {
      candidates.push(previewUrl);
    }
  }

  return {
    candidates,
    matchedSource: matched,
    isSavedAvatar: hasSavedCandidate,
    label: matched ? decodePercentText(matched.title) : user.name,
  };
}

/**
 * Stable unique selection key for a Download Library entry card.
 */
export function libraryEntryKey(folderPath: string, item: LibraryEntryItem): string {
  return `${folderPath}:${item.identity}:${item.filename || ""}`;
}

/**
 * Toggle one item or select a contiguous Shift+Click range across ``orderedKeys``.
 */
export function applyShiftRangeSelection(
  orderedKeys: string[],
  current: Set<string>,
  anchorKey: string | null,
  clickedKey: string,
  shiftKey: boolean
): { next: Set<string>; anchor: string } {
  const next = new Set(current);
  if (shiftKey && anchorKey && orderedKeys.includes(anchorKey)) {
    const startIdx = orderedKeys.indexOf(anchorKey);
    const endIdx = orderedKeys.indexOf(clickedKey);
    if (startIdx !== -1 && endIdx !== -1) {
      const [lo, hi] = startIdx <= endIdx ? [startIdx, endIdx] : [endIdx, startIdx];
      for (let i = lo; i <= hi; i++) {
        next.add(orderedKeys[i]);
      }
      return { next, anchor: anchorKey };
    }
  }
  if (next.has(clickedKey)) {
    next.delete(clickedKey);
  } else {
    next.add(clickedKey);
  }
  return { next, anchor: clickedKey };
}
