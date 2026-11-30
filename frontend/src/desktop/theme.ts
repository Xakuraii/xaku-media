import { useEffect, useRef, useState } from "react";
import { runThemeCircleTransition } from "../lib/themeTransition";

export type ThemePreference = "dark" | "light" | "system";
export type ResolvedTheme = "dark" | "light";

/** localStorage key mirrored from the SQLite preference for pre-paint use. */
const PREPAINT_KEY = "xakumedia_desktop_theme";

function systemPrefersDark(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-color-scheme: dark)").matches
  );
}

export function resolveTheme(preference: ThemePreference): ResolvedTheme {
  if (preference === "system") return systemPrefersDark() ? "dark" : "light";
  return preference;
}

/** Apply the resolved theme to <html> and keep the browser chrome in sync. */
export function applyTheme(preference: ThemePreference): ResolvedTheme {
  const resolved = resolveTheme(preference);
  const root = document.documentElement;
  root.classList.toggle("dark", resolved === "dark");
  root.classList.toggle("light", resolved === "light");
  root.dataset.theme = resolved;

  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute("content", resolved === "dark" ? "#0b0c10" : "#f4f5f7");
  }

  try {
    localStorage.setItem(PREPAINT_KEY, preference);
  } catch {
    // Ignore storage failures (private mode / locked profile).
  }

  return resolved;
}

export function normalizeThemePreference(raw: unknown): ThemePreference | null {
  if (raw === "dark" || raw === "light" || raw === "system") return raw;
  return null;
}

function readCachedDesktopTheme(): ThemePreference | null {
  if (typeof window === "undefined") return null;
  try {
    const cached = normalizeThemePreference(localStorage.getItem(PREPAINT_KEY));
    if (cached) return cached;
  } catch {
    // Ignore storage access errors.
  }
  try {
    const queryTheme = normalizeThemePreference(
      new URLSearchParams(window.location.search).get("desktopTheme")
    );
    if (queryTheme) return queryTheme;
  } catch {
    // Ignore invalid URL query parsing.
  }
  return null;
}

function readInitialPreference(): ThemePreference {
  const cached = readCachedDesktopTheme();
  if (cached) return cached;
  if (typeof document !== "undefined" && document.documentElement.classList.contains("light")) {
    return "light";
  }
  return "dark";
}

function readInitialResolved(initialPref: ThemePreference): ResolvedTheme {
  if (typeof document !== "undefined") {
    if (document.documentElement.classList.contains("light")) return "light";
    if (document.documentElement.classList.contains("dark")) return "dark";
  }
  return resolveTheme(initialPref);
}

/**
 * Desktop theme controller. The preference is persisted in SQLite by the
 * Python engine and mirrored to localStorage so the pre-paint script can
 * avoid a flash on the next launch.
 */
export function useDesktopTheme() {
  const [preference, setPreferenceState] = useState<ThemePreference>(readInitialPreference);
  const [resolved, setResolved] = useState<ResolvedTheme>(() =>
    readInitialResolved(readInitialPreference())
  );
  const [ready, setReady] = useState(false);
  // If the user toggles before the stored preference resolves, their click wins.
  const interacted = useRef(false);

  useEffect(() => {
    let cancelled = false;

    (async () => {
      let pref: ThemePreference | null = null;
      const loadFromApi = async (): Promise<ThemePreference | null> => {
        const prefs = await window.api?.getPreferences?.();
        return normalizeThemePreference(prefs?.theme);
      };

      try {
        pref = await loadFromApi();
      } catch (err) {
        // Python bridge might still be warming up on first render; retry once shortly.
        await new Promise((resolve) => setTimeout(resolve, 450));
        if (!cancelled && !interacted.current) {
          try {
            pref = await loadFromApi();
          } catch (retryErr) {
            console.error("Failed to load theme preference:", retryErr || err);
          }
        }
      }
      if (cancelled || interacted.current) {
        setReady(true);
        return;
      }
      // Preserve an existing stored/cached preference instead of overwriting it with "dark"
      // if backend initialization failed or returned an invalid value.
      const resolvedPref = pref ?? readInitialPreference();
      setPreferenceState(resolvedPref);
      setResolved(applyTheme(resolvedPref));
      setReady(true);
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  // Follow OS changes live while the preference is "system".
  useEffect(() => {
    if (preference !== "system" || typeof window.matchMedia !== "function") {
      return;
    }
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => setResolved(applyTheme("system"));
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, [preference]);

  /**
   * Apply a theme immediately and mirror it to localStorage. The caller may
   * opt out of persistence when it already writes preferences through its own
   * update call (e.g. the Settings form).
   */
  const setPreference = (
    next: ThemePreference,
    options?: { persist?: boolean; origin?: HTMLElement | null }
  ) => {
    interacted.current = true;
    const currentResolved: ResolvedTheme =
      typeof document !== "undefined" && document.documentElement.classList.contains("dark")
        ? "dark"
        : "light";
    const nextResolved = resolveTheme(next);

    const commit = () => {
      setPreferenceState(next);
      setResolved(applyTheme(next));
    };

    if (options?.origin && nextResolved !== currentResolved) {
      runThemeCircleTransition(commit, options.origin);
    } else {
      commit();
    }

    if (options?.persist === false) return;
    window.api?.updatePreferences?.({ theme: next }).catch((err) => {
      console.error("Failed to persist theme preference:", err);
    });
  };

  return { preference, resolved, ready, setPreference };
}
