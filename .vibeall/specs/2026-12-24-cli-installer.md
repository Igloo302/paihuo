---
status: building
worktree: <worktree>/paihuo-cli-installer
last_sha: 8527b2b
---

# Issue #45 面向普通人的命令行安装流程

## Goal

Provide a zero-dependency, one-command CLI installation and lifecycle management flow for ordinary users (no Python, launchd, or systemd knowledge assumed): install, initialize configuration, start service, verify health, and give plain-Chinese hints on any failure.

## Scope

- In:
  - `install.sh`: one-command installer (`curl -fsSL ... | bash` or `bash install.sh` from a local checkout), macOS/Linux check, Python >= 3.9 detection (guarding `/usr/bin/python3` CLT stub on macOS), tarball download or local copy without overwriting user state/configs, handoff to `paihuo_cli.py setup`.
  - `paihuo_cli.py`: Python 3.9+ stdlib-only CLI & service manager (`setup`, `init`, `start`, `stop`, `restart`, `status`, `doctor`, `logs`, `key`, `uninstall`, `check-plugin`, `serve`) with `launchd`, `systemd --user`, and portable `background` backends.
  - `.gitignore`: ignore `service.json` and `paihuo.pid`.
  - `README.md`: concise bilingual `### 一键安装 / Quick Install` section under `## 安装 / Install`.
  - `tests/test_installer.py`: unit, mocked service manager, proxy-immunity, port-conflict, and end-to-end tests using isolated temp `HOME` directories and free ports.
- Out:
  - Modifying `paihuo.py` (must stay untouched so `--check-plugin` and all existing tests are preserved).
  - Windows native service support (explicit plain-Chinese WSL2 hint instead).
  - Touching port `8977` or `~/Library/LaunchAgents/com.<user>.paihuo.plist`.

## Acceptance

- [ ] `install.sh` supports one-line `curl | bash` and local `bash install.sh`, validates OS/port/Python >= 3.9 (without triggering macOS CLT stub), wraps execution in `main "$@"`, cleans temp staging dir, and never overwrites user state or configs (`api-key.txt`, `registry.json`, `paihuo.lock`, `service.json`, `paihuo.pid`, `*-targets.json`, `nodes.json`, `plugins.json`, `plugins/`, `logs/`, `workspace/`, `chrome-profile/`, `*.log`).
- [ ] `paihuo_cli.py` is Python 3.9+ stdlib only, produces plain-Chinese diagnostics without raw tracebacks, validates `port` (`1..65535`) and `label` (`^[A-Za-z0-9._-]{1,64}$`), and stores no secrets in `service.json`, launchd plist, or systemd unit.
- [ ] `init_config` creates `api-key.txt` (`0600`), `logs/` & `workspace/` (`0700`), `acp-targets.json` (`mock` when `examples/mock_acp.py` exists), detected-only `cli-targets.json` (with `--refresh` additive merge), and empty `[]` for `a2a-targets.json`/`nodes.json`/`plugins.json`; validates JSON list structure with exact path/line/column errors; refuses empty `api-key.txt`.
- [ ] Wrapper installed at `~/.local/bin/paihuo` (`0755`, safely shell-quoted) with idempotent `# >>> paihuo >>>` / `# <<< paihuo <<<` shell rc PATH block and clean removal on `uninstall`.
- [ ] Service backends (`launchd`, `systemd --user`, `background` fallback): detect conflicting `WorkingDirectory` before overwriting existing plist/unit; pre-flight check port conflict without touching another process; roll back service on failed health verification; `background` stop only kills PID when lock is held and cmdline matches `paihuo.py`.
- [ ] Health verification uses direct loopback `http.client.HTTPConnection("127.0.0.1", port)` (immune to `http_proxy`/`ALL_PROXY`), checking `/health` 200 `status == "ok"`, `is_lock_held`, AND Bearer `/targets` 200 with local `api-key.txt`.
- [ ] `paihuo key` masks secret by default (`--raw` prints exact key); `paihuo uninstall` preserves data dir unless `--purge`.
- [ ] `README.md` documents Quick Install cleanly without breaking `tests/test_examples.py` or `tests/test_skill.py`.
- [ ] Old behavior kept: `paihuo.py` untouched; `tests/smoke.py` and all existing unit tests pass alongside new `tests/test_installer.py`.
