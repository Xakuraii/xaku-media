import { memo, useEffect, useMemo, useRef, useState } from "react";
import { Film, Image as ImageIcon, Layers } from "lucide-react";
import type { DiscoveredMediaItem } from "../../../../desktop/shared/types";
import { buildScanThumbnailCandidates } from "./utils";

const MAX_CONCURRENT_PROXY_REGISTRATIONS = 6;
let activeProxyRegistrations = 0;
const proxyWaitQueue: Array<() => void> = [];

async function withProxySemaphore<T>(task: () => Promise<T>): Promise<T> {
  if (activeProxyRegistrations >= MAX_CONCURRENT_PROXY_REGISTRATIONS) {
    await new Promise<void>((resolve) => {
      proxyWaitQueue.push(resolve);
    });
  }
  activeProxyRegistrations += 1;
  try {
    return await task();
  } finally {
    activeProxyRegistrations = Math.max(0, activeProxyRegistrations - 1);
    const next = proxyWaitQueue.shift();
    if (next) next();
  }
}

function appendRetryParam(rawUrl: string, epoch: number): string {
  if (epoch <= 0 || !/^https?:\/\//i.test(rawUrl)) return rawUrl;
  try {
    const u = new URL(rawUrl);
    u.searchParams.set("_xaku_rt", String(epoch));
    return u.toString();
  } catch {
    return rawUrl;
  }
}

interface ScanThumbnailImageProps {
  item: DiscoveredMediaItem;
  refreshEpoch: number;
  onStatusChange?: (itemId: string, broken: boolean) => void;
}

/**
 * Resilient Scan Media card thumbnail with automatic direct-candidate + authenticated
 * proxy fallback and non-destructive reload for failed thumbnails only.
 */
export const ScanThumbnailImage = memo(function ScanThumbnailImage({
  item,
  refreshEpoch,
  onStatusChange,
}: ScanThumbnailImageProps) {
  const candidates = useMemo(() => buildScanThumbnailCandidates(item), [item]);
  const [candIdx, setCandIdx] = useState(0);
  const [proxySrc, setProxySrc] = useState<string | null>(null);
  const [proxyAttempted, setProxyAttempted] = useState(false);
  const [retryTick, setRetryTick] = useState(0);
  const [broken, setBroken] = useState(false);

  const imgRef = useRef<HTMLImageElement | null>(null);
  const mountedRef = useRef(true);
  const lastHandledEpochRef = useRef(0);
  const lastLoadedItemRef = useRef<string>(item.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Reset state if item identity or its primary URL changes
  const primaryKey = `${item.id}|${candidates[0]?.url || ""}`;
  useEffect(() => {
    if (lastLoadedItemRef.current !== primaryKey) {
      lastLoadedItemRef.current = primaryKey;
      setCandIdx(0);
      setProxySrc(null);
      setProxyAttempted(false);
      setRetryTick(0);
      setBroken(false);
      onStatusChange?.(item.id, false);
    }
  }, [primaryKey, item.id, onStatusChange]);

  // Reload ONLY if this thumbnail actually failed or has naturalWidth === 0 — never flicker healthy cards
  useEffect(() => {
    if (refreshEpoch <= lastHandledEpochRef.current) return;
    lastHandledEpochRef.current = refreshEpoch;
    const isUnloaded =
      imgRef.current !== null &&
      (!imgRef.current.complete || imgRef.current.naturalWidth === 0);
    if (!broken && !isUnloaded && candidates.length > 0) return;
    setCandIdx(0);
    setProxySrc(null);
    setProxyAttempted(false);
    setBroken(false);
    setRetryTick(refreshEpoch);
    onStatusChange?.(item.id, false);
  }, [refreshEpoch, broken, candidates.length, item.id, onStatusChange]);

  const activeDirect = candidates[candIdx] || null;
  const activeSrc = proxySrc
    ? proxySrc
    : activeDirect
      ? appendRetryParam(activeDirect.url, retryTick)
      : null;

  const triggerProxyFallback = async () => {
    if (proxyAttempted || !window.api?.registerPreviewStream || candidates.length === 0) {
      setBroken(true);
      onStatusChange?.(item.id, true);
      return;
    }
    setProxyAttempted(true);
    const target = candidates[0];
    try {
      const proxied = await withProxySemaphore(() =>
        window.api!.registerPreviewStream!(
          target.url,
          target.headers,
          item.source_url || item.original_url
        )
      );
      if (!mountedRef.current) return;
      if (proxied) {
        setProxySrc(proxied);
      } else {
        setBroken(true);
        onStatusChange?.(item.id, true);
      }
    } catch {
      if (!mountedRef.current) return;
      setBroken(true);
      onStatusChange?.(item.id, true);
    }
  };

  if (!activeSrc || broken) {
    return (
      <div className="flex h-full w-full items-center justify-center text-muted">
        {item.media_type === "video" ? (
          <Film className="h-8 w-8 stroke-1" />
        ) : item.media_type === "image" ? (
          <ImageIcon className="h-8 w-8 stroke-1" />
        ) : (
          <Layers className="h-8 w-8 stroke-1" />
        )}
      </div>
    );
  }

  return (
    <img
      ref={imgRef}
      key={`${item.id}-${proxySrc ? "p" : candIdx}-${retryTick}`}
      src={activeSrc}
      alt=""
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      onLoad={() => {
        if (broken) setBroken(false);
        onStatusChange?.(item.id, false);
      }}
      onError={() => {
        if (proxySrc) {
          setBroken(true);
          onStatusChange?.(item.id, true);
          return;
        }
        if (candIdx + 1 < candidates.length) {
          setCandIdx((i) => i + 1);
          return;
        }
        void triggerProxyFallback();
      }}
      className="h-full w-full object-cover"
    />
  );
});
