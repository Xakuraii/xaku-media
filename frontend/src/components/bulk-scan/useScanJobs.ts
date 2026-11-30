import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  LibraryStats,
  ScanJobSnapshot,
  ScanOptionsPayload,
  ScanPost,
  ScanStartedPayload,
} from "../../../../desktop/shared/types";
import type { JobEntry, PostWithScan } from "./types";
import { EMPTY_PROGRESS, dedupePosts } from "./utils";

export interface StartScanResult {
  started: number;
  failures: string[];
}

function tagPosts(posts: ScanPost[], jobId: string, scanId?: string | null): PostWithScan[] {
  return posts.map((post) => ({ ...post, _job_id: jobId, _scan_id: scanId ?? null }));
}

/**
 * Owns scan job snapshots, progressive event merging, and live stats.
 */
export function useScanJobs() {
  const [jobs, setJobs] = useState<Record<string, JobEntry>>({});
  const [jobPostsMap, setJobPostsMap] = useState<Record<string, PostWithScan[]>>({});
  const [starting, setStarting] = useState<boolean>(false);
  const [stats, setStats] = useState<LibraryStats | null>(null);
  const statsTimerRef = useRef<number | null>(null);
  const statsInFlightRef = useRef<boolean>(false);

  const refreshStats = useCallback(async () => {
    if (statsInFlightRef.current) return;
    statsInFlightRef.current = true;
    try {
      const next = await window.api?.getLibraryStats?.();
      if (next) setStats(next);
    } catch {
      // ignore transient errors
    } finally {
      statsInFlightRef.current = false;
    }
  }, []);

  const scheduleRefreshStats = useCallback(() => {
    if (statsTimerRef.current !== null) {
      window.clearTimeout(statsTimerRef.current);
    }
    statsTimerRef.current = window.setTimeout(() => {
      statsTimerRef.current = null;
      void refreshStats();
    }, 450);
  }, [refreshStats]);

  const mergeSnapshot = useCallback((snapshot: ScanJobSnapshot) => {
    const incoming = tagPosts(snapshot.posts || [], snapshot.job_id, snapshot.scan_id);
    setJobs((prev) => {
      const existing = prev[snapshot.job_id];
      const merged = dedupePosts([...(existing?.posts || []), ...incoming]);
      return {
        ...prev,
        [snapshot.job_id]: {
          snapshot,
          posts: merged,
        },
      };
    });
    setJobPostsMap((prev) => ({
      ...prev,
      [snapshot.job_id]: dedupePosts([...(prev[snapshot.job_id] || []), ...incoming]),
    }));
  }, []);

  const upsertStarted = useCallback((data: ScanStartedPayload) => {
    setJobs((prev) => {
      if (prev[data.job_id]) return prev;
      return {
        ...prev,
        [data.job_id]: {
          snapshot: {
            job_id: data.job_id,
            scan_id: data.scan_id,
            url: data.url,
            provider: data.provider,
            status: "queued",
            capabilities: data.capabilities,
            classified_url: data.classified_url,
            progress: { ...EMPTY_PROGRESS },
            posts: [],
            warnings: [],
          },
          posts: [],
        },
      };
    });
  }, []);

  useEffect(() => {
    const api = window.api;
    if (!api) return;
    const offs: Array<() => void> = [];

    offs.push(api.onScanStarted?.((data) => upsertStarted(data)) ?? (() => undefined));

    offs.push(
      api.onScanPost?.((data) => {
        const post = tagPosts([data.post], data.job_id, data.scan_id)[0];
        setJobPostsMap((prev) => {
          const cur = prev[data.job_id];
          if (!cur) return { ...prev, [data.job_id]: [post] };
          if (cur.some((existing) => existing.id === post.id)) return prev;
          return { ...prev, [data.job_id]: [...cur, post] };
        });
        setJobs((prev) => {
          const entry = prev[data.job_id];
          if (!entry) return prev;
          const alreadyPresent = entry.posts.some((existing) => existing.id === post.id);
          return {
            ...prev,
            [data.job_id]: {
              snapshot: { ...entry.snapshot, status: "running", progress: data.progress },
              posts: alreadyPresent ? entry.posts : [...entry.posts, post],
            },
          };
        });
      }) ?? (() => undefined)
    );

    offs.push(
      api.onScanProgress?.((data) => {
        setJobs((prev) => {
          const entry = prev[data.job_id];
          if (!entry) return prev;
          return {
            ...prev,
            [data.job_id]: {
              ...entry,
              snapshot: { ...entry.snapshot, status: data.status, progress: data.progress },
            },
          };
        });
      }) ?? (() => undefined)
    );

    offs.push(
      api.onScanWarning?.((data) => {
        setJobs((prev) => {
          const entry = prev[data.job_id];
          if (!entry || entry.snapshot.warnings.includes(data.message)) return prev;
          return {
            ...prev,
            [data.job_id]: {
              ...entry,
              snapshot: {
                ...entry.snapshot,
                warnings: [...entry.snapshot.warnings, data.message],
              },
            },
          };
        });
      }) ?? (() => undefined)
    );

    offs.push(
      api.onScanFinished?.((data) => {
        setJobs((prev) => {
          const entry = prev[data.job_id];
          if (!entry) return prev;
          return {
            ...prev,
            [data.job_id]: {
              ...entry,
              snapshot: {
                ...entry.snapshot,
                status: data.status,
                progress: data.progress,
                warnings: data.warnings?.length ? data.warnings : entry.snapshot.warnings,
                error: data.error ?? null,
                error_category: data.error_category ?? null,
                error_details: data.error_details ?? {},
                stop_reason: data.stop_reason ?? null,
              },
            },
          };
        });
        void refreshStats();
      }) ?? (() => undefined)
    );
    offs.push(api.onLibraryChanged?.(() => scheduleRefreshStats()) ?? (() => undefined));
    offs.push(api.onDownloadCompleted?.(() => scheduleRefreshStats()) ?? (() => undefined));

    void api
      .listScanJobs?.(20)
      .then((result) => {
        const restored: Record<string, JobEntry> = {};
        const restoredPosts: Record<string, PostWithScan[]> = {};
        for (const snapshot of result.jobs || []) {
          const tagged = tagPosts(snapshot.posts || [], snapshot.job_id, snapshot.scan_id);
          restored[snapshot.job_id] = {
            snapshot,
            posts: tagged,
          };
          restoredPosts[snapshot.job_id] = tagged;
        }
        setJobs((prev) => ({ ...restored, ...prev }));
        setJobPostsMap((prev) => ({ ...restoredPosts, ...prev }));
      })
      .catch(() => undefined);

    void refreshStats();
    return () => {
      if (statsTimerRef.current !== null) {
        window.clearTimeout(statsTimerRef.current);
        statsTimerRef.current = null;
      }
      offs.forEach((off) => off());
    };
  }, [refreshStats, scheduleRefreshStats, upsertStarted]);

  const start = useCallback(
    async (urls: string[], options: ScanOptionsPayload): Promise<StartScanResult> => {
      setStarting(true);
      const failures: string[] = [];
      let started = 0;
      try {
        const results = await Promise.allSettled(
          urls.map((url) => window.api!.startScan(url, options))
        );
        for (let index = 0; index < results.length; index += 1) {
          const result = results[index];
          if (result.status === "fulfilled") {
            started += 1;
            upsertStarted({
              job_id: result.value.job_id,
              scan_id: result.value.scan_id,
              url: result.value.url,
              provider: result.value.provider,
              capabilities: result.value.capabilities,
              classified_url: result.value.classified_url,
            });
            mergeSnapshot(result.value);
          } else {
            const reason =
              result.reason instanceof Error ? result.reason.message : String(result.reason);
            failures.push(`${urls[index]} — ${reason}`);
          }
        }
      } finally {
        setStarting(false);
        refreshStats();
      }
      return { started, failures };
    },
    [mergeSnapshot, refreshStats, upsertStarted]
  );

  const cancel = useCallback(async (jobId: string) => {
    await window.api?.cancelScan?.(jobId);
  }, []);

  const removeJob = useCallback((jobId: string) => {
    setJobs((prev) => {
      if (!prev[jobId]) return prev;
      const next = { ...prev };
      delete next[jobId];
      return next;
    });
    setJobPostsMap((prev) => {
      if (!prev[jobId]) return prev;
      const next = { ...prev };
      delete next[jobId];
      return next;
    });
  }, []);

  const allPosts = useMemo(
    () => dedupePosts(Object.values(jobPostsMap).flatMap((posts) => posts)),
    [jobPostsMap]
  );

  const activeJobs = useMemo(
    () =>
      Object.values(jobs).sort((a, b) =>
        (b.snapshot.started_at || b.snapshot.finished_at || "").localeCompare(
          a.snapshot.started_at || a.snapshot.finished_at || ""
        )
      ),
    [jobs]
  );

  const runningJobs = useMemo(
    () =>
      activeJobs.filter(
        (entry) =>
          entry.snapshot.status === "running" || entry.snapshot.status === "queued"
      ),
    [activeJobs]
  );

  const totalProgress = useMemo(
    () =>
      runningJobs.reduce(
        (acc, entry) => {
          acc.posts += entry.snapshot.progress.posts_discovered;
          acc.media += entry.snapshot.progress.media_discovered;
          return acc;
        },
        { posts: 0, media: 0 }
      ),
    [runningJobs]
  );

  return {
    jobs,
    allPosts,
    activeJobs,
    runningJobs,
    totalProgress,
    stats,
    starting,
    start,
    cancel,
    removeJob,
    refreshStats,
  };
}
