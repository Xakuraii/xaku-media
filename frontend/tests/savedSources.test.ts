import assert from "node:assert/strict";
import test from "node:test";
import type { SavedSourceRecord } from "../../desktop/shared/types";
import type { PostWithScan } from "../src/components/bulk-scan/types";
import { formatScanSourceLabel } from "../src/components/bulk-scan/utils";
import {
  classifySourcePlatform,
  formatSourceAuthorHandle,
  groupSourcesByPlatform,
} from "../src/components/savedSourcesUtils";

const makeSource = (
  id: string,
  url: string,
  platform?: string | null,
  isFavorite = false
): SavedSourceRecord => ({
  id,
  url,
  title: id,
  platform: platform ?? null,
  tags: [],
  is_favorite: isFavorite,
  last_item_count: 0,
  created_at: "2026-12-03T00:00:00Z",
  updated_at: "2026-12-03T00:00:00Z",
});

test("groupSourcesByPlatform separates sources cleanly by platform order", () => {
  const sources = [
    makeSource("yt1", "https://www.youtube.com/@chan", "Youtube", true),
    makeSource("fb1", "https://www.facebook.com/100065861130788", "Facebook", true),
    makeSource("tt1", "https://www.tiktok.com/@creator", "Tiktok", true),
    makeSource("ig1", "https://www.instagram.com/art/", "Instagram", false),
    makeSource("ot1", "https://example.org/gallery", null, false),
  ];

  assert.equal(classifySourcePlatform(sources[1]), "facebook");
  const groups = groupSourcesByPlatform(sources);
  assert.deepEqual(
    groups.map((g) => [g.platform, g.sources.map((s) => s.id)]),
    [
      ["facebook", ["fb1"]],
      ["instagram", ["ig1"]],
      ["tiktok", ["tt1"]],
      ["youtube", ["yt1"]],
      ["others", ["ot1"]],
    ]
  );
});

test("formatSourceAuthorHandle displays numeric IDs cleanly without leading @", () => {
  assert.equal(formatSourceAuthorHandle("100065861130788"), "ID: 100065861130788");
  assert.equal(formatSourceAuthorHandle("@alice"), "@alice");
  assert.equal(formatSourceAuthorHandle("bob"), "@bob");
  assert.equal(formatSourceAuthorHandle(null), null);
});

test("formatScanSourceLabel shows creator name or ID instead of bare platform domain", () => {
  assert.equal(
    formatScanSourceLabel("https://www.tiktok.com/@nich1246"),
    "@nich1246"
  );
  assert.equal(
    formatScanSourceLabel("https://www.facebook.com/profile.php?id=100065861130788"),
    "ID: 100065861130788"
  );
  assert.equal(
    formatScanSourceLabel("https://www.facebook.com/somnang.votey.3", {
      savedTitle: "Pich Votey",
    }),
    "Pich Votey"
  );
  const discoveredPost = {
    author: "Real Creator",
    media_items: [],
  } as unknown as PostWithScan;
  assert.equal(
    formatScanSourceLabel("https://www.facebook.com/profile.php?id=100065861130788", {
      posts: [discoveredPost],
    }),
    "Real Creator"
  );
});
