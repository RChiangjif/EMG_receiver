# Plugin Visualizations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let each running detector plugin mount and remove its own live visualization below the four EXG plots through the existing `frontend_module` manifest field.

**Architecture:** `PluginManager` resolves a manifest-declared frontend file inside the plugin directory and FastAPI exposes it through a fixed endpoint. A generic browser-side `PluginVisualizationHost` reconciles plugin state with dynamically imported ES modules and routes declared `produces` events; focused plugin modules build on one shared categorical timeline renderer.

**Tech Stack:** Python 3.10+, FastAPI, browser-native ES modules, Canvas 2D, `unittest`, Node.js built-in test runner.

**Spec:** `docs/superpowers/specs/2026-10-05-plugin-visualization-interface-design.md`

## Global Constraints

- Work directly in `/home/ray/proj/EMG_receiver`; do not create or use a worktree.
- Do not commit or push. The user will explicitly request a commit after manual review.
- Preserve the existing four CH1–CH4 canvases and the desktop `minmax(0, 1fr) minmax(0, 1fr)` layout.
- Keep camera preview and MediaPipe landmark overlay behavior unchanged; camera has no visualization module in this release.
- A visualization failure must not affect BLE, waveform, time sync, recording, backend plugin state, or another frontend module.
- Use only browser-native modules and APIs; do not add an npm runtime dependency or build step.
- Keep all dynamic frontend paths inside their declaring plugin directory.

## Review Focus

- A manifest containing an absolute path, `..`, a symlink escape, or an empty module path must never expose a file outside its plugin directory; Task 1 tests each input.
- A plugin disabled while its dynamic import is pending must not mount a stale panel; Task 2 includes a deferred-import race test.
- Repeated 500 ms state snapshots must not recreate a running visualization or lose its history; Task 2 checks factory call count and instance identity.
- One module throwing or rejecting from `onEvent` or `destroy` must not prevent dispatch or cleanup for other modules; Task 2 tests both failure paths.
- Out-of-order or malformed timestamps and labels must not grow history indefinitely or produce invalid drawing coordinates; Task 3 tests normalization, ordering, and five-second trimming.

---

### Task 1: Safely expose manifest-declared frontend modules

**Files:**
- Modify: `src/emg_receiver/plugins/base.py`
- Modify: `src/emg_receiver/plugins/manager.py`
- Modify: `src/emg_receiver/app.py`
- Modify: `src/emg_receiver/plugins/builtin/emg_hand_state/manifest.yaml`
- Modify: `src/emg_receiver/plugins/builtin/mediapipe_gesture/manifest.yaml`
- Modify: `pyproject.toml`
- Test: `tests/plugins/test_manager.py`
- Test: `tests/web/test_api.py`

**Interfaces:**
- Consumes: existing `PluginManifest.frontend_module`, `PluginManager.status(plugin_id)`, and `PluginStatus.as_dict()`.
- Produces: `PluginManager.frontend_path(plugin_id: str) -> Path | None` and `GET /api/v1/plugins/{plugin_id}/frontend.js`.

- [ ] **Step 1: Write failing manifest and resolver tests**

Extend the `write_plugin(...)` fixture with an optional `frontend_module` value. Add tests asserting that:

- a manifest value `frontend.js` is preserved by `PluginStatus.as_dict()` and resolves to the existing file;
- no declaration returns `None`;
- an empty string is rejected during manifest parsing;
- absolute paths, `../outside.js`, and a symlink resolving outside the plugin directory raise `ValueError` from `frontend_path()`;
- a declared missing file raises `FileNotFoundError`.

- [ ] **Step 2: Run the resolver tests and confirm the red state**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.plugins.test_manager -v`

Expected: FAIL because `frontend_path()` and stricter module validation do not exist.

- [ ] **Step 3: Implement manifest validation and `frontend_path()`**

In `PluginManifest.from_mapping(...)`, accept only `None` or a non-empty trimmed string for `frontend_module`. In `PluginManager`, add:

```python
def frontend_path(self, plugin_id: str) -> Path | None:
    ...
