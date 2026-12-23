#!/usr/bin/env node
// VibeAll blindrun · verify.mjs
// Deterministic fallback for delivery, not a full pre-delivery physical.
//
//   Always (whole file): exposed secrets and dead local imports — the indisputable reds.
//   Anti-fake group (empty catch, fake async, TODO/mock, localStorage, long setTimeout):
//     scans only lines added in the current diff by default; --all scans whole files.
//   Typecheck/build: never automatic. Pass --build to run them (60s timeout each).
//   Review convention: if AGENTS.md declares a review/blind-review flow, anti-fake checks
//     are skipped and only secrets + dead imports run; --full restores the full scan.
//
// Language coverage:
//   All supported languages: secret scan, TODO/FIXME, mock/placeholder, empty catch.
//   JS/TS family only: fake setTimeout async, localStorage, process.env, dead local imports.
// A file outside CODE_EXT is never silently dropped: it is reported on stderr and in the
// JSON `skipped` list, and if every candidate is filtered out the run exits 1, never 0.
//
// Usage:
//   node .vibeall/core/scripts/verify.mjs --files src/a.js,src/b.tsx,App/View.swift
//   node .vibeall/core/scripts/verify.mjs --all        # anti-fake over whole files
//   node .vibeall/core/scripts/verify.mjs --full       # ignore review degradation
//   node .vibeall/core/scripts/verify.mjs --build      # also run typecheck/build
//
// Exit codes: 0 pass / 1 problem found or no scannable file / 2 script error

import { promises as fs } from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const execFileP = promisify(execFile);
const ROOT = process.cwd();
const SCRIPT_TIMEOUT = 60_000;

// Every extension verify.mjs is willing to read and scan.
const CODE_EXT = new Set([
  // JS/TS family (full rule set, including imports/env)
  '.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.vue', '.svelte',
  // Swift / Kotlin / Java / .NET
  '.swift', '.kt', '.kts', '.java', '.cs',
  // scripting
  '.py', '.rb', '.php',
  // systems
  '.go', '.rs',
  // C family
  '.c', '.h', '.cpp', '.hpp',
]);

// Imports / process.env / fake-async web APIs only make sense for these.
const JS_EXT = new Set(['.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.vue', '.svelte']);

const ENV_WHITELIST = new Set([
  'NODE_ENV', 'PATH', 'HOME', 'PWD', 'SHELL', 'USER', 'CI', 'PORT', 'TZ',
  'LANG', 'LC_ALL', 'TMPDIR', 'TERM', 'npm_package_version',
]);

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--files') out.files = argv[++i];
    else if (argv[i] === '--build') out.build = true;
    else if (argv[i] === '--all') out.all = true;
    else if (argv[i] === '--full') out.full = true;
    else if (argv[i] === '--help' || argv[i] === '-h') out.help = true;
  }
  return out;
}
function out(obj) {
  process.stdout.write(JSON.stringify(obj, null, 2) + '\n', 'utf8');
}
function say(msg) {
  process.stderr.write(msg + '\n', 'utf8');
}

async function gitDiffFiles() {
  try {
    const { stdout } = await execFileP('git', ['diff', '--name-only', 'HEAD'], { cwd: ROOT });
    let files = stdout.split('\n').map((s) => s.trim()).filter(Boolean);
    if (!files.length) {
      const st = await execFileP('git', ['status', '--porcelain'], { cwd: ROOT });
      files = st.stdout
        .split('\n')
        .map((l) => l.slice(3).trim())
        .filter(Boolean);
    }
    return files;
  } catch {
    return [];
  }
}

