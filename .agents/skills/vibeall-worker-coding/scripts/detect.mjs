#!/usr/bin/env node
// VibeAll blindrun · detect.mjs
// Read-only project scan. Reports which VibeAll mode to use and what the project
// already covers, so the router does not stack a second workflow on top of a
// mature spec/execution skill. Writes nothing. Zero dependencies, Node 20+.
//
// Usage:
//   node .vibeall/core/scripts/detect.mjs [--root <path>]
//
// Output (stdout JSON):
//   mode        "standalone" | "middleware"
//   coverage    { specify, openspec, superpowers }
//   stack       { languages, frameworks, ui, tests }
//   git         { repo, worktree_in_use, dirty }
//   reason      one-line explanation
//
// Exit codes: 0 always (read-only) / 2 script error

import { promises as fs } from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const execFileP = promisify(execFile);
const MAX_FILES = 5000;
const MAX_DEPTH = 5;
const SKIP_DIRS = new Set([
  'node_modules', '.git', 'dist', 'build', 'out', '.next', '.nuxt', '.output',
  'vendor', 'Pods', '.venv', 'venv', '__pycache__', 'target', 'coverage',
]);

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--root') out.root = argv[++i];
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

async function kindOf(p) {
  try {
    const s = await fs.stat(p);
    return s.isDirectory() ? 'dir' : s.isFile() ? 'file' : null;
  } catch {
    return null;
  }
}

async function exists(p) {
  return (await kindOf(p)) !== null;
}

async function readTextIfFile(p) {
  try {
    const s = await fs.stat(p);
    if (!s.isFile() || s.size > 256 * 1024) return '';
    return await fs.readFile(p, 'utf8');
  } catch {
    return '';
  }
}

const EXT_LANGUAGE = new Map([
  ['.js', 'js/ts'], ['.mjs', 'js/ts'], ['.cjs', 'js/ts'], ['.jsx', 'js/ts'],
  ['.ts', 'js/ts'], ['.tsx', 'js/ts'], ['.vue', 'js/ts'], ['.svelte', 'js/ts'],
  ['.swift', 'Swift'], ['.kt', 'Kotlin'], ['.kts', 'Kotlin'], ['.java', 'Java'],
  ['.cs', 'C#'], ['.py', 'Python'], ['.rb', 'Ruby'], ['.php', 'PHP'],
  ['.go', 'Go'], ['.rs', 'Rust'], ['.dart', 'Dart'],
  ['.c', 'C/C++'], ['.h', 'C/C++'], ['.cpp', 'C/C++'], ['.hpp', 'C/C++'],
]);

const UI_EXT = new Set(['.jsx', '.tsx', '.vue', '.svelte', '.dart', '.swift']);
const TEST_HINT = /(^|[\\/])(tests?|__tests__|spec)([\\/]|$)|\.(test|spec)\.[A-Za-z0-9]+$/i;

const FRAMEWORK_DEPS = [
  ['next', 'Next.js'], ['nuxt', 'Nuxt'], ['react', 'React'], ['vue', 'Vue'],
  ['svelte', 'Svelte'], ['@angular/core', 'Angular'], ['react-native', 'React Native'],
  ['expo', 'Expo'], ['electron', 'Electron'], ['express', 'Express'],
  ['fastify', 'Fastify'], ['@nestjs/core', 'NestJS'], ['vite', 'Vite'],
  ['vitest', 'Vitest'], ['jest', 'Jest'], ['@playwright/test', 'Playwright'],
];

