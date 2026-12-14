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

export interface CollectionTreeNode {
  view: CollectionFolderView;
  children: CollectionTreeNode[];
  treeMembers: SavedSourceRecord[];
  treeFavoriteMembers: SavedSourceRecord[];
  subfolderCount: number;
  platforms: ConcretePlatformCategory[];
}

export function getInvalidParentIds(
  collectionId: string,
  collections: SourceCollectionRecord[]
): Set<string> {
  const childrenByParent = new Map<string, string[]>();
  for (const col of collections) {
    if (col.parent_id) {
      const list = childrenByParent.get(col.parent_id) ?? [];
      list.push(col.id);
      childrenByParent.set(col.parent_id, list);
    }
  }
  const invalid = new Set<string>([collectionId]);
  const stack = [collectionId];
  while (stack.length > 0) {
    const cur = stack.pop()!;
    for (const childId of childrenByParent.get(cur) ?? []) {
      if (!invalid.has(childId)) {
        invalid.add(childId);
        stack.push(childId);
      }
    }
  }
  return invalid;
}

export function getCollectionBreadcrumb(
  collectionId: string,
  collectionById: Map<string, SourceCollectionRecord>
): SourceCollectionRecord[] {
  const trail: SourceCollectionRecord[] = [];
  const visited = new Set<string>();
  let cur: SourceCollectionRecord | undefined = collectionById.get(collectionId);
  while (cur && !visited.has(cur.id)) {
    visited.add(cur.id);
    trail.push(cur);
    cur = cur.parent_id ? collectionById.get(cur.parent_id) : undefined;
  }
  return trail.reverse();
}

export function getCollectionAncestorIds(
  collectionId: string,
  collectionById: Map<string, SourceCollectionRecord>
): Set<string> {
  const ancestors = new Set<string>([collectionId]);
  let cur = collectionById.get(collectionId);
  while (cur?.parent_id && !ancestors.has(cur.parent_id)) {
    ancestors.add(cur.parent_id);
    cur = collectionById.get(cur.parent_id);
  }
  return ancestors;
}

export interface SubfolderOption {
  collection: SourceCollectionRecord;
  currentParentName: string | null;
}

export function getEligibleSubfolderOptions(
  collections: SourceCollectionRecord[],
  options?: { editingId?: string | null; parentId?: string | null }
): SubfolderOption[] {
  const byId = new Map<string, SourceCollectionRecord>();
  for (const col of collections) {
    byId.set(col.id, col);
  }
  const blocked = new Set<string>();
  if (options?.editingId) {
    for (const id of getCollectionAncestorIds(options.editingId, byId)) {
      blocked.add(id);
    }
  }
  if (options?.parentId) {
    for (const id of getCollectionAncestorIds(options.parentId, byId)) {
      blocked.add(id);
    }
  }

  return collections
    .filter((col) => !blocked.has(col.id))
    .map((col) => ({
      collection: col,
      currentParentName:
        col.parent_id && byId.has(col.parent_id) ? byId.get(col.parent_id)!.name : null,
    }))
    .sort((a, b) => {
      // Unnested root folders first so wrapping them is immediate
      const aRoot = a.currentParentName === null ? 0 : 1;
      const bRoot = b.currentParentName === null ? 0 : 1;
      if (aRoot !== bRoot) return aRoot - bRoot;
      return a.collection.name.localeCompare(b.collection.name);
    });
}

