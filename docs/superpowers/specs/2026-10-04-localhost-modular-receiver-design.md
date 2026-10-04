# Localhost Modular EMG Receiver Design

## Intent

Replace the coupled Tkinter/OpenCV applications with one loopback-only web
application. BLE connection, TS01 decoding, device/host time synchronization,
waveform display, and EXG recording are the required core. Camera capture,
MediaPipe gestures, the EXG paper/stone predictor, and future detectors are
runtime-selectable Python plugins.

The application is a single-user research instrument for WSL2 and Apple
Silicon macOS. It must keep raw acquisition and recording independent from UI
refresh rates and optional inference failures.

## Architecture

The Python 3.11 package is split into connection, protocol, time sync,
waveform, recording, plugin runtime, and web API units. A bounded in-process
event bus carries decoded EXG batches, camera frames, and plugin results.
Lossy live consumers receive the newest data without building latency;
recording uses a lossless bounded path and fails a session explicitly on
overflow.

`ConnectionService` owns the one Bleak connection and reconnect loop. It
passes byte fragments to the existing tested `NUSStreamParser` and publishes
decoded `ExgBatch` values after tick expansion. `TimeSyncService` owns SY01 /
SR01 exchanges and produces provisional live mappings plus the final fit.
`WaveformService` owns the ten-second buffer and display-only filter.

`PluginManager` discovers local trusted plugins from manifest files at server
startup. Enabling a plugin starts its dependencies; a provider cannot stop
while a consumer is running. Multiple detector plugins may run together.
Plugin membership and relevant settings are locked for an active recording.
The first release runs plugins inside the server process but keeps the runner
boundary replaceable.

## Plugin Contract

Each plugin directory contains `manifest.yaml` and `plugin.py`. Its manifest
declares id, display name, version, dependencies, consumed and produced
streams, recording support, a settings schema, and an optional frontend ES
module. Discovery never imports plugin code; enable performs the lazy import.
New source code requires a server restart to be discovered.

Plugins implement async `start(context)`, `stop()`, `on_session_start(session)`,
and `on_session_stop(session)`. Runtime states are `disabled`, `loading`,
`running`, `stopping`, and `error`. A failed optional plugin is isolated,
reported in the UI, and added to the active session warnings without stopping
EXG capture.

Built-ins are:

- `camera`: OpenCV capture, raw MP4 recording, per-frame epoch timestamps, and
  an MJPEG preview.
- `mediapipe_gesture`: consumes camera frames and records gesture, confidence,
  handedness, position, and landmarks.
- `emg_hand_state`: consumes the shared TS01 CH1 stream and reuses the current
  paper/stone feature extractor and model without opening a second BLE link.

## Recording

Start is allowed only when a compatible TS01 stream, initial clock sync, and
ten-second waveform warm-up are ready. It creates one session, snapshots
settings/plugins, and starts all enabled recording participants transactionally.
Start failure rolls every participant back. Plugin toggles and recording-
relevant settings are disabled until Stop completes.

Schema v1 is:

```text
sessions/<session-id>/
  session.json
  events.ndjson
  exg/samples.csv
  exg/time_sync.json
  camera/video.mp4
  camera/frames.csv
  plugins/<plugin-id>/...
```

The EXG CSV contains final epoch nanoseconds, expanded device tick, sample
counter, and the configured channels. Clock observations, fit, skew, and
quality live in JSON. Files use temporary names and atomic replacement on
successful finalization. BLE loss stops the session and marks it
`interrupted`; available sync observations are still used to finalize data.
Recorder queue overflow stops the session rather than silently losing samples.

No legacy session migration is performed.

## Web Contract

FastAPI serves static HTML/CSS/ES modules and JSON under `/api/v1`. REST owns
commands and WebSocket `/api/v1/events` owns live events. Every event has
`type`, `timestamp_ns`, `source`, and `payload`. The camera preview is a
separate MJPEG endpoint. The server binds to `127.0.0.1` and rejects non-
loopback Host headers and foreign Origins.

REST resources cover aggregate state, BLE device scan/connect/disconnect,
plugins, settings, session start/stop, and camera preview. The default BLE
device auto-connects by advertised name; users can scan and select another
device. Core status, session controls, waveform, plugin controls/results, and
camera preview share one desktop-first dashboard.

The visual language is a dark technical instrument: near-black surfaces,
thin dividers, compact square panels, tabular numbers, restrained status
colors, no gradients/glow/glass/floating-card effects, and no decorative
motion. Necessary state motion honors `prefers-reduced-motion`.

## Platforms and Migration

WSL2 keeps explicit USBIP helper commands and `/dev/video0` defaults. macOS
uses Bleak/CoreBluetooth and OpenCV camera index 0, with actionable Bluetooth
and Camera privacy guidance. Device identity is retained by advertised name;
the scanned `BLEDevice` object is passed to Bleak so macOS UUID addresses are
not treated as portable MAC addresses.

Reusable code and tests move from `exg_program2`, `mediapipe`, and
`paper_stone_predict` into the package. Old entrypoints are removed after the
new command replaces them. The entire `exg_program` directory, including its
ignored local `data/session01-05` recordings, is intentionally deleted. Other
existing sessions, root recordings, and firmware sources are untouched.

## Acceptance

- One command starts the loopback dashboard on WSL2 and macOS.
- BLE reconnect, initial/background/final sync, ten-second warm-up, live
  waveform, and session Start/Stop work without an optional plugin.
- Camera, MediaPipe, and paper/stone can be enabled independently according to
  dependencies; multiple detectors can run concurrently.
- Recording locks plugin membership and produces schema-v1, timestamp-aligned
  output. Disconnect, disk pressure, and plugin failure are explicit.
- Automated tests use fake BLE, camera, streams, and plugins. Hardware smoke
  checklists cover both supported platforms.

