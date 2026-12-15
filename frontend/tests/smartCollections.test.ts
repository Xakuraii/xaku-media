import assert from "node:assert/strict";
import test from "node:test";
import type {
  DownloadLibrarySnapshot,
  SavedSourceRecord,
  SmartDuplicateGroupRecord,
} from "../../desktop/shared/types";
import {
  buildPlatformCategories,
  extractSelectableFolders,
} from "../src/components/smart-collections/LibraryFolderPickerRow";
import {
  buildBulkActionResolutions,
  buildSelectedGroupResolutions,
  formatBytes,
  formatDuration,
  formatSimilarityPercent,
  matchKindBadgeInfo,
  summarizeRecoveryAccounting,
  toggleShiftRangeSelection,
} from "../src/components/smart-collections/smartCollectionsUtils";

test("formatting helpers produce clean human-readable units", () => {
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1536), "1.5 KB");
  assert.equal(formatDuration(125), "2:05");
  assert.equal(formatDuration(3661), "1:01:01");
  assert.equal(formatSimilarityPercent(0.954), "95.4%");
  assert.equal(matchKindBadgeInfo("exact").label, "Exact Match");
  assert.equal(matchKindBadgeInfo("partial_overlap").label, "Partial Overlap");
  assert.equal(matchKindBadgeInfo("visual").label, "Visual Match");
});

test("Shift-click range selection selects contiguous range and supports multiple keepers", () => {
  const orderedIds = ["a1", "a2", "a3", "a4", "a5"];
  let selected: string[] = [];
  let anchor: string | null = null;

  ({ selectedIds: selected, nextAnchorId: anchor } = toggleShiftRangeSelection({
    orderedIds,
    selectedIds: selected,
    targetId: "a2",
    anchorId: anchor,
    shiftKey: false,
  }));
  assert.deepEqual(selected, ["a2"]);
  assert.equal(anchor, "a2");

  ({ selectedIds: selected, nextAnchorId: anchor } = toggleShiftRangeSelection({
    orderedIds,
    selectedIds: selected,
    targetId: "a4",
    anchorId: anchor,
    shiftKey: true,
  }));
  assert.deepEqual(selected, ["a2", "a3", "a4"]);

  // Deselect one middle item without Shift preserves multi-keep
  ({ selectedIds: selected, nextAnchorId: anchor } = toggleShiftRangeSelection({
    orderedIds,
    selectedIds: selected,
    targetId: "a3",
    anchorId: anchor,
    shiftKey: false,
  }));
  assert.deepEqual(selected, ["a2", "a4"]);
});

test("recovery accounting distinguishes hardlink shared copies from reclaimable files", () => {
  const summary = summarizeRecoveryAccounting({
    collection_id: "col_1",
    collection_name: "Creator",
    total_logical_bytes: 5_000_000,
    estimated_physical_bytes: 2_000_000,
    hardlinked_shared_count: 1,
    candidates: [
      {
        asset_id: "a1",
        platform: "Facebook",
        source_relative_path: "Facebook/c/1.jpg",
        source_absolute_path: "D:/DL/Facebook/c/1.jpg",
        retained_collection_path: "Collections/Creator/images/Creator_img_0001.jpg",
        retained_absolute_path: "D:/DL/Collections/Creator/images/Creator_img_0001.jpg",
        file_size: 3_000_000,
        nlink_count: 2,
        reclaimable_physical_bytes: 0,
        reason: "Hardlinked copy",
      },
      {
        asset_id: "a2",
        platform: "Instagram",
        source_relative_path: "Instagram/c/2.jpg",
        source_absolute_path: "D:/DL/Instagram/c/2.jpg",
        retained_collection_path: "Collections/Creator/images/Creator_img_0001.jpg",
        retained_absolute_path: "D:/DL/Collections/Creator/images/Creator_img_0001.jpg",
        file_size: 2_000_000,
        nlink_count: 1,
        reclaimable_physical_bytes: 2_000_000,
        reason: "Independent copy",
      },
    ],
  });
  assert.equal(summary.candidateCount, 2);
  assert.equal(summary.hardlinkedCount, 1);
  assert.equal(summary.independentCount, 1);
  assert.equal(summary.logicalBytes, 5_000_000);
  assert.equal(summary.physicalReclaimableBytes, 2_000_000);
});

