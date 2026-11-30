import assert from "node:assert/strict";
import test from "node:test";
import {
  computeVirtualWindow,
  estimateCardRowHeightPx,
  resolveGridColumns,
} from "../src/components/bulk-scan/virtualGrid";

test("resolveGridColumns scales cleanly across container widths", () => {
  assert.equal(resolveGridColumns(1280, "video"), 4);
  assert.equal(resolveGridColumns(920, "video"), 3);
  assert.equal(resolveGridColumns(600, "video"), 2);
  assert.equal(resolveGridColumns(360, "video"), 1);

  assert.equal(resolveGridColumns(1280, "image"), 6);
  assert.equal(resolveGridColumns(800, "image"), 4);
  assert.equal(resolveGridColumns(400, "image"), 2);
});

test("computeVirtualWindow bounds DOM slice cleanly for 1,000 and 10,000 items", () => {
  const rowHeight = estimateCardRowHeightPx({
    containerWidthPx: 1200,
    columns: 4,
    gapPx: 12,
    aspectRatio: 16 / 9,
    chromeHeightPx: 50,
  });
  assert.ok(rowHeight > 180 && rowHeight < 300);

  // 10,000 videos = 2,500 rows; scrolled mid-way down
  const totalItems = 10_000;
  const scrollOffsetPx = rowHeight * 1200;
  const win = computeVirtualWindow({
    totalItems,
    columns: 4,
    rowHeightPx: rowHeight,
    scrollOffsetPx,
    viewportHeightPx: 900,
    overscanRows: 3,
  });

  assert.equal(win.totalRows, 2500);
  const mountedCount = win.endIndex - win.startIndex;
  // Regardless of 10,000 items total, only visible rows + overscan (< 48 cards) stay mounted!
  assert.ok(mountedCount > 0 && mountedCount <= 48, `Expected <=48 mounted, got ${mountedCount}`);
  assert.equal(win.topSpacerPx, win.startRow * rowHeight);
  assert.equal(win.bottomSpacerPx, (win.totalRows - win.endRow) * rowHeight);
});

test("computeVirtualWindow handles empty lists and end-of-list clamping safely", () => {
  const empty = computeVirtualWindow({
    totalItems: 0,
    columns: 4,
    rowHeightPx: 220,
    scrollOffsetPx: 0,
    viewportHeightPx: 800,
  });
  assert.deepEqual(empty, {
    totalRows: 0,
    startRow: 0,
    endRow: 0,
    startIndex: 0,
    endIndex: 0,
    topSpacerPx: 0,
    bottomSpacerPx: 0,
  });

  const tail = computeVirtualWindow({
    totalItems: 1000,
    columns: 4,
    rowHeightPx: 220,
    scrollOffsetPx: 220 * 249,
    viewportHeightPx: 800,
    overscanRows: 2,
  });
  assert.equal(tail.endIndex, 1000);
  assert.equal(tail.bottomSpacerPx, 0);
});
