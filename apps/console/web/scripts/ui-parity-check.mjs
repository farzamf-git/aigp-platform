#!/usr/bin/env node
// UI parity check (boxed-layout redesign): node scripts/ui-parity-check.mjs <before-dir> <after-dir>
// Both dirs hold e2e/parity-capture.ts output from the same specs. For each test, every non-empty BEFORE text line
// must still appear in the AFTER text. Whitespace, order and brackets are ignored (a counter "(3)" may become a chip "3"),
// and clock readings (times, ISO stamps, dates) are masked, since BEFORE and AFTER run at different times.
// Exits 1 on any missing line or missing test.
import { readdirSync, readFileSync } from "node:fs";

const [before, after] = process.argv.slice(2);
if (!before || !after) { console.error("usage: ui-parity-check.mjs <before-dir> <after-dir>"); process.exit(2); }
const squash = value => value.replace(/\d{4}-\d\d-\d\d[T ][\d:.]+Z/g, "ISO").replace(/\b\d{1,2}:\d\d(:\d\d)?(\s?[ap]m)?/gi, "TIME")
  .replace(/\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s?\d{1,2},\s?\d{4}/g, "DATE").replace(/\d{4}-\d\d-\d\dT?TIME[.\d]*Z?/g, "ISO").replace(/[\s()]+/g, "");
// A loading line is a moment in the read, not content: BEFORE and AFTER may catch the read at different moments.
const transient = line => line.startsWith("Loading");
const read = dir => Object.fromEntries(readdirSync(dir).filter(name => name.endsWith(".json")).map(name => [name, JSON.parse(readFileSync(`${dir}/${name}`, "utf8"))]));
const was = read(before), now = read(after);
const pages = {};
let failed = 0;
for (const [name, item] of Object.entries(was)) {
  const page = (pages[item.path] ??= { tests: 0, lines: 0, missing: [] });
  page.tests += 1;
  if (!now[name]) { page.missing.push(`[test not captured after] ${item.test}`); failed += 1; continue; }
  const haystack = squash(now[name].text);
  for (const line of new Set(item.text.split("\n").map(squash).filter(line => line && !transient(line)))) {
    page.lines += 1;
    if (!haystack.includes(line)) { page.missing.push(`${item.project} ${item.test}: ${line}`); failed += 1; }
  }
}
for (const [path, page] of Object.entries(pages).sort()) {
  console.log(`${page.missing.length ? "FAIL" : "PASS"} ${path}: ${page.tests} captures, ${page.lines} text items, ${page.missing.length} missing`);
  for (const line of page.missing.slice(0, 20)) console.log(`  missing: ${line}`);
}
process.exit(failed ? 1 : 0);