export function buildCollectionTree(
  collections: SourceCollectionRecord[],
  sources: SavedSourceRecord[],
  options?: {
    favoritesOnly?: boolean;
    searchQuery?: string;
    platformFilter?: PlatformCategory;
    tagFilter?: string;
  }
): {
  roots: CollectionTreeNode[];
  nodeById: Map<string, CollectionTreeNode>;
} {
  const favoritesOnly = Boolean(options?.favoritesOnly);
  const query = (options?.searchQuery || "").trim().toLowerCase();
  const platformFilter = options?.platformFilter ?? "all";
  const tagFilter = options?.tagFilter ?? "all";
  const hasFacetFilter = platformFilter !== "all" || tagFilter !== "all";

  const byId = new Map<string, SavedSourceRecord>();
  for (const s of sources) {
    byId.set(s.id, s);
  }

  const colById = new Map<string, SourceCollectionRecord>();
  const childrenIds = new Map<string, string[]>();
  const rootIds: string[] = [];

  for (const col of collections) {
    colById.set(col.id, col);
  }
  for (const col of collections) {
    const pid = col.parent_id && colById.has(col.parent_id) && col.parent_id !== col.id
      ? col.parent_id
      : null;
    if (pid) {
      const arr = childrenIds.get(pid) ?? [];
      arr.push(col.id);
      childrenIds.set(pid, arr);
    } else {
      rootIds.push(col.id);
    }
  }

  const buildNode = (
    colId: string,
    ancestorIds: Set<string>,
    ancestorMatchedQuery: boolean
  ): CollectionTreeNode | null => {
    const col = colById.get(colId);
    if (!col || ancestorIds.has(colId)) return null;
    const nextAncestors = new Set(ancestorIds);
    nextAncestors.add(colId);

    const nameMatches = query !== "" && col.name.toLowerCase().includes(query);
    const effectiveQuery = query === "" || nameMatches || ancestorMatchedQuery ? "" : query;

    const resolved: SavedSourceRecord[] = [];
    const seenMemberIds = new Set<string>();
    for (const sid of col.source_ids || []) {
      if (seenMemberIds.has(sid)) continue;
      seenMemberIds.add(sid);
      const src = byId.get(sid);
      if (!src) continue;
      if (favoritesOnly && !src.is_favorite) continue;
      if (platformFilter !== "all" && classifySourcePlatform(src) !== platformFilter) continue;
      if (
        tagFilter !== "all" &&
        !(src.tags && src.tags.some((t) => t.toLowerCase() === tagFilter.toLowerCase()))
      ) {
        continue;
      }
      if (
        effectiveQuery !== "" &&
        !src.title.toLowerCase().includes(effectiveQuery) &&
        !src.url.toLowerCase().includes(effectiveQuery) &&
        !(src.author && src.author.toLowerCase().includes(effectiveQuery))
      ) {
        continue;
      }
      resolved.push(src);
    }

    const childNodes: CollectionTreeNode[] = [];
    for (const cid of childrenIds.get(colId) ?? []) {
      const child = buildNode(cid, nextAncestors, ancestorMatchedQuery || nameMatches);
      if (child) {
        childNodes.push(child);
      }
    }

    const mergedById = new Map<string, SavedSourceRecord>();
    for (const m of resolved) mergedById.set(m.id, m);
    for (const child of childNodes) {
      for (const m of child.treeMembers) {
        if (!mergedById.has(m.id)) mergedById.set(m.id, m);
      }
    }
    const treeMembers = Array.from(mergedById.values());
    const treeFavoriteMembers = treeMembers.filter((m) => Boolean(m.is_favorite));
    const subfolderCount = childNodes.reduce(
      (acc, child) => acc + 1 + child.subfolderCount,
      0
    );

    const directHasNonFavoriteOnly =
      favoritesOnly && (col.source_ids?.length || 0) > 0 && resolved.length === 0;
    if (
      favoritesOnly &&
      treeFavoriteMembers.length === 0 &&
      childNodes.length === 0 &&
      directHasNonFavoriteOnly
    ) {
      return null;
    }
    if (hasFacetFilter && treeMembers.length === 0) {
      return null;
    }
    if (query !== "" && !nameMatches && !ancestorMatchedQuery && resolved.length === 0 && childNodes.length === 0) {
      return null;
    }

    const directPlatformSet = new Set<ConcretePlatformCategory>();
    for (const m of resolved) directPlatformSet.add(classifySourcePlatform(m));
    const treePlatformSet = new Set<ConcretePlatformCategory>();
    for (const m of treeMembers) treePlatformSet.add(classifySourcePlatform(m));

    return {
      view: {
        collection: col,
        members: resolved,
        favoriteMembers: resolved.filter((m) => Boolean(m.is_favorite)),
        platforms: PLATFORM_CATEGORY_ORDER.filter((p) => directPlatformSet.has(p)),
      },
      children: childNodes,
      treeMembers,
      treeFavoriteMembers,
      subfolderCount,
      platforms: PLATFORM_CATEGORY_ORDER.filter((p) => treePlatformSet.has(p)),
    };
  };

  const nodeById = new Map<string, CollectionTreeNode>();
  const register = (node: CollectionTreeNode) => {
    nodeById.set(node.view.collection.id, node);
    for (const child of node.children) register(child);
  };

  const roots: CollectionTreeNode[] = [];
  for (const rid of rootIds) {
    const built = buildNode(rid, new Set(), false);
    if (built) {
      roots.push(built);
      register(built);
    }
  }
  return { roots, nodeById };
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
