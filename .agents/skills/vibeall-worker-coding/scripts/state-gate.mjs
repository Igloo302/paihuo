#!/usr/bin/env node
// VibeAll blindrun · state-gate.mjs
// Four-state gate: statically scan a UI file for Loading / Empty / Error / long-text
// truncation coverage, and check whether the ?vibe_state= debug switch is wired.
// Non-UI files degrade to a boundary-input self-check list. Zero dependencies, Node 20+.
//
// UI platforms detected:
//   Web        .jsx .tsx .vue .svelte, and .js/.mjs/.ts that look like components
//   SwiftUI    .swift importing SwiftUI or declaring a View
//   Compose    .kt/.kts containing @Composable
//   Flutter    .dart containing Widget
// The ?vibe_state= debug switch is a Web-only concept; non-Web files are not penalized
// for not having it.
//
// Usage: node .vibeall/core/scripts/state-gate.mjs --files src/List.tsx,App/ListView.swift
// Exit codes: 0 pass (or quiet skip when no UI file is present) / 1 missing states
//             or debug switch / 2 script error
// Quiet skip: a set with no UI file prints { skipped: true } and exits 0. It did not
// check anything, so it must never be read as a pass.

import { promises as fs } from 'node:fs';
import path from 'node:path';

const ROOT = process.cwd();

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--files') out.files = argv[++i];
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

const WEB_UI_EXT = new Set(['.jsx', '.tsx', '.vue', '.svelte']);
const JOINT_EXT = new Set(['.js', '.mjs', '.ts']);

