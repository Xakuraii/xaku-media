/**
 * XakuMedia — Versioned Windows Packaging Runner
 *
 * Ensures each release builds into its own isolated `dist-package/v<version>/`
 * directory instead of overwriting previous versions.
 */

import fs from "fs";
import path from "path";
import { execSync } from "child_process";
import { fileURLToPath } from "url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");

const pkg = JSON.parse(fs.readFileSync(path.join(rootDir, "package.json"), "utf-8"));
const version = String(pkg.version || "2.4.0").trim();
const versionOutDir = `dist-package/v${version}`;

const extraArgs = process.argv.slice(2);
const builderArgs = extraArgs.length > 0 ? extraArgs.join(" ") : "--win";

console.log(`[package-build] Preparing XakuMedia v${version} -> ${versionOutDir}`);
execSync("node scripts/package-prepare.mjs", { cwd: rootDir, stdio: "inherit" });

console.log(`[package-build] Running electron-builder -> ${versionOutDir}`);
execSync(
  `npx --prefix frontend electron-builder --config config/electron-builder.yml --config.directories.output=${versionOutDir} ${builderArgs}`,
  { cwd: rootDir, stdio: "inherit" }
);
