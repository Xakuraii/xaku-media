import React, { useEffect, useRef, useState } from "react";
import { ExternalLink, Film, Loader2 } from "lucide-react";
import { localUrlForPath } from "./smartCollectionsUtils";

const UNSUPPORTED_WEB_CODECS = new Set([
  "hevc",
  "h265",
  "hvc1",
  "hev1",
  "bytevc1",
  "mpeg4",
  "msmpeg4v3",
  "wmv3",
  "vc1",
]);

function isUnsupportedWebVideo(
  absPath?: string | null,
  videoCodec?: string | null
): boolean {
  const codec = (videoCodec || "").trim().toLowerCase();
  if (codec && UNSUPPORTED_WEB_CODECS.has(codec)) return true;
  if (absPath) {
    const ext = absPath.split(".").pop()?.toLowerCase() || "";
    if (ext === "mkv" || ext === "avi" || ext === "flv" || ext === "ts" || ext === "mov") {
      return true;
    }
  }
  return false;
}

// Shared bounded queue, in-flight deduplication, and poster cache so visible cards
// load fast without saturating Electron IPC or Python RPC workers.
const MAX_CONCURRENT_THUMB_REQUESTS = 3;
const MAX_POSTER_CACHE_SIZE = 2000;
const resolvedPosterCache = new Map<string, string>();
const inFlightPosterJobs = new Map<string, Promise<string | null>>();
const pendingThumbQueue: Array<() => void> = [];
let activeThumbCount = 0;

function runQueuedThumbnailJob(task: () => Promise<string | null>): Promise<string | null> {
  return new Promise((resolve) => {
    const start = () => {
      activeThumbCount += 1;
      task()
        .then(resolve)
        .catch(() => resolve(null))
        .finally(() => {
          activeThumbCount = Math.max(0, activeThumbCount - 1);
          const next = pendingThumbQueue.shift();
          if (next) next();
        });
    };

    if (activeThumbCount < MAX_CONCURRENT_THUMB_REQUESTS) {
      start();
    } else {
      pendingThumbQueue.push(start);
    }
  });
}

function getOrExtractPosterUrl(
  absPath: string,
  itemId: string,
  forceRegenerate = false
): Promise<string | null> {
  const cacheKey = `${absPath}|${itemId}`;
  if (!forceRegenerate) {
    const cached = resolvedPosterCache.get(cacheKey);
    if (cached) {
      return Promise.resolve(cached);
    }
    const existing = inFlightPosterJobs.get(cacheKey);
    if (existing) {
      return existing;
    }
  } else {
    resolvedPosterCache.delete(cacheKey);
  }

  const job = runQueuedThumbnailJob(async () => {
    const res = await window.api?.generateThumbnail?.(
      absPath,
      itemId,
      "video",
      forceRegenerate,
      0.5
    );
    const thumbPath = res?.thumbnail_path;
    const baseUrl = thumbPath ? localUrlForPath(thumbPath) : null;
    const url =
      baseUrl && forceRegenerate
        ? `${baseUrl}${baseUrl.includes("?") ? "&" : "?"}t=${Date.now()}`
        : baseUrl;
    if (url) {
      if (resolvedPosterCache.size >= MAX_POSTER_CACHE_SIZE) {
        const firstKey = resolvedPosterCache.keys().next().value;
        if (firstKey !== undefined) resolvedPosterCache.delete(firstKey);
      }
      resolvedPosterCache.set(cacheKey, url);
    }
    return url;
  }).finally(() => {
    inFlightPosterJobs.delete(cacheKey);
  });

  inFlightPosterJobs.set(cacheKey, job);
  return job;
}

interface LocalVideoCardThumbProps {
  assetId: string;
  absPath?: string | null;
  videoCodec?: string | null;
  className?: string;
}