test("extractSelectableFolders resolves Saved Source avatars and builds platform categories", () => {
  const snapshot: DownloadLibrarySnapshot = {
    root_dir: "D:/DL",
    platforms: [
      {
        name: "Collections",
        path: "D:/DL/Collections",
        user_count: 1,
        downloaded_count: 10,
        skipped_count: 0,
        video_count: 5,
        image_count: 5,
        size_bytes: 1000,
        users: [
          {
            name: "AlreadyMerged",
            path: "D:/DL/Collections/AlreadyMerged",
            downloaded_count: 10,
            skipped_count: 0,
            video_count: 5,
            image_count: 5,
            size_bytes: 1000,
            folders: [],
          },
        ],
      },
      {
        name: "Tiktok",
        path: "D:/DL/Tiktok",
        user_count: 1,
        downloaded_count: 12,
        skipped_count: 0,
        video_count: 10,
        image_count: 2,
        size_bytes: 2048,
        users: [
          {
            name: "chuly99",
            path: "D:/DL/Tiktok/chuly99",
            downloaded_count: 12,
            skipped_count: 0,
            video_count: 10,
            image_count: 2,
            size_bytes: 2048,
            preview_path: "D:/DL/Tiktok/chuly99/images/fallback.jpg",
            folders: [],
          },
        ],
      },
      {
        name: "Facebook",
        path: "D:/DL/Facebook",
        user_count: 1,
        downloaded_count: 8,
        skipped_count: 0,
        video_count: 2,
        image_count: 6,
        size_bytes: 4096,
        users: [
          {
            name: "Chuly Official",
            path: "D:/DL/Facebook/Chuly Official",
            downloaded_count: 8,
            skipped_count: 0,
            video_count: 2,
            image_count: 6,
            size_bytes: 4096,
            preview_path: "D:/DL/Facebook/Chuly Official/images/fb_cover.jpg",
            folders: [],
          },
        ],
      },
    ],
    totals: {
      platforms: 2,
      users: 2,
      downloaded: 20,
      skipped: 0,
      videos: 12,
      images: 8,
      size_bytes: 6144,
    },
  };

  const savedSources: SavedSourceRecord[] = [
    {
      id: "src_tt_1",
      url: "https://www.tiktok.com/@chuly99",
      title: "chuly99",
      author: "chuly99",
      platform: "Tiktok",
      category: null,
      thumbnail_url: "https://cdn.example.com/tt_avatar.jpg",
      cached_avatar_path: "C:/Cache/avatars/tt.jpg",
      tags: [],
      collection_ids: [],
      is_favorite: true,
      created_at: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-10T00:00:00Z",
    },
  ];

  const folders = extractSelectableFolders(
    snapshot,
    savedSources,
    (p) => `media-loader://local?path=${encodeURIComponent(p)}`
  );
  assert.equal(folders.length, 2);

  const tt = folders.find((f) => f.platform === "Tiktok");
  assert.ok(tt);
  assert.equal(tt.avatar.isSavedAvatar, true);
  assert.match(tt.avatar.candidates[0], /tt\.jpg/);

  const fb = folders.find((f) => f.platform === "Facebook");
  assert.ok(fb);
  assert.equal(fb.avatar.isSavedAvatar, false);
  assert.match(fb.avatar.candidates[0], /fb_cover\.jpg/);

  const cats = buildPlatformCategories(folders);
  assert.deepEqual(
    cats.map((c) => `${c.label}:${c.count}`),
    ["All:2", "Facebook:1", "Tiktok:1"]
  );
});

test("bulk resolution builders build per-selected and all-album action payloads", () => {
  const sampleGroups: SmartDuplicateGroupRecord[] = [
    {
      id: "g1",
      collection_id: "col_1",
      media_type: "image",
      match_kind: "visual",
      status: "pending",
      recommended_asset_id: "a1",
      confidence: 0.99,
      selected_keeper_ids: ["a1"],
      created_at: "2026-12-15T00:00:00Z",
      updated_at: "2026-12-15T00:00:00Z",
      members: [
        {
          group_id: "g1",
          asset_id: "a1",
          is_existing_collection: false,
          similarity_score: 0.99,
          match_kind: "visual",
          match_reason: "pdq",
          quality_score: 80,
          quality_notes: "",
          decision: "pending",
          platform: "TikTok",
          relative_path: "TikTok/a1.jpg",
          filename: "a1.jpg",
          media_type: "image",
          file_size: 1000,
          has_audio: false,
          is_recommended: true,
        },
        {
          group_id: "g1",
          asset_id: "a2",
          is_existing_collection: true,
          similarity_score: 0.99,
          match_kind: "visual",
          match_reason: "pdq",
          quality_score: 70,
          quality_notes: "",
          decision: "pending",
          platform: "Collection",
          relative_path: "Collections/C/images/a2.jpg",
          filename: "a2.jpg",
          media_type: "image",
          file_size: 800,
          has_audio: false,
          is_recommended: false,
        },
      ],
    },
    {
      id: "g2",
      collection_id: "col_1",
      media_type: "image",
      match_kind: "exact",
      status: "pending",
      recommended_asset_id: "b1",
      confidence: 1.0,
      selected_keeper_ids: [],
      created_at: "2026-12-15T00:00:00Z",
      updated_at: "2026-12-15T00:00:00Z",
      members: [
        {
          group_id: "g2",
          asset_id: "b1",
          is_existing_collection: false,
          similarity_score: 1.0,
          match_kind: "exact",
          match_reason: "exact",
          quality_score: 85,
          quality_notes: "",
          decision: "pending",
          platform: "Facebook",
          relative_path: "Facebook/b1.jpg",
          filename: "b1.jpg",
          media_type: "image",
          file_size: 1200,
          has_audio: false,
          is_recommended: true,
        },
      ],
    },
  ];

  const selectedPayloads = buildSelectedGroupResolutions(sampleGroups);
  assert.equal(selectedPayloads.length, 1);
  assert.equal(selectedPayloads[0].group_id, "g1");
  assert.equal(selectedPayloads[0].action, "replace_existing");
  assert.deepEqual(selectedPayloads[0].keeper_asset_ids, ["a1"]);

  const bestPayloads = buildBulkActionResolutions(sampleGroups, "keep_recommended");
  assert.equal(bestPayloads.length, 2);
  assert.equal(bestPayloads[0].action, "keep_recommended");
  assert.deepEqual(bestPayloads[1].keeper_asset_ids, ["b1"]);

  const notDupPayloads = buildBulkActionResolutions(sampleGroups, "not_duplicate");
  assert.equal(notDupPayloads.length, 2);
  assert.equal(notDupPayloads[0].action, "not_duplicate");
});
