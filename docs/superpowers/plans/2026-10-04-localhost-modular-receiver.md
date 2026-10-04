# Localhost Modular EMG Receiver Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a loopback web dashboard with a tested BLE/time-sync/waveform/recording core and runtime-selectable camera and detector plugins.

**Architecture:** A Python 3.11 FastAPI modular monolith publishes typed batches over a bounded event bus. A manifest-driven plugin manager supplies optional producers and consumers, while one transactional session manager owns schema-v1 recording.

**Tech Stack:** Python 3.11, asyncio, Bleak, NumPy, SciPy, PyYAML, FastAPI, Uvicorn, OpenCV, MediaPipe, HTML/CSS/ES modules, pytest.

**Spec:** `docs/superpowers/specs/2026-10-04-localhost-modular-receiver-design.md`

## Global Constraints

- Bind only to `127.0.0.1`; reject foreign Host and Origin values.
- Support WSL2 and native Apple Silicon macOS without Rosetta.
- Preserve the tested TS01/SR01 protocol and time-sync calculations.
- Raw recording is never coupled to browser refresh or optional model speed.
- Recording locks plugin membership and fails explicitly rather than dropping EXG samples.
- Do not modify existing root sessions, root recordings, or firmware source.
- Delete `exg_program/`, including its ignored local data, only after migration.

## Review Focus

- A BLE notification containing partial/coalesced TS01 and SR01 frames preserves packet order and sync correlation.
- A slow live subscriber drops stale snapshots while a slow recorder reports overflow and interrupts recording.
- A provider plugin cannot be disabled while a running consumer depends on it; recording rejects all plugin mutations.
- BLE loss after recording begins finalizes with available clock observations and marks the session interrupted.
- Foreign Host/Origin requests cannot issue localhost hardware or recording commands.

---

### Task 1: Package, protocol, and typed acquisition core

**Files:**
- Create: `pyproject.toml`, `src/emg_receiver/core/{models,protocol,time_sync,waveform}.py`
- Test: `tests/core/test_{protocol,time_sync,waveform}.py`

**Interfaces:**
- Produces: `ExgBatch`, `NUSStreamParser`, `TickUnwrapper`, `fit_clock()`, and `WaveformService`.

- [ ] Write migrated and new tests for typed TS01 batches and warm-up/waveform snapshots.
- [ ] Run them and verify failure because the package does not exist.
- [ ] Move protocol/time-sync logic without semantic changes and implement the typed models/waveform boundary.
- [ ] Run the task tests and the legacy protocol/time-sync suite.
- [ ] Commit `refactor: extract acquisition core`.

### Task 2: Bounded event bus and plugin runtime

**Files:**
- Create: `src/emg_receiver/runtime/event_bus.py`, `src/emg_receiver/plugins/{base,manager}.py`
- Test: `tests/runtime/test_event_bus.py`, `tests/plugins/test_manager.py`

**Interfaces:**
- Consumes: stream payloads such as `ExgBatch` from Task 1.
- Produces: `EventBus.subscribe(name, capacity, loss_policy)`, `PluginManifest`, `PluginContext`, `PluginManager` lifecycle and dependency APIs.

- [ ] Write tests for lossy newest-value delivery, lossless overflow, lazy discovery, dependency start/stop, error isolation, and mutation locks.
- [ ] Run and verify missing-interface failures.
- [ ] Implement the minimal bus, manifest validation, discovery, state machine, and supervisors.
- [ ] Run task tests and the full current suite.
- [ ] Commit `feat: add plugin runtime and bounded event bus`.

### Task 3: Transactional schema-v1 sessions

**Files:**
- Create: `src/emg_receiver/recording/session.py`
- Test: `tests/recording/test_session.py`

**Interfaces:**
- Consumes: `ExgBatch`, clock observations/fit, enabled recording plugins.
- Produces: `SessionManager.start()`, `stop()`, `interrupt()`, `SessionContext`, and schema-v1 files.

