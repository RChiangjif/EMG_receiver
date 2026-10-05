# WSL Live Development and Reference Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Start the hardware-facing receiver once per WSL development session, automatically restart and refresh it after source edits, and isolate historical EXG/firmware code under `reference/`.

**Architecture:** `make dev` performs the existing host USB attachment once and launches the native Python CLI in Uvicorn reload mode. Reload children expose an instance token in state; a small browser-side observer reloads the page when that token changes. Historical sources are physically separated under `reference/`, while the mistaken firmware build subsystem is removed.

**Tech Stack:** Python 3.10+, FastAPI, Uvicorn/watchfiles, browser ES modules, GNU Make, unittest, Node.js test runner.

**Spec:** `docs/superpowers/specs/2026-10-06-wsl-live-development-reference-layout-design.md`

## Global Constraints

- BLE, USBIP, and camera access remain in the WSL-native Python process; Docker is not used.
- Active code remains under `src/emg_receiver/`; nothing under `reference/` is imported, built, or included in test discovery.
- Preserve every unrelated receiver, waveform, time-sync, recording, plugin, and web change already present in the dirty working tree.
- Do not commit implementation tasks because their files overlap user-owned uncommitted work; record verification in the execution ledger instead.
- An edit during recording uses the existing lifespan shutdown path and may interrupt that recording.

## Review Focus

- Missing or malformed reload environment configuration must fail clearly rather than silently selecting unrelated paths; Task 1 tests missing and valid configuration.
- Normal `serve` must not expose development metadata or enable file watching; Task 1 tests the normal snapshot and parser defaults.
- The browser must reload exactly once per changed process token and never loop on the initial token; Task 2 tests initial, repeated, changed, and absent tokens.
- USB attachment must run once before the reload supervisor, not once per child restart; Task 3 verifies the expanded Make recipe.
- Reference trees must not become runtime/test dependencies after relocation; Task 4 verifies layout, ignore behavior, and repository references.

---

### Task 1: Native reload server

**Files:**
- Modify: `src/emg_receiver/cli.py`
- Modify: `src/emg_receiver/app.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/web/test_api.py`

**Interfaces:**
- Produces: `serve --reload`; `create_reload_app()` Uvicorn factory; optional `RuntimeServices.reload_token: str | None`; snapshot field `development.reload_token` only in reload mode.
- Consumes: existing `build_services(...)` and `create_app(services)` paths without duplicating application construction.

- [ ] **Step 1: Write failing CLI and snapshot tests**

Add tests proving `--reload` defaults false, parses true, normal snapshots omit `development`, reload snapshots contain the literal token, valid private JSON configuration launches the import-string factory with Python/static/YAML include patterns, and missing factory configuration raises a clear `RuntimeError`.

- [ ] **Step 2: Run focused tests and verify RED**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.test_cli tests.web.test_api -v`

Expected: FAIL because the flag, factory, and reload token do not exist.

- [ ] **Step 3: Implement minimal reload support**

Add `--reload`, serialize resolved serve inputs into one private JSON environment variable, add `create_reload_app()`, and launch Uvicorn with the import string/factory/reload options. Add the optional token to `RuntimeServices` and its snapshot only when non-null. Keep browser opening in the parent CLI invocation.

- [ ] **Step 4: Run focused tests and verify GREEN**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.test_cli tests.web.test_api -v`

Expected: PASS.

### Task 2: Browser reload observer

**Files:**
- Create: `src/emg_receiver/web/static/development_reload.js`
- Create: `tests/web/test_development_reload.mjs`
- Modify: `src/emg_receiver/web/static/app.js`
- Modify: `src/emg_receiver/web/static/index.html`

**Interfaces:**
- Consumes: optional `snapshot.development.reload_token` from Task 1.
- Produces: `DevelopmentReloader.observe(snapshot) -> boolean`, returning true only when it initiated a reload.

- [ ] **Step 1: Write the failing Node behavior test**

Test absent tokens, the first token, a repeated token, and a changed token. Assert only the changed token invokes the injected reload callback, once.

- [ ] **Step 2: Run focused test and verify RED**

Run: `node --test tests/web/test_development_reload.mjs`

Expected: FAIL because the module does not exist.

