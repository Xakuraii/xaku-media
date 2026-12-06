import assert from "node:assert/strict";
import test from "node:test";
import type { DiscoveredMediaItem } from "../../desktop/shared/types";
import {
  itemMatchesReviewFilter,
  resolveItemFileSizeBytes,
  type ReviewFilterOptions,
} from "../src/components/bulk-scan/filterUtils";
import { isItemSkipped, itemKeys } from "../src/components/bulk-scan/types";

function makeItem(
  overrides: Partial<DiscoveredMediaItem> & { id: string }
): DiscoveredMediaItem {
  return {
    media_type: "video",
    original_url: `https://example.com/${overrides.id}.mp4`,
    available_formats: [],
    ...overrides,
  };
}

function baseOpts(overrides: Partial<ReviewFilterOptions> = {}): ReviewFilterOptions {
  return {
    showNewOnly: false,
    hideSkipped: false,
    skippedOnly: false,
    longVideosOnly: false,
    longVideoMinSeconds: 120,
    largeFilesOnly: false,
    largeFileMinMb: 25,
    includeUnknownSize: false,
    preferredResolution: "1080p",
    downloaded: new Set(),
    skipped: new Set(),
    ...overrides,
  };
}

test("Skipped Only filter isolates skipped items and ignores unskipped ones", () => {
  const skippedItem = makeItem({ id: "v-skip", media_type: "video" });
  const normalItem = makeItem({ id: "v-ok", media_type: "video" });
  const opts = baseOpts({
    skippedOnly: true,
    skipped: new Set(["v-skip"]),
  });

  assert.equal(itemMatchesReviewFilter(skippedItem, opts), true);
  assert.equal(itemMatchesReviewFilter(normalItem, opts), false);
});

test("Long Videos filter checks video type and duration threshold, safely ignoring missing metadata", () => {
  const shortVideo = makeItem({ id: "v-short", media_type: "video", duration_seconds: 90 });
  const longVideo = makeItem({ id: "v-long", media_type: "video", duration_seconds: 185 });
  const unknownDurVideo = makeItem({ id: "v-unk", media_type: "video", duration_seconds: null });
  const imageWithDur = makeItem({ id: "img-1", media_type: "image", duration_seconds: 600 });

  const opts = baseOpts({ longVideosOnly: true, longVideoMinSeconds: 120 });

  assert.equal(itemMatchesReviewFilter(shortVideo, opts), false);
  assert.equal(itemMatchesReviewFilter(longVideo, opts), true);
  assert.equal(itemMatchesReviewFilter(unknownDurVideo, opts), false);
  assert.equal(itemMatchesReviewFilter(imageWithDur, opts), false);

  // Custom lower threshold (60s) now admits the 90s video
  assert.equal(
    itemMatchesReviewFilter(shortVideo, baseOpts({ longVideosOnly: true, longVideoMinSeconds: 60 })),
    true
  );
});

test("Large Files filter uses format/item size and handles unknown size separately", () => {
  const mb = 1024 * 1024;
  const smallImg = makeItem({ id: "i-small", media_type: "image", filesize_bytes: 5 * mb });
  const largeImg = makeItem({ id: "i-large", media_type: "image", filesize_bytes: 32 * mb });
  const unknownImg = makeItem({ id: "i-unk", media_type: "image", filesize_bytes: null });
  const largeFmtVideo = makeItem({
    id: "v-fmt",
    media_type: "video",
    filesize_bytes: null,
    available_formats: [
      {
        format_id: "1080p",
        extension: "mp4",
        resolution: "1920x1080",
        filesize_bytes: 60 * mb,
        url: "https://example.com/1080.mp4",
      },
    ],
  });

  assert.equal(resolveItemFileSizeBytes(largeFmtVideo, "1080p"), 60 * mb);
  assert.equal(resolveItemFileSizeBytes(unknownImg, "1080p"), null);

  const excludeUnknownOpts = baseOpts({
    largeFilesOnly: true,
    largeFileMinMb: 25,
    includeUnknownSize: false,
  });
  assert.equal(itemMatchesReviewFilter(smallImg, excludeUnknownOpts), false);
  assert.equal(itemMatchesReviewFilter(largeImg, excludeUnknownOpts), true);
  assert.equal(itemMatchesReviewFilter(largeFmtVideo, excludeUnknownOpts), true);
  assert.equal(itemMatchesReviewFilter(unknownImg, excludeUnknownOpts), false);

  const includeUnknownOpts = baseOpts({
    largeFilesOnly: true,
    largeFileMinMb: 25,
    includeUnknownSize: true,
  });
  assert.equal(itemMatchesReviewFilter(unknownImg, includeUnknownOpts), true);
  assert.equal(itemMatchesReviewFilter(smallImg, includeUnknownOpts), false);
});

test("Review filters compose together cleanly", () => {
  const mb = 1024 * 1024;
  const target = makeItem({
    id: "v-match",
    media_type: "video",
    duration_seconds: 310,
    filesize_bytes: 80 * mb,
  });
  const longButSmall = makeItem({
    id: "v-small",
    media_type: "video",
    duration_seconds: 310,
    filesize_bytes: 12 * mb,
  });
  const largeButShort = makeItem({
    id: "v-short",
    media_type: "video",
    duration_seconds: 30,
    filesize_bytes: 80 * mb,
  });

  const opts = baseOpts({
    skippedOnly: true,
    longVideosOnly: true,
    longVideoMinSeconds: 300,
    largeFilesOnly: true,
    largeFileMinMb: 50,
    skipped: new Set(["v-match", "v-small", "v-short"]),
  });

  assert.equal(itemMatchesReviewFilter(target, opts), true);
  assert.equal(itemMatchesReviewFilter(longButSmall, opts), false);
  assert.equal(itemMatchesReviewFilter(largeButShort, opts), false);
});

test("itemKeys and isItemSkipped isolate album siblings sharing provider_media_id", () => {
  const slide0 = makeItem({
    id: "item-album-0",
    media_type: "image",
    provider_media_id: "shared_album_id",
    attachment_index: 0,
    original_url: "https://cdn.example.com/album_0.jpg",
  });
  const slide1 = makeItem({
    id: "item-album-1",
    media_type: "image",
    provider_media_id: "shared_album_id",
    attachment_index: 1,
    original_url: "https://cdn.example.com/album_1.jpg",
  });

  const skipped = new Set(itemKeys(slide0));
  assert.equal(isItemSkipped(slide0, skipped), true);
  assert.equal(isItemSkipped(slide1, skipped), false);
});
