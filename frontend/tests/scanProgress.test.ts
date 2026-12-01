import assert from "node:assert/strict";
import test from "node:test";
import type { ScanJobSnapshot } from "../../desktop/shared/types";
import { EMPTY_PROGRESS, computeScanProgress } from "../src/components/bulk-scan/utils";

function makeSnapshot(overrides: Partial<ScanJobSnapshot> = {}): ScanJobSnapshot {
  return {
    job_id: "job-1",
    url: "https://www.facebook.com/creator",
    status: "running",
    progress: { ...EMPTY_PROGRESS },
    posts: [],
    warnings: [],
    ...overrides,
  };
}

test("computeScanProgress keeps indeterminate bar during initial probe, then tracks real %", () => {
  const probing = computeScanProgress(makeSnapshot(), Date.now());
  assert.equal(probing.percent, null);

  const stageProgress = computeScanProgress(
    makeSnapshot({
      progress: {
        ...EMPTY_PROGRESS,
        posts_discovered: 12,
        media_discovered: 15,
        percent: 42,
        stage_label: "highlights",
        phase: "hydrating",
      },
    }),
    Date.now()
  );
  assert.equal(stageProgress.percent, 42);
  assert.equal(stageProgress.stageLabel, "highlights");

  const itemTotal = computeScanProgress(
    makeSnapshot({
      progress: {
        ...EMPTY_PROGRESS,
        posts_discovered: 15,
        total_posts: 30,
        percent: 20,
        stage_label: "posts",
        phase: "hydrating",
      },
    }),
    Date.now()
  );
  assert.equal(itemTotal.percent, 50);

  const done = computeScanProgress(makeSnapshot({ status: "completed" }), Date.now());
  assert.equal(done.percent, 100);
});