```

Resolve the declared file and plugin directory with `Path.resolve()`, require the file to remain under the directory with `is_relative_to()`, and require `is_file()`. Preserve `KeyError` for unknown plugins, return `None` for an undeclared frontend, use `ValueError` for unsafe paths, and `FileNotFoundError` for a safe missing target.

- [ ] **Step 4: Run the resolver tests and confirm they pass**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.plugins.test_manager -v`

Expected: PASS.

- [ ] **Step 5: Write failing API route tests**

Use a real temporary `PluginManager` in `tests/web/test_api.py`. Assert that the endpoint:

- returns the exact declared JavaScript, a JavaScript `content-type`, and `Cache-Control: no-store`;
- returns 404 for an unknown plugin, an undeclared frontend, and a declared missing file;
- returns 404 without leaking the target path for an unsafe declaration.

- [ ] **Step 6: Run the API tests and confirm the red state**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.web.test_api -v`

Expected: FAIL with 404 for the not-yet-defined successful route.

- [ ] **Step 7: Add the fixed FastAPI module endpoint**

Add `GET /api/v1/plugins/{plugin_id}/frontend.js` to `create_app()`. Call `services.plugins.frontend_path(plugin_id)`, map all unknown, undeclared, missing, and unsafe cases to a generic 404, and return `FileResponse(path, media_type="text/javascript", headers={"Cache-Control": "no-store"})`.

- [ ] **Step 8: Declare and package the two built-in frontends**

Set `frontend_module: frontend.js` in the `emg_hand_state` and `mediapipe_gesture` manifests only. Add `plugins/builtin/*/*.js` to `tool.setuptools.package-data` so editable and built distributions include the declared files. The actual files are created in Task 4.

- [ ] **Step 9: Verify the backend contract**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.plugins.test_manager tests.web.test_api -v`

Expected: PASS.

### Task 2: Add the generic visualization lifecycle and event router

**Files:**
- Create: `src/emg_receiver/web/static/plugin_visualizations.js`
- Create: `tests/web/test_plugin_visualizations.mjs`
- Modify: `src/emg_receiver/web/static/index.html`
- Modify: `src/emg_receiver/web/static/app.js`
- Modify: `src/emg_receiver/web/static/style.css`
- Modify: `tests/web/test_static_ui.py`

**Interfaces:**
- Consumes: plugin state objects containing `id`, `name`, `state`, `produces`, and `frontend_module`; frontend modules exporting `createVisualization({root, plugin})`.
- Produces: `PluginVisualizationHost` with `reconcile(plugins: object[]): Promise<void>`, `dispatch(event: object): void`, and `destroyAll(): Promise<void>`.

- [ ] **Step 1: Write failing lifecycle tests with a minimal fake DOM**

In the Node test file, inject a fake container and `importer`. Cover these exact behaviors:

- one `running` plugin with a frontend declaration mounts once across two `reconcile()` calls;
- panels follow input plugin order and a plugin without `frontend_module` creates no panel;
- `dispatch()` sends only event types listed in each plugin's `produces` array, including delivery to two plugins declaring the same type;
- events arriving during a deferred import retain only the latest matching event and replay it after mount;
- disable and removal each call `destroy()` once and remove the panel;
- disable before a deferred import resolves discards and destroys the stale instance;
- rejected import, invalid factory, rejected `onEvent`, and throwing `destroy` produce a single panel-local error and do not interrupt a healthy plugin.

- [ ] **Step 2: Run the Node tests and confirm the red state**

Run: `node --experimental-default-type=module --test tests/web/test_plugin_visualizations.mjs`

Expected: FAIL because `plugin_visualizations.js` does not exist.

- [ ] **Step 3: Implement `PluginVisualizationHost`**

Export:

```js
export class PluginVisualizationHost {
  constructor({ container, importer, moduleUrl, logger } = {}) {}
  async reconcile(plugins) {}
  dispatch(event) {}
  async destroyAll() {}
}
```

Default `importer` to dynamic `import()`, default `moduleUrl(pluginId)` to `/api/v1/plugins/${encodeURIComponent(pluginId)}/frontend.js`, and key records by plugin ID. Each record owns its panel root, declared event set, generation token, latest buffered event, instance, and single error element. Contain sync errors and promise rejections. Reorder existing roots without remounting, and invalidate the generation before teardown so pending imports cannot mount.

- [ ] **Step 4: Run the lifecycle tests and confirm they pass**

Run: `node --experimental-default-type=module --test tests/web/test_plugin_visualizations.mjs`

Expected: PASS.

- [ ] **Step 5: Write failing dashboard integration tests**

In `tests/web/test_static_ui.py`, assert:

- `plugin-visualizations` occurs after the fourth waveform canvas and before `warmup` in HTML;
- `app.js` imports and constructs `PluginVisualizationHost`;
- `render()` reconciles `next.plugins`;
- every parsed WebSocket envelope is passed to `dispatch()` before existing camera/MediaPipe special handling;
- CSS keeps the two equal columns and constrains visualization canvases to the left panel width.

- [ ] **Step 6: Run the dashboard tests and confirm the red state**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.web.test_static_ui -v`

Expected: FAIL because the host and integration are absent.

- [ ] **Step 7: Integrate the host into the existing dashboard**

Add `<div id="plugin-visualizations" class="plugin-visualizations"></div>` after `.waveform-grid` and before `#warmup`. Construct one host in `app.js`, call `void pluginVisualizations.reconcile(next.plugins)` from `render()`, and call `pluginVisualizations.dispatch(event)` for every valid WebSocket event before the existing hardcoded camera status and hand-overlay branches. Ignore malformed JSON/envelopes without killing reconnect behavior.

- [ ] **Step 8: Add bounded shared panel styles**

Style the host and `.plugin-visualization` panels as full-width children of the left column with `min-width: 0`, `max-width: 100%`, and overflow containment. Do not change the equal desktop grid or four waveform canvas rules.

- [ ] **Step 9: Verify lifecycle and dashboard integration**

Run: `node --experimental-default-type=module --test tests/web/test_plugin_visualizations.mjs`

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.web.test_static_ui -v`

Expected: both PASS.

### Task 3: Build the reusable five-second categorical timeline

**Files:**
- Create: `src/emg_receiver/web/static/plugin_chart.js`
- Create: `tests/web/test_plugin_chart.mjs`
- Modify: `src/emg_receiver/web/static/style.css`

**Interfaces:**
- Consumes: normalized `{timestampMs: number, label: string, confidence: number | null}` predictions.
- Produces: `normalizePrediction(...)`, `appendTimelineSample(...)`, `colorForLabel(...)`, and `createCategoricalTimeline({root, title, palette})` returning `{update(prediction), destroy()}`.

- [ ] **Step 1: Write failing pure transformation tests**

Test that:

- nanosecond envelope timestamps become finite millisecond values;
- blank labels and non-finite timestamps normalize to `UNKNOWN` and a supplied current time;
- confidence is retained only when finite and clamped to `0..1`;
- appending a sample sorts out-of-order input, replaces an equal timestamp, and retains only samples at or after `latestTimestampMs - 5000`;
- repeated calls never mutate the input array;
- `PAPER`, `STONE`, and `UNKNOWN` map to `#4D96FF`, `#FF9F43`, and `#6B7280`; arbitrary gesture labels receive a stable color.

- [ ] **Step 2: Run the chart tests and confirm the red state**

Run: `node --experimental-default-type=module --test tests/web/test_plugin_chart.mjs`

Expected: FAIL because `plugin_chart.js` does not exist.

- [ ] **Step 3: Implement the pure timeline helpers**

Export these signatures:

```js
export function normalizePrediction({ timestampNs, label, confidence, nowMs = Date.now() }) {}
export function appendTimelineSample(samples, sample, windowMs = 5000) {}
export function colorForLabel(label, palette = {}) {}
```

Use the newest timestamp in the sorted result as the trimming anchor, not arrival order. Normalize case for palette lookup while retaining an uppercase display label.

- [ ] **Step 4: Run the pure tests and confirm they pass**

Run: `node --experimental-default-type=module --test tests/web/test_plugin_chart.mjs`

Expected: PASS.

- [ ] **Step 5: Add failing renderer cleanup and resize tests**

Using fake canvas/context, `ResizeObserver`, and root objects, assert that `createCategoricalTimeline(...)`:

- creates current-label, confidence, legend, and canvas elements inside only the supplied root;
- draws retained samples as adjacent colored bands over a five-second axis;
- redraws on resize without clearing its samples;
- updates one legend entry per observed category;
- `destroy()` disconnects the observer and prevents further redraws.

- [ ] **Step 6: Implement `createCategoricalTimeline(...)`**

Create a high-DPI Canvas 2D timeline with fixed five-second extent, current label/confidence text, and a compact dynamic legend. Keep samples private to the returned instance. Use `ResizeObserver` when available and a window resize listener fallback; remove whichever resource was installed in `destroy()`.

- [ ] **Step 7: Add shared visualization styles and verify**

Add generic `.plugin-chart-*` rules for title, current value, confidence, legend, and a `width: 100%` bounded canvas. Keep the existing dark technical visual language and add no animation, gradient, glow, or backdrop filter.

Run: `node --experimental-default-type=module --test tests/web/test_plugin_chart.mjs`

Expected: PASS.

### Task 4: Add built-in hand-state and gesture frontends

**Files:**
- Create: `src/emg_receiver/plugins/builtin/emg_hand_state/frontend.js`
- Create: `src/emg_receiver/plugins/builtin/mediapipe_gesture/frontend.js`
- Modify: `tests/web/test_static_ui.py`

**Interfaces:**
- Consumes: `createCategoricalTimeline(...)`, `plugin.result.emg_hand_state`, and `plugin.result.mediapipe_gesture` envelopes.
- Produces: each file exports `createVisualization({root, plugin}) -> {onEvent(event), destroy()}`.

- [ ] **Step 1: Write failing built-in module contract tests**

Extend `tests/web/test_static_ui.py` to read both manifests and frontend sources and assert:

- only the two detector manifests declare `frontend_module: frontend.js`; camera does not;
- both modules export `createVisualization`, import `/static/plugin_chart.js`, and return `onEvent` plus `destroy`;
- the hand-state module accepts only `plugin.result.emg_hand_state`, passes `payload.state` and `payload.confidence`, and supplies the exact PAPER/STONE/UNKNOWN palette;
- the MediaPipe module accepts only `plugin.result.mediapipe_gesture`, maps `hand_detected: false` to `UNKNOWN`, and passes gesture/confidence otherwise.

- [ ] **Step 2: Run the contract tests and confirm the red state**

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.web.test_static_ui -v`

Expected: FAIL because the frontend files do not exist.

- [ ] **Step 3: Implement the hand-state visualization module**

Export only the required factory. Create a chart titled from `plugin.name`, use the legacy palette `PAPER: #4D96FF`, `STONE: #FF9F43`, `UNKNOWN: #6B7280`, and derive timestamp from `event.timestamp_ns`. Ignore all non-hand-state events.

- [ ] **Step 4: Implement the MediaPipe visualization module**

Export the same factory shape. Use `UNKNOWN` when no hand is detected, otherwise normalize `payload.gesture`; forward confidence and event timestamp to the shared chart. Ignore status and unrelated events. Leave the existing landmark overlay handling in `app.js` intact.

- [ ] **Step 5: Verify JavaScript syntax and built-in contracts**

Run: `node --experimental-default-type=module --check src/emg_receiver/plugins/builtin/emg_hand_state/frontend.js`

Run: `node --experimental-default-type=module --check src/emg_receiver/plugins/builtin/mediapipe_gesture/frontend.js`

Run: `PYTHONPATH=src:. .venv/bin/python -m unittest tests.web.test_static_ui -v`

Expected: all PASS.

- [ ] **Step 6: Run the complete automated verification**

Run: `node --experimental-default-type=module --test tests/web/test_plugin_visualizations.mjs tests/web/test_plugin_chart.mjs`

Run: `make test`

Run: `git diff --check`

Expected: all Node tests pass, the complete Python suite passes, and `git diff --check` prints no errors.

- [ ] **Step 7: Perform the localhost browser smoke test**

Run the existing server command without committing. Confirm manually that:

1. CH1–CH4 remain visible in four canvases and the right column stays onscreen.
2. Enabling EXG Paper / Stone adds one timeline below CH4 and disabling removes it.
3. Enabling MediaPipe adds a second timeline; both can coexist and continue updating.
4. Camera preview and landmark overlay still work without a camera timeline.
5. A frontend error remains panel-local and does not stop recording or live waveform updates.

Record any hardware-only limitation in the handoff instead of claiming it was tested.
