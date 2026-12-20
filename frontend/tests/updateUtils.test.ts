import assert from "node:assert/strict";
import test from "node:test";
import type { AppUpdateCheckResult } from "../../desktop/shared/types";
import { shouldShowUpdateButton } from "../src/desktop/updateUtils";
import { parseInlineMarkdown, parseMarkdownBlocks } from "../src/desktop/markdownUtils";

function makeUpdateResult(
  overrides: Partial<AppUpdateCheckResult>
): AppUpdateCheckResult {
  return {
    currentVersion: "2.4.0",
    latestVersion: "v2.4.0",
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
        latestVersion: "v2.4.0",
      })
    ),
    true
  );
});

test("parseMarkdownBlocks and parseInlineMarkdown render release notes safely", () => {
  const md = [
    "## What's New",
    "",
    "- **Smart Collections** now supports `hardlink` recovery",
    "- See [Releases](https://github.com/Xakuraii/xaku-media/releases) and ignore [bad](javascript:alert(1))",
    "",
    "---",
    "",
    "1. First step",
    "2. Second *italic* step",
  ].join("\n");

  const blocks = parseMarkdownBlocks(md);
  assert.deepEqual(
    blocks.map((b) => b.type),
    ["heading", "ul", "hr", "ol"]
  );

  const inline = parseInlineMarkdown(
    "Use **bold** with `code` and [link](https://example.com) and [xss](javascript:alert(1))"
  );
  assert.equal(inline.some((t) => t.type === "bold" && t.value === "bold"), true);
  assert.equal(inline.some((t) => t.type === "code" && t.value === "code"), true);
  assert.equal(
    inline.some((t) => t.type === "link" && t.label === "link" && t.href === "https://example.com"),
    true
  );
  assert.equal(inline.some((t) => t.type === "link" && t.href.startsWith("javascript:")), false);
});
