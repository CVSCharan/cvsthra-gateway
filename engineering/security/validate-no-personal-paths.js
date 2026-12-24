#!/usr/bin/env node
// Adapted from CVSCharan/ECC scripts/ci/validate-no-personal-paths.js (88e768f, MIT)
// Supports explicit --root <dir> across macOS (/Users/...), Linux (/home/...), and Windows (C:\\Users\\...).
const fs = require("fs");
const path = require("path");

const rootIdx = process.argv.indexOf("--root");
const rootDir = rootIdx !== -1 && process.argv[rootIdx + 1] ? path.resolve(process.argv[rootIdx + 1]) : process.cwd();
const PATTERNS = [
  /\/Users\/[A-Za-z0-9._-]+\//g,
  /\/home\/[A-Za-z0-9._-]+\//g,
  /[A-Za-z]:\\Users\\[A-Za-z0-9._-]+\\/g,
];
const SKIP = new Set([".git", "node_modules", ".venv", "__pycache__", "dist"]);
const hits = [];

function walk(dir) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    if (SKIP.has(ent.name)) continue;
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) { walk(full); continue; }
    if (!/\.(md|txt|ya?ml|json|py|ts|tsx|js|mjs)$/i.test(ent.name)) continue;
    const text = fs.readFileSync(full, "utf8");
    const lines = text.split(/\r?\n/);
    lines.forEach((line, idx) => {
      for (const re of PATTERNS) {
        if (re.test(line)) {
          hits.push(`${path.relative(rootDir, full)}:${idx + 1}: personal path pattern detected`);
          re.lastIndex = 0;
        }
      }
    });
  }
}

walk(rootDir);
if (hits.length > 0) {
  console.error(hits.join("\n"));
  process.exit(1);
}
console.log("OK: no personal paths detected");
