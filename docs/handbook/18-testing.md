# 18. Testing and how to run things

Area rules: `tests/AGENTS.md` (read it before writing a test), `CONTRIBUTING.md` (test environment).

## 18.1 The one rule

**Always use `scripts/run_tests.sh`, never bare `pytest`.** The runner enforces CI parity: credential
variables unset, `TZ=UTC`, `LANG=C.UTF-8`, `HERMES_HOME` pointed at a temporary directory, and per-file
subprocess isolation through `scripts/run_tests_parallel.py` (no xdist), so module-level state and context
variables cannot leak between files.

## 18.2 Setup

```bash
# from the checkout, with its bootstrapped Python
python -m pm.build_env --source . --out .venv --group dev --group test
# optional, when the environment lives outside the checkout
export HERMES_PYTHON=/path/to/that/env/bin/python
```

`pm.build_env` makes a fresh build; the output directory must not exist yet. The runner clears
`PYTHONPATH`, so shell activation alone does not provide pytest.

For development shells, `source ./activate` provisions and activates the PM environment; pick an isolated
`HERMES_HOME` first (root `AGENTS.md`).

## 18.3 Running

```bash
scripts/run_tests.sh                                    # full suite
scripts/run_tests.sh tests/agent/                       # one directory
scripts/run_tests.sh tests/agent/test_foo.py -k test_x  # file-granular, -k narrows
scripts/run_tests.sh -j 4 tests/cron/                   # parallel workers
HERMES_TEST_FILE_RETRIES=0 scripts/run_tests.sh ...     # disable the one retry per failing file
python scripts/check                                    # every blocking lint check CI runs
python scripts/check --install-hook pre-push            # run it on every push
```

Examples from fork notes: `docs/governance-schema-projection.md` lists the exact governance test files;
`agent/SEMANTIC_ROUTING.md` names `tests/agent/test_model_tiering.py`.

```mermaid
flowchart LR
    dev["change"] --> unit["scripts/run_tests.sh on the touched area"]
    unit --> lint["python scripts/check"]
    lint --> full["full suite or CI lanes (scripts/ci/classify_changes.py)"]
    full --> pair["for engine and WebUI pairs: WebUI tests against the pinned engine"]
```

## 18.4 Rules for tests

From `tests/AGENTS.md` and the root guide:

- **Placement mirrors the source tree** (`tests/agent/`, `tests/cron/`, `tests/gateway/`, `tests/tools/`,
  `tests/hermes_cli/`, ...). Loop and phase tests go in `tests/agent/` and must patch the binding the phase
  actually reads (siblings often import from the facade inside the function).
- **Never write to `~/.hermes/`.** The autouse `_isolate_hermes_home` fixture redirects `HERMES_HOME`; profile
  tests also mock `Path.home()`. A live-system guard refuses to open a production `state.db` from a test
  ([chapter 8](08-sessions-and-state-db.md#86-test-isolation)).
- **Behaviour contracts, not change detectors.** Assert invariants (role alternation, byte-stable system
  prompt, every tool has a toolset) instead of snapshotting prompt text or counting tools. No tests that read
  source files.
- **Resolution, config, security and I/O changes** get end-to-end tests with real imports against a temporary
  `HERMES_HOME` (fallback chains, credential pools, approvals).
- **Timing:** no new non-zero sleeps (ratchet HX013); use `tests.waiting.wait_until` or events; wall-clock
  bounds of at least 2 s.
- **Host-specific behaviour** uses `@pytest.mark.platforms(...)` and runs on that host; never fake
  `sys.platform`.
- **Flakes:** a failing file is retried once; pass-on-retry is printed as FLAKY and is a bug to fix.
- Markers (`pyproject.toml`): `integration`, `live`, `real_concurrent_gate`, `real_agent_prewarm`,
  `real_retry_backoff`, `requires_wal`, `no_isolate`, `ssh`, `platforms(...)`; by default
  `integration` and `live` are excluded.

## 18.5 Code health ratchets

`python scripts/check` runs the same checks as CI, including `scripts/code_health/` ratchets: new functions
at most cyclomatic complexity 20, 300 lines and nesting depth 6; files at most 2,000 lines; units already over
may only shrink (root `AGENTS.md`, "Facade + siblings layout"). Behaviour goes into a sibling module, never
into a facade. `# health: allow <RULE> -- <why>` documents an accepted exception.

## 18.6 Running the engine locally

- Interactive: `hermes` (or `hermes -p NAME`) with an isolated `HERMES_HOME`.
- Gateway in the foreground: `hermes gateway run`.
- Headless backend: `hermes serve`.
- One cron pass: `hermes cron tick` (agent jobs need a gateway that owns the home).
- WebUI against a local checkout: point the WebUI at the checkout with `HERMES_WEBUI_AGENT_DIR`
  ([chapter 13](13-gateways-and-platforms.md#139-the-webui-boundary)).
