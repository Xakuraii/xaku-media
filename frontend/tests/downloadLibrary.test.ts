import assert from "node:assert/strict";
import test from "node:test";
import type {
  LibraryEntryItem,
  LibraryPlatformFolder,
  LibraryUserFolder,
  SavedSourceRecord,
} from "../../desktop/shared/types";
import {
  applyShiftRangeSelection,
  libraryEntryKey,
  resolveLibraryUserAvatar,
  sortLibraryItems,
  sortLibraryPlatforms,
  sortLibraryUsers,
  summarizeLibraryUserFolders,
} from "../src/components/downloadLibraryUtils";

const makeItem = (
  identity: string,
  filename: string,
  updatedAt: string,
  sourceUrl?: string
): LibraryEntryItem => ({
  identity,
  status: "downloaded",
  media_type: "image",
  filename,
  file_path: `C:/Downloads/${filename}`,
  source_url: sourceUrl ?? null,
  updated_at: updatedAt,
});

const makeUser = (
  name: string,
  items: LibraryEntryItem[],
  previewPath?: string | null
): LibraryUserFolder => ({
  name,
  path: `C:/Downloads/TikTok/${name}`,
  downloaded_count: items.length,
  skipped_count: 0,
  video_count: 0,
  image_count: items.length,
  size_bytes: 1024,
  preview_path: previewPath ?? items[0]?.file_path ?? null,
  folders: [
    {
      name: "Images",
      media_type: "image",
      path: `C:/Downloads/TikTok/${name}/Images`,
      downloaded_count: items.length,
      skipped_count: 0,
      video_count: 0,
      image_count: items.length,
      size_bytes: 1024,
      items,
    },
  ],
});

test("sortLibrary utilities sort items, users, and platforms by date and character asc/desc", () => {
  const iOld = makeItem("1", "z_item_2.jpg", "2026-12-01T10:00:00Z");
  const iNew = makeItem("2", "a_item_10.jpg", "2026-12-10T10:00:00Z");
  const iMid = makeItem("3", "b_item_3.jpg", "2026-12-05T10:00:00Z");

  const entries = [
    { item: iOld, folderPath: "x" },
    { item: iNew, folderPath: "x" },
    { item: iMid, folderPath: "x" },
  ];

  assert.deepEqual(
    sortLibraryItems(entries, "date", "desc").map((e) => e.item.identity),
    ["2", "3", "1"]
  );
  assert.deepEqual(
    sortLibraryItems(entries, "date", "asc").map((e) => e.item.identity),
    ["1", "3", "2"]
  );
  assert.deepEqual(
    sortLibraryItems(entries, "name", "asc").map((e) => e.item.filename),
    ["a_item_10.jpg", "b_item_3.jpg", "z_item_2.jpg"]
  );
  assert.deepEqual(
    sortLibraryItems(entries, "name", "desc").map((e) => e.item.filename),
    ["z_item_2.jpg", "b_item_3.jpg", "a_item_10.jpg"]
  );

  const uBeta = makeUser("beta_2", [iNew]);
  const uAlpha = makeUser("alpha_10", [iOld]);
  assert.deepEqual(
    sortLibraryUsers([uBeta, uAlpha], "name", "asc").map((u) => u.name),
    ["alpha_10", "beta_2"]
  );
  assert.deepEqual(
    sortLibraryUsers([uBeta, uAlpha], "date", "asc").map((u) => u.name),
    ["alpha_10", "beta_2"]
  );
  assert.deepEqual(
    sortLibraryUsers([uAlpha, uBeta], "date", "desc").map((u) => u.name),
    ["beta_2", "alpha_10"]
  );

  const pTikTok: LibraryPlatformFolder = {
    name: "TikTok",
    path: "C:/Downloads/TikTok",
    user_count: 1,
    downloaded_count: 1,
    skipped_count: 0,
    video_count: 0,
    image_count: 1,
    size_bytes: 100,
    users: [uAlpha],
  };
  const pInstagram: LibraryPlatformFolder = {
    ...pTikTok,
    name: "Instagram",
    path: "C:/Downloads/Instagram",
    users: [uBeta],
  };
  assert.deepEqual(
    sortLibraryPlatforms([pTikTok, pInstagram], "date", "desc").map((p) => p.name),
    ["Instagram", "TikTok"]
  );
  assert.deepEqual(
    sortLibraryPlatforms([pTikTok, pInstagram], "name", "asc").map((p) => p.name),
    ["Instagram", "TikTok"]
  );
});

