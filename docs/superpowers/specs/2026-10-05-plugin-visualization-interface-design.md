# Plugin Visualization Interface Design

## Intent

Add an extensible visualization area below the four always-visible EXG channel
plots. When an optional module is running, its own frontend ES module may mount
a live graph in that area. Disabling or failing the module removes its graph
without affecting BLE acquisition, EXG rendering, recording, or other modules.

The first visualizations reproduce the useful behavior of the legacy
`paper_stone` view for `emg_hand_state` and provide the same style of recent
history for `mediapipe_gesture`. The camera plugin keeps its existing preview
behavior and does not add a graph now, while retaining the same extension point
for a future frontend.

## Scope and Layout

The existing desktop dashboard remains a two-column layout. The left waveform
column must remain bounded to half of the available width and must never push
the controls in the right column off-screen. Its fixed waveform section keeps
four separate canvases, one each for CH1 through CH4.

A `plugin-visualizations` host is inserted immediately below the four channel
plots and above the waveform warm-up notice. Every running plugin with a
configured frontend module receives one panel in this host. Panels stack
vertically in stable plugin-list order and stay within the width of the left
column. A plugin without a frontend module does not receive an empty panel.

The visualization host is independent from the camera preview. In particular,
the camera plugin is allowed to keep using the existing preview element even
though it does not declare a visualization module in this release.

## Manifest and Server Contract

The existing optional `frontend_module` field in `PluginManifest` becomes an
active contract. It contains a path relative to the plugin directory, for
example:

```yaml
frontend_module: frontend.js
```

The aggregate plugin state continues to expose this value so the browser can
decide whether a running plugin needs a visualization. Discovery remains
side-effect free and does not import JavaScript.

FastAPI serves a configured module at:

```text
GET /api/v1/plugins/{plugin_id}/frontend.js
```

The endpoint resolves only the module declared by that plugin's discovered
manifest. It must reject unknown plugin IDs, plugins without a frontend module,
missing or non-file targets, and any resolved target outside the plugin's own
directory. Client-supplied filesystem paths are never accepted. The response
uses a JavaScript media type and disables stale caching during local
development so changing a module and restarting the server is predictable.

The server does not bundle, rewrite, or execute plugin JavaScript. Plugin
frontend files therefore use browser-native ES modules and may import only
browser APIs or stable shared modules served by the application.

## Frontend Module Contract

Each plugin frontend exports exactly one required factory:

```js
export function createVisualization({ root, plugin }) {
  return {
    onEvent(event) {},
    destroy() {},
  };
}
```

`root` is an empty element owned by that plugin. `plugin` is the latest plugin
state object from `/api/v1/state`. The factory builds its panel contents inside
`root` and returns a visualization instance.

The instance contract is:

- `onEvent(event)` accepts the normal WebSocket event envelope. It may ignore
  events it does not understand. It must not mutate the event object.
- `destroy()` removes listeners, observers, timers, and other resources owned
  by the instance. The host removes `root` after this call.
- Both methods may be synchronous or return a promise. The host contains
  rejections and reports them only in that plugin's panel.

Plugins must render only inside their assigned `root`. They may not query or
modify the waveform canvases, the right-side controls, or another plugin's
panel. Shared chart helpers provide high-DPI canvas sizing, resize handling,
time-axis mapping, categorical-band drawing, legends, and cleanup. They do not
hold plugin-specific state.

## Visualization Lifecycle

The browser keeps a registry keyed by plugin ID. Repeated state polling must
not remount an already-running visualization.

The lifecycle is:

1. A plugin enters `running` and has `frontend_module` configured.
2. The host creates its root and dynamically imports the fixed API endpoint.
3. The host validates `createVisualization`, invokes it once, and stores the
   returned instance.
4. Matching live events are passed to `onEvent`.
5. When the plugin leaves `running`, loses its frontend declaration, or is no
   longer present, the host calls `destroy` and removes its panel.

Dynamic import is asynchronous, so every mount has a generation token. If the
plugin is disabled, errors, or is re-enabled while an earlier import is still
pending, the stale result is discarded and cleaned up rather than mounted.
Only one live instance may exist for a plugin ID.

