import assert from "node:assert/strict";
import test from "node:test";
import type { AppUpdateCheckResult } from "../../desktop/shared/types";
import { shouldShowUpdateButton } from "../src/desktop/updateUtils";

function makeUpdateResult(
  overrides: Partial<AppUpdateCheckResult>
): AppUpdateCheckResult {
  return {
    currentVersion: "1.5.0",
    latestVersion: "v1.5.0",
    hasUpdate: false,
    status: "up_to_date",
    releaseUrl: "https://github.com/Xakuraii/xaku-media/releases",
    downloadUrl: null,
    assetName: null,
    ...overrides,
  };
}

test("Update button stays hidden on null, up_to_date, error, unpublished, or offline", () => {
  assert.equal(shouldShowUpdateButton(null), false);
  assert.equal(shouldShowUpdateButton(undefined), false);
  assert.equal(
    shouldShowUpdateButton(makeUpdateResult({ hasUpdate: false, status: "up_to_date" })),
    false
  );
  assert.equal(
    shouldShowUpdateButton(
      makeUpdateResult({ hasUpdate: false, status: "error", error: "offline" })
    ),
    false
  );
  assert.equal(
    shouldShowUpdateButton(
      makeUpdateResult({ hasUpdate: false, status: "unpublished", latestVersion: null })
    ),
    false
  );
  assert.equal(
    shouldShowUpdateButton(
      makeUpdateResult({ hasUpdate: false, status: "update_available" })
    ),
    false
  );
});

test("Update button renders only when update_available with hasUpdate=true", () => {
  assert.equal(
    shouldShowUpdateButton(
      makeUpdateResult({
        hasUpdate: true,
        status: "update_available",
        latestVersion: "v1.6.0",
      })
    ),
    true
  );
});
