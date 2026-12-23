#!/usr/bin/env node
// VibeAll blindrun · checkpoint.mjs
// Pre-change snapshot with three downgrade levels:
//   1. Git repo      → a lightweight ref marker (refs/vibeall/checkpoints/<id>); no file copy.
//   2. No Git        → copy the target files into .vibeall/snapshots/<id>/files/.
//   3. Host rewind   → no snapshot at all (--host-rewind): high-risk scan plus a record only.
// Every level still scans target paths and the intended command for high-risk operations.
// Zero dependencies, Node 20+.
//
// Usage:
//   node .vibeall/core/scripts/checkpoint.mjs --files src/a.js,src/b.js [--command "git rebase -i"]
//   node .vibeall/core/scripts/checkpoint.mjs --files src/a.js --host-rewind
//   node .vibeall/core/scripts/checkpoint.mjs --restore 001
//
// Exit codes: 0 pass / 1 problem found (risk=HIGH) / 2 script error

import { promises as fs } from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const execFileP = promisify(execFile);
const ROOT = process.cwd();
const SNAP_ROOT = path.join(ROOT, '.vibeall', 'snapshots');
const RECORD_FILE = path.join(ROOT, '.vibeall', 'checkpoints.jsonl');
const REF_PREFIX = 'refs/vibeall/checkpoints';

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--files') out.files = argv[++i];
    else if (a === '--command') out.command = argv[++i];
    else if (a === '--restore') out.restore = argv[++i];
    else if (a === '--host-rewind') out.hostRewind = true;
    else if (a === '--help' || a === '-h') out.help = true;
  }
  return out;
}

function out(obj) {
  process.stdout.write(JSON.stringify(obj, null, 2) + '\n', 'utf8');
}
function say(msg) {
  process.stderr.write(msg + '\n', 'utf8');
}

async function isGitRepo() {
  try {
    const { stdout } = await execFileP('git', ['rev-parse', '--is-inside-work-tree'], { cwd: ROOT });
    return stdout.trim() === 'true';
  } catch {
    return false;
  }
}

async function gitHead() {
  try {
    const { stdout } = await execFileP('git', ['rev-parse', 'HEAD'], { cwd: ROOT });
    return stdout.trim();
  } catch {
    return null;
  }
}

async function gitDirty() {
  try {
    const { stdout } = await execFileP('git', ['status', '--porcelain'], { cwd: ROOT });
    return stdout.trim().length > 0;
  } catch {
    return false;
  }
}

async function gitRef(seq) {
  return `${REF_PREFIX}/${seq}`;
}

async function nextSeq() {
  let existing = [];
  try {
    existing = await fs.readdir(SNAP_ROOT, { withFileTypes: true });
  } catch {
    return '001';
  }
  let max = 0;
  for (const e of existing) {
    if (!e.isDirectory()) continue;
    const n = parseInt(e.name, 10);
    if (Number.isFinite(n) && n > max) max = n;
  }
  return String(max + 1).padStart(3, '0');
}

const HIGH_PATH = [
  { re: /(^|[\\/])\.env(\.|$)/i, why: 'environment file (.env)' },
  { re: /(\.pem|\.key|\.p12|\.pfx)$/i, why: 'certificate / private key file' },
  { re: /(^|[\\/])id_(rsa|ed25519|ecdsa)(\.|$)/i, why: 'SSH private key' },
  { re: /(secret|credential|apikey|api-key|token)/i, why: 'likely secret / credential file' },
  { re: /(^|[\\/])(auth|oauth|login|session)[\\/]/i, why: 'auth-related path' },
  { re: /(^|[\\/])(pay|payment|billing|checkout|invoice)[\\/]/i, why: 'payment / billing path' },
  { re: /(^|[\\/])(migrations?|schema\.(sql|prisma))[\\/]/i, why: 'database migration / schema path' },
];

const HIGH_CMD = [
  { re: /\bdrop\s+(table|database|schema)\b/i, why: 'DROP TABLE / DATABASE statement' },
  { re: /\btruncate\s+table\b/i, why: 'TRUNCATE TABLE statement' },
  { re: /\bdelete\s+from\b/i, why: 'DELETE FROM statement' },
  { re: /\b(migrate|migration|prisma\s+migrate|alembic)\b/i, why: 'migration command' },
  { re: /\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r\b/i, why: 'rm -rf recursive delete' },
  { re: /\breset\s+--hard\b/i, why: 'git reset --hard' },
  { re: /\bpush\s+.*--force\b|\bpush\s+-f\b/i, why: 'force push' },
  { re: /\bgit\s+clean\s+-[a-z]*f/i, why: 'git clean force delete of untracked files' },
];