export const LocalVideoCardThumb: React.FC<LocalVideoCardThumbProps> = ({
  assetId,
  absPath,
  videoCodec,
  className = "w-full h-full object-cover",
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const itemId = `sc_${assetId}`;
  const cacheKey = absPath ? `${absPath}|${itemId}` : "";
  const initialPoster = cacheKey ? resolvedPosterCache.get(cacheKey) || null : null;

  const directSrc = localUrlForPath(absPath);
  const needsPosterFirst = isUnsupportedWebVideo(absPath, videoCodec);
  const [inView, setInView] = useState<boolean>(
    () => typeof IntersectionObserver === "undefined" || Boolean(initialPoster)
  );
  const [posterUrl, setPosterUrl] = useState<string | null>(initialPoster);
  const [fallbackToPoster, setFallbackToPoster] = useState<boolean>(
    needsPosterFirst || Boolean(initialPoster)
  );
  const [posterFailed, setPosterFailed] = useState<boolean>(false);
  const [retriedImg, setRetriedImg] = useState<boolean>(false);

  useEffect(() => {
    const cached = absPath ? resolvedPosterCache.get(`${absPath}|${itemId}`) || null : null;
    setPosterUrl(cached);
    setFallbackToPoster(isUnsupportedWebVideo(absPath, videoCodec) || Boolean(cached));
    setPosterFailed(false);
    setRetriedImg(false);
    if (cached) setInView(true);
  }, [absPath, videoCodec, itemId]);

  useEffect(() => {
    if (inView || typeof IntersectionObserver === "undefined") {
      setInView(true);
      return;
    }
    const el = containerRef.current;
    if (!el) return;
    const obs = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setInView(true);
          obs.disconnect();
        }
      },
      { rootMargin: "260px" }
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, [inView]);

  useEffect(() => {
    if (!inView || !fallbackToPoster || !absPath || posterUrl || posterFailed) return;
    let cancelled = false;
    void getOrExtractPosterUrl(absPath, itemId).then((url) => {
      if (cancelled) return;
      if (url) {
        setPosterUrl(url);
      } else {
        setPosterFailed(true);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [inView, fallbackToPoster, absPath, itemId, posterUrl, posterFailed]);

  return (
    <div ref={containerRef} className="w-full h-full">
      {!directSrc && !posterUrl ? (
        <div className="w-full h-full flex items-center justify-center text-muted">
          <Film className="h-7 w-7" />
        </div>
      ) : fallbackToPoster ? (
        posterUrl ? (
          <img
            src={posterUrl}
            alt="Video thumbnail"
            loading="lazy"
            decoding="async"
            className={className}
            onError={() => {
              if (cacheKey) resolvedPosterCache.delete(cacheKey);
              if (absPath && !retriedImg) {
                setRetriedImg(true);
                setPosterUrl(null);
                void getOrExtractPosterUrl(absPath, itemId, true).then((url) => {
                  if (url) setPosterUrl(url);
                  else setPosterFailed(true);
                });
              } else {
                setPosterUrl(null);
                setPosterFailed(true);
              }
            }}
          />
        ) : (
          <div className="w-full h-full flex flex-col items-center justify-center text-muted space-y-1">
            <Film className="h-7 w-7" />
            <span className="text-[9px] font-mono">
              {posterFailed ? "Video preview" : inView ? "Loading frame..." : "Video"}
            </span>
          </div>
        )
      ) : !inView ? (
        <div className="w-full h-full flex items-center justify-center text-muted">
          <Film className="h-7 w-7" />
        </div>
      ) : (
        <video
          src={`${directSrc}#t=0.5`}
          muted
          playsInline
          preload="metadata"
          onLoadedMetadata={(e) => {
            if (e.currentTarget.videoWidth === 0) {
              setFallbackToPoster(true);
            }
          }}
          onError={() => setFallbackToPoster(true)}
          className={className}
        />
      )}
    </div>
  );
};

interface LocalPlayableVideoProps {
  absPath?: string | null;
  videoCodec?: string | null;
  videoRef?: React.Ref<HTMLVideoElement>;
  className?: string;
}

export const LocalPlayableVideo: React.FC<LocalPlayableVideoProps> = ({
  absPath,
  videoCodec,
  videoRef,
  className = "max-h-full max-w-full",
}) => {
  const [src, setSrc] = useState<string | null>(() =>
    isUnsupportedWebVideo(absPath, videoCodec) ? null : localUrlForPath(absPath)
  );
  const [preparing, setPreparing] = useState<boolean>(false);
  const [triedTranscode, setTriedTranscode] = useState<boolean>(false);
  const [failed, setFailed] = useState<boolean>(false);

  const requestTranscode = () => {
    if (!absPath || preparing || triedTranscode || !window.api?.preparePlayablePreview) {
      setFailed(true);
      return;
    }
    setPreparing(true);
    setTriedTranscode(true);
    setFailed(false);
    window.api
      .preparePlayablePreview(absPath)
      .then((res) => {
        const nextUrl = res?.preview_path ? localUrlForPath(res.preview_path) : null;
        if (nextUrl) {
          setSrc(nextUrl);
          setPreparing(false);
        } else {
          setPreparing(false);
          setFailed(true);
        }
      })
      .catch(() => {
        setPreparing(false);
        setFailed(true);
      });
  };

  useEffect(() => {
    const unsupported = isUnsupportedWebVideo(absPath, videoCodec);
    setTriedTranscode(false);
    setFailed(false);
    if (unsupported && absPath) {
      setSrc(null);
      requestTranscode();
    } else {
      setPreparing(false);
      setSrc(localUrlForPath(absPath));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [absPath, videoCodec]);

  if (preparing) {
    return (
      <div className="flex flex-col items-center justify-center space-y-2 text-xs font-mono text-white/80 p-6">
        <Loader2 className="h-6 w-6 animate-spin text-[#e53945]" />
        <span>Preparing playable H.264 preview...</span>
      </div>
    );
  }

  if (failed || !src) {
    return (
      <div className="flex flex-col items-center justify-center space-y-3 text-xs font-mono text-white/80 p-6 text-center">
        <span>Preview codec cannot play natively in Chromium ({videoCodec || "video"}).</span>
        {absPath && (
          <button
            type="button"
            onClick={() => void window.api?.openMediaExternally?.(absPath)}
            className="px-3 py-1.5 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white font-semibold flex items-center space-x-1.5 cursor-pointer"
          >
            <ExternalLink className="h-3.5 w-3.5" />
            <span>Open in Player</span>
          </button>
        )}
      </div>
    );
  }

  return (
    <video
      ref={videoRef}
      src={src}
      controls
      playsInline
      onLoadedMetadata={(e) => {
        if (e.currentTarget.videoWidth === 0 && !triedTranscode) {
          requestTranscode();
        }
      }}
      onError={() => {
        if (!triedTranscode) {
          requestTranscode();
        } else {
          setFailed(true);
        }
      }}
      className={className}
    />
  );
};
