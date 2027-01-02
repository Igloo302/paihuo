# Contributing to paihuo

Thank you for contributing to `paihuo`. The project stays intentionally small, deterministic, and dependency-free.

## Core Principles

1. **Pure stdlib, headless core:** `paihuo.py`, `paihuo_cli.py`, `paihuo_tasks.py` and `paihuo_switch.py` use Python 3.9+ standard library only. Do not add third-party runtime dependencies, built-in GUIs, or implicit LLM calls inside the kernel.
2. **Conclusion-only by default:** New adapters and routes should preserve full logs on disk (`logs/<sid>.md`) while keeping default responses focused on the `RESULT:` conclusion line.
3. **Loopback-first security:** Services listen on `127.0.0.1` only. Never read browser/app credential vaults, never store raw tokens inline in config files, and never log secrets.
4. **Docs match code:** Any change to routes, CLI flags, config fields, or MCP tools should update the relevant docs (`README.md`, `README_zh.md`, `SPEC.md`, `docs/plugins.md`, `skills/paihuo/SKILL.md`).

## Adding a New Target

Prefer the lightest layer that fits:

- **One-shot or resumable CLI:** Add an entry to `cli-targets.example.json` and document it in `README.md` (`tests/test_examples.py` verifies this).
- **New custom adapter:** Write an out-of-process plugin following [docs/plugins.md](docs/plugins.md) instead of modifying `paihuo.py`. Validate it with:
  ```bash
  python3 paihuo.py --check-plugin <folder> --prompt "hello"
  ```
- **A2A service:** Point `a2a-targets.json` at the service's URL; no code change is needed.
- **Somebody else's UI or service:** Plugins of this repository that drive a desktop app or a web page, or talk to a service that may change at any time, live in `experimental/<name>/`, with `"tier": "experimental"`. Each folder has to work when it is copied alone, so `acp_loop.py` is in each of the Python ones, and a test compares the copies.

## Running Tests

Tests use only the Python standard library, require no Vibe Island CLI, and do not launch real agents:

```bash
# Unit test suite
python3 -m unittest discover -t . -s tests

# Plugin adapter contract (manifest, RESULT:, permissions, echo smoke)
python3 -m unittest tests.test_plugin_contract -v

# Smoke test (two local paihuo instances + examples/mock_acp.py)
python3 tests/smoke.py
```

`tests/test_dispatch_matrix.py` tries every way in (HTTP, MCP, A2A) with every kind of target, and every kind of agent as the one that gives a task to another. Its tests come from two lists: a new kind of target is one line in `KINDS`. `tests/stub_worker.py` plays the agents and does what its task says.

What only real agents can show is in `tests/live_matrix.py`. Run it by hand on a computer where paihuo and some agents are set up; it is not part of the unit test suite, because every task costs tokens. It sends a very short task to each target that `paihuo scan` calls ready, then lets some agents give one to another, and says before it starts how many tasks that will be:

```bash
python3 tests/live_matrix.py --dry-run
python3 tests/live_matrix.py --targets cli:claude,cli:codex --json
```

`tests/conformance` checks a running paihuo against [SPEC.md](SPEC.md) from outside, and `tests/test_conformance.py` runs it in the unit test suite. A change to a rule in SPEC.md needs a change to its check, and to the broken rule in the test that proves that the check notices it:

```bash
python3 tests/conformance http://127.0.0.1:8977 --key-file ~/.paihuo/api-key.txt
```

What no answer shows (rights of files, the end of processes, restarts; SPEC.md, section 6.2) is in its second part, `tests/conformance/lifecycle`. It starts and stops the server itself, in throwaway folders and with stand-in agents, and the same rule holds: a check there needs a line in `WITHOUT` in `tests/test_conformance.py`, which takes the matching part out of `paihuo.py`.

```bash
python3 tests/conformance/lifecycle --copy paihuo.py python3 paihuo.py
```

## Pull Requests

- Keep each PR focused on a single change or issue.
- Explain what changed, why, and which tests were run.
- Do not commit `api-key.txt`, `registry.json`, `logs/`, `chrome-profile/`, `doubao-profile/`, or personal config files.
