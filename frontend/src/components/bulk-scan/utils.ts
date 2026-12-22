import type {
  ClassifiedUrlInfo,
  DiscoveredMediaItem,
  MediaFormatInfoPayload,
  ScanJobSnapshot,
  ScanProgressPayload,
} from "../../../../desktop/shared/types";
import type { MediaFilter, PostWithScan } from "./types";

export const EMPTY_PROGRESS: ScanProgressPayload = {
  posts_discovered: 0,
  media_discovered: 0,
  images_discovered: 0,
  videos_discovered: 0,
  pages_fetched: 0,
  duplicates_skipped: 0,
  current_page: null,
  limit_applied: false,
  total_posts: null,
  total_media: null,
  total_pages: null,
  percent: null,
  stage_label: null,
  phase: "discovering",
};

export function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

const GENERIC_SCAN_NAMES = new Set([
  "media",
  "gallery",
  "unknown",
  "none",
  "user",
  "facebook",
  "tiktok",
  "instagram",
  "youtube",
  "x",
  "twitter",
  "watch",
  "playlist",
  "shorts",
  "reel",
  "reels",
  "p",
  "explore",
  "share",
  "photo",
  "video",
  "stories",
  "story.php",
  "profile.php",
]);

/**
 * Decode percent-encoded UTF-8 sequences in handles, titles, and URL segments
 * into readable Unicode across all languages (Chinese, Japanese, Korean, Khmer,
 * Arabic, Cyrillic, etc.), safely preserving any literal `%` characters.
 */
export function decodePercentText(raw?: string | null): string {
  if (!raw) return "";
  if (!raw.includes("%")) return raw;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw.replace(/(?:%[0-9a-fA-F]{2})+/g, (seq) => {
      try {
        return decodeURIComponent(seq);
      } catch {
        return seq;
      }
    });
  }
}

/**
 * Decode UTF-8 non-ASCII percent sequences inside a URL (such as `@%E4%B8%AD%E6%96%87`)
 * so international channel/user handles read cleanly when pasted or displayed,
 * without altering ASCII reserved escapes (`%2F`, `%3F`, `%26`, `%20`, etc.).
 */
export function decodeNonAsciiUri(url: string): string {
  if (!url || !url.includes("%")) return url;
  return url.replace(/(?:%[89a-fA-F][0-9a-fA-F](?:%[0-9a-fA-F]{2})*)+/g, (seq) => {
    try {
      const decoded = decodeURIComponent(seq);
      return /[^\x00-\x7f]/.test(decoded) ? decoded : seq;
    } catch {
      return seq;
    }
  });
}

