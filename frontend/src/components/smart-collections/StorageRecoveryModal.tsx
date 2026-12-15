import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  HardDrive,
  Loader2,
  RotateCcw,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import type {
  SmartStorageRecoveryPlan,
  SmartStorageRecoveryResult,
} from "../../../../desktop/shared/types";
import { formatBytes, summarizeRecoveryAccounting } from "./smartCollectionsUtils";

interface StorageRecoveryModalProps {
  collectionId: string | null;
  onClose: () => void;
  onCompleted: () => void;
}

export const StorageRecoveryModal: React.FC<StorageRecoveryModalProps> = ({
  collectionId,
  onClose,
  onCompleted,
}) => {
  const [plan, setPlan] = useState<SmartStorageRecoveryPlan | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [method, setMethod] = useState<"recycle_bin" | "quarantine">("recycle_bin");
  const [loading, setLoading] = useState(false);
  const [executing, setExecuting] = useState(false);
  const [result, setResult] = useState<SmartStorageRecoveryResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!collectionId) return;
    let cancelled = false;
    setLoading(true);
    setResult(null);
    setError(null);
    window.api
      ?.scPlanStorageRecovery?.(collectionId)
      .then((res) => {
        if (!cancelled && res?.plan) {
          setPlan(res.plan);
          setSelectedIds(new Set(res.plan.candidates.map((c) => c.asset_id)));
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err?.message || "Failed computing recovery plan.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [collectionId]);

  if (!collectionId) return null;

  const accounting = plan ? summarizeRecoveryAccounting(plan) : null;

  const handleExecute = async () => {
    if (!plan || selectedIds.size === 0) return;
    setExecuting(true);
    setError(null);
    try {
      const res = await window.api?.scExecuteStorageRecovery?.({
        collection_id: plan.collection_id,
        asset_ids: Array.from(selectedIds),
        method,
      });
      if (res?.result) {
        setResult(res.result);
        onCompleted();
      }
    } catch (err: any) {
      setError(err?.message || "Failed executing storage recovery.");
    } finally {
      setExecuting(false);
    }
  };

  const handleUndo = async () => {
    if (!result?.operation_id) return;
    setExecuting(true);
    setError(null);
    try {
      await window.api?.scUndoStorageRecovery?.(result.operation_id);
      onCompleted();
      onClose();
    } catch (err: any) {
      setError(err?.message || "Failed restoring quarantined files.");
    } finally {
      setExecuting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
      <div className="bg-surface border border-hairline rounded-2xl w-full max-w-2xl shadow-2xl overflow-hidden flex flex-col max-h-[88vh]">
        <div className="px-5 py-4 border-b border-hairline flex items-center justify-between">
          <div className="flex items-center space-x-2.5">
            <HardDrive className="h-5 w-5 text-[#e53945]" />
            <div>
              <h2 className="text-sm font-bold text-ink">
                Recover Storage — {plan?.collection_name || "Loading..."}
              </h2>
              <p className="text-[11px] font-mono text-muted">
                Only explicitly rejected duplicate originals with a verified Collection copy are eligible.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-raised text-muted hover:text-ink cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-5 space-y-4 overflow-y-auto flex-1">
          {loading ? (
            <div className="py-10 flex items-center justify-center space-x-2 text-xs font-mono text-muted">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Verifying retained collection copies & link counts...</span>
            </div>
          ) : result ? (
            <div className="space-y-4">
              <div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 space-y-2">
                <div className="flex items-center space-x-2 text-emerald-500 font-bold text-xs">
                  <ShieldCheck className="h-4 w-4" />
                  <span>Storage Recovery Completed</span>
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
                  <div>
                    <div className="text-muted">Removed</div>
                    <div className="font-bold text-ink">{result.removed_count} files</div>
                  </div>
                  <div>
                    <div className="text-muted">Logical Duplicate Size</div>
                    <div className="font-bold text-ink">
                      {formatBytes(result.logical_bytes_removed)}
                    </div>
                  </div>
                  <div>
                    <div className="text-muted">Physical Reclaimed</div>
                    <div className="font-bold text-emerald-500">
                      {formatBytes(result.actual_physical_bytes_reclaimed)}
                    </div>
                  </div>
                  <div>
                    <div className="text-muted">Method</div>
                    <div className="font-bold text-ink capitalize">
                      {result.method.replace("_", " ")}
                    </div>
                  </div>
                </div>
                {result.method === "recycle_bin" && (
                  <p className="text-[10px] font-mono text-muted">
                    Windows Recycle Bin holds deleted items until emptied. Empty Recycle Bin if OS free space has not risen immediately.
                  </p>
                )}
                {result.errors.length > 0 && (
                  <p className="text-[11px] font-mono text-rose-500">
                    Warnings: {result.errors.join("; ")}
                  </p>
                )}
              </div>

              {result.can_undo && result.operation_id && (
                <button
                  type="button"
                  disabled={executing}
                  onClick={handleUndo}
                  className="px-4 py-2 rounded-xl bg-raised border border-hairline text-xs font-semibold text-ink hover:bg-hairline/40 flex items-center space-x-1.5 cursor-pointer"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>Undo Quarantine & Restore Files</span>
                </button>
              )}
            </div>
          ) : plan && accounting ? (
            <>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
                <div className="bg-raised border border-hairline rounded-xl p-2.5">
                  <div className="text-muted text-[10px]">Eligible Duplicates</div>
                  <div className="font-bold text-ink text-sm">{accounting.candidateCount}</div>
                </div>
                <div className="bg-raised border border-hairline rounded-xl p-2.5">
                  <div className="text-muted text-[10px]">Hardlink Shared</div>
                  <div className="font-bold text-amber-500 text-sm">
                    {accounting.hardlinkedCount}
                  </div>
                </div>
                <div className="bg-raised border border-hairline rounded-xl p-2.5">
                  <div className="text-muted text-[10px]">Logical Size</div>
                  <div className="font-bold text-ink text-sm">
                    {formatBytes(accounting.logicalBytes)}
                  </div>
                </div>
                <div className="bg-raised border border-hairline rounded-xl p-2.5">
                  <div className="text-muted text-[10px]">Physical Reclaimable</div>
                  <div className="font-bold text-emerald-500 text-sm">
                    {formatBytes(accounting.physicalReclaimableBytes)}
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setMethod("recycle_bin")}
                  className={`p-2.5 rounded-xl border text-left cursor-pointer ${
                    method === "recycle_bin"
                      ? "border-[#e53945] bg-[#e53945]/10"
                      : "border-hairline bg-raised"
                  }`}
                >
                  <div className="text-xs font-semibold text-ink">Windows Recycle Bin</div>
                  <div className="text-[10px] font-mono text-muted">
                    Standard OS recovery via Recycle Bin.
                  </div>
                </button>
                <button
                  type="button"
                  onClick={() => setMethod("quarantine")}
                  className={`p-2.5 rounded-xl border text-left cursor-pointer ${
                    method === "quarantine"
                      ? "border-[#e53945] bg-[#e53945]/10"
                      : "border-hairline bg-raised"
                  }`}
                >
                  <div className="text-xs font-semibold text-ink">
                    XakuMedia Quarantine (One-Click Undo)
                  </div>
                  <div className="text-[10px] font-mono text-muted">
                    Moves into .xakumedia-quarantine/ with instant restore.
                  </div>
                </button>
              </div>

              {plan.candidates.length === 0 ? (
                <div className="p-6 text-center rounded-xl bg-raised border border-hairline text-xs font-mono text-muted">
                  No rejected duplicate originals pending cleanup. Review suspected duplicate albums first.
                </div>
              ) : (
                <div className="border border-hairline rounded-xl bg-page max-h-60 overflow-y-auto divide-y divide-hairline">
                  {plan.candidates.map((c) => {
                    const checked = selectedIds.has(c.asset_id);
                    return (
                      <button
                        key={c.asset_id}
                        type="button"
                        onClick={() =>
                          setSelectedIds((prev) => {
                            const next = new Set(prev);
                            if (next.has(c.asset_id)) next.delete(c.asset_id);
                            else next.add(c.asset_id);
                            return next;
                          })
                        }
                        className="w-full px-3.5 py-2 flex items-center justify-between text-left hover:bg-raised cursor-pointer"
                      >
                        <div className="flex items-center space-x-2.5 min-w-0">
                          <div
                            className={`h-4 w-4 rounded flex items-center justify-center border shrink-0 ${
                              checked
                                ? "bg-[#e53945] border-[#e53945] text-white"
                                : "border-hairline bg-surface"
                            }`}
                          >
                            {checked && <Check className="h-3 w-3" />}
                          </div>
                          <div className="min-w-0">
                            <div className="text-xs font-mono text-ink truncate">
                              [{c.platform}] {c.source_relative_path}
                            </div>
                            <div className="text-[10px] font-mono text-emerald-500 truncate">
                              Retained: {c.retained_collection_path}
                            </div>
                          </div>
                        </div>
                        <div className="text-right shrink-0 ml-2 font-mono text-[10px]">
                          <div className="text-ink">{formatBytes(c.file_size)}</div>
                          <div className="text-muted">
                            {c.nlink_count > 1
                              ? "0 B phys (hardlink)"
                              : `${formatBytes(c.reclaimable_physical_bytes)} phys`}
                          </div>
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}

              <div className="flex items-start space-x-2 text-[11px] font-mono text-amber-500">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                <span>
                  Download history and settled manifests stay marked skipped so Scan Media will not re-download removed duplicates.
                </span>
              </div>
            </>
          ) : null}

          {error && (
            <div className="px-3 py-2 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs font-mono text-rose-500">
              {error}
            </div>
          )}
        </div>

        <div className="px-5 py-3 border-t border-hairline flex items-center justify-end space-x-2">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-1.5 rounded-xl bg-raised border border-hairline text-xs font-medium text-ink hover:bg-hairline/40 cursor-pointer"
          >
            {result ? "Close" : "Cancel"}
          </button>
          {!result && plan && plan.candidates.length > 0 && (
            <button
              type="button"
              disabled={executing || selectedIds.size === 0}
              onClick={handleExecute}
              className="px-4 py-1.5 rounded-xl bg-[#e53945] hover:bg-[#d32f3b] text-white text-xs font-semibold flex items-center space-x-1.5 disabled:opacity-50 cursor-pointer"
            >
              {executing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Trash2 className="h-3.5 w-3.5" />
              )}
              <span>Confirm Cleanup ({selectedIds.size})</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