async function walk(root) {
  const languages = new Map();
  const uiFiles = [];
  const testFiles = [];
  let count = 0;

  async function visit(dir, depth) {
    if (depth > MAX_DEPTH || count >= MAX_FILES) return;
    let entries;
    try {
      entries = await fs.readdir(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of entries) {
      if (count >= MAX_FILES) return;
      if (e.name.startsWith('.') && e.name !== '.github') continue;
      if (e.isDirectory()) {
        if (SKIP_DIRS.has(e.name)) continue;
        await visit(path.join(dir, e.name), depth + 1);
        continue;
      }
      if (!e.isFile()) continue;
      count++;
      const ext = path.extname(e.name).toLowerCase();
      const lang = EXT_LANGUAGE.get(ext);
      if (lang) languages.set(lang, (languages.get(lang) || 0) + 1);
      const rel = path.relative(root, path.join(dir, e.name));
      if (UI_EXT.has(ext)) uiFiles.push(rel);
      if (TEST_HINT.test(rel)) testFiles.push(rel);
    }
  }

  await visit(root, 0);
  return { languages, uiFileCount: uiFiles.length, testFileCount: testFiles.length };
}

async function detectPackage(root) {
  const raw = await readTextIfFile(path.join(root, 'package.json'));
  if (!raw) return { frameworks: [], testScripts: [] };
  let pkg;
  try {
    pkg = JSON.parse(raw);
  } catch {
    return { frameworks: [], testScripts: [] };
  }
  const deps = { ...(pkg.dependencies || {}), ...(pkg.devDependencies || {}) };
  const frameworks = [];
  for (const [dep, label] of FRAMEWORK_DEPS) {
    if (deps[dep]) frameworks.push(label);
  }
  const scripts = pkg.scripts || {};
  const testScripts = Object.keys(scripts).filter((k) => /^(test|typecheck|lint)/.test(k));
  return { frameworks: [...new Set(frameworks)], testScripts };
}

async function detectCoverage(root) {
  const specifyCandidates = ['.specify', 'specs', '.spec-kit'];
  // `specs/` alone is too generic; only count it when it carries Spec Kit markers.
  let specify = (await exists(path.join(root, '.specify'))) || (await exists(path.join(root, '.spec-kit')));
  if (!specify && (await exists(path.join(root, 'specs')))) {
    specify = (await exists(path.join(root, 'specs', 'memory'))) ||
      (await exists(path.join(root, '.github', 'prompts')));
  }
  const openspec = (await exists(path.join(root, 'openspec'))) ||
    (await exists(path.join(root, '.openspec')));

  let superpowers = (await exists(path.join(root, '.superpowers'))) ||
    (await exists(path.join(root, '.claude', 'skills', 'superpowers'))) ||
    (await exists(path.join(root, '.codex', 'skills', 'superpowers')));

  if (!superpowers) {
    for (const skillsDir of [path.join(root, '.claude', 'skills'), path.join(root, '.codex', 'skills')]) {
      try {
        const entries = await fs.readdir(skillsDir);
        if (entries.some((n) => /superpowers/i.test(n))) superpowers = true;
      } catch {
        /* no skills dir */
      }
    }
  }
  if (!superpowers) {
    for (const doc of ['AGENTS.md', 'CLAUDE.md', '.claude/CLAUDE.md']) {
      const text = await readTextIfFile(path.join(root, doc));
      if (/superpowers/i.test(text)) {
        superpowers = true;
        break;
      }
    }
  }

  return { specify, openspec, superpowers };
}

async function gitInfo(root) {
  let repo = (await kindOf(path.join(root, '.git'))) !== null;
  let worktreeInUse = false;
  let dirty = false;

  // A `.git` file (not a directory) means this checkout is itself a linked worktree.
  try {
    const s = await fs.stat(path.join(root, '.git'));
    if (s.isFile()) worktreeInUse = true;
  } catch {
    /* no .git */
  }

  try {
    const { stdout } = await execFileP('git', ['rev-parse', '--is-inside-work-tree'], { cwd: root });
    if (stdout.trim() === 'true') repo = true;
  } catch {
    /* not a git repo */
  }

  if (repo) {
    try {
      const { stdout } = await execFileP('git', ['worktree', 'list', '--porcelain'], { cwd: root });
      const worktrees = stdout.split(/\n/).filter((l) => l.startsWith('worktree '));
      if (worktrees.length > 1) worktreeInUse = true;
    } catch {
      /* older git */
    }
    try {
      const { stdout } = await execFileP('git', ['status', '--porcelain'], { cwd: root });
      dirty = stdout.trim().length > 0;
    } catch {
      /* ignore */
    }
  }

  return { repo, worktree_in_use: worktreeInUse, dirty };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    say('Usage: detect.mjs [--root <path>]');
    out({ usage: 'detect.mjs [--root <path>]' });
    return 0;
  }

  const root = path.resolve(args.root || process.cwd());
  if (!(await exists(root))) {
    say(`Root not found: ${root}`);
    out({ error: 'root not found', root });
    return 2;
  }

  const [coverage, pkg, tree, git] = await Promise.all([
    detectCoverage(root),
    detectPackage(root),
    walk(root),
    gitInfo(root),
  ]);

  const languages = [...tree.languages.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([name]) => name);

  const ui = tree.uiFileCount > 0 ||
    pkg.frameworks.some((f) => ['React', 'Vue', 'Svelte', 'Next.js', 'Nuxt', 'Angular', 'React Native', 'Expo', 'Electron'].includes(f));

  const middleware = coverage.specify || coverage.openspec || coverage.superpowers;
  const mode = middleware ? 'middleware' : 'standalone';

  let reason;
  if (middleware) {
    const found = [
      coverage.specify ? 'Spec Kit' : null,
      coverage.openspec ? 'OpenSpec' : null,
      coverage.superpowers ? 'Superpowers' : null,
    ].filter(Boolean);
    reason = `${found.join(', ')} detected; VibeAll mounts as middleware and yields planning/review ownership`;
  } else {
    reason = 'no mature spec/execution skill detected; VibeAll owns the flow in standalone mode';
  }

  out({
    mode,
    coverage,
    stack: {
      languages,
      frameworks: pkg.frameworks,
      ui,
      tests: pkg.testScripts.length ? pkg.testScripts : tree.testFileCount ? ['test files present'] : [],
    },
    git,
    reason,
    scanned_files: tree.languages.size ? [...tree.languages.values()].reduce((a, b) => a + b, 0) : 0,
  });
  return 0;
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    say(`detect internal error: ${e && e.stack ? e.stack : e}`);
    out({ error: String(e && e.message ? e.message : e) });
    process.exit(2);
  });