test("resolveLibraryUserAvatar prefers Saved Sources avatar and falls back to library preview", () => {
  const userWithSourceUrl = makeUser(
    "creator_one",
    [makeItem("1", "photo.jpg", "2026-12-10T00:00:00Z", "https://www.tiktok.com/@creator_one")],
    "C:/Downloads/TikTok/creator_one/Images/random_preview.jpg"
  );
  const userWithoutSaved = makeUser(
    "unknown_local_user",
    [makeItem("2", "local.jpg", "2026-12-09T00:00:00Z")],
    "C:/Downloads/TikTok/unknown_local_user/Images/local.jpg"
  );
  const savedSources: SavedSourceRecord[] = [
    {
      id: "src-1",
      url: "https://tiktok.com/@creator_one/",
      title: "Creator One",
      platform: "Tiktok",
      author: "creator_one",
      thumbnail_url: "https://cdn.example.com/avatar.jpg",
      cached_avatar_path: "C:/Cache/avatars/src-1.jpg",
      tags: [],
      last_item_count: 1,
      created_at: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-10T00:00:00Z",
    },
  ];
  const toLoader = (p: string) => `media-loader://local?path=${encodeURIComponent(p)}`;

  const resolvedSaved = resolveLibraryUserAvatar("TikTok", userWithSourceUrl, savedSources, toLoader);
  assert.equal(resolvedSaved.isSavedAvatar, true);
  assert.equal(resolvedSaved.matchedSource?.id, "src-1");
  assert.ok(resolvedSaved.candidates[0].startsWith("media-loader://local?path="));
  assert.equal(resolvedSaved.candidates[1], "https://cdn.example.com/avatar.jpg");
  assert.ok(resolvedSaved.candidates[2].includes("random_preview.jpg"));

  const resolvedFallback = resolveLibraryUserAvatar(
    "TikTok",
    userWithoutSaved,
    savedSources,
    toLoader
  );
  assert.equal(resolvedFallback.isSavedAvatar, false);
  assert.equal(resolvedFallback.matchedSource, null);
  assert.equal(resolvedFallback.candidates.length, 1);
  assert.ok(resolvedFallback.candidates[0].includes("local.jpg"));
});

test("applyShiftRangeSelection selects forward, reverse, and single toggles cleanly", () => {
  const keys = ["k1", "k2", "k3", "k4", "k5"].map((id) =>
    libraryEntryKey("C:/Downloads/Images", makeItem(id, `${id}.jpg`, "2026-12-01T00:00:00Z"))
  );

  // Single click selects k2 and sets anchor
  const s1 = applyShiftRangeSelection(keys, new Set(), null, keys[1], false);
  assert.deepEqual(Array.from(s1.next), [keys[1]]);
  assert.equal(s1.anchor, keys[1]);

  // Forward Shift+Click selects k2..k4
  const s2 = applyShiftRangeSelection(keys, s1.next, s1.anchor, keys[3], true);
  assert.deepEqual(Array.from(s2.next).sort(), [keys[1], keys[2], keys[3]]);

  // Reverse Shift+Click from k4 back to k1 selects k1..k4
  const s3 = applyShiftRangeSelection(keys, new Set([keys[3]]), keys[3], keys[0], true);
  assert.deepEqual(Array.from(s3.next).sort(), [keys[0], keys[1], keys[2], keys[3]]);

  // Clicking an already-selected item without Shift deselects it
  const s4 = applyShiftRangeSelection(keys, s3.next, keys[3], keys[1], false);
  assert.equal(s4.next.has(keys[1]), false);
  assert.equal(s4.anchor, keys[1]);
});

test("summarizeLibraryUserFolders keeps creator cards compact when many subfolders exist", () => {
  const mkFolder = (name: string) => ({
    name,
    media_type: "image" as const,
    path: `C:/Downloads/Others/creator/${name}`,
    downloaded_count: 1,
    skipped_count: 0,
    video_count: 0,
    image_count: 1,
    size_bytes: 100,
    items: [],
  });

  const manyAlbums = summarizeLibraryUserFolders([
    mkFolder("Images"),
    mkFolder("Videos"),
    mkFolder("Album A/Images"),
    mkFolder("Album A/Videos"),
    mkFolder("Album B/Images"),
    mkFolder("Album C/Images"),
  ]);
  assert.equal(manyAlbums.label, "3 albums · Images · Videos");
  assert.ok(manyAlbums.title.includes("Album A/Images"));
  assert.ok(manyAlbums.title.includes("Album C/Images"));

  const basicFolders = summarizeLibraryUserFolders([mkFolder("Images"), mkFolder("Videos")]);
  assert.equal(basicFolders.label, "Images · Videos");

  const manyPlain = summarizeLibraryUserFolders([
    mkFolder("Images"),
    mkFolder("Videos"),
    mkFolder("Audio"),
    mkFolder("Clips"),
  ]);
  assert.equal(manyPlain.label, "4 subfolders");
});
