# Live / Session Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an in-page Session Review mode with timestamp-aligned recordings, pose state/onset timelines, and independently selectable registry-backed model timelines without changing Live acquisition or recording behavior.

**Architecture:** A read-only `ReviewService` owns finalized-session discovery, timestamp-aligned data loading, registry model discovery, and cached offline inference. A separate live model runtime consumes the existing EXG event stream but never participates in recording. The browser keeps the existing Live controllers running, switches one shared visualization surface between live and review clocks, and maps video media time through `frames.csv` timestamps.

**Tech Stack:** FastAPI, NumPy/SciPy preprocessing, existing NPZ `NumpyModel`, browser ES modules/canvas, Python pytest, Node test runner.

**Spec:** User-provided “Live／Session Review 分頁與模型時間線實作計畫” in the 2026-10-07 conversation, with its model-artifact section superseded by `docs/superpowers/plans/2026-10-07-demo-model-artifact-registry.md`.

## Global Constraints

- Keep the only page at `GET /`; tabs must not navigate or reload.
- Switching tabs must not mutate or interrupt BLE, recording, or existing Live plugins.
- Do not modify `reference/exg_program2/`, `SessionManager` schema, recording format, pose thresholds, model decisions, or EXG preprocessing logic.
- Use actual directory names as session keys and only list finalized `completed`/`interrupted` sessions that contain camera video.
- Align camera, EXG, plugins, overlays, pose labels, and models with `timestamp_ns`.
- Review exposes recorded CH1–CH4 only; ACC remains Live-only.
- Model discovery accepts only checksum-verified complete registry runs and creates one independent module per run/architecture. It must not scan mutable root NPZ files.
- Live and replay inference use the artifact's own window size, threshold and cooldown with the existing causal/preprocessing and NumPy inference logic.
- Model modules are never recording participants and never create session CSV output.

## Review Focus

- A finalized directory with malformed metadata, missing CSV, or missing video is omitted or rejected without exposing files outside `sessions_root`; Task 1 tests this.
- Camera timestamps with irregular frame gaps still map seek/playback to nearest recorded frame and preserve pause state; Task 4 tests this.
- A corrupted or partial model run never appears in the model API and cannot be enabled; Task 2 tests this.
- Repeated model enable/disable and repeat session requests reuse cached replay and do not create duplicate Live subscriptions; Task 2 tests this.
- UNKNOWN pose frames and exactly 135° knees preserve existing boundary semantics while only valid SITTING→STANDING transitions receive onset markers; Task 1 tests this.

---

### Task 1: Read-only session review service and pose timeline

**Files:**
- Create: `src/emg_receiver/review.py`
- Modify: `src/emg_receiver/app.py`
- Modify: `demo_model/labels.py`
- Modify: `src/emg_receiver/plugins/builtin/mediapipe_body_state/recognizer.py`
- Test: `tests/web/test_review_api.py`
- Test: `tests/demo_model/test_labels.py`

**Interfaces:**
- Produces: `ReviewService.list_sessions()`, `ReviewService.load_session(session_key)`, `ReviewService.video_path(session_key)`, and shared pose helpers returning `SITTING`, `STANDING`, or `UNKNOWN` plus valid rise-onset timestamps.
- Consumes: existing session manifests, `exg/samples.csv`, `camera/frames.csv`, camera MP4, saved plugin CSV files, and unchanged label validity rules.

- [ ] **Step 1: Write failing API and label tests** for newest-first finalized filtering, literal `(walking)` keys, path confinement, CH1–CH4 payloads, recorded display filter, body states at `<135`, `>=135`, UNKNOWN, valid transition onset, and video response.
- [ ] **Step 2: Run the focused tests and confirm they fail** with missing review routes/service/shared helpers.
- [ ] **Step 3: Implement the service and shared pose functions** without changing threshold or transition validity logic; wire the three session endpoints into `create_app`.
- [ ] **Step 4: Run `pytest tests/web/test_review_api.py tests/demo_model/test_labels.py tests/plugins/test_mediapipe_body_state.py -q` and confirm PASS.**
- [ ] **Step 5: Commit** `feat: add timestamp aligned session review api`.

### Task 2: Registry model catalog, cached replay, and Live inference runtime

**Files:**
- Create: `src/emg_receiver/review_models.py`
- Modify: `demo_model/replay.py`
- Modify: `src/emg_receiver/app.py`
- Test: `tests/web/test_review_models.py`
- Test: `tests/demo_model/test_replay.py`

**Interfaces:**
- Consumes: `ReviewService`, `verify_run`, registry `runs/*/manifest.json`, `CausalExgPreprocessor`, `NumpyModel`, existing 20 ms hop and `detect_triggers` cooldown behavior.
- Produces: stable model IDs `<run_id>--<architecture>`, `GET /review/models`, `PUT /review/models/{model_id}/state`, `GET /review/sessions/{session_key}/models/{model_id}`, and bus events `plugin.result.sit_to_stand.<model_id>`.

