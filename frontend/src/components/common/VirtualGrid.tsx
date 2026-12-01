import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  computeVirtualWindow,
  estimateCardRowHeightPx,
  resolveGridColumns,
} from "../bulk-scan/virtualGrid";

interface VirtualGridProps<T> {
  items: T[];
  variant: "video" | "image" | "library";
  gapPx?: number;
  chromeHeightPx?: number;
  overscanRows?: number;
  /** Below this item count, render directly without virtualization overhead. */
  virtualizeThreshold?: number;
  getKey: (item: T, index: number) => string;
  renderItem: (item: T, index: number) => ReactNode;
  className?: string;
}

export function VirtualGrid<T>({
  items,
  variant,
  gapPx = 12,
  chromeHeightPx = 52,
  overscanRows = 3,
  virtualizeThreshold = 36,
  getKey,
  renderItem,
  className = "",
}: VirtualGridProps<T>) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [metrics, setMetrics] = useState({
    width: 960,
    scrollOffset: 0,
    viewportHeight: 800,
  });

  const shouldVirtualize = items.length > virtualizeThreshold;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const scrollParent = el.closest('[data-scroll-container="main"]') as HTMLElement | null;
    let rafId: number | null = null;

    const measure = () => {
      rafId = null;
      const rect = el.getBoundingClientRect();
      const width = Math.max(240, rect.width || el.clientWidth || 960);
      if (scrollParent) {
        const parentRect = scrollParent.getBoundingClientRect();
        const scrollOffset = parentRect.top - rect.top;
        const viewportHeight = scrollParent.clientHeight || 800;
        setMetrics((prev) =>
          prev.width === width &&
          Math.abs(prev.scrollOffset - scrollOffset) < 16 &&
          prev.viewportHeight === viewportHeight
            ? prev
            : { width, scrollOffset, viewportHeight }
        );
      } else {
        const scrollOffset = -rect.top;
        const viewportHeight = window.innerHeight || 800;
        setMetrics((prev) =>
          prev.width === width &&
          Math.abs(prev.scrollOffset - scrollOffset) < 16 &&
          prev.viewportHeight === viewportHeight
            ? prev
            : { width, scrollOffset, viewportHeight }
        );
      }
    };

    const scheduleMeasure = () => {
      if (rafId !== null) return;
      rafId = window.requestAnimationFrame(measure);
    };

    measure();

    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => scheduleMeasure())
        : null;
    ro?.observe(el);

    const target: EventTarget = scrollParent ?? window;
    target.addEventListener("scroll", scheduleMeasure, { passive: true });
    window.addEventListener("resize", scheduleMeasure, { passive: true });

    return () => {
      if (rafId !== null) window.cancelAnimationFrame(rafId);
      ro?.disconnect();
      target.removeEventListener("scroll", scheduleMeasure);
      window.removeEventListener("resize", scheduleMeasure);
    };
  }, [shouldVirtualize, items.length]);

  const columns = useMemo(
    () => resolveGridColumns(metrics.width, variant),
    [metrics.width, variant]
  );

  const rowHeightPx = useMemo(
    () =>
      estimateCardRowHeightPx({
        containerWidthPx: metrics.width,
        columns,
        gapPx,
        aspectRatio: variant === "image" ? 1 : 16 / 9,
        chromeHeightPx,
      }),
    [metrics.width, columns, gapPx, variant, chromeHeightPx]
  );

  const windowRange = useMemo(() => {
    if (!shouldVirtualize) {
      return {
        totalRows: Math.ceil(items.length / columns),
        startRow: 0,
        endRow: Math.ceil(items.length / columns),
        startIndex: 0,
        endIndex: items.length,
        topSpacerPx: 0,
        bottomSpacerPx: 0,
      };
    }
    return computeVirtualWindow({
      totalItems: items.length,
      columns,
      rowHeightPx,
      scrollOffsetPx: metrics.scrollOffset,
      viewportHeightPx: metrics.viewportHeight,
      overscanRows,
    });
  }, [
    shouldVirtualize,
    items.length,
    columns,
    rowHeightPx,
    metrics.scrollOffset,
    metrics.viewportHeight,
    overscanRows,
  ]);

  const visibleSlice = useMemo(
    () => items.slice(windowRange.startIndex, windowRange.endIndex),
    [items, windowRange.startIndex, windowRange.endIndex]
  );

  return (
    <div ref={containerRef} className={className}>
      {windowRange.topSpacerPx > 0 && (
        <div style={{ height: `${windowRange.topSpacerPx}px` }} aria-hidden="true" />
      )}
      <div
        className="grid"
        style={{
          gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
          gap: `${gapPx}px`,
        }}
      >
        {visibleSlice.map((item, offset) => {
          const index = windowRange.startIndex + offset;
          return <div key={getKey(item, index)}>{renderItem(item, index)}</div>;
        })}
      </div>
      {windowRange.bottomSpacerPx > 0 && (
        <div style={{ height: `${windowRange.bottomSpacerPx}px` }} aria-hidden="true" />
      )}
    </div>
  );
}
