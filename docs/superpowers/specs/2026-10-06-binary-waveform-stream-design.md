# Binary Live Waveform Stream Design

## Goal

Replace repeated full-window waveform snapshots with a dedicated WebSocket that
streams each newly received EXG or accelerometer batch once. The browser builds
its own bounded five-second preview from those increments. Recording remains a
server-side responsibility and never depends on browser connectivity or speed.

This change must preserve the device sample rate and render the foreground live
preview at a target 60 frames per second. It improves latency by removing
redundant filtering, JSON serialization, transfer, parsing, slicing, and
allocation of historical samples on every packet.

## Current Bottleneck

The server currently emits about 20 `waveform.snapshot` events per second. With
two enabled EXG channels, each JSON event is about 189 KB because it contains a
complete ten-second time axis and rolling channel history. The browser displays
only the newest five seconds, so half the transferred history is discarded
after parsing. Each event also allocates new arrays and triggers all waveform
canvas drawing paths.

Separating module queues exposed this overproduction: waveform events stopped
being accidentally dropped by a shared bounded queue, so the browser began
receiving every redundant full snapshot. The data rate, not the requested
20 Hz update cadence, is the defect.

## Architecture

The application will have two independent browser data planes:

1. `/api/v1/events` remains a JSON WebSocket for receiver status, recording
   state, errors, MediaPipe results, and EMG module results. Each declared event
   stream retains its independent latest-value queue.
2. `/api/v1/waveform` is a binary WebSocket for incremental EXG and ACC batches.
   It never sends a rolling waveform history.

Decoded device batches fan out inside the server:

```text
BLE notification
  -> protocol decoder
     +-> SessionManager raw writer (lossless server-side recording)
     +-> detector plugins
     +-> live waveform subscription (lossy latest-value preview)
```

The recording path remains the existing direct `ReceiverService` to
`SessionManager` path. It is not routed through either browser WebSocket. A
closed, slow, or disconnected browser therefore cannot drop, delay, start, or
stop recorded samples.

## Live WebSocket Lifecycle

When `/api/v1/waveform` connects, the server sends one small JSON `hello`
message containing:

- protocol version;
- EXG and ACC sample rates;
- selected EXG channel indices;
- five-second client ring-buffer sizes;
- active display-filter settings.

The connection then receives only new binary EXG and ACC frames. It starts at
the current device packet and does not replay old waveform history. Reconnect
creates empty browser buffers and starts again from the then-current packet.

EXG and ACC each use an exact event-bus subscription with capacity one and
drop-oldest behavior. A slow preview client can lose an obsolete display batch,
but it cannot block device ingestion, plugins, or recording. Absolute sample
indices in each frame let the browser recognize a preview gap rather than
silently compressing time.

## Binary Protocol

All integer and floating-point fields use little-endian byte order. Every frame
starts with this 32-byte header:

| Offset | Type | Field |
| ---: | --- | --- |
| 0 | 4 bytes | ASCII magic `EWV1` |
| 4 | `uint8` | frame kind: `1` EXG, `2` ACC |
| 5 | `uint8` | EXG channel mask; zero for ACC |
| 6 | `uint16` | samples per channel |
| 8 | `uint32` | connection-local frame sequence |
| 12 | `uint16` | sample rate in Hz |
| 14 | `uint16` | reserved, must be zero |
| 16 | `uint64` | absolute first-sample index |
| 24 | `uint64` | Unix nanosecond timestamp of the first sample |

EXG payloads contain one little-endian `float32` block per selected channel, in
ascending channel order. Each block has `samples per channel` values expressed
in volts. ACC payloads contain three little-endian `int16` blocks in X, Y, Z
order.

The fixed header and typed payload avoid JSON number formatting, parsing, and
per-sample object allocation. Float32 retains substantially more precision than
the display requires while cutting voltage payload size in half relative to
Float64.

Malformed magic, unknown versions or kinds, inconsistent payload lengths, and
impossible channel masks cause the browser to discard that frame and report a
single local diagnostic. They do not close the control-event socket or affect
recording.

## Display Filtering

