# Legacy Parity Recovery Plan

This plan completes the approved localhost modular receiver design by restoring
behaviour that was present in the archived `exg_program2` and
`paper_stone_predict` sources without reintroducing either legacy application.

## 1. Safe runtime shutdown

- Add a receiver-owned recording interruption method that uses the last valid
  clock fit and epoch anchor.
- During FastAPI shutdown, finalize the active session before disabling plugins
  so every recording participant can flush its files.
- Verify that a Ctrl+C-equivalent lifespan exit leaves no `.tmp` sample file and
  records an interrupted session.

## 2. Waveform parity

- Draw every configured waveform channel instead of hard-coding CH1.
- Keep the legacy five-second visible window while retaining ten seconds for
  readiness/calibration.
- Restore channel/time labels and distinct start, stop, and calibration markers.

## 3. Maintained diagnostics and model training

- Restore the BLE time-sync capture as `diagnose-time-sync`, reusing the current
  protocol definitions and automatic device-name selection.
- Restore the paper/stone trainer as `train-hand-state` beside the hand-state
  plugin, with the archived training recordings under `training_data/`.
- Port the legacy regression tests for tick wrapping, clock fitting, capture
  summaries, feature extraction, model round-trips, and training inputs.

## 4. Camera and MediaPipe recording parity

- Track requested and negotiated camera properties, use negotiated FPS for the
  video writer, and persist timing/configuration metadata.
- Report camera low-FPS status plus MediaPipe inference FPS and hand count.
- Preserve every detected hand for the browser overlay while keeping the first
  hand in the compatibility CSV columns.
- Write a 20 Hz nearest-observation compatibility CSV at session finalization.

## Intentional non-restorations

- The old ACC/timeline panel remains omitted: it was display-only and conflicts
  with the current TS01 payload layout; the user requested logs instead of an
  events panel.
- `hand_landmarker.task` remains archived because no legacy code referenced it.
- Schema v1 session filenames remain canonical; compatibility exports are added
  alongside them instead of replacing the modular format.

No commit or push is part of this plan.