function scanRisk(files, command) {
  const reasons = [];
  for (const f of files) {
    for (const p of HIGH_PATH) {
      if (p.re.test(f)) reasons.push(`path hit high-risk: ${f} (${p.why})`);
    }
  }
  if (command) {
    for (const p of HIGH_CMD) {
      if (p.re.test(command)) reasons.push(`command hit high-risk: ${p.why} -> ${command}`);
    }
  }
  return { risk: reasons.length ? 'HIGH' : 'LOW', reasons };
}

function splitFiles(raw) {
  return (raw || '').split(',').map((s) => s.trim()).filter(Boolean);
}

async function writeMeta(seq, meta) {
  const snapDir = path.join(SNAP_ROOT, seq);
  await fs.mkdir(snapDir, { recursive: true });
  await fs.writeFile(path.join(snapDir, 'meta.json'), JSON.stringify(meta, null, 2) + '\n', 'utf8');
  return snapDir;
}

async function doCheckpoint(args) {
  const files = splitFiles(args.files);
  if (!files.length) {
    say('Missing --files (comma-separated paths); nothing was backed up.');
    out({ snapshot_id: null, mode: null, backed_up: [], risk: 'UNKNOWN', reasons: ['no --files provided'] });
    return 2;
  }

  const { risk, reasons } = scanRisk(files, args.command);
  const seq = await nextSeq();

  // Level 3: the host already snapshots (rewind). Do not duplicate it.
  if (args.hostRewind) {
    await fs.mkdir(path.dirname(RECORD_FILE), { recursive: true });
    const record = {
      created_at: new Date().toISOString(),
      mode: 'host-rewind',
      command: args.command || null,
      files,
      risk,
      reasons,
    };
    await fs.appendFile(RECORD_FILE, JSON.stringify(record) + '\n', 'utf8');
    say(
      `Host rewind assumed: no VibeAll snapshot taken; checkpoint recorded in .vibeall/checkpoints.jsonl.` +
        (risk === 'HIGH' ? ` Risk HIGH: ${reasons.length} reason(s).` : '')
    );
    out({ snapshot_id: null, mode: 'host-rewind', backed_up: [], risk, reasons, recorded: true });
    return risk === 'HIGH' ? 1 : 0;
  }

  const git = await isGitRepo();
  const head = git ? await gitHead() : null;
  const dirty = git ? await gitDirty() : null;

  // Level 1: Git repo with a commit → lightweight ref marker, no file copies.
  if (git && head) {
    const ref = await gitRef(seq);
    try {
      await execFileP('git', ['update-ref', ref, head], { cwd: ROOT });
    } catch (e) {
      say(`Could not create ${ref}: ${e.message}. Falling back to file copy.`);
    }
    if (await refExists(ref)) {
      const meta = {
        snapshot_id: seq,
        created_at: new Date().toISOString(),
        mode: 'git-ref',
        ref,
        git: true,
        head,
        worktree_dirty: dirty,
        command: args.command || null,
        files,
        backed_up: [],
        risk,
        reasons,
      };
      await writeMeta(seq, meta);
      say(
        `Checkpoint ${seq} (git ref ${ref} -> ${head.slice(0, 8)}); no files copied.` +
          (dirty ? ' Worktree was dirty: restore returns target files to HEAD, not to their uncommitted state.' : '')
      );
      if (risk === 'HIGH') say(`Risk HIGH: ${reasons.length} reason(s); confirm before editing.`);
      out({
        snapshot_id: seq,
        mode: 'git-ref',
        ref,
        backed_up: [],
        risk,
        reasons,
        head: head.slice(0, 12),
        worktree_dirty: dirty,
      });
      return risk === 'HIGH' ? 1 : 0;
    }
  }

  // Level 2: no Git (or no commit) → copy the target files.
  const snapDir = path.join(SNAP_ROOT, seq);
  await fs.mkdir(snapDir, { recursive: true });

  const backedUp = [];
  const missing = [];
  for (const rel of files) {
    const abs = path.resolve(ROOT, rel);
    if (!abs.startsWith(ROOT + path.sep) && abs !== ROOT) {
      missing.push({ file: rel, reason: 'path is outside the project directory; skipped' });
      continue;
    }
    try {
      const stat = await fs.stat(abs);
      if (!stat.isFile()) {
        missing.push({ file: rel, reason: 'not a regular file' });
        continue;
      }
      const dest = path.join(snapDir, 'files', rel);
      await fs.mkdir(path.dirname(dest), { recursive: true });
      await fs.copyFile(abs, dest);
      backedUp.push(rel);
    } catch (e) {
      if (e.code === 'ENOENT') missing.push({ file: rel, reason: 'file does not exist (may be new)' });
      else throw e;
    }
  }

  const meta = {
    snapshot_id: seq,
    created_at: new Date().toISOString(),
    mode: 'file-copy',
    git,
    head,
    worktree_dirty: dirty,
    command: args.command || null,
    files,
    backed_up: backedUp,
    risk,
    reasons,
  };
  await fs.writeFile(path.join(snapDir, 'meta.json'), JSON.stringify(meta, null, 2) + '\n', 'utf8');

  say(
    `Checkpoint ${seq} (file copy): backed up ${backedUp.length}/${files.length} file(s)` +
      (git ? `, HEAD ${String(head).slice(0, 8)}` : ' (not a git repo)') +
      '.'
  );
  if (risk === 'HIGH') say(`Risk HIGH: ${reasons.length} reason(s); confirm before editing.`);

  out({ snapshot_id: seq, mode: 'file-copy', backed_up: backedUp, risk, reasons, head: head ? head.slice(0, 12) : null, missing });
  return risk === 'HIGH' ? 1 : 0;
}