- [ ] **Step 3: Implement and integrate the observer**

Create the dependency-injected observer, instantiate it once in `app.js`, and call it before rendering each full snapshot. Stop rendering when it initiates reload. Update the application asset version so the new import is fetched.

- [ ] **Step 4: Run focused web tests and verify GREEN**

Run: `node --test tests/web/test_development_reload.mjs tests/web/test_waveform_stream.mjs tests/web/test_waveform_renderer.mjs tests/web/test_plugin_chart.mjs tests/web/test_plugin_visualizations.mjs`

Expected: PASS.

### Task 3: One-command WSL development entry point

**Files:**
- Modify: `Makefile`
- Modify: `tests/platform/test_makefile.py`
- Modify: `README.md`
- Modify: `docs/hardware-smoke-test.md`

**Interfaces:**
- Consumes: Task 1's `serve --reload` CLI.
- Produces: `make dev`, which expands to one USB attachment followed by one native reload server; retains `make run` and `make attach-usb`; removes `run-wsl`.

- [ ] **Step 1: Replace source-text tests with a failing Make behavior test**

Run `make --dry-run dev` from the test and assert the emitted commands attach USB before invoking `emg_receiver.cli serve --reload --open`. Assert dry-running `run` does not include `--reload`.

- [ ] **Step 2: Run focused test and verify RED**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.platform.test_makefile -v`

Expected: FAIL because `dev` does not exist.

- [ ] **Step 3: Implement Make target and rewrite operator docs**

Add `dev: attach-usb` with the reload CLI invocation, remove `run-wsl`, and document one invocation per development session, automatic server/browser reload, native device ownership, and the recording interruption warning. Keep stable `make run` documentation and remove firmware/Docker build instructions.

- [ ] **Step 4: Run focused test and verify GREEN**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.platform.test_makefile -v`

Expected: PASS.

### Task 4: Reference archive and obsolete subsystem removal

**Files:**
- Create: `reference/README.md`
- Restore/move: historical `exg_program/**` to `reference/exg_program/**`
- Restore/move: historical `exg_program2/**` to `reference/exg_program2/**`
- Move ignored local archive: `EMG_firmware_source_code/` to `reference/firmware/`
- Modify: `.gitignore`
- Delete: `.dockerignore`, `compose.yaml`, `docker/**`, `firmware/**`, `tools/**`
- Delete: `tests/firmware/**`, `tests/tools/test_firmware_build.py`, `tests/platform/test_firmware_container.py`
- Delete: `docs/superpowers/specs/2026-10-06-cross-platform-firmware-watch-design.md`
- Delete: `docs/superpowers/plans/2026-10-06-cross-platform-firmware-watch-implementation.md`

**Interfaces:**
- Produces: a documented `reference/` boundary with tracked historical EXG programs and an ignored local firmware archive.
- Consumes: no active application interface.

- [ ] **Step 1: Restore historical trees from their last pre-removal revisions**

Extract `exg_program/` from `ce2f11c^` and `exg_program2/` from `1ae9ac2^` into temporary directories, then add their preserved contents under `reference/` without executing them.

- [ ] **Step 2: Relocate the ignored firmware archive and document the boundary**

Move the existing local archive to `reference/firmware/`, update `.gitignore`, and write `reference/README.md` with explicit non-runtime/non-build/non-test rules.

- [ ] **Step 3: Remove the mistaken firmware build subsystem and generated outputs**

Delete only the paths listed in this task. Preserve protocol observations and all unrelated dirty files.

- [ ] **Step 4: Verify layout and dependency isolation**

Run: `test -d reference/firmware && test -f reference/exg_program/realtime_exg_acc_custom.py && test -f reference/exg_program2/realtime_exg_custom_sync.py && git check-ignore -q reference/firmware && ! rg -n 'firmware-watch|firmware-build|docker/firmware|tools\.firmware_build|make run-wsl' README.md Makefile src tests docs/hardware-smoke-test.md`

Expected: exit 0.

- [ ] **Step 5: Run complete project verification**

Run: `make test`

Expected: all Python tests pass.

Run: `node --test tests/web/*.mjs`

Expected: all JavaScript tests pass.

Run: `git diff --check`

Expected: exit 0 with no whitespace errors.