async function findPackageJson() {
  let dir = ROOT;
  for (let i = 0; i < 6; i++) {
    const p = path.join(dir, 'package.json');
    try {
      const raw = await fs.readFile(p, 'utf8');
      return { path: p, json: JSON.parse(raw) };
    } catch {
      /* keep walking up */
    }
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return null;
}

function runScript(cwd, name) {
  return new Promise((resolve) => {
    const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
    const child = execFile(
      npm,
      ['run', name],
      { cwd, timeout: SCRIPT_TIMEOUT, maxBuffer: 8 * 1024 * 1024 },
      (err, stdout, stderr) => {
        if (err) {
          const msg = (stderr || stdout || err.message || '').toString().trim();
          resolve({ ok: false, message: `npm run ${name} failed: ${msg.split('\n').slice(-6).join(' | ')}` });
        } else {
          resolve({ ok: true, message: `npm run ${name} passed` });
        }
      }
    );
    child.on('error', (e) => resolve({ ok: false, message: `npm run ${name} could not start: ${e.message}` }));
  });
}

const SECRET_RULES = [
  { re: /\bsk-[A-Za-z0-9]{16,}\b/, message: 'possible OpenAI-compatible API key (plaintext sk- prefix)' },
  { re: /\bAKIA[0-9A-Z]{16}\b/, message: 'possible AWS Access Key ID in plaintext' },
  { re: /\bgh[pousr]_[A-Za-z0-9]{20,}\b/, message: 'possible GitHub token in plaintext' },
  { re: /\b(xox[baprs]-[A-Za-z0-9-]{10,})\b/, message: 'possible Slack token in plaintext' },
  { re: /\bAIza[0-9A-Za-z_-]{30,}\b/, message: 'possible Google API key in plaintext' },
  {
    re: /(token|secret|api[_-]?key|password|passwd|private[_-]?key)\s*[:=]\s*['"][^'"\n]{8,}['"]/i,
    message: 'possible hardcoded token/secret/password assignment',
  },
];

const FAKE_RULES = [
  {
    re: /(simulate|fake|mock|placeholder)\s*(load|loading|delay|async|request|fetch|api)/i,
    message: 'possible fake async / fake request comment or name',
    level: 'yellow',
  },
  { re: /\b(TODO|FIXME|XXX|HACK)\b/, message: 'TODO/FIXME left behind', level: 'yellow' },
  { re: /\b(mock|placeholder|dummy|lorem ipsum)\b/i, message: 'mock/placeholder left behind; confirm it should ship', level: 'yellow' },
  {
    re: /localStorage\.(setItem|getItem)\s*\(/,
    message: 'business data in localStorage: check it is not faking backend persistence (yellow, needs context)',
    level: 'yellow',
  },
  {
    re: /setTimeout\s*\([^)]*,\s*(\d{3,})\s*\)/,
    message: 'long setTimeout: check it is not simulating a loading/fake async delay',
    level: 'yellow',
  },
];

// Rules that only make sense for browser/JS code; skip them for Swift, Kotlin, Go, etc.
const JS_ONLY_RULES = new Set([
  'business data in localStorage: check it is not faking backend persistence (yellow, needs context)',
  'long setTimeout: check it is not simulating a loading/fake async delay',
]);

// Empty catch across languages:
//   JS          catch (e) {}
//   Swift       catch {} / catch let error {}
//   Kotlin      catch (e: Exception) {}
//   Java / C#   catch (IOException e) {}
// A catch body containing only a line or block comment still counts as swallowed.
const EMPTY_CATCH =
  /catch\s*(?:\([^)]*\)|[A-Za-z_][^\n{()]*)?\s*\{\s*(?:(?:\/\/|#)[^\n]*|\/\*[\s\S]*?\*\/)?\s*\}/g;

function lineOfIndex(content, index) {
  let n = 1;
  for (let i = 0; i < index && i < content.length; i++) if (content[i] === '\n') n++;
  return n;
}

function scanLines(rel, content, ext, opts = {}) {
  const { addedLines = null, antiFake = true } = opts;
  const red = [];
  const yellow = [];
  const jsLike = JS_EXT.has(ext);
  const lines = content.split(/\r?\n/);
  // addedLines === null means "whole file" (--all/--full, untracked, or no git).
  const inScope = (ln) => addedLines === null || addedLines.has(ln);

  // Empty catch may span lines (catch (e) {\n}), so scan whole content separately.
  if (antiFake) {
    EMPTY_CATCH.lastIndex = 0;
    let cm;
    while ((cm = EMPTY_CATCH.exec(content))) {
      const ln = lineOfIndex(content, cm.index);
      if (inScope(ln)) {
        red.push({ file: rel, line: ln, message: 'empty catch: swallows the error' });
      }
    }
  }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const ln = i + 1;
    // Secrets are the indisputable red: always whole-file, never diff-scoped.
    for (const r of SECRET_RULES) {
      if (r.re.test(line) && !/process\.env|import\.meta\.env/.test(line)) {
        red.push({ file: rel, line: ln, message: r.message });
      }
    }
    if (!antiFake) continue;
    for (const r of FAKE_RULES) {
      if (JS_ONLY_RULES.has(r.message) && !jsLike) continue;
      if (!inScope(ln)) continue;
      if (r.re.test(line)) {
        const item = { file: rel, line: ln, message: r.message };
        if (r.level === 'red') red.push(item);
        else yellow.push(item);
      }
    }
  }
  return { red, yellow };
}

function resolveImport(fromAbs, spec) {
  const base = spec.startsWith('/') ? path.join(ROOT, spec) : path.resolve(path.dirname(fromAbs), spec);
  const candidates = [base];
  const ext = path.extname(base);
  if (!ext) {
    for (const e of ['.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.json', '.vue', '.svelte']) {
      candidates.push(base + e);
    }
    for (const idx of ['index.js', 'index.ts', 'index.tsx', 'index.mjs']) {
      candidates.push(path.join(base, idx));
    }
  }
  return candidates;
}

async function existsAny(candidates) {
  for (const c of candidates) {
    try {
      const s = await fs.stat(c);
      if (s.isFile()) return true;
    } catch {
      /* try next */
    }
  }
  return false;
}

async function loadEnvKeys() {
  const keys = new Set();
  const names = ['.env', '.env.example', '.env.local', '.env.sample', '.env.development', '.env.production'];
  for (const n of names) {
    try {
      const raw = await fs.readFile(path.join(ROOT, n), 'utf8');
      for (const line of raw.split(/\r?\n/)) {
        const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=/);
        if (m) keys.add(m[1]);
      }
    } catch {
      /* missing is fine */
    }
  }
  return keys;
}

async function scanImportsAndEnv(fileAbs, rel, content, envKeys) {
  const red = [];
  const yellow = [];
  const lines = content.split(/\r?\n/);
  const importRe = /(?:import\s[^'"]*?from\s*|import\s*\(\s*|require\s*\(\s*)['"]([^'"]+)['"]/g;
  const envRe = /process\.env\.([A-Za-z_][A-Za-z0-9_]*)/g;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let m;
    importRe.lastIndex = 0;
    while ((m = importRe.exec(line))) {
      const spec = m[1];
      if (!(spec.startsWith('.') || spec.startsWith('/'))) continue; // only local paths
      const ok = await existsAny(resolveImport(fileAbs, spec));
      if (!ok) red.push({ file: rel, line: i + 1, message: `dead local import: ${spec} resolves to no file` });
    }
    envRe.lastIndex = 0;
    while ((m = envRe.exec(line))) {
      const key = m[1];
      if (ENV_WHITELIST.has(key)) continue;
      if (envKeys.size && envKeys.has(key)) continue;
      yellow.push({
        file: rel,
        line: i + 1,
        message: `process.env.${key} is not defined in .env/.env.example; confirm it is provided at runtime`,
      });
    }
  }
  return { red, yellow };
}

async function hasCiConfig() {
  try {
    const s = await fs.stat(path.join(ROOT, '.github', 'workflows'));
    if (s.isDirectory()) return true;
  } catch {
    /* no GitHub Actions */
  }
  try {
    await fs.access(path.join(ROOT, '.gitlab-ci.yml'));
    return true;
  } catch {
    /* no GitLab CI */
  }
  return false;
}

// AGENTS.md may declare an external review / blind-review flow, in which case verify
// should only supply the two indisputable checks.
async function agentsDeclaresReview() {
  try {
    const raw = await fs.readFile(path.join(ROOT, 'AGENTS.md'), 'utf8');
    return /\breview\b|盲审|代码审查/i.test(raw);
  } catch {
    return false;
  }
}

async function isGitRepo() {
  try {
    await execFileP('git', ['rev-parse', '--is-inside-work-tree'], { cwd: ROOT });
    return true;
  } catch {
    return false;
  }
}

// Added-line numbers for a file versus HEAD. Returns null when the scope is "whole file":
// not tracked yet (every line is new) or git could not produce a diff.
async function addedLinesFor(rel) {
  try {
    await execFileP('git', ['ls-files', '--error-unmatch', '--', rel], { cwd: ROOT, maxBuffer: 4 * 1024 * 1024 });
  } catch {
    return null; // untracked: all lines count as new
  }
  let stdout;
  try {
    ({ stdout } = await execFileP('git', ['diff', '--unified=0', '--no-color', 'HEAD', '--', rel], {
      cwd: ROOT,
      maxBuffer: 16 * 1024 * 1024,
    }));
  } catch {
    return null; // no HEAD yet or diff failed: degrade to whole-file
  }
  const added = new Set();
  for (const line of stdout.split('\n')) {
    const m = line.match(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@/);
    if (!m) continue;
    const start = Number(m[1]);
    const count = m[2] === undefined ? 1 : Number(m[2]);
    for (let i = 0; i < count; i++) added.add(start + i);
  }
  return added;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    say('Usage: verify.mjs [--files a.js,b.tsx,View.swift] [--build] [--all|--full]');
    out({ usage: 'verify.mjs [--files <csv>] [--build] [--all|--full]' });
    return 0;
  }

  const red = [];
  const yellow = [];
  const green = [];

  // 1. package.json scripts. Compile checks are opt-in: real builds are expensive and
  // overlap with a human review pass, so verify is a fallback, not a full physical.
  const pkg = await findPackageJson();
  if (pkg) {
    const scripts = (pkg.json && pkg.json.scripts) || {};
    const cwd = path.dirname(pkg.path);
    if (args.build) {
      for (const name of ['typecheck', 'build']) {
        if (!scripts[name]) continue;
        const r = await runScript(cwd, name);
        (r.ok ? green : red).push({ file: path.relative(ROOT, pkg.path) || 'package.json', line: 1, message: r.message });
        say(`[${r.ok ? 'PASS' : 'FAIL'}] ${r.message}`);
      }
      if (!scripts.typecheck && !scripts.build) {
        say('--build given but package.json defines no typecheck/build script; nothing ran.');
      }
    } else if (scripts.typecheck || scripts.build) {
      say('Compile checks skipped (default): verify stays cheap. Pass --build to run typecheck/build.');
      if (scripts.build && !(await hasCiConfig())) {
        say('No CI config detected (.github/workflows or .gitlab-ci.yml); consider --build for a one-off compile check.');
      }
    } else {
      say('package.json defines no typecheck/build script; skipping compile check.');
    }
  } else {
    say('No package.json found; skipping typecheck/build.');
  }

  // 2. Scan scope: anti-fake checks are diff-scoped unless --all/--full, and are dropped
  // entirely when AGENTS.md already mandates a review pass (unless --full).
  const fullScan = !!(args.all || args.full);
  const git = await isGitRepo();
  const degraded = !args.full && (await agentsDeclaresReview());
  if (degraded) {
    say(
      'AGENTS.md declares a review/blind-review convention: verify is degraded to secrets + ' +
        'dead imports. Pass --full to restore the anti-fake scan.'
    );
  }
  if (!git && !fullScan) {
    say('Not a git repository: cannot diff added lines, so anti-fake checks scan whole files.');
  }
  const scanMeta = {
    build: !!args.build,
    line_scope: fullScan || !git ? 'all' : 'new',
    rules: degraded ? 'degraded' : 'anti-fake',
  };

  // 3. Files to inspect. Never silently drop unsupported extensions.
  const explicitFiles = args.files !== undefined;
  let candidates = (args.files || '').split(',').map((s) => s.trim()).filter(Boolean);
  if (!candidates.length) candidates = await gitDiffFiles();

  const files = [];
  const skipped = [];
  for (const rel of candidates) {
    const ext = path.extname(rel).toLowerCase();
    if (CODE_EXT.has(ext)) files.push(rel);
    else skipped.push({ file: rel, reason: `unsupported extension ${ext || '(none)'}` });
  }

  if (skipped.length) {
    say(`WARNING: skipped ${skipped.length} file(s) verify.mjs cannot scan:`);
    for (const s of skipped) say(`  - ${s.file}: ${s.reason}`);
  }

  // Anti-false-green: if there were candidates but none survive the extension filter,
  // report a failure instead of printing a clean pass.
  if (!files.length && skipped.length) {
    say(
      `ERROR: ${skipped.length} candidate file(s) were all filtered out (unsupported extension); ` +
        'refusing to report a pass. Add the extension to CODE_EXT or pass a supported file.'
    );
    out({ red, yellow, green, skipped, scan: scanMeta });
    return 1;
  }
  if (!files.length) {
    if (explicitFiles) {
      say('No scannable files in --files; nothing was verified (exit 0 is a no-op, not a pass).');
    } else {
      say('No changed files to verify.');
    }
    out(skipped.length ? { red, yellow, green, skipped, scan: scanMeta } : { red, yellow, green, scan: scanMeta });
    return red.length ? 1 : 0;
  }

  const envKeys = await loadEnvKeys();
  for (const rel of files) {
    const abs = path.resolve(ROOT, rel);
    const ext = path.extname(rel).toLowerCase();
    let content;
    try {
      content = await fs.readFile(abs, 'utf8');
    } catch {
      yellow.push({ file: rel, line: 1, message: 'could not read file (possibly deleted)' });
      continue;
    }
    const addedLines = fullScan || !git ? null : await addedLinesFor(rel);
    const a = scanLines(rel, content, ext, { addedLines, antiFake: !degraded });
    red.push(...a.red);
    yellow.push(...a.yellow);
    // Import resolution and process.env are JS/TS concepts only.
    if (JS_EXT.has(ext)) {
      const b = await scanImportsAndEnv(abs, rel, content, envKeys);
      red.push(...b.red);
      yellow.push(...b.yellow);
    }
  }

  say(
    `Verified ${files.length} file(s) [${scanMeta.line_scope} lines, ${scanMeta.rules}]: ` +
      `red ${red.length} / yellow ${yellow.length}.`
  );
  const payload = { red, yellow, green, scan: scanMeta };
  if (skipped.length) payload.skipped = skipped;
  out(payload);
  return red.length ? 1 : 0;
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    say(`verify internal error: ${e && e.stack ? e.stack : e}`);
    out({ error: String(e && e.message ? e.message : e) });
    process.exit(2);
  });
