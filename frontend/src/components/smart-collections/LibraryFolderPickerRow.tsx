import React, { useEffect, useState } from "react";
import { User, X, ZoomIn } from "lucide-react";
import type {
  DownloadLibrarySnapshot,
  SavedSourceRecord,
} from "../../../../desktop/shared/types";
import {
  isVideoAvatarSrc,
  resolveLibraryUserAvatar,
  type ResolvedLibraryAvatar,
} from "../downloadLibraryUtils";

export interface SelectableLibraryFolder {
  platform: string;
  source_name: string;
  relative_path: string;
  item_count: number;
  total_bytes: number;
  avatar: ResolvedLibraryAvatar;
}

export interface AvatarPreviewTarget {
  sourceName: string;
  platform: string;
  avatar: ResolvedLibraryAvatar;
}

const PREFERRED_PLATFORM_ORDER = ["Facebook", "Tiktok", "Instagram", "X", "Youtube"];

export function extractSelectableFolders(
  snapshot: DownloadLibrarySnapshot | null,
  savedSources: SavedSourceRecord[] = [],
  toMediaLoaderUrl?: (localPath: string) => string
): SelectableLibraryFolder[] {
  if (!snapshot) return [];
  const root = snapshot.root_dir.replace(/[\\/]+$/, "");
  const out: SelectableLibraryFolder[] = [];
  for (const plat of snapshot.platforms || []) {
    if (plat.name.toLowerCase() === "collections") continue;
    for (const user of plat.users || []) {
      const cleanUserPath = user.path.replace(/[\\/]+$/, "");
      let rel = cleanUserPath.startsWith(root)
        ? cleanUserPath.slice(root.length).replace(/^[\\/]+/, "")
        : `${plat.name}/${user.name}`;
      rel = rel.replace(/\\/g, "/");
      if (!rel || rel.toLowerCase().startsWith("collections/")) continue;
      out.push({
        platform: plat.name,
        source_name: user.name,
        relative_path: rel,
        item_count: user.downloaded_count || user.image_count + user.video_count || 0,
        total_bytes: user.size_bytes || 0,
        avatar: resolveLibraryUserAvatar(
          plat.name,
          user,
          savedSources,
          toMediaLoaderUrl
        ),
      });
    }
  }
  return out.sort(
    (a, b) =>
      a.platform.localeCompare(b.platform) ||
      a.source_name.localeCompare(b.source_name)
  );
}

export function buildPlatformCategories(
  folders: SelectableLibraryFolder[]
): Array<{ id: string; label: string; count: number }> {
  const counts = new Map<string, number>();
  for (const f of folders) {
    counts.set(f.platform, (counts.get(f.platform) || 0) + 1);
  }
  const ordered = Array.from(counts.keys()).sort((a, b) => {
    const ia = PREFERRED_PLATFORM_ORDER.findIndex(
      (p) => p.toLowerCase() === a.toLowerCase()
    );
    const ib = PREFERRED_PLATFORM_ORDER.findIndex(
      (p) => p.toLowerCase() === b.toLowerCase()
    );
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a.localeCompare(b);
  });

  return [
    { id: "all", label: "All", count: folders.length },
    ...ordered.map((p) => ({
      id: p,
      label: p,
      count: counts.get(p) || 0,
    })),
  ];
}