The live preview preserves the existing configurable display bandpass without
changing recorded or model input. Filtering becomes incremental rather than
re-filtering an entire rolling history for every device packet.

The server applies a stateful causal SOS Butterworth filter to each enabled EXG
channel before encoding its preview block. Filter state is scoped to the live
waveform connection. Changing the display filter sends a reset control message,
clears the browser preview, and rebuilds the filter state. Raw `ExgBatch` values
continue unchanged to `SessionManager` and detector plugins.

This introduces only display phase delay; it avoids look-ahead and permits the
current packet to be streamed immediately. The display is not used as recorded
scientific data.

## Browser Buffer and Rendering

The browser owns fixed-size TypedArray ring buffers:

- 1,250 EXG samples per selected channel at 250 Hz;
- 250 samples per ACC axis at 50 Hz.

Incoming frames are decoded with `DataView` and copied directly into the ring
buffers. Absolute sample indices preserve gaps. No array grows with runtime,
and no repeated `slice()` of a ten-second history is required.

While the waveform connection is active and the page is visible, a
`requestAnimationFrame` loop renders at a target 60 FPS. The loop uses monotonic
arrival time and the latest absolute sample index to move the time axis smoothly
between device batches without inventing or interpolating sample values. Newly
received samples enter the ring buffer immediately; the next animation frame
draws them. Displays whose refresh rate exceeds 60 Hz are capped with a
16.67 ms render interval, while normal browser background-tab throttling is
allowed when the preview is not visible.

The binary WebSocket still sends each device batch immediately when it arrives.
It does not split or duplicate a batch merely to create 60 network messages per
second. Network cadence therefore remains tied to real data availability, while
visual cadence is 60 FPS.

The existing four EXG canvases, ACC canvas, markers, channel selection, and
five-second time axis remain. Disabled channels retain empty buffers and incur
no payload or drawing work.

## State and Markers

`/api/v1/state` and `state.snapshot` will return waveform metadata only:

- readiness;
- total received samples;
- enabled channels;
- saturated channel names;
- current markers;
- ACC availability and received count.

They will not contain waveform sample arrays or time-axis arrays. Lightweight
`waveform.status` events update readiness, counts, saturation, and reset state.
Recording/calibration markers carry an absolute EXG sample index so the browser
can place them against its local ring buffer.

## Failure Isolation

- A waveform WebSocket disconnect affects only live preview.
- A slow client drops only obsolete preview batches through its capacity-one
  subscription.
- Binary encode/decode errors do not affect plugins, BLE ingestion, or recording.
- MediaPipe and EMG results remain on `/api/v1/events` and cannot be displaced
  by waveform traffic.
- Server shutdown and session finalization continue to flush recording files
  through the existing session lifecycle.

## Verification

Focused automated coverage will verify:

- exact binary header and EXG/ACC payload layout;
- incremental frames contain only the new batch, not rolling history;
- the browser ring buffer wraps at five seconds and preserves absolute gaps;
- all samples are accepted while a fake animation clock verifies foreground
  rendering at 60 FPS without duplicating or interpolating samples;
- raw server-side recording remains complete when no waveform client exists or
  when the preview subscription drops batches;
- module events remain independent from waveform traffic;
- state responses no longer include waveform arrays.

An integration measurement will confirm that a live two-channel preview remains
at the source update cadence while transferred bytes per second drop by at
least an order of magnitude relative to the current full-snapshot stream.

## Acceptance Criteria

- Live preview begins with the next device packet and shows a rolling five-second
  window without replaying history.
- The foreground waveform display targets 60 FPS through
  `requestAnimationFrame`; background tabs may follow normal browser throttling.
- The source packet cadence is unchanged; no WebSocket throttle or artificial
  packet duplication is added.
- Browser waveform traffic scales with new samples, not window length.
- Starting, stopping, disconnecting, or slowing the browser cannot alter the
  recorded sample count or files.
- MediaPipe and EMG modules remain responsive while all enabled waveform samples
  are streamed.
- Existing recording, channel selection, display filter, saturation, marker,
  and ACC behavior remains available.
