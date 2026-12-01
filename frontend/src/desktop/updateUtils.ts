import type { AppUpdateCheckResult } from "../../../desktop/shared/types";

/**
 * Top-right shell Update button should ONLY render when a newer stable release
 * has actually been detected (never on up-to-date, error, offline, or unpublished states).
 */
export function shouldShowUpdateButton(
  updateInfo: AppUpdateCheckResult | null | undefined
): boolean {
  return Boolean(
    updateInfo &&
      updateInfo.hasUpdate === true &&
      updateInfo.status === "update_available"
  );
}
