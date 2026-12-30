import React from "react";
import {
  CheckCircle2,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  Sparkles,
  Square,
} from "lucide-react";
import type { SmartScanSessionRecord } from "../../../../desktop/shared/types";
import { formatDuration } from "./smartCollectionsUtils";

interface ScanProgressPanelProps {
  session: SmartScanSessionRecord | null;
  onPause: () => void;
  onResume: () => void;
  onCancel: () => void;
  onRetryFailed: () => void;
  onOpenReview: () => void;
}

const PHASE_LABELS: Record<string, string> = {
  enumerating: "Discovering media across linked folders...",
  indexing: "Checking file signatures & reusing valid fingerprints...",
  hashing: "Streaming exact BLAKE3 checksums...",
  analyzing_images: "Computing Rust perceptual & multi-region fingerprints...",
  analyzing_videos: "Extracting adaptive FFmpeg temporal video frames...",
  analyzing: "Analyzing media...",
  matching: "Running Multi-Index search & SSIM / temporal verification...",
  importing_unique: "Safely importing unique media into Collections/...",
  paused: "Scan paused (progress checkpoint saved)",
  completed: "Scan completed",
  cancelled: "Scan cancelled (completed fingerprints preserved)",
  failed: "Scan encountered an error",
};

export const ScanProgressPanel: React.FC<ScanProgressPanelProps> = ({
  session,
  onPause,
  onResume,
  onCancel,
  onRetryFailed,
  onOpenReview,
}) => {
  if (!session) return null;

  const isRunning = session.status === "running" || session.status === "queued";
  const isPaused = session.status === "paused";
  const isActive = isRunning || isPaused || session.status === "cancelling";

  return (
    <div className="bg-surface border border-hairline rounded-2xl p-4 space-y-3 shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center space-x-2.5">
          {isRunning ? (
            <Loader2 className="h-4 w-4 animate-spin text-[#e53945]" />
          ) : isPaused ? (
            <Pause className="h-4 w-4 text-amber-500" />
          ) : session.status === "completed" ? (
            <CheckCircle2 className="h-4 w-4 text-emerald-500" />
          ) : (
            <Sparkles className="h-4 w-4 text-muted" />
          )}
          <div>
            <div className="text-xs font-bold text-ink flex items-center space-x-2">
              <span className="capitalize">
                {session.scan_type === "rescan"
                  ? "Rescan All"
                  : `${session.scan_type} Scan`}
              </span>
              <span className="px-1.5 py-0.5 rounded bg-raised border border-hairline text-[10px] font-mono uppercase text-muted">
                {session.status}
              </span>
            </div>
            <p className="text-[11px] font-mono text-muted">
              {PHASE_LABELS[session.phase] || session.phase}
            </p>
          </div>
        </div>

        <div className="flex items-center space-x-2">
          {isRunning && (
            <button
              type="button"
              onClick={onPause}
              className="px-2.5 py-1 rounded-lg bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 flex items-center space-x-1 cursor-pointer"
            >
              <Pause className="h-3.5 w-3.5" />
              <span>Pause</span>
            </button>
          )}
          {isPaused && (
            <button
              type="button"
              onClick={onResume}
              className="px-2.5 py-1 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-xs font-medium text-emerald-500 hover:bg-emerald-500/25 flex items-center space-x-1 cursor-pointer"
            >
              <Play className="h-3.5 w-3.5" />
              <span>Resume</span>
            </button>
          )}
          {isActive && (
            <button
              type="button"
              onClick={onCancel}
              className="px-2.5 py-1 rounded-lg bg-rose-500/15 border border-rose-500/30 text-xs font-medium text-rose-500 hover:bg-rose-500/25 flex items-center space-x-1 cursor-pointer"
            >
              <Square className="h-3 w-3" />
              <span>Cancel</span>
            </button>
          )}
          {!isActive && session.failed_files > 0 && (
            <button
              type="button"
              onClick={onRetryFailed}
              className="px-2.5 py-1 rounded-lg bg-amber-500/15 border border-amber-500/30 text-xs font-medium text-amber-500 hover:bg-amber-500/25 flex items-center space-x-1 cursor-pointer"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              <span>Retry Failed ({session.failed_files})</span>
            </button>
          )}
          {!isActive && session.duplicate_groups > 0 && (
            <button
              type="button"
              onClick={onOpenReview}
              className="px-3 py-1 rounded-lg bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold cursor-pointer"
            >
              Review {session.duplicate_groups} Albums
            </button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-5 lg:grid-cols-9 gap-2 text-[11px] font-mono">
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Discovered</div>
          <div className="font-bold text-ink">{session.discovered_files}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Indexed Before</div>
          <div className="font-bold text-ink">{session.previously_indexed}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Reused FP</div>
          <div className="font-bold text-emerald-500">{session.reused_fingerprints}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Analyzed</div>
          <div className="font-bold text-sky-500">{session.newly_analyzed}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Remaining</div>
          <div className="font-bold text-ink">{session.remaining_files}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Dup Albums</div>
          <div className="font-bold text-amber-500">{session.duplicate_groups}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Auto-Imported</div>
          <div className="font-bold text-emerald-500">{session.unique_auto_imported}</div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Failed</div>
          <div
            className={`font-bold ${
              session.failed_files > 0 ? "text-rose-500" : "text-ink"
            }`}
          >
            {session.failed_files}
          </div>
        </div>
        <div className="bg-raised border border-hairline rounded-xl px-2.5 py-1.5">
          <div className="text-[10px] text-muted">Time / ETA</div>
          <div className="font-bold text-ink">
            {formatDuration(session.elapsed_seconds)}
            {session.eta_seconds ? ` / ~${formatDuration(session.eta_seconds)}` : ""}
          </div>
        </div>
      </div>

      {session.error_message && (
        <div className="px-3 py-2 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs font-mono text-rose-500">
          {session.error_message}
        </div>
      )}
    </div>
  );
};
