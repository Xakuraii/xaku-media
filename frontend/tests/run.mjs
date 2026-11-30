import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const esbuild = require("../node_modules/esbuild");

const testDir = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
const testFiles = fs
  .readdirSync(testDir)
  .filter((name) => name.endsWith(".test.ts"))
  .map((name) => path.join(testDir, name));

const tmpOutDir = fs.mkdtempSync(path.join(os.tmpdir(), "xaku-fe-tests-"));
try {
  const builtFiles = [];
  for (const entry of testFiles) {
    const outFile = path.join(
      tmpOutDir,
      `${path.basename(entry, ".test.ts")}.test.mjs`
    );
    await esbuild.build({
      entryPoints: [entry],
      outfile: outFile,
      bundle: true,
      format: "esm",
      platform: "node",
      target: "node22",
      external: ["node:*"],
    });
    builtFiles.push(outFile);
  }

  const res = spawnSync(process.execPath, ["--test", ...builtFiles], {
    stdio: "inherit",
  });
  process.exitCode = res.status ?? 1;
} finally {
  fs.rmSync(tmpOutDir, { recursive: true, force: true });
}