export const FolderAvatarThumbnail: React.FC<{
  avatar: ResolvedLibraryAvatar;
  sizeClass?: string;
  onPreview?: (e: React.MouseEvent) => void;
}> = ({ avatar, sizeClass = "h-9 w-9", onPreview }) => {
  const [candidateIdx, setCandidateIdx] = useState(0);
  const candidatesKey = avatar.candidates.join("|");

  useEffect(() => {
    setCandidateIdx(0);
  }, [candidatesKey]);

  const activeSrc =
    candidateIdx < avatar.candidates.length ? avatar.candidates[candidateIdx] : null;

  const content = activeSrc ? (
    isVideoAvatarSrc(activeSrc) ? (
      <video
        key={activeSrc}
        src={`${activeSrc}#t=0.5`}
        muted
        playsInline
        preload="metadata"
        onError={() => setCandidateIdx((i) => i + 1)}
        className={`${sizeClass} shrink-0 rounded-lg border border-hairline bg-raised object-cover`}
      />
    ) : (
      <img
        key={activeSrc}
        src={activeSrc}
        alt={avatar.label}
        loading="lazy"
        decoding="async"
        referrerPolicy="no-referrer"
        onError={() => setCandidateIdx((i) => i + 1)}
        className={`${sizeClass} shrink-0 rounded-lg border border-hairline bg-raised object-cover`}
      />
    )
  ) : (
    <div
      className={`flex ${sizeClass} shrink-0 items-center justify-center rounded-lg border border-hairline bg-raised text-muted`}
    >
      <User className="h-4 w-4" />
    </div>
  );

  if (!activeSrc || !onPreview) {
    return content;
  }

  return (
    <span
      role="button"
      tabIndex={0}
      onClick={(e) => {
        e.stopPropagation();
        onPreview(e);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          e.stopPropagation();
          onPreview(e as unknown as React.MouseEvent);
        }
      }}
      title={
        avatar.isSavedAvatar
          ? `Preview Saved Source avatar for ${avatar.label}`
          : `Preview folder image for ${avatar.label}`
      }
      className={`group/avatar relative ${sizeClass} shrink-0 cursor-zoom-in rounded-lg focus:outline-none focus:ring-2 focus:ring-[#e53945]/50`}
    >
      {content}
      <span className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-lg bg-black/50 text-white opacity-0 transition-opacity group-hover/avatar:opacity-100">
        <ZoomIn className="h-3.5 w-3.5" />
      </span>
    </span>
  );
};

export const FolderAvatarPreviewLightbox: React.FC<{
  target: AvatarPreviewTarget | null;
  onClose: () => void;
}> = ({ target, onClose }) => {
  const [candidateIdx, setCandidateIdx] = useState(0);

  useEffect(() => {
    setCandidateIdx(0);
    if (!target) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [target, onClose]);

  if (!target || candidateIdx >= target.avatar.candidates.length) {
    return null;
  }
  const previewSrc = target.avatar.candidates[candidateIdx];

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="relative flex max-w-2xl flex-col items-center gap-3 rounded-2xl border border-white/15 bg-zinc-950/90 p-5 text-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <button
          type="button"
          onClick={onClose}
          className="absolute right-3 top-3 flex h-8 w-8 items-center justify-center rounded-full border border-white/25 bg-black/60 text-white transition-colors hover:bg-white/20 cursor-pointer"
          aria-label="Close avatar preview"
          title="Close (Esc)"
        >
          <X className="h-4 w-4" />
        </button>

        <div className="flex items-center justify-center overflow-hidden rounded-xl border border-white/10 bg-black/40">
          {isVideoAvatarSrc(previewSrc) ? (
            <video
              key={previewSrc}
              src={previewSrc}
              controls
              autoPlay
              loop
              muted
              playsInline
              onError={() => setCandidateIdx((i) => i + 1)}
              className="max-h-[70vh] max-w-[80vw] rounded-xl object-contain"
            />
          ) : (
            <img
              key={previewSrc}
              src={previewSrc}
              alt={target.avatar.label}
              referrerPolicy="no-referrer"
              onError={() => setCandidateIdx((i) => i + 1)}
              className="max-h-[70vh] max-w-[80vw] rounded-xl object-contain"
            />
          )}
        </div>

        <div className="flex w-full items-center justify-between gap-4 pt-1 font-mono text-xs">
          <div className="min-w-0">
            <div className="truncate font-sans text-sm font-bold text-white">
              {target.sourceName}
            </div>
            <div className="truncate text-zinc-400">
              {target.platform} ·{" "}
              {target.avatar.isSavedAvatar ? "Saved Source Avatar" : "Folder Preview Image"}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 rounded-lg border border-white/20 bg-white/10 px-3 py-1.5 text-white hover:bg-white/20 cursor-pointer"
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
};
