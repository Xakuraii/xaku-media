import assert from "node:assert/strict";
import test from "node:test";
import {
  applyBatchSelectionReplace,
  applyToggleMediaSelection,
  buildItemJobMap,
  createInitialScanWorkspaceState,
  getScopedSelectedSet,
  pruneDeletedJobFromSelection,
} from "../src/components/bulk-scan/selectionUtils";
import type { PostWithScan } from "../src/components/bulk-scan/types";

function makePost(jobId: string, itemIds: string[]): PostWithScan {
  return {
    id: `post-${jobId}-${itemIds.join("-")}`,
    source_url: `https://example.com/${jobId}`,
    post_url: `https://example.com/${jobId}`,
    provider: "direct",
    title: `Post ${jobId}`,
    author: "tester",
    media_items: itemIds.map((id) => ({
      id,
      media_type: "image",
      original_url: `https://example.com/${id}.jpg`,
      available_formats: [],
    })),
    _job_id: jobId,
    _scan_id: `scan-${jobId}`,
  };
}

test("forward and reverse Shift-Click select exact visual ranges without touching hidden items", () => {
  const posts = [makePost("job-a", ["v1", "v2", "i1", "i2", "i3", "i4"])];
  const itemJobMap = buildItemJobMap(posts);
  // Visual grid after filtering might exclude "i2"
  const visualOrderIds = ["v1", "v2", "i1", "i3", "i4"];

  // Plain click on v2 sets anchor to v2
  let state = createInitialScanWorkspaceState();
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "v2",
      itemJobId: "job-a",
      focusedJobId: null,
      shiftKey: false,
      visualOrderIds,
      itemJobMap,
    }));

  // Forward Shift+Click on i3 selects v2, i1, i3 (skipping filtered-out i2)
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "i3",
      itemJobId: "job-a",
      focusedJobId: null,
      shiftKey: true,
      visualOrderIds,
      itemJobMap,
    }));

  assert.deepEqual(
    Array.from(getScopedSelectedSet(state.selectedById, null)).sort(),
    ["i1", "i3", "v2"]
  );
  assert.equal("i2" in state.selectedById, false);

  // New anchor at i4, then reverse Shift+Click to v1 -> selects entire visualOrderIds
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyBatchSelectionReplace({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      focusedJobId: null,
      entries: [],
    }));
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "i4",
      itemJobId: "job-a",
      focusedJobId: null,
      shiftKey: false,
      visualOrderIds,
      itemJobMap,
    }));
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "v1",
      itemJobId: "job-a",
      focusedJobId: null,
      shiftKey: true,
      visualOrderIds,
      itemJobMap,
    }));

  assert.deepEqual(
    Array.from(getScopedSelectedSet(state.selectedById, null)).sort(),
    ["i1", "i3", "i4", "v1", "v2"]
  );
});

test("invalid or filtered-out anchor falls back safely without corrupt range", () => {
  const posts = [makePost("job-a", ["a1", "a2", "a3"])];
  const itemJobMap = buildItemJobMap(posts);
  const visualOrderIds = ["a1", "a3"];

  const next = applyToggleMediaSelection({
    selectedById: {},
    anchorByScope: { __all__: "deleted-anchor" },
    itemId: "a3",
    itemJobId: "job-a",
    focusedJobId: null,
    shiftKey: true,
    visualOrderIds,
    itemJobMap,
  });

  assert.deepEqual(Object.keys(next.selectedById), ["a3"]);
  assert.equal(next.anchorByScope.__all__, "a3");
});

test("selection persists across scans without leaking between focused scans and prunes on delete", () => {
  const posts = [makePost("job-a", ["a1", "a2"]), makePost("job-b", ["b1", "b2"])];
  const itemJobMap = buildItemJobMap(posts);
  const validIds = new Set(["a1", "a2", "b1", "b2"]);

  let state = createInitialScanWorkspaceState();
  // Focus job-a, select a1..a2
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "a1",
      itemJobId: "job-a",
      focusedJobId: "job-a",
      visualOrderIds: ["a1", "a2"],
      itemJobMap,
    }));
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "a2",
      itemJobId: "job-a",
      focusedJobId: "job-a",
      shiftKey: true,
      visualOrderIds: ["a1", "a2"],
      itemJobMap,
    }));

  // Focusing job-b must NOT leak job-a's selections
  assert.deepEqual(Array.from(getScopedSelectedSet(state.selectedById, "job-b", validIds)), []);
  // Switching back to job-a preserves a1, a2
  assert.deepEqual(
    Array.from(getScopedSelectedSet(state.selectedById, "job-a", validIds)).sort(),
    ["a1", "a2"]
  );

  // Select b1 in job-b, then delete job-a -> only b1 survives
  ({ selectedById: state.selectedById, anchorByScope: state.anchorByScope } =
    applyToggleMediaSelection({
      selectedById: state.selectedById,
      anchorByScope: state.anchorByScope,
      itemId: "b1",
      itemJobId: "job-b",
      focusedJobId: "job-b",
      visualOrderIds: ["b1", "b2"],
      itemJobMap,
    }));

  const pruned = pruneDeletedJobFromSelection({
    selectedById: state.selectedById,
    anchorByScope: state.anchorByScope,
    deletedJobId: "job-a",
    itemJobMap,
  });

  assert.deepEqual(Object.keys(pruned.selectedById), ["b1"]);
  assert.equal("job-a" in pruned.anchorByScope, false);
  assert.equal(pruned.anchorByScope["job-b"], "b1");
});
