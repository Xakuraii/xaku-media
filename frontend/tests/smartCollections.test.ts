import assert from "node:assert/strict";
import test from "node:test";
import {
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