function cleanCandidateName(raw?: string | null): string | null {
  if (!raw) return null;
  let cleaned = decodePercentText(raw).trim().replace(/\s*\(profile\)$/i, "").trim();
  if (!cleaned) return null;
  if (/^https?:\/\//i.test(cleaned)) return null;
  const bare = cleaned.replace(/^@/, "").toLowerCase();
  if (!bare || GENERIC_SCAN_NAMES.has(bare)) return null;
  if (/^\d+$/.test(cleaned)) return `ID: ${cleaned}`;
  return cleaned;
}

export function formatScanSourceLabel(
  url: string,
  options?: {
    savedTitle?: string | null;
    classified?: ClassifiedUrlInfo | null;
    posts?: PostWithScan[];
  }
): string {
  const saved = cleanCandidateName(options?.savedTitle);
  if (saved) return saved;

  for (const post of options?.posts || []) {
    const postAuthor = cleanCandidateName(post.author);
    if (postAuthor) {
      return postAuthor.startsWith("@") || postAuthor.startsWith("ID: ") || /\s/.test(postAuthor)
        ? postAuthor
        : `@${postAuthor}`;
    }
    for (const item of post.media_items || []) {
      const itemAuthor = cleanCandidateName(item.author);
      if (itemAuthor) {
        return itemAuthor.startsWith("@") || itemAuthor.startsWith("ID: ") || /\s/.test(itemAuthor)
          ? itemAuthor
          : `@${itemAuthor}`;
      }
    }
  }

  const authorHint = cleanCandidateName(options?.classified?.author_hint);
  if (authorHint) {
    return authorHint.startsWith("@") || authorHint.startsWith("ID: ")
      ? authorHint
      : `@${authorHint}`;
  }
  const titleHint = cleanCandidateName(options?.classified?.title_hint);
  if (titleHint) return titleHint;

  try {
    const parsed = new URL(url);
    const segs = parsed.pathname.split("/").filter(Boolean);
    if (segs.length > 0) {
      const first = segs[0];
      if (first.toLowerCase() === "profile.php") {
        const pid = parsed.searchParams.get("id")?.trim();
        if (pid) return `ID: ${pid}`;
      } else if (
        (first.toLowerCase() === "channel" || first.toLowerCase() === "c" || first.toLowerCase() === "user") &&
        segs.length > 1
      ) {
        const sub = cleanCandidateName(segs[1]);
        if (sub) return sub.startsWith("@") ? sub : `@${sub}`;
      } else {
        const segName = cleanCandidateName(first);
        if (segName) {
          return segName.startsWith("@") || segName.startsWith("ID: ") ? segName : `@${segName}`;
        }
      }
    }
  } catch {
    // fallback to hostOf below
  }

  return hostOf(url);
}

export function formatBytes(value?: number | null): string {
  if (!value || value <= 0) return "—";
  const units = ["B", "KB", "MB", "GB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(size >= 100 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export function dedupePosts<T extends { id: string }>(posts: T[]): T[] {
  const seen = new Set<string>();
  const result: T[] = [];
  for (const post of posts) {
    if (seen.has(post.id)) continue;
    seen.add(post.id);
    result.push(post);
  }
  return result;
}

export function parseUrls(text: string): string[] {
  const found: string[] = [];
  for (const token of text.split(/[\s,]+/)) {
    const cleaned = token.trim().replace(/^[("'<[]+/, "").replace(/[)"'>\],.;]+$/, "");
    if (!cleaned) continue;
    if (/^https?:\/\//i.test(cleaned)) {
      found.push(cleaned);
      continue;
    }
    // Accept scheme-less links such as "tiktok.com/@user" or "vm.tiktok.com/…".
    if (
      /^[a-z0-9-]+(\.[a-z0-9-]+)+(\/|\?|#|$)/i.test(cleaned) &&
      !/^[^/\s]+@[^/\s]+$/.test(cleaned)
    ) {
      found.push(`https://${cleaned}`);
    }
  }
  return Array.from(new Set(found));
}

const MACROBLOCK_TOLERANCE = 16;

function resolutionHeight(resolution?: string | null): number {
  if (!resolution) return 0;
  const dim = resolution.match(/(\d{3,4})\s*[xX×]\s*(\d{3,4})/);
  if (dim) return Math.min(parseInt(dim[1], 10), parseInt(dim[2], 10));
  const match = resolution.match(/(\d{3,4})/);
  return match ? parseInt(match[1], 10) : 0;
}

/**
 * Effective quality tier for a stream. Portrait 1080x1920 videos (TikTok,
 * Shorts, Reels) are 1080p Full HD — using the short edge prevents a 1080p
 * resolution cap from rejecting 1080x1920 and dropping to 480p/360p.
 */
function qualityTier(format: MediaFormatInfoPayload): number {
  if (format.width && format.height) {
    return Math.min(format.width, format.height);
  }
  if (format.height) return format.height;
  const parsed = resolutionHeight(format.resolution);
  if (parsed > 0) return parsed;
  if (format.width) return Math.round((format.width * 9) / 16);
  return 0;
}

function isProgressiveVideoFallback(format: MediaFormatInfoPayload): boolean {
  if (format.requires_merge) return false;
  const container = (format.container || "").toLowerCase();
  const isVideoContainer = ["mp4", "webm", "mov", "m4v", "mkv", "flv", "ogv"].includes(container);
  if (!isVideoContainer) return false;
  if (/audio/i.test(format.format_id || "") || /audio\s*only/i.test(format.resolution || "")) {
    return false;
  }
  const hasExplicitAudio = Boolean(format.audio_codec && format.audio_codec !== "none");
  return !format.video_codec && !hasExplicitAudio;
}

function hasVideo(format: MediaFormatInfoPayload): boolean {
  return Boolean(format.video_codec && format.video_codec !== "none") || isProgressiveVideoFallback(format);
}

function hasAudio(format: MediaFormatInfoPayload): boolean {
  return Boolean(format.audio_codec && format.audio_codec !== "none") || isProgressiveVideoFallback(format);
}

function formatSize(format: MediaFormatInfoPayload): number {
  return format.filesize_bytes ?? 0;
}

/**
 * Rank candidate video tracks: highest quality tier first, then complete
 * streams (no FFmpeg merge), then higher fps, then largest file.
 * `targetHeight` is Infinity for "best".
 */
function pickVideoTrack(
  tracks: MediaFormatInfoPayload[],
  targetHeight: number
): MediaFormatInfoPayload | null {
  if (tracks.length === 0) return null;
  const ranked = [...tracks].sort(
    (a, b) =>
      qualityTier(b) - qualityTier(a) ||
      Number(hasAudio(b)) - Number(hasAudio(a)) ||
      (b.fps || 0) - (a.fps || 0) ||
      formatSize(b) - formatSize(a)
  );
  if (!Number.isFinite(targetHeight)) return ranked[0];
  const known = ranked.filter((format) => qualityTier(format) > 0);
  const within = known.filter(
    (format) => qualityTier(format) <= targetHeight + MACROBLOCK_TOLERANCE
  );
  if (within.length > 0) return within[0];
  if (known.length > 0) return known[known.length - 1];
  return ranked[0];
}

export function chooseFormat(
  item: DiscoveredMediaItem,
  preferredResolution?: string | null
): MediaFormatInfoPayload | null {
  const formats = item.available_formats || [];
  if (formats.length === 0) return null;

  // Only formats with a direct URL can be downloaded. Providers occasionally
  // omit URLs; fall back to the raw list so cards still show useful metadata.
  const downloadable = formats.filter((format) => Boolean(format.url));
  const nonPlaylist = downloadable.filter(
    (format) => !/\.m3u8(?:$|\?)|\/hls_playlist\//i.test(format.url || "")
  );
  const pool =
    nonPlaylist.length > 0
      ? nonPlaylist
      : downloadable.length > 0
        ? downloadable
        : formats;

  if (item.media_type === "video") {
    const pref = (preferredResolution || "").toLowerCase();
    // No preference means "best": an empty string must not collapse to a
    // 0px ceiling that would select the lowest-resolution track.
    const targetHeight =
      !pref || pref === "best" || pref === "original"
        ? Infinity
        : resolutionHeight(pref) || Infinity;

    const videoTracks = pool.filter(hasVideo);
    const hasAudioPartner = pool.some((format) => hasAudio(format) && !hasVideo(format));
    // A video-only track is usable only when a matching audio-only stream
    // exists; otherwise it would download as a silent file.
    const playable = videoTracks.filter((format) => hasAudio(format) || hasAudioPartner);
    const chosen = pickVideoTrack(playable, targetHeight);
    if (chosen) return chosen;
  }

  const direct = pool.find((format) => !format.requires_merge && Boolean(format.url));
  return direct ?? pool[0] ?? null;
}

export function postMatchesFilter(post: PostWithScan, filter: MediaFilter): boolean {
  if (filter === "all") return true;
  if (filter === "album") return post.media_items.length > 1;
  if (filter === "image") return post.media_items.some((item) => item.media_type === "image");
  return post.media_items.some((item) => item.media_type === "video");
}

export function visibleMedia(post: PostWithScan, filter: MediaFilter): DiscoveredMediaItem[] {
  if (filter === "image") return post.media_items.filter((item) => item.media_type === "image");
  if (filter === "video") return post.media_items.filter((item) => item.media_type === "video");
  return post.media_items;
}

/**
 * Pick the thumbnail URL for saving/bookmarking a specific video or photo card
 * as a creator's Saved Source avatar, preferring that media's own image/cover
 * before falling back to an extractor's default profile avatar.
 */
export function avatarThumbFor(item: DiscoveredMediaItem): string | null {
  const thumb = typeof item.thumbnail_url === "string" ? item.thumbnail_url.trim() : "";
  if (thumb) return thumb;
  const orig = typeof item.original_url === "string" ? item.original_url.trim() : "";
  if (orig) return orig;
  const extra = (item.metadata_extra || {}) as Record<string, unknown>;
  const authorAvatar = typeof extra.author_avatar === "string" ? extra.author_avatar.trim() : "";
  return authorAvatar || null;
}

export interface ImageEntry {
  item: DiscoveredMediaItem;
  post: PostWithScan;
}

export interface AlbumImageGroup {
  post: PostWithScan;
  items: DiscoveredMediaItem[];
}

export function isAlbumImagePost(post: PostWithScan): boolean {
  const totalImages = post.media_items.filter((item) => item.media_type === "image").length;
  if (totalImages > 1) return true;
  if (/\/media\/set\//i.test(post.post_url || "")) return true;
  return false;
}

/**
 * Separate single-photo posts (across all platforms) into one flat list for a
 * compact grid shelf while keeping multi-image albums / carousels grouped by post.
 */
export function partitionImagePosts(
  posts: PostWithScan[],
  filter: MediaFilter,
  itemMatchesView: (item: DiscoveredMediaItem) => boolean = () => true
): { standalonePhotos: ImageEntry[]; albumGroups: AlbumImageGroup[] } {
  if (filter === "video") {
    return { standalonePhotos: [], albumGroups: [] };
  }

  const standalonePhotos: ImageEntry[] = [];
  const albumGroups: AlbumImageGroup[] = [];

  for (const post of posts) {
    const items = post.media_items.filter(
      (item) => item.media_type === "image" && itemMatchesView(item)
    );
    if (items.length === 0) continue;

    if (isAlbumImagePost(post)) {
      albumGroups.push({ post, items });
    } else {
      for (const item of items) {
        standalonePhotos.push({ item, post });
      }
    }
  }

  return { standalonePhotos, albumGroups };
}

export function filterPosts(
  posts: PostWithScan[],
  filter: MediaFilter,
  search: string,
  focusedJobId: string | null
): PostWithScan[] {
  const query = search.trim().toLowerCase();
  return posts.filter((post) => {
    if (focusedJobId && post._job_id !== focusedJobId) return false;
    if (!postMatchesFilter(post, filter)) return false;
    if (!query) return true;
    const haystack = [
      post.title,
      post.author,
      post.post_url,
      ...post.media_items.map((item) => item.title),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(query);
  });
}

export function countPosts(posts: PostWithScan[]) {
  const media = posts.flatMap((post) => post.media_items);
  return {
    posts: posts.length,
    media: media.length,
    images: media.filter((item) => item.media_type === "image").length,
    videos: media.filter((item) => item.media_type === "video").length,
    albums: posts.filter((post) => post.media_items.length > 1).length,
  };
}

export function statusTone(status: string): string {
  if (status === "completed")
    return "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
  if (status === "running" || status === "queued")
    return "border-accent/30 bg-accent/10 text-accent";
  if (status === "cancelled")
    return "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300";
  return "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-300";
}

function itemPublishedTimestamp(item: DiscoveredMediaItem): number | null {
  const raw = (item.metadata_extra as Record<string, unknown> | undefined)?.published_timestamp;
  return typeof raw === "number" && Number.isFinite(raw) ? raw : null;
}

/**
 * Order batch items oldest-first so file #1 lands on the creator's oldest
 * selected post, while keeping slides within each multi-image album ordered
 * naturally (attachment_index 0, 1, 2...).
 */
export function orderItemsOldestFirst(items: DiscoveredMediaItem[]): DiscoveredMediaItem[] {
  if (items.length <= 1) return items;

  const groupsMap = new Map<
    string,
    { order: number; ts: number | null; items: DiscoveredMediaItem[] }
  >();
  for (const item of items) {
    const key = item.post_id || item.post_url || item.original_url || item.id;
    let group = groupsMap.get(key);
    const ts = itemPublishedTimestamp(item);
    if (!group) {
      group = { order: groupsMap.size, ts, items: [] };
      groupsMap.set(key, group);
    } else if (group.ts === null && ts !== null) {
      group.ts = ts;
    }
    group.items.push(item);
  }

  const groups = Array.from(groupsMap.values());
  for (const group of groups) {
    if (group.items.length > 1) {
      group.items.sort((a, b) => (a.attachment_index ?? 0) - (b.attachment_index ?? 0));
    }
  }

  const hasAnyTimestamp = groups.some((g) => g.ts !== null);
  if (hasAnyTimestamp) {
    groups.sort((a, b) => {
      if (a.ts !== null && b.ts !== null) {
        if (a.ts !== b.ts) return a.ts - b.ts;
        return b.order - a.order;
      }
      if (a.ts !== null) return -1;
      if (b.ts !== null) return 1;
      return b.order - a.order;
    });
  } else if (groups.length > 1) {
    groups.reverse();
  }

  return groups.flatMap((g) => g.items);
}

export function computeScanProgress(snapshot: ScanJobSnapshot, now: number) {
  const running = snapshot.status === "running" || snapshot.status === "queued";
  const started = snapshot.started_at ? Date.parse(snapshot.started_at) : null;
  const finished = snapshot.finished_at ? Date.parse(snapshot.finished_at) : null;
  const elapsed = started ? Math.max(0, ((finished ?? now) - started) / 1000) : 0;
  const maxMedia = snapshot.options?.max_media ?? null;
  const maxPosts = snapshot.options?.max_posts ?? null;
  const totalMedia = snapshot.progress.total_media ?? null;
  const totalPosts = snapshot.progress.total_posts ?? null;
  const totalPages = snapshot.progress.total_pages ?? null;
  const reportedPercent = snapshot.progress.percent ?? null;
  const stageLabel = snapshot.progress.stage_label ?? null;

  let percent: number | null = null;
  if (!running) percent = 100;
  else if (
    totalMedia &&
    totalMedia > 0 &&
    (snapshot.progress.media_discovered > 0 || snapshot.progress.phase === "hydrating")
  ) {
    percent = Math.min(99, Math.round((snapshot.progress.media_discovered / totalMedia) * 100));
  } else if (
    totalPosts &&
    totalPosts > 0 &&
    (snapshot.progress.posts_discovered > 0 || snapshot.progress.phase === "hydrating")
  ) {
    percent = Math.min(99, Math.round((snapshot.progress.posts_discovered / totalPosts) * 100));
  } else if (reportedPercent !== null && reportedPercent >= 0) {
    percent = Math.min(99, Math.max(0, Math.round(reportedPercent)));
  } else if (
    totalPages &&
    totalPages > 0 &&
    snapshot.progress.pages_fetched > 0 &&
    snapshot.progress.pages_fetched <= totalPages &&
    (snapshot.progress.posts_discovered > 0 || snapshot.progress.phase === "hydrating")
  ) {
    percent = Math.min(99, Math.round((snapshot.progress.pages_fetched / totalPages) * 100));
  }

  const target =
    totalMedia && totalMedia > 0
      ? `${totalMedia} media`
      : totalPosts && totalPosts > 0
        ? `${totalPosts} posts`
        : maxMedia && maxMedia > 0
          ? `limit ${maxMedia} media`
          : maxPosts && maxPosts > 0
            ? `limit ${maxPosts} posts`
            : null;
  return { running, elapsed, percent, target, totalPages, stageLabel };
}

export interface ScanThumbnailCandidate {
  url: string;
  headers?: Record<string, string>;
}

/**
 * Build ordered thumbnail URL candidates for Scan Media cards.
 * Images fall back from `thumbnail_url` to `original_url` and direct formats so
 * cards stay visible even if a low-res CDN thumb 403s or expires while Preview works.
 */
export function buildScanThumbnailCandidates(
  item: DiscoveredMediaItem
): ScanThumbnailCandidate[] {
  const formats = item.available_formats || [];
  const defaultHeaders = formats.find((f) => f.http_headers)?.http_headers;
  const rawList: ScanThumbnailCandidate[] = [];
  if (item.thumbnail_url) {
    rawList.push({ url: item.thumbnail_url, headers: defaultHeaders });
  }
  if (item.media_type === "image") {
    if (item.original_url) {
      rawList.push({ url: item.original_url, headers: defaultHeaders });
    }
    for (const fmt of formats) {
      if (
        fmt.url &&
        !/\.m3u8(?:$|\?)|\/hls_playlist\//i.test(fmt.url)
      ) {
        rawList.push({ url: fmt.url, headers: fmt.http_headers || defaultHeaders });
      }
    }
  }
  const seen = new Set<string>();
  const out: ScanThumbnailCandidate[] = [];
  for (const entry of rawList) {
    const clean = (entry.url || "").trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push({ url: clean, headers: entry.headers });
  }
  return out;
}

const ALBUM_HOST_ALIASES: Record<string, string> = {
  "twitter.com": "x.com",
  "mobile.twitter.com": "x.com",
  "fb.com": "facebook.com",
  "instagr.am": "instagram.com",
  "youtu.be": "youtube.com",
};

const RESERVED_ALBUM_NAMES = new Set(["images", "videos", "audio", "collections"]);

/**
 * Canonical source URL key matching backend ``canonical_source_cache_key``.
 */
export function canonicalAlbumKey(url: string): string {
  const raw = (url || "").trim();
  if (!raw) return "";
  const withScheme = raw.includes("://") ? raw : `https://${raw}`;
  try {
    const parsed = new URL(withScheme);
    let host = parsed.hostname.toLowerCase();
    for (const prefix of ["www.", "m.", "mobile."]) {
      if (host.startsWith(prefix)) {
        host = host.slice(prefix.length);
      }
    }
    host = ALBUM_HOST_ALIASES[host] || host;
    const path = (parsed.pathname || "").replace(/\/+$/, "");
    const kept: Array<[string, string]> = [];
    if (host === "facebook.com" && path.toLowerCase() === "/profile.php") {
      const id = parsed.searchParams.get("id");
      if (id) kept.push(["id", id]);
    } else if (
      host === "facebook.com" &&
      ["/media/set", "/photo", "/photo.php"].includes(path.toLowerCase())
    ) {
      const setId = parsed.searchParams.get("set");
      if (setId) kept.push(["set", setId]);
    } else if (host === "facebook.com" && path.toLowerCase() === "/permalink.php") {
      const id = parsed.searchParams.get("id");
      const storyFbid = parsed.searchParams.get("story_fbid");
      if (id) kept.push(["id", id]);
      if (storyFbid) kept.push(["story_fbid", storyFbid]);
    } else if (host === "youtube.com" && path.toLowerCase() === "/playlist") {
      const list = parsed.searchParams.get("list");
      if (list) kept.push(["list", list]);
    } else {
      const keys = Array.from(new Set(parsed.searchParams.keys())).sort();
      for (const k of keys) {
        if (["v", "id", "list"].includes(k.toLowerCase())) {
          const val = parsed.searchParams.get(k);
          if (val) kept.push([k, val]);
        }
      }
    }
    const qs =
      kept.length > 0
        ? `?${new URLSearchParams(kept).toString()}`
        : "";
    return `${parsed.protocol.toLowerCase()}//${host}${path}${qs}`;
  } catch {
    return raw.toLowerCase().replace(/\/+$/, "");
  }
}

/**
 * Return the display library folder name for a URL (5 main platforms or Others)
 * using exact hostname matching so third-party domains never substring-match.
 */
export function platformLabelForUrl(sourceUrl: string): string {
  const raw = (sourceUrl || "").trim();
  if (!raw) return "Others";
  try {
    const parsed = new URL(raw.includes("://") ? raw : `https://${raw}`);
    const host = parsed.hostname.toLowerCase().replace(/^(www|m|mobile)\./, "");
    const isHost = (domain: string) => host === domain || host.endsWith(`.${domain}`);
    if (isHost("facebook.com") || isHost("fb.com") || isHost("fb.watch")) return "Facebook";
    if (isHost("instagram.com") || isHost("instagr.am")) return "Instagram";
    if (isHost("tiktok.com")) return "Tiktok";
    if (isHost("x.com") || isHost("twitter.com")) return "X";
    if (isHost("youtube.com") || isHost("youtu.be")) return "Youtube";
  } catch {
    // fall through
  }
  return "Others";
}

const PROFILE_PATH_RE =
  /\/(?:model|models|profile|profiles|user|users|creator|creators|artist|artists|channel|channels|performer|performers|star|stars|pornstar|pornstars|u)\/[^/]+/i;

function isProfileLikeUrl(host: string, path: string): boolean {
  if (PROFILE_PATH_RE.test(path)) return true;
  if (/^\/@[^/]+/.test(path)) return true;
  // Picazor creator profile URLs use /<lang>/<username> or /<username>
  if (host === "picazor.com" || host.endsWith(".picazor.com")) {
    const segs = path.split("/").filter(Boolean);
    if (segs.length === 1) return true;
    if (segs.length === 2 && /^[a-z]{2}(?:-[a-z]{2})?$/i.test(segs[0])) return true;
  }
  return false;
}

/**
 * Return true when a scan source represents an album/gallery/playlist/post set
 * rather than a direct user/channel profile across all 5 main platforms & Others.
 */
export function isAlbumSourceUrl(
  sourceUrl: string,
  items?: DiscoveredMediaItem[]
): boolean {
  const raw = (sourceUrl || "").trim();
  if (!raw) return false;
  try {
    const parsed = new URL(raw.includes("://") ? raw : `https://${raw}`);
    const host = parsed.hostname.toLowerCase().replace(/^(www|m|mobile)\./, "");
    const isHost = (domain: string) => host === domain || host.endsWith(`.${domain}`);
    const path = parsed.pathname.toLowerCase();
    const qs = parsed.search.toLowerCase();

    if (isHost("youtube.com") || isHost("youtu.be")) {
      return path.includes("/playlist") || parsed.searchParams.has("list");
    }
    if (isHost("tiktok.com")) {
      return (
        path.includes("/playlist/") ||
        path.includes("/collection/") ||
        path.includes("/photo/")
      );
    }
    if (isHost("x.com") || isHost("twitter.com")) {
      if (path.startsWith("/i/lists/")) return true;
      if (/^\/(?:[^/]+|i(?:\/web)?)\/status\/\d+/.test(path)) {
        return (items?.length ?? 0) > 1;
      }
      return false;
    }
    if (isHost("facebook.com") || isHost("fb.com")) {
      return (
        path.includes("/media/set") ||
        /[?&]set=(?:a|pb|pcb)\./.test(qs) ||
        path.includes("/album/") ||
        path.includes("/albums/") ||
        path.includes("/posts/") ||
        path.includes("/share/p/") ||
        (path === "/permalink.php" && parsed.searchParams.has("story_fbid"))
      );
    }
    if (isHost("instagram.com") || isHost("instagr.am")) {
      return (
        /^\/(?:[^/]+\/)?p\//.test(path) ||
        path.includes("/stories/highlights/")
      );
    }
    if (
      /\/(album|albums|gallery|galleries|set|sets|artworks|post|posts|photo-set|photoset)\//i.test(path) ||
      (isHost("imgur.com") && (path.startsWith("/a/") || path.startsWith("/gallery/")))
    ) {
      return true;
    }
    if (isProfileLikeUrl(host, path)) {
      return false;
    }
    if (items?.some((it) => String(it.metadata_extra?.extractor || "").toLowerCase() === "web")) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

export function sanitizeAlbumFolderName(raw: string): string {
  const cleaned = (raw || "")
    .replace(/[\\/:*?"<>|]/g, "_")
    .replace(/\s+/g, " ")
    .replace(/[. ]+$/, "")
    .trim()
    .slice(0, 80);
  if (!cleaned || cleaned === "." || cleaned === "..") return "";
  if (RESERVED_ALBUM_NAMES.has(cleaned.toLowerCase())) return "";
  return cleaned;
}

export function suggestAlbumFolderName(
  sourceUrl: string,
  titleHint?: string | null
): string {
  const cleanTitle = (titleHint || "").trim();
  if (cleanTitle && !/^https?:\/\//i.test(cleanTitle)) {
    const safeTitle = sanitizeAlbumFolderName(cleanTitle);
    if (safeTitle) return safeTitle;
  }
  try {
    const parsed = new URL(sourceUrl.includes("://") ? sourceUrl : `https://${sourceUrl}`);
    const segs = parsed.pathname.split("/").filter(Boolean);
    const last = segs[segs.length - 1] || parsed.hostname;
    const decoded = decodePercentText(last).replace(/[-_]+/g, " ").trim();
    return sanitizeAlbumFolderName(decoded) || "Album";
  } catch {
    return "Album";
  }
}