While a module is loading, the host retains only that plugin's latest relevant
event. Once the instance mounts, the event is replayed so the panel does not
remain blank until the next prediction. This is intentionally a single-value
buffer; the live dashboard must not accumulate latency.

## Event Routing

The existing WebSocket remains the only live transport. Plugin result events
must be included in the server's browser-visible event stream. The host derives
each plugin's accepted event types from the manifest's `produces` list already
present in plugin state and dispatches an event only to matching running
plugins.

This routing avoids hardcoded plugin IDs in the dashboard. If two plugins
declare the same produced event type, both receive it. Core waveform and camera
preview handling remain independent of the plugin visualization registry.

An event sent during module loading replaces the prior buffered event for that
plugin. Events received after disable are ignored. Malformed envelopes are
ignored without interrupting other event handling.

## Built-in Visualizations

### EMG Hand State

`emg_hand_state/frontend.js` consumes
`plugin.result.emg_hand_state`. Its panel shows:

- the current `PAPER`, `STONE`, or unknown state;
- the current confidence when supplied by the backend;
- a rolling five-second categorical timeline;
- a compact legend using the legacy visual distinction: PAPER blue, STONE
  orange, and unknown gray.

The timeline advances using each event envelope's timestamp. Samples are drawn
as contiguous categorical bands rather than interpolated numeric lines. Old
samples outside the five-second window are discarded. The canvas redraws on
resize without resetting retained history.

### MediaPipe Gesture

`mediapipe_gesture/frontend.js` consumes
`plugin.result.mediapipe_gesture`. Its panel shows the current gesture label,
confidence when supplied, and a rolling five-second categorical timeline.
Gesture labels receive stable colors for the life of the instance, with an
unknown/no-gesture category rendered gray. Its layout, timing, resize behavior,
and cleanup follow the same shared chart interface as the EMG hand-state panel.

### Camera and Future Plugins

The camera manifest does not declare `frontend_module` in this release, so no
extra camera graph is created. Adding one later requires only a manifest entry
and a module implementing the same factory contract.

A future detector follows the same path: declare its produced events and
frontend module, emit ordinary plugin events, and implement its visualization
without editing the dashboard's central event switch or HTML structure.

## Failure Isolation

A frontend import, validation, construction, event, or drawing failure is a UI
failure only. It must not change backend plugin state or stop acquisition,
recording, BLE reconnection, or another visualization.

The affected panel displays a compact error message containing the plugin name
and a useful local diagnostic. Repeated event failures are rate-limited or
collapsed so the browser console and DOM do not grow without bound. A later
disable removes the failed panel; a later enable attempts a fresh import and
mount.

Backend plugin errors follow the normal plugin-state behavior. Their existing
visualizations are destroyed when state is no longer `running`.

## Verification

Automated tests cover:

- manifest parsing and state serialization of `frontend_module`;
- successful serving of a declared module with the correct media type;
- rejection of unknown, undeclared, missing, and out-of-plugin-directory
  module targets;
- one-time mounting across repeated state polls;
- dispatch based on `produces`, including shared event types;
- latest-event replay after asynchronous loading;
- cleanup on disable, error, removal, and enable/disable races;
- isolation of import, factory, event-handler, and destroy failures;
- five-second history trimming and categorical timeline transformation;
- presence and ordering of the visualization host below all four EXG canvases;
- preservation of the bounded two-column desktop layout.

Verification also includes the full Python test suite, JavaScript syntax checks,
and a browser smoke test enabling and disabling both built-in detector plugins.

## Acceptance Criteria

- CH1 through CH4 remain simultaneously visible as four distinct graphs and
  the waveform column stays within the left half of the desktop dashboard.
- Enabling `emg_hand_state` adds its current state and five-second PAPER/STONE
  timeline below the channel graphs; disabling it removes the panel.
- Enabling `mediapipe_gesture` independently adds its gesture timeline; both
  panels can coexist and update without interfering with each other.
- Camera continues to work without creating a visualization panel.
- A newly added plugin can supply a visualization through only its manifest,
  backend-produced event declarations, and frontend module, with no central UI
  plugin-specific branch.
- Optional visualization failures never interrupt required connection,
  waveform, time synchronization, or recording behavior.
