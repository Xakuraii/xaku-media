import React, { useEffect, useState } from "react";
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
  const directSrc = localUrlForPath(absPath);
  const needsPosterFirst = isUnsupportedWebVideo(absPath, videoCodec);
  const [posterUrl, setPosterUrl] = useState<string | null>(null);
  const [fallbackToPoster, setFallbackToPoster] = useState<boolean>(needsPosterFirst);
  const [posterFailed, setPosterFailed] = useState<boolean>(false);

  useEffect(() => {
    setFallbackToPoster(isUnsupportedWebVideo(absPath, videoCodec));
    setPosterUrl(null);
    setPosterFailed(false);
  }, [absPath, videoCodec]);

  useEffect(() => {
    if (!fallbackToPoster || !absPath || posterUrl || posterFailed) return;
    let cancelled = false;
    window.api
      ?.generateThumbnail?.(absPath, `sc_${assetId}`, "video", false, 0.5)
      .then((res) => {
        if (cancelled) return;
        const p = res?.thumbnail_path;
        if (p) {
          setPosterUrl(localUrlForPath(p));
        } else {
          setPosterFailed(true);
        }
      })
      .catch(() => {
        if (!cancelled) setPosterFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [fallbackToPoster, absPath, assetId, posterUrl, posterFailed]);

  if (!directSrc && !posterUrl) {
    return (
      <div className="w-full h-full flex items-center justify-center text-muted">
        <Film className="h-7 w-7" />
      </div>
    );
  }

  if (fallbackToPoster) {
    if (posterUrl) {
      return (
        <img
          src={posterUrl}
          alt="Video thumbnail"
          loading="lazy"
          decoding="async"
          className={className}
        />
      );
    }
    return (
      <div className="w-full h-full flex flex-col items-center justify-center text-muted space-y-1">
        <Film className="h-7 w-7" />
        <span className="text-[9px] font-mono">
          {posterFailed ? "Video preview" : "Loading frame..."}
        </span>
      </div>
    );
  }

  return (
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
