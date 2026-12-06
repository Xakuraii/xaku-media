import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  DiscoveredMediaItem,
  LibraryStats,
  ScanFinishedEventPayload,
  ScanJobSnapshot,
  ScanOptionsPayload,
  ScanPost,
  ScanStartedPayload,
} from "../../../../desktop/shared/types";
import {
  itemKeys,
  type AutoRescanQueueStatus,
  type AutoRescanTarget,
  type JobEntry,
  type PostWithScan,
} from "./types";
import { EMPTY_PROGRESS, dedupePosts } from "./utils";

export interface StartScanResult {
  started: number;
  failures: string[];
}

function tagPosts(posts: ScanPost[], jobId: string, scanId?: string | null): PostWithScan[] {
  return posts.map((post) => ({ ...post, _job_id: jobId, _scan_id: scanId ?? null }));
}

const TERMINAL_SCAN_STATUSES = new Set(["completed", "failed", "cancelled"]);

/**
 * Owns scan job snapshots, progressive event merging, and live stats.
 */
export function useScanJobs() {
  const [jobs, setJobs] = useState<Record<string, JobEntry>>({});
  const [jobPostsMap, setJobPostsMap] = useState<Record<string, PostWithScan[]>>({});
  const [starting, setStarting] = useState<boolean>(false);
  const [stats, setStats] = useState<LibraryStats | null>(null);
  const [autoQueue, setAutoQueue] = useState<AutoRescanQueueStatus | null>(null);
  const statsTimerRef = useRef<number | null>(null);
  const statsInFlightRef = useRef<boolean>(false);
  const queueTimerRef = useRef<number | null>(null);
  const finishedEventsRef = useRef<Map<string, ScanFinishedEventPayload>>(new Map());
  const handledQueueJobsRef = useRef<Set<string>>(new Set());
  const queueRunRef = useRef<{
    runId: number;
    active: boolean;
    targets: AutoRescanTarget[];
    options: ScanOptionsPayload;
    currentIndex: number;
    currentJobId: string | null;
    completedCount: number;
    failures: Array<{ title: string; url: string; reason: string }>;
  } | null>(null);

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

  const launchQueueAt = useCallback(
    async (runId: number, idx: number): Promise<void> => {
      const api = window.api;
      const q = queueRunRef.current;
      if (!api?.startScan || !q || !q.active || q.runId !== runId) return;
      if (idx >= q.targets.length) {
        q.active = false;
        setAutoQueue({
          active: false,
          total: q.targets.length,
          completedCount: q.completedCount,
          currentIndex: q.targets.length,
          currentTarget: null,
          currentJobId: null,
          failures: [...q.failures],
          stoppedReason: "completed",
        });
        void refreshStats();
        return;
      }

      const target = q.targets[idx];
      q.currentIndex = idx;
      q.currentJobId = null;
      setAutoQueue({
        active: true,
        total: q.targets.length,
        completedCount: q.completedCount,
        currentIndex: idx,
        currentTarget: target,
        currentJobId: null,
        failures: [...q.failures],
      });

      try {
        const snapshot = await api.startScan(target.url, q.options);
        const latest = queueRunRef.current;
        if (!latest || !latest.active || latest.runId !== runId) {
          void api.cancelScan?.(snapshot.job_id);
          return;
        }
        latest.currentJobId = snapshot.job_id;
        upsertStarted({
          job_id: snapshot.job_id,
          scan_id: snapshot.scan_id,
          url: snapshot.url,
          provider: snapshot.provider,
          capabilities: snapshot.capabilities,
          classified_url: snapshot.classified_url,
        });
        mergeSnapshot(snapshot);
        setAutoQueue((prev) =>
          prev
            ? {
                ...prev,
                currentJobId: snapshot.job_id,
              }
            : prev
        );

        const earlyFinished = finishedEventsRef.current.get(snapshot.job_id);
        const terminalStatus = earlyFinished?.status ?? snapshot.status;
        if (TERMINAL_SCAN_STATUSES.has(terminalStatus)) {
          handleQueueTerminalRef.current(
            snapshot.job_id,
            terminalStatus,
            earlyFinished?.error_category ?? snapshot.error_category,
            earlyFinished?.error ?? snapshot.error
          );
        }
      } catch (err) {
        const latest = queueRunRef.current;
        if (!latest || !latest.active || latest.runId !== runId) return;
        const reason = err instanceof Error ? err.message : String(err);
        latest.failures.push({
          title: target.title || target.url,
          url: target.url,
          reason,
        });
        latest.completedCount += 1;
        await launchQueueAt(runId, idx + 1);
      }
    },
    [mergeSnapshot, refreshStats, upsertStarted]
  );

  const handleQueueTerminalRef = useRef<
    (
      jobId: string,
      status: string,
      errorCategory?: string | null,
      errorMsg?: string | null
    ) => void
  >(() => undefined);

  handleQueueTerminalRef.current = (jobId, status, errorCategory, errorMsg) => {
    const q = queueRunRef.current;
    if (!q || !q.active || q.currentJobId !== jobId) return;
    if (handledQueueJobsRef.current.has(jobId)) return;
    handledQueueJobsRef.current.add(jobId);
    if (handledQueueJobsRef.current.size > 150) {
      const oldest = handledQueueJobsRef.current.values().next().value;
      if (oldest) handledQueueJobsRef.current.delete(oldest);
    }

    const curTarget = q.targets[q.currentIndex];
    q.completedCount += 1;
    const haltedSession =
      errorCategory === "FacebookSessionHaltedError" ||
      Boolean(errorMsg && /checkpoint|restriction|wait at least 30 minutes/i.test(errorMsg));

    if (status === "cancelled" || haltedSession) {
      if (status === "failed" && errorMsg && curTarget) {
        q.failures.push({
          title: curTarget.title || curTarget.url,
          url: curTarget.url,
          reason: errorMsg,
        });
      }
      q.active = false;
      setAutoQueue({
        active: false,
        total: q.targets.length,
        completedCount: q.completedCount,
        currentIndex: q.currentIndex,
        currentTarget: curTarget ?? null,
        currentJobId: null,
        failures: [...q.failures],
        stoppedReason: haltedSession ? "session_halted" : "cancelled",
      });
      return;
    }

    if (status === "failed" && curTarget) {
      q.failures.push({
        title: curTarget.title || curTarget.url,
        url: curTarget.url,
        reason: errorMsg || "Scan failed",
      });
    }

    const nextIdx = q.currentIndex + 1;
    if (nextIdx >= q.targets.length) {
      q.active = false;
      setAutoQueue({
        active: false,
        total: q.targets.length,
        completedCount: q.completedCount,
        currentIndex: q.targets.length,
        currentTarget: null,
        currentJobId: null,
        failures: [...q.failures],
        stoppedReason: "completed",
      });
      return;
    }

    const nextTarget = q.targets[nextIdx];
    const isAuthSocial = /(?:facebook|fb|instagram)\.(?:com|watch)/i.test(
      nextTarget?.url || ""
    );
    const delayMs = isAuthSocial ? 2000 : 250;
    if (queueTimerRef.current !== null) {
      window.clearTimeout(queueTimerRef.current);
    }
    const activeRunId = q.runId;
    queueTimerRef.current = window.setTimeout(() => {
      queueTimerRef.current = null;
      void launchQueueAt(activeRunId, nextIdx);
    }, delayMs);
  };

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
        finishedEventsRef.current.set(data.job_id, data);
        if (finishedEventsRef.current.size > 150) {
          const oldestKey = finishedEventsRef.current.keys().next().value;
          if (oldestKey) finishedEventsRef.current.delete(oldestKey);
        }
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
        handleQueueTerminalRef.current(
          data.job_id,
          data.status,
          data.error_category,
          data.error
        );
      }) ?? (() => undefined)
    );

    // Watchdog fallback ensures sequential Auto Rescan never stalls even if an IPC finish event
    // arrived before startScan returned or was coalesced away.
    const watchdogTimer = window.setInterval(() => {
      const q = queueRunRef.current;
      const jid = q?.active ? q.currentJobId : null;
      if (!jid || handledQueueJobsRef.current.has(jid) || !api.getScanStatus) return;
      void api
        .getScanStatus(jid)
        .then((snap) => {
          if (!snap || !TERMINAL_SCAN_STATUSES.has(snap.status)) return;
          mergeSnapshot(snap);
          handleQueueTerminalRef.current(
            snap.job_id,
            snap.status,
            snap.error_category,
            snap.error
          );
        })
        .catch(() => undefined);
    }, 2000);
    let effectDisposed = false;
    let refreshInFlight = false;
    let refreshPending = false;
    let jobsRefreshTimer: number | null = null;

    const refreshJobs = async () => {
      if (!api?.listScanJobs || effectDisposed) return;
      if (refreshInFlight) {
        refreshPending = true;
        return;
      }
      refreshInFlight = true;
      try {
        const result = await api.listScanJobs(20);
        if (effectDisposed) return;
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
        setJobs((prev) => {
          const merged: Record<string, JobEntry> = { ...restored };
          for (const [jid, entry] of Object.entries(prev)) {
            if (!merged[jid]) merged[jid] = entry;
          }
          return merged;
        });
        setJobPostsMap((prev) => {
          const merged: Record<string, PostWithScan[]> = { ...restoredPosts };
          for (const [jid, posts] of Object.entries(prev)) {
            if (!merged[jid]) merged[jid] = posts;
          }
          return merged;
        });
      } catch {
        // ignore transient refresh failures
      } finally {
        refreshInFlight = false;
        if (refreshPending && !effectDisposed) {
          refreshPending = false;
          scheduleRefreshJobs(350);
        }
      }
    };

    const scheduleRefreshJobs = (delayMs = 550) => {
      if (effectDisposed) return;
      if (jobsRefreshTimer !== null) {
        window.clearTimeout(jobsRefreshTimer);
      }
      jobsRefreshTimer = window.setTimeout(() => {
        jobsRefreshTimer = null;
        void refreshJobs();
      }, delayMs);
    };

    offs.push(
      api.onLibraryChanged?.(() => {
        scheduleRefreshStats();
        scheduleRefreshJobs(600);
      }) ?? (() => undefined)
    );
    offs.push(
      api.onDownloadCompleted?.(() => {
        scheduleRefreshStats();
      }) ?? (() => undefined)
    );

    void refreshJobs();

    void refreshStats();
    return () => {
      effectDisposed = true;
      window.clearInterval(watchdogTimer);
      if (jobsRefreshTimer !== null) {
        window.clearTimeout(jobsRefreshTimer);
        jobsRefreshTimer = null;
      }
      if (statsTimerRef.current !== null) {
        window.clearTimeout(statsTimerRef.current);
        statsTimerRef.current = null;
      }
      if (queueTimerRef.current !== null) {
        window.clearTimeout(queueTimerRef.current);
        queueTimerRef.current = null;
      }
      if (queueRunRef.current) {
        queueRunRef.current.active = false;
      }
      offs.forEach((off) => off());
    };
  }, [mergeSnapshot, refreshStats, scheduleRefreshStats, upsertStarted]);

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

  const stopSequentialQueue = useCallback(async () => {
    if (queueTimerRef.current !== null) {
      window.clearTimeout(queueTimerRef.current);
      queueTimerRef.current = null;
    }
    const q = queueRunRef.current;
    if (!q || !q.active) return;
    q.active = false;
    const jobIdToCancel = q.currentJobId;
    setAutoQueue({
      active: false,
      total: q.targets.length,
      completedCount: q.completedCount,
      currentIndex: q.currentIndex,
      currentTarget: q.targets[q.currentIndex] ?? null,
      currentJobId: null,
      failures: [...q.failures],
      stoppedReason: "cancelled",
    });
    if (jobIdToCancel) {
      try {
        await window.api?.cancelScan?.(jobIdToCancel);
      } catch {
        // ignore cancel failures
      }
    }
  }, []);

  const dismissAutoQueue = useCallback(() => {
    setAutoQueue(null);
  }, []);

  const startSequentialQueue = useCallback(
    async (targets: AutoRescanTarget[], options: ScanOptionsPayload) => {
      if (targets.length === 0 || !window.api?.startScan) return;
      if (queueTimerRef.current !== null) {
        window.clearTimeout(queueTimerRef.current);
        queueTimerRef.current = null;
      }
      const prevJobToCancel = queueRunRef.current?.active
        ? queueRunRef.current.currentJobId
        : null;
      const runId = Date.now() + Math.floor(Math.random() * 10000);
      const q = {
        runId,
        active: true,
        targets: [...targets],
        options: { ...options, only_new: true },
        currentIndex: 0,
        currentJobId: null as string | null,
        completedCount: 0,
        failures: [] as Array<{ title: string; url: string; reason: string }>,
      };
      queueRunRef.current = q;
      setAutoQueue({
        active: true,
        total: targets.length,
        completedCount: 0,
        currentIndex: 0,
        currentTarget: targets[0],
        currentJobId: null,
        failures: [],
      });

      if (prevJobToCancel) {
        try {
          await window.api.cancelScan?.(prevJobToCancel);
        } catch {
          // ignore
        }
      }

      await launchQueueAt(runId, 0);
    },
    [launchQueueAt]
  );

  const markItemsStatus = useCallback(
    (items: DiscoveredMediaItem[], status: "downloaded" | "skipped" | null) => {
      if (items.length === 0) return;
      const targetKeys = new Set<string>();
      for (const item of items) {
        itemKeys(item).forEach((key) => targetKeys.add(key));
      }
      if (targetKeys.size === 0) return;
      const updatePosts = (posts: PostWithScan[]): PostWithScan[] => {
        let changed = false;
        const nextPosts = posts.map((post) => {
          let postChanged = false;
          const nextItems = post.media_items.map((item) => {
            if (!itemKeys(item).some((key) => targetKeys.has(key))) return item;
            if (item.library_status === status) return item;
            postChanged = true;
            return { ...item, library_status: status };
          });
          if (!postChanged) return post;
          changed = true;
          return { ...post, media_items: nextItems };
        });
        return changed ? nextPosts : posts;
      };
      setJobPostsMap((prev) => {
        const next: Record<string, PostWithScan[]> = {};
        let anyChanged = false;
        for (const [jid, posts] of Object.entries(prev)) {
          const updated = updatePosts(posts);
          next[jid] = updated;
          if (updated !== posts) anyChanged = true;
        }
        return anyChanged ? next : prev;
      });
      setJobs((prev) => {
        const next: Record<string, JobEntry> = {};
        let anyChanged = false;
        for (const [jid, entry] of Object.entries(prev)) {
          const updated = updatePosts(entry.posts);
          if (updated !== entry.posts) {
            anyChanged = true;
            next[jid] = { ...entry, posts: updated };
          } else {
            next[jid] = entry;
          }
        }
        return anyChanged ? next : prev;
      });
    },
    []
  );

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
    autoQueue,
    starting,
    start,
    startSequentialQueue,
    stopSequentialQueue,
    dismissAutoQueue,
    cancel,
    removeJob,
    refreshStats,
    markItemsStatus,
  };
}
