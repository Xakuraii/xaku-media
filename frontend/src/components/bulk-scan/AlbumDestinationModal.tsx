import { useState } from "react";
import { Folder, FolderPlus, X } from "lucide-react";
import { sanitizeAlbumFolderName } from "./utils";

export interface AlbumDestinationPromptEntry {
  key: string;
  sourceUrl: string;
  platformLabel: string;
  userLabel: string;
  suggestedName: string;
  itemCount: number;
}

export interface AlbumDestinationDecision {
  sourceUrl: string;
  key: string;
  mode: "direct" | "album";
  name: string;
}

interface AlbumDestinationModalProps {
  entries: AlbumDestinationPromptEntry[];
  onCancel: () => void;
  onConfirm: (decisions: AlbumDestinationDecision[]) => void;
  busy?: boolean;
}

export function AlbumDestinationModal({
  entries,
  onCancel,
  onConfirm,
  busy = false,
}: AlbumDestinationModalProps) {
  const [choices, setChoices] = useState<
    Record<string, { mode: "direct" | "album"; name: string }>
  >(() => {
    const init: Record<string, { mode: "direct" | "album"; name: string }> = {};
    for (const entry of entries) {
      init[entry.key] = { mode: "album", name: entry.suggestedName };
    }
    return init;
  });

  const [validationError, setValidationError] = useState<string | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const decisions: AlbumDestinationDecision[] = [];
    for (const entry of entries) {
      const choice = choices[entry.key] ?? { mode: "album", name: entry.suggestedName };
      if (choice.mode === "album") {
        const safe = sanitizeAlbumFolderName(choice.name);
        if (!safe) {
          setValidationError(
            `Please enter a valid album folder name for "${entry.suggestedName}". Avoid Images, Videos, Audio, Collections, or reserved Windows characters.`
          );
          return;
        }
        decisions.push({
          sourceUrl: entry.sourceUrl,
          key: entry.key,
          mode: "album",
          name: safe,
        });
      } else {
        decisions.push({
          sourceUrl: entry.sourceUrl,
          key: entry.key,
          mode: "direct",
          name: "",
        });
      }
    }
    setValidationError(null);
    onConfirm(decisions);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="album-dest-modal-title"
    >
      <form
        onSubmit={handleSubmit}
        className="w-full max-w-xl rounded-2xl border border-hairline bg-surface p-5 shadow-2xl"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-accent/15 text-accent">
              <FolderPlus className="h-5 w-5" />
            </div>
            <div>
              <h2
                id="album-dest-modal-title"
                className="text-sm font-semibold text-ink"
              >
                Choose Album Download Folder
              </h2>
              <p className="text-[11px] text-muted">
                Saved for future scans &amp; downloads from these album URLs.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded-lg p-1.5 text-muted transition-colors hover:bg-raised hover:text-ink"
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 max-h-[55vh] space-y-3 overflow-y-auto pr-1">
          {entries.map((entry) => {
            const choice = choices[entry.key] ?? {
              mode: "album" as const,
              name: entry.suggestedName,
            };
            const previewSafe = sanitizeAlbumFolderName(choice.name) || "Album";
            return (
              <div
                key={entry.key}
                className="rounded-xl border border-hairline bg-band p-3.5 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate text-xs font-semibold text-ink">
                      {entry.suggestedName}
                    </p>
                    <p className="truncate font-mono text-[10px] text-muted">
                      {entry.sourceUrl}
                    </p>
                  </div>
                  <span className="shrink-0 rounded-full border border-hairline bg-surface px-2 py-0.5 font-mono text-[10px] text-muted">
                    {entry.itemCount} {entry.itemCount === 1 ? "item" : "items"}
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      setChoices((prev) => ({
                        ...prev,
                        [entry.key]: { ...choice, mode: "album" },
                      }))
                    }
                    className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                      choice.mode === "album"
                        ? "border-accent bg-accent/10 font-medium text-ink"
                        : "border-hairline bg-surface text-muted hover:text-ink"
                    }`}
                  >
                    <FolderPlus className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">Album subfolder</span>
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      setChoices((prev) => ({
                        ...prev,
                        [entry.key]: { ...choice, mode: "direct" },
                      }))
                    }
                    className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                      choice.mode === "direct"
                        ? "border-accent bg-accent/10 font-medium text-ink"
                        : "border-hairline bg-surface text-muted hover:text-ink"
                    }`}
                  >
                    <Folder className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">Direct in root folder</span>
                  </button>
                </div>

                {choice.mode === "album" && (
                  <div className="space-y-1">
                    <label className="block font-mono text-[10px] uppercase tracking-wider text-muted">
                      Album folder name
                    </label>
                    <input
                      type="text"
                      value={choice.name}
                      onChange={(e) => {
                        setValidationError(null);
                        setChoices((prev) => ({
                          ...prev,
                          [entry.key]: { ...choice, name: e.target.value },
                        }));
                      }}
                      placeholder="e.g., Dongeuran Party 256 Photos"
                      className="w-full rounded-lg border border-hairline bg-surface px-3 py-1.5 text-xs text-ink outline-none transition-colors focus:border-accent"
                    />
                  </div>
                )}

                <p className="truncate font-mono text-[10px] text-muted">
                  Path:{" "}
                  <span className="text-ink">
                    {choice.mode === "album"
                      ? `${entry.platformLabel}/${entry.userLabel}/${previewSafe}/{Images,Videos}`
                      : `${entry.platformLabel}/${entry.userLabel}/{Images,Videos}`}
                  </span>
                </p>
              </div>
            );
          })}
        </div>

        <p className="mt-3 text-[11px] text-muted">
          Each album subfolder keeps its own <code className="font-mono">Images</code>,{" "}
          <code className="font-mono">Videos</code>, and{" "}
          <code className="font-mono">xakumedia-library.json</code> manifest.
        </p>

        {validationError && (
          <p className="mt-2 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-[11px] text-red-400">
            {validationError}
          </p>
        )}

        <div className="mt-4 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded-lg border border-hairline bg-surface px-3.5 py-1.5 text-xs font-medium text-muted transition-colors hover:text-ink"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={busy}
            className="rounded-lg bg-accent px-4 py-1.5 text-xs font-semibold text-on-accent transition-colors hover:bg-accent-vivid disabled:opacity-50"
          >
            {busy ? "Saving..." : "Save & Download"}
          </button>
        </div>
      </form>
    </div>
  );
}