async function refExists(ref) {
  try {
    await execFileP('git', ['rev-parse', '--verify', '--quiet', ref], { cwd: ROOT });
    return true;
  } catch {
    return false;
  }
}

async function restoreGitRef(meta) {
  const files = meta.files || [];
  const restored = [];
  const failed = [];
  for (const rel of files) {
    try {
      await execFileP('git', ['checkout', meta.head, '--', rel], { cwd: ROOT });
      restored.push(rel);
    } catch (e) {
      failed.push({ file: rel, reason: `not restorable from ${meta.head.slice(0, 8)} (${e.message.split('\n')[0]})` });
    }
  }
  return { restored, failed };
}

async function doRestore(id) {
  const snapDir = path.join(SNAP_ROOT, id);
  let meta;
  try {
    meta = JSON.parse(await fs.readFile(path.join(snapDir, 'meta.json'), 'utf8'));
  } catch {
    say(`Snapshot ${id} not found.`);
    out({ restored: [], snapshot_id: id, error: 'snapshot not found' });
    return 2;
  }

  if (meta.mode === 'host-rewind') {
    say(`Checkpoint ${id} was recorded only; nothing to restore here. Use the host's own rewind.`);
    out({ restored: [], snapshot_id: id, mode: 'host-rewind', error: 'no snapshot exists; use host rewind' });
    return 2;
  }

  if (meta.mode === 'git-ref') {
    const { restored, failed } = await restoreGitRef(meta);
    say(`Checkpoint ${id} (git ref) restored ${restored.length} file(s) to ${String(meta.head).slice(0, 8)}.`);
    out({ restored, failed, snapshot_id: id, mode: 'git-ref' });
    return failed.length ? 1 : 0;
  }

  // file-copy, including older snapshots without a mode field.
  const restored = [];
  const failed = [];
  for (const rel of meta.backed_up || []) {
    const src = path.join(snapDir, 'files', rel);
    const dest = path.resolve(ROOT, rel);
    try {
      await fs.mkdir(path.dirname(dest), { recursive: true });
      await fs.copyFile(src, dest);
      restored.push(rel);
    } catch (e) {
      failed.push({ file: rel, reason: e.message });
    }
  }
  say(`Checkpoint ${id} (file copy) restored ${restored.length} file(s).`);
  out({ restored, failed, snapshot_id: id, mode: 'file-copy' });
  return failed.length ? 1 : 0;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    say('Usage: checkpoint.mjs --files a.js,b.js [--command "..."] [--host-rewind] | --restore <id>');
    out({ usage: 'checkpoint.mjs --files <csv> [--command <cmd>] [--host-rewind] | --restore <id>' });
    return 0;
  }
  if (args.restore) return doRestore(args.restore);
  return doCheckpoint(args);
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    say(`checkpoint internal error: ${e && e.stack ? e.stack : e}`);
    out({ error: String(e && e.message ? e.message : e) });
    process.exit(2);
  });
