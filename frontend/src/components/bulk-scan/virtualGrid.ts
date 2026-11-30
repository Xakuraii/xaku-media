export interface VirtualWindowRange {
  totalRows: number;
  startRow: number;
  endRow: number;
  startIndex: number;
  endIndex: number;
  topSpacerPx: number;
  bottomSpacerPx: number;
}

export function resolveGridColumns(
  containerWidthPx: number,
  variant: "video" | "image" | "library"
): number {
  if (variant === "video") {
    if (containerWidthPx >= 1200) return 4;
    if (containerWidthPx >= 900) return 3;
    if (containerWidthPx >= 560) return 2;
    return 1;
  }
  if (variant === "library") {
    if (containerWidthPx >= 1100) return 4;
    if (containerWidthPx >= 780) return 3;
    if (containerWidthPx >= 520) return 2;
    return 1;
  }
  // Scan image cards: 2..6 columns
  if (containerWidthPx >= 1200) return 6;
  if (containerWidthPx >= 960) return 5;
  if (containerWidthPx >= 740) return 4;
  if (containerWidthPx >= 560) return 3;
  return 2;
}

export function estimateCardRowHeightPx(params: {
  containerWidthPx: number;
  columns: number;
  gapPx: number;
  aspectRatio: number; // width / height, e.g. 16/9 or 1
  chromeHeightPx: number;
}): number {
  const { containerWidthPx, columns, gapPx, aspectRatio, chromeHeightPx } = params;
  const cols = Math.max(1, columns);
  const usableWidth = Math.max(120, containerWidthPx - gapPx * Math.max(0, cols - 1));
  const cardWidth = usableWidth / cols;
  const mediaHeight = cardWidth / Math.max(0.2, aspectRatio);
  return Math.max(80, Math.round(mediaHeight + chromeHeightPx + gapPx));
}

export function computeVirtualWindow(params: {
  totalItems: number;
  columns: number;
  rowHeightPx: number;
  scrollOffsetPx: number;
  viewportHeightPx: number;
  overscanRows?: number;
}): VirtualWindowRange {
  const {
    totalItems,
    columns,
    rowHeightPx,
    scrollOffsetPx,
    viewportHeightPx,
    overscanRows = 3,
  } = params;

  if (totalItems <= 0) {
    return {
      totalRows: 0,
      startRow: 0,
      endRow: 0,
      startIndex: 0,
      endIndex: 0,
      topSpacerPx: 0,
      bottomSpacerPx: 0,
    };
  }

  const cols = Math.max(1, columns);
  const totalRows = Math.ceil(totalItems / cols);
  const rowHeight = Math.max(40, rowHeightPx);
  const vpHeight = Math.max(rowHeight, viewportHeightPx);

  const visibleTop = Math.max(0, scrollOffsetPx);
  const visibleBottom = Math.max(0, scrollOffsetPx + vpHeight);

  const rawStart = Math.floor(visibleTop / rowHeight);
  const rawEnd = Math.ceil(visibleBottom / rowHeight);

  const startRow = Math.max(0, Math.min(totalRows - 1, rawStart - overscanRows));
  const endRow = Math.max(startRow + 1, Math.min(totalRows, rawEnd + overscanRows));

  const startIndex = startRow * cols;
  const endIndex = Math.min(totalItems, endRow * cols);

  return {
    totalRows,
    startRow,
    endRow,
    startIndex,
    endIndex,
    topSpacerPx: startRow * rowHeight,
    bottomSpacerPx: Math.max(0, (totalRows - endRow) * rowHeight),
  };
}