function looksLikeWebUi(rel, content) {
  const ext = path.extname(rel).toLowerCase();
  if (WEB_UI_EXT.has(ext)) return true;
  if (JOINT_EXT.has(ext)) {
    return /className\s*=|React\.|useState|useEffect|return\s*\(\s*<|<[A-Z][A-Za-z0-9]*[\s/>]/.test(content);
  }
  return false;
}

// Returns 'web' | 'swiftui' | 'compose' | 'flutter' | null.
function detectPlatform(rel, content) {
  const ext = path.extname(rel).toLowerCase();
  if (looksLikeWebUi(rel, content)) return 'web';
  if (ext === '.swift') {
    // SwiftUI view: imports SwiftUI or conforms to the View protocol.
    if (/import\s+SwiftUI\b/.test(content)) return 'swiftui';
    if (/:\s*(?:some\s+)?View\b/.test(content) || /\bsome\s+View\b/.test(content)) return 'swiftui';
    return null;
  }
  if ((ext === '.kt' || ext === '.kts') && /@Composable\b/.test(content)) return 'compose';
  if (ext === '.dart' && /\bWidget\b/.test(content)) return 'flutter';
  return null;
}

const WEB_STATE_RULES = {
  loading: [
    { re: /\b(is)?loading\b/i, label: 'loading flag' },
    { re: /\bskeleton\b/i, label: 'skeleton' },
    { re: /\bspinner\b/i, label: 'spinner' },
    { re: /loading|please wait/i, label: 'loading copy' },
  ],
  empty: [
    { re: /\b(is)?empty\b/i, label: 'empty flag' },
    { re: /\bno[_-]?data\b/i, label: 'no-data' },
    { re: /no (data|results|items)|nothing here|empty state/i, label: 'empty copy' },
    { re: /EmptyState|EmptyPlaceholder|placeholder/i, label: 'empty-state component' },
  ],
  error: [
    { re: /\b(is)?error\b/i, label: 'error flag' },
    { re: /\bcatch\b/, label: 'catch branch' },
    { re: /failed|error|retry|something went wrong/i, label: 'error/retry copy' },
    { re: /ErrorState|ErrorBoundary/, label: 'error component' },
  ],
  truncation: [
    { re: /\btruncate\b/i, label: 'truncate' },
    { re: /\bline[-_]?clamp\b/i, label: 'line-clamp' },
    { re: /text-overflow|overflow[^;\n]*ellipsis/i, label: 'ellipsis' },
    { re: /\.slice\(\s*0\s*,/, label: 'slice truncation' },
    { re: /max[-_]?length|maxLength/i, label: 'maxLength' },
  ],
};

const SWIFTUI_STATE_RULES = {
  loading: [
    { re: /\bProgressView\s*\(/, label: 'ProgressView' },
    { re: /\b(is)?loading\b/i, label: 'loading flag' },
    { re: /\bspinner\b/i, label: 'spinner' },
    { re: /loading|please wait/i, label: 'loading copy' },
  ],
  empty: [
    { re: /\bContentUnavailableView\b/, label: 'ContentUnavailableView' },
    { re: /\.isEmpty\b/, label: 'isEmpty check' },
    { re: /\b(is)?empty\b/i, label: 'empty flag' },
    { re: /no (data|results|items)|nothing here|empty state/i, label: 'empty copy' },
    { re: /EmptyState|EmptyPlaceholder/, label: 'empty-state view' },
  ],
  error: [
    { re: /\.alert\s*\(|\balert\s*\(/, label: 'alert presentation' },
    { re: /\b(is)?error\b/i, label: 'error flag' },
    { re: /\bcatch\b/, label: 'catch branch' },
    { re: /failed|error|retry|something went wrong/i, label: 'error/retry copy' },
    { re: /ErrorState|ErrorView|ErrorBoundary/, label: 'error view' },
  ],
  truncation: [
    { re: /\.lineLimit\s*\(|\blineLimit\b/, label: 'lineLimit' },
    { re: /\.truncationMode\s*\(/, label: 'truncationMode' },
    { re: /\btruncate\b/i, label: 'truncate' },
    { re: /\.prefix\s*\(/, label: 'prefix truncation' },
    { re: /maximumNumberOfLines/, label: 'maximumNumberOfLines' },
  ],
};

const COMPOSE_STATE_RULES = {
  loading: [
    { re: /\bCircularProgressIndicator\b|\bLinearProgressIndicator\b/, label: 'progress indicator' },
    { re: /\b(is)?loading\b/i, label: 'loading flag' },
    { re: /\bspinner\b/i, label: 'spinner' },
    { re: /loading|please wait/i, label: 'loading copy' },
  ],
  empty: [
    { re: /\bisEmpty\s*\(\)/, label: 'isEmpty check' },
    { re: /\b(is)?empty\b/i, label: 'empty flag' },
    { re: /no (data|results|items)|nothing here|empty state/i, label: 'empty copy' },
    { re: /EmptyState|EmptyPlaceholder/, label: 'empty-state composable' },
  ],
  error: [
    { re: /\b(is)?error\b/i, label: 'error flag' },
    { re: /\bcatch\b/, label: 'catch branch' },
    { re: /failed|error|retry|something went wrong/i, label: 'error/retry copy' },
    { re: /ErrorState|ErrorContent/, label: 'error composable' },
  ],
  truncation: [
    { re: /\bmaxLines\s*=/, label: 'maxLines' },
    { re: /\bTextOverflow\.Ellipsis\b/, label: 'ellipsis overflow' },
    { re: /\boverflow\s*=/, label: 'overflow' },
    { re: /\btruncate\b/i, label: 'truncate' },
  ],
};

const FLUTTER_STATE_RULES = {
  loading: [
    { re: /\bCircularProgressIndicator\b|\bLinearProgressIndicator\b/, label: 'progress indicator' },
    { re: /\b(is)?loading\b/i, label: 'loading flag' },
    { re: /\bspinner\b/i, label: 'spinner' },
    { re: /loading|please wait/i, label: 'loading copy' },
  ],
  empty: [
    { re: /\bisEmpty\b/, label: 'isEmpty check' },
    { re: /\b(is)?empty\b/i, label: 'empty flag' },
    { re: /no (data|results|items)|nothing here|empty state/i, label: 'empty copy' },
    { re: /EmptyState|EmptyPlaceholder/, label: 'empty-state widget' },
  ],
  error: [
    { re: /\b(is)?error\b/i, label: 'error flag' },
    { re: /\bcatch\b/, label: 'catch branch' },
    { re: /failed|error|retry|something went wrong/i, label: 'error/retry copy' },
    { re: /ErrorState|ErrorWidget/, label: 'error widget' },
  ],
  truncation: [
    { re: /\bTextOverflow\.ellipsis\b/, label: 'ellipsis overflow' },
    { re: /\bmaxLines\s*:/, label: 'maxLines' },
    { re: /\boverflow\s*:/, label: 'overflow' },
    { re: /\btruncate\b/i, label: 'truncate' },
  ],
};

function rulesFor(platform) {
  switch (platform) {
    case 'swiftui':
      return SWIFTUI_STATE_RULES;
    case 'compose':
      return COMPOSE_STATE_RULES;
    case 'flutter':
      return FLUTTER_STATE_RULES;
    default:
      return WEB_STATE_RULES;
  }
}

function findEvidence(lines, rules) {
  for (let i = 0; i < lines.length; i++) {
    for (const r of rules) {
      if (r.re.test(lines[i])) return { line: i + 1, hit: r.label, snippet: lines[i].trim().slice(0, 100) };
    }
  }
  return null;
}

const BOUNDARY_CHECKLIST = [
  'empty string / null / undefined input is handled',
  'very long input (>10k chars) is truncated or paginated',
  'special characters / newlines / emoji do not break rendering',
  'array empty / length 1 / very large (10k+)',
  'network timeout / non-200 response / missing response fields',
  'duplicate concurrent submits / rapid double-clicks',
];

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    say('Usage: state-gate.mjs --files src/Comp.tsx,App/ListView.swift');
    out({ usage: 'state-gate.mjs --files <csv>' });
    return 0;
  }
  const files = (args.files || '').split(',').map((s) => s.trim()).filter(Boolean);
  if (!files.length) {
    say('Missing --files.');
    out({ error: 'missing --files' });
    return 2;
  }

  const results = [];
  const nonUi = [];
  const readErrors = [];
  let anyMissing = false;

  for (const rel of files) {
    let content;
    try {
      content = await fs.readFile(path.resolve(ROOT, rel), 'utf8');
    } catch {
      say(`Failed to read: ${rel}`);
      readErrors.push(rel);
      results.push({ file: rel, is_ui: false, error: 'read failed' });
      continue;
    }
    const platform = detectPlatform(rel, content);
    if (!platform) {
      nonUi.push(rel);
      continue;
    }
    const isWeb = platform === 'web';
    const lines = content.split(/\r?\n/);
    const rules = rulesFor(platform);
    const states = {};
    const missing = [];
    for (const [key, stateRules] of Object.entries(rules)) {
      const ev = findEvidence(lines, stateRules);
      states[key] = ev ? { present: true, ...ev } : { present: false };
      if (!ev) missing.push(key);
    }
    // ?vibe_state= is a Web debug switch; non-Web platforms are not expected to have it.
    const vibeSwitch = isWeb
      ? /vibe_state/.test(content) ||
        /['"]vibe_state['"]/.test(content) ||
        /get\(['"]vibe_state['"]\)/.test(content)
      : null;

    if (missing.length) anyMissing = true;
    if (isWeb && !vibeSwitch) anyMissing = true;

    say(
      `${rel} [${platform}]: missing [${missing.join(', ') || 'none'}]` +
        (isWeb && !vibeSwitch ? ', no ?vibe_state= debug switch' : '')
    );
    results.push({
      file: rel,
      platform,
      is_ui: true,
      states,
      missing,
      vibe_state_switch: vibeSwitch,
    });
  }

  // Quiet skip: no UI file in this set means the gate did not run. It is not a
  // pass, so never print all_covered=true or a checklist that implies a check.
  const uiChecked = results.filter((r) => r.is_ui).length;
  if (!uiChecked) {
    if (readErrors.length) {
      say(`state-gate: no UI file could be checked (${readErrors.length} read error(s)); not a pass.`);
      out({ skipped: false, reason: 'no UI file could be read', non_ui_files: nonUi, read_errors: readErrors });
      return 2;
    }
    say('state-gate: skipped — no UI files detected in the given set; nothing was checked.');
    out({
      skipped: true,
      reason: 'no UI files detected; state gate not run (this is not a pass)',
      non_ui_files: nonUi,
    });
    return 0;
  }

  out({
    skipped: false,
    ui_files: results,
    non_ui_files: nonUi,
    boundary_checklist: BOUNDARY_CHECKLIST,
    all_covered: !anyMissing,
  });
  return anyMissing ? 1 : 0;
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    say(`state-gate internal error: ${e && e.stack ? e.stack : e}`);
    out({ error: String(e && e.message ? e.message : e) });
    process.exit(2);
  });