- [ ] **Step 1: Write failing tests** proving all six verified artifacts are independently listed, corrupt runs are excluded, replay returns timestamped probabilities/threshold/triggers at `t+100 ms`, repeated replay is cached, Live enable is idempotent, and model modules do not enter recording participants.
- [ ] **Step 2: Run focused tests and confirm failure** before implementation.
- [ ] **Step 3: Extend replay with one reusable timestamped prediction function** that preserves model window, preprocessing, hop, threshold, and cooldown.
- [ ] **Step 4: Implement `ReviewModelService` and lifecycle-managed live subscriptions**; publish the specified event fields and expose APIs without touching plugin/session state.
- [ ] **Step 5: Run `pytest tests/web/test_review_models.py tests/demo_model/test_replay.py -q` and confirm PASS.**
- [ ] **Step 6: Commit** `feat: expose registry models for live and review`.

### Task 3: Shared clock-aware waveform and timeline renderers

**Files:**
- Modify: `src/emg_receiver/web/static/waveform_renderer.js`
- Modify: `src/emg_receiver/web/static/plugin_chart.js`
- Create: `src/emg_receiver/web/static/review_timeline.js`
- Test: `tests/web/test_waveform_renderer.mjs`
- Test: `tests/web/test_plugin_chart.mjs`
- Create: `tests/web/test_review_timeline.mjs`

**Interfaces:**
- Produces: renderer mode/playhead methods that render Live `-5..0 s` or Review `-2.5..+2.5 s`, clock-aware plugin charts, model probability/threshold/trigger timelines, and pure nearest-frame/media-time mapping helpers.
- Consumes: existing waveform store/renderer and visualization contract without duplicating canvas markup.

- [ ] **Step 1: Add failing Node tests** for both time ranges, review playhead updates, clock injection, model trigger position, nearest-frame seek, playback-rate correction, and empty/irregular frame inputs.
- [ ] **Step 2: Run those Node tests and confirm failure.**
- [ ] **Step 3: Add the minimal clock/range interfaces and pure review timeline helpers**, keeping existing Live defaults byte-for-byte compatible at their public boundary.
- [ ] **Step 4: Run `node --test tests/web/test_waveform_renderer.mjs tests/web/test_plugin_chart.mjs tests/web/test_review_timeline.mjs` and confirm PASS.**
- [ ] **Step 5: Commit** `feat: make dashboard renderers review clock aware`.

### Task 4: Tabs, review playback, shared camera overlay, and model module rows

**Files:**
- Modify: `src/emg_receiver/web/static/index.html`
- Modify: `src/emg_receiver/web/static/style.css`
- Modify: `src/emg_receiver/web/static/app.js`
- Create: `src/emg_receiver/web/static/review_controller.js`
- Modify: `src/emg_receiver/web/static/camera_overlay.js`
- Test: `tests/web/test_review_controller.mjs`
- Modify: `tests/web/test_static_ui.py`

**Interfaces:**
- Consumes: Tasks 1–3 APIs, frame mapping, renderer clocks, the existing plugin visualization host, and one shared overlay canvas.
- Produces: accessible LIVE/SESSION REVIEW tabs, persistent review selection/playhead/pause state, real-time slider and ±5-second controls, muted autoplay, session camera/landmarks, 135° timeline, and independent model rows.

- [ ] **Step 1: Write failing DOM/controller and static-contract tests** for tab active/keyboard behavior, no mutation API calls on tab switch, latest-session autoplay, leave-review pause/return position, controls preserving play state, CH1–CH4/no ACC, shared overlay, fixed body timeline, and simultaneous model toggles.
- [ ] **Step 2: Run focused Python and Node tests and confirm failure.**
- [ ] **Step 3: Implement tabs and `ReviewController`** while leaving the existing Live websocket, BLE, recorder, plugin host, and camera controller mounted and active.
- [ ] **Step 4: Implement review video synchronization and overlays** using nearest camera timestamp and corrected playback rate; switch the shared camera surface between MJPEG and MP4.
- [ ] **Step 5: Feed recorded data into shared waveform/plugin renderers and add body/model timelines**; cache enabled model results client-side as well as server-side.
- [ ] **Step 6: Run `pytest tests/web/test_static_ui.py tests/web/test_review_api.py tests/web/test_review_models.py -q` and `node --test tests/web/*.mjs`; confirm PASS.**
- [ ] **Step 7: Commit** `feat: add live and session review dashboard tabs`.

### Task 5: Full regression verification and documentation

**Files:**
- Modify: `README.md`
- Modify: `demo_model/README.md`

**Interfaces:**
- Consumes: the completed session review/model system.
- Produces: operator documentation and final regression evidence.

- [ ] **Step 1: Document review selection/playback, registry model IDs, independent enablement, cache behavior, and the fact that replay is not held-out evaluation.**
- [ ] **Step 2: Run `pytest -q` and confirm the complete Python suite passes.**
- [ ] **Step 3: Run `node --test tests/web/*.mjs` and confirm the complete browser-module suite passes.**
- [ ] **Step 4: Run registry verification over every listed run/model and confirm no checksum failures.**
- [ ] **Step 5: Commit** `docs: explain session review and model timelines`.