- [ ] Write tests for readiness gates, unique ids, transactional plugin start rollback, CSV/timing output, atomic completion, interruption, warnings, and overflow.
- [ ] Run and verify failures.
- [ ] Implement writer queue, manifest/events, final tick-to-epoch mapping, and lifecycle coordination.
- [ ] Run task tests and all core/runtime tests.
- [ ] Commit `feat: add transactional session recording`.

### Task 4: BLE connection and time-sync orchestration

**Files:**
- Create: `src/emg_receiver/services/{connection,time_sync_runtime,receiver}.py`
- Test: `tests/services/test_receiver.py`

**Interfaces:**
- Consumes: Task 1 parser/time sync, Task 2 bus, Task 3 session manager.
- Produces: `ReceiverService.start/stop/connect/disconnect`, status snapshots, reconnect and sync lifecycle.

- [ ] Write fake-Bleak tests for name selection, passing `BLEDevice`, reconnect, sync readiness, packet publication, counter/tick gaps, and disconnect interruption.
- [ ] Run and verify failures.
- [ ] Implement one BLE owner, sync bursts, warm-up, and shutdown behavior.
- [ ] Run task tests and all non-hardware tests.
- [ ] Commit `feat: orchestrate BLE receiver and time sync`.

### Task 5: Built-in camera and detector plugins

**Files:**
- Create: `src/emg_receiver/plugins/builtin/{camera,mediapipe_gesture,emg_hand_state}/`
- Test: `tests/plugins/test_builtin_plugins.py`

**Interfaces:**
- Consumes: camera frame and EXG streams plus session hooks.
- Produces: MJPEG-ready frames and plugin-specific prediction CSV output.

- [ ] Write tests using fake capture/recognizers/models for lifecycle, dependencies, timestamps, sample-gap reset, and output files.
- [ ] Run and verify failures.
- [ ] Adapt existing camera/MediaPipe/model logic behind plugin contracts with lazy heavy imports.
- [ ] Run plugin and legacy model behavior tests.
- [ ] Commit `feat: add camera and detector plugins`.

### Task 6: Versioned API and instrument dashboard

**Files:**
- Create: `src/emg_receiver/web/`, `src/emg_receiver/app.py`, `src/emg_receiver/cli.py`
- Test: `tests/web/test_api.py`, `tests/web/test_static_ui.py`

**Interfaces:**
- Consumes: receiver, plugin manager, session manager, waveform and camera preview state.
- Produces: `/api/v1` REST, `/api/v1/events`, MJPEG, static dashboard, and `emg-receiver` CLI.

- [ ] Write API tests for state transitions, recording lock responses, WebSocket envelopes, Host/Origin rejection, and preview lifecycle; add static assertions for required UI regions and prohibited visual effects.
- [ ] Run and verify failures.
- [ ] Implement FastAPI lifespan/routes/security middleware and the dark desktop-first dashboard.
- [ ] Run API/UI tests and launch a no-hardware smoke server.
- [ ] Commit `feat: add localhost control dashboard`.

### Task 7: Platform adapters, migration, and documentation

**Files:**
- Create/Modify: root `Makefile`, `README.md`, platform/config helpers and tests
- Delete after verification: legacy executable directories, especially `exg_program/`

**Interfaces:**
- Consumes: CLI and settings from Task 6.
- Produces: WSL USBIP helpers, macOS permission guidance, install extras, unified test command, and operator docs.

- [ ] Write platform/config tests for WSL `/dev/video0`, macOS camera index 0, permission messages, and name-based BLE identity.
- [ ] Run and verify failures.
- [ ] Implement adapters, dependency extras, Make targets, README, and hardware smoke checklist.
- [ ] Migrate remaining reusable tests/assets, remove superseded entrypoints, then remove authorized `exg_program/` code/data.
- [ ] Run the full suite, compile/import checks, and no-hardware server smoke test.
- [ ] Commit `refactor: complete cross-platform localhost migration`.

