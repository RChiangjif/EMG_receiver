# Binary Waveform Stream at 60 FPS Implementation Plan

> **For agent:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Replace repeated JSON waveform snapshots with an incremental binary WebSocket whose browser renderer targets 60 FPS, while keeping server-side recording lossless and independent from preview backpressure.

**Architecture:** The receiver will continue to own raw EXG/ACC batches and recording. It will additionally publish lightweight indexed preview chunks on internal capacity-one streams. A dedicated `/api/v1/waveform` WebSocket will apply display-only causal filtering, encode each real incoming batch into a fixed binary frame, and drop stale preview work rather than queueing it. The browser will decode frames into typed-array ring buffers and repaint from those buffers on `requestAnimationFrame`; it will never manufacture samples to reach 60 FPS.

**Tech Stack:** Python 3.11, FastAPI/Starlette WebSockets, NumPy/SciPy, vanilla JavaScript ES modules, Canvas 2D, pytest, Node's built-in test runner.

**Design reference:** `docs/superpowers/specs/2026-10-06-binary-waveform-stream-design.md`

**Workspace constraint:** Work in the existing checkout and preserve all unrelated dirty changes. Do not commit or push implementation changes from this shared dirty worktree; use focused diffs and verification checkpoints instead.

---

## Task 1: Publish indexed live chunks without changing recording

**Files:**
- Modify: `src/emg_receiver/core/models.py`
- Modify: `src/emg_receiver/core/waveform.py`
- Modify: `src/emg_receiver/services/receiver.py`
- Test: `tests/core/test_waveform.py`
- Test: `tests/services/test_receiver.py`

### Step 1: Write failing tests for stable absolute indices

Add tests proving:

- `WaveformService.append()` returns the absolute first-sample index of the appended EXG batch.
- `WaveformService.append_acc()` returns the absolute first-sample index of the appended ACC batch.
- Indices continue increasing after the rolling deques begin evicting old samples.
- `reset()` returns both counters to zero.

Run:

```bash
pytest tests/core/test_waveform.py -q
```

Expected: FAIL because the append methods currently return no index.

### Step 2: Add typed indexed-batch envelopes

In `core/models.py`, add immutable internal transport types:

```python
@dataclass(frozen=True)
class IndexedExgBatch:
    first_sample_index: int
    batch: ExgBatch


@dataclass(frozen=True)
class IndexedAccBatch:
    first_sample_index: int
    batch: AccBatch
```

These objects remain internal Python messages; they are not serialized as JSON.

### Step 3: Return indices from the waveform service

Capture `received_samples` or `acc_received_samples` before incrementing it, append the batch exactly as today, then return that captured value. Do not alter the stored values, filter behavior, rolling-window capacity, or recording data.

Run the core waveform tests again.

Expected: PASS.

### Step 4: Write failing receiver tests for the new preview streams

Add tests that subscribe to `waveform.exg` and `waveform.acc` and prove:

- one indexed preview event is emitted for each matching device batch;
- the envelope carries the original batch object and the correct first-sample index;
- `exg.samples` and `acc.samples` still carry their current raw payloads for modules;
- `SessionService.record_batch()` still receives every EXG batch even when the preview subscription capacity is one and never consumed.

Run:

```bash
pytest tests/services/test_receiver.py -q
```

Expected: FAIL because the indexed streams do not exist yet.

### Step 5: Publish indexed preview events non-blockingly

In `ReceiverService`:

- append to `WaveformService` and retain the returned first index;
- publish the existing module event unchanged;
- publish `IndexedExgBatch` or `IndexedAccBatch` to the new preview stream;
- keep `SessionService.record_batch()` on the direct receiver path, never in a WebSocket callback or queue consumer;
- keep the existing JSON waveform snapshot path temporarily so the application remains functional until the browser cutover in Task 5.

Review focus: the event bus publication must remain synchronous/non-blocking and capacity-one subscribers must overwrite stale data rather than block acquisition.

Run:

```bash
pytest tests/core/test_waveform.py tests/services/test_receiver.py -q
```

Expected: PASS.

---

## Task 2: Implement the binary protocol and stateful display filter

**Files:**
- Create: `src/emg_receiver/web/waveform_stream.py`
- Create: `tests/web/test_waveform_stream.py`

### Step 1: Write failing codec tests

Cover the exact 24-byte little-endian header from the design:

```python
HEADER = struct.Struct("<4sBBHIHHQ")
```

Test these behaviors:

- EXG magic is `EWV1`, kind is `1`, channel mask matches selected channels, and payload is channel-major `float32` volts.
- ACC kind is `2`, mask is zero, and payload is X/Y/Z channel-major `int16`.
- sequence increments across both frame kinds and wraps as unsigned 32-bit.
- sample rate, samples per channel, and absolute first-sample index are correct.
- zero selected EXG channels produces no EXG frame.
- inconsistent array shapes, excessive sample counts, invalid channel indices, and values that cannot fit the protocol fail explicitly.

Run:

```bash
pytest tests/web/test_waveform_stream.py -q
```

Expected: FAIL because the encoder does not exist.

### Step 2: Implement pure frame encoders

Provide small pure functions for EXG and ACC encoding. Convert only the outgoing preview payload to its wire dtype and contiguous channel-major layout. Never mutate the source arrays.

Review focus:

- validate before packing;
- derive payload byte length from validated channel/sample counts;
- avoid Python lists and per-sample objects;
- return `bytes` ready for `WebSocket.send_bytes()`.

Run the codec tests.

Expected: the structural tests PASS; filter tests added next still fail.

### Step 3: Write failing stateful-filter tests

Test a `LivePreviewFilter` interface with:

- Butterworth bandpass configured by EXG sample rate and low/high cutoffs;
- one persistent SOS state per enabled channel;
- processing two adjacent batches equals processing their concatenation with one SciPy `sosfilt` state;
- reset clears history;
- reconfigure rebuilds coefficients and clears history;
- source `ExgBatch.channels` remains byte-for-byte unchanged.

Do not compare the live causal output with the existing full-window `filtfilt` output; they intentionally have different edge/phase behavior.

### Step 4: Implement the live encoder session

Implement a per-WebSocket session object that owns:

- selected channel indices;
- filter configuration and SOS state;
- shared EXG/ACC sequence number;
- protocol hello/reset metadata;
- `encode_exg(IndexedExgBatch) -> bytes | None`;
- `encode_acc(IndexedAccBatch) -> bytes`.

The hello metadata must include protocol version, sample rates, selected channel mask/order, five-second ring capacities, and active display filter settings.

Run:

```bash
pytest tests/web/test_waveform_stream.py -q
```

Expected: PASS.

---

## Task 3: Add the dedicated waveform WebSocket

**Files:**
- Modify: `src/emg_receiver/app.py`
- Modify: `src/emg_receiver/services/api.py`
- Test: `tests/web/test_api.py`

### Step 1: Write failing WebSocket integration tests

Using FastAPI's test client, prove:

- `/api/v1/waveform` accepts loopback clients and sends a JSON hello before binary frames;
- an indexed EXG event produces one correctly encoded EXG binary frame;
- an indexed ACC event produces one correctly encoded ACC binary frame;
- subscriptions use capacity one, so a slow consumer receives the newest pending chunk rather than an unbounded backlog;
- disconnect closes every subscription and leaves no subscriber leak;
- non-loopback access follows the existing access policy;
- channel/filter setting changes issue a reset/hello control message and reset filter state.

Run:

```bash
pytest tests/web/test_api.py -q
```

Expected: FAIL because the route does not exist.

### Step 2: Add preview configuration events

When an API call changes enabled channels or filter cutoffs, publish a small internal `waveform.config` event after the setting is successfully applied. On waveform reset/reconnect, publish `waveform.reset`.

These events are control messages only. They must not contain sample arrays.

### Step 3: Implement `/api/v1/waveform`

The route must:

1. accept the socket;
2. create exact capacity-one subscriptions for `waveform.exg`, `waveform.acc`, `waveform.config`, and `waveform.reset`;
3. send hello metadata;
4. wait on the subscriptions without polling;
5. encode and send only the newest pending real batch;
6. rebuild/reset the per-connection encoder after configuration/reset events;
7. cleanly cancel pending waits and close subscriptions on disconnect.

Keep `/api/v1/events` unchanged in this task so the existing UI still works.

### Step 4: Verify route behavior and independence

Run:

```bash
pytest tests/web/test_api.py tests/services/test_receiver.py -q
```

Expected: PASS, including the test where recording continues with no waveform client and the test where preview is slow.

---

## Task 4: Build the browser binary decoder and ring buffers

**Files:**
- Create: `src/emg_receiver/web/static/waveform_stream.js`
- Create: `tests/web/test_waveform_stream.mjs`

### Step 1: Write failing JavaScript protocol tests

Test `decodeWaveformFrame(arrayBuffer)` against Python-compatible fixture bytes:

- validates magic, supported kind, exact payload length, channel mask, and nonzero sample count;
- decodes EXG channel-major `Float32Array` views;
- decodes ACC X/Y/Z `Int16Array` views;
- returns sequence and absolute first-sample index without losing 64-bit precision;
- rejects truncated, oversized, malformed, or unsupported frames without modifying store state.

Run:

```bash
node --test tests/web/test_waveform_stream.mjs
```

Expected: FAIL because the module does not exist.

### Step 2: Implement the strict decoder

Use `DataView` for header fields and typed-array views or one bounded copy for payload data. Treat the absolute sample index as `BigInt` internally. Do not create one JavaScript object per sample.

### Step 3: Write failing typed-ring-buffer tests

Test a `WaveformStreamStore` that:

- allocates 1,250 EXG positions at 250 Hz and 250 ACC positions at 50 Hz for the five-second view;
- appends batches across physical wrap-around while preserving chronological read order;
- tracks the latest absolute sample index and arrival timestamp;
- fills forward sequence/index gaps with `NaN` for EXG and a validity mask for ACC rather than drawing false connecting lines;
- ignores duplicate/older frames;
- resets on hello/config reset, sample-rate change, channel-mask change, or an out-of-range gap;
- never grows arrays as runtime continues.

### Step 4: Implement bounded stores

Use preallocated typed arrays and cursor/length metadata. Expose iteration/window methods that the renderer can consume without converting the entire buffer to ordinary arrays every animation frame.

Run:

```bash
node --test tests/web/test_waveform_stream.mjs
```

Expected: PASS.

---

## Task 5: Add the 60 FPS renderer and cut the browser over

**Files:**
- Create: `src/emg_receiver/web/static/waveform_renderer.js`
- Create: `tests/web/test_waveform_renderer.mjs`
- Modify: `src/emg_receiver/web/static/app.js`
- Modify: `src/emg_receiver/web/static/index.html`
- Modify: `src/emg_receiver/app.py`
- Modify: `src/emg_receiver/services/receiver.py`
- Modify: `tests/web/test_static_assets.py`
- Modify: `tests/web/test_api.py`
- Modify: `tests/services/test_receiver.py`

### Step 1: Write failing render-loop tests

With fake `requestAnimationFrame`, time, and visibility state, prove:

- foreground scheduling targets 60 FPS using the display's animation callback;
- repeated animation frames repaint the same stored samples when no device packet arrives, without inserting or duplicating sample values;
- rendering pauses or naturally throttles while hidden and resumes without a catch-up burst;
- start/stop is idempotent and never creates two animation loops;
- a reset clears the trace immediately.

Run:

```bash
node --test tests/web/test_waveform_renderer.mjs
```

Expected: FAIL because the renderer does not exist.

### Step 2: Implement the Canvas renderer

Move waveform-specific drawing into `waveform_renderer.js`. The renderer should:

- read the five-second window directly from the typed rings;
- redraw dynamic traces on `requestAnimationFrame`, targeting 60 FPS;
- place actual samples according to their absolute sample indices;
- use elapsed time since the newest packet only to move the time viewport/playhead smoothly, never to interpolate or invent measurement samples;
- break paths at invalid/gap positions;
- cache or redraw static axes only when size/range/settings change;
- preserve disabled-channel, saturation, marker, and ACC displays.

### Step 3: Write failing frontend integration assertions

Extend static-asset tests to assert:

- `index.html` loads the new module graph with a bumped cache version;
- `app.js` opens `/api/v1/waveform`, sets `binaryType = "arraybuffer"`, and routes messages to the store;
- the control `/api/v1/events` handler no longer accepts `waveform.snapshot` arrays;
- page state initialization uses waveform metadata only.

### Step 4: Integrate the waveform client

In `app.js`:

- retain `/api/v1/events` for receiver/status/errors/modules/MediaPipe;
- create a reconnecting `/api/v1/waveform` client for hello/reset JSON plus binary frames;
- start one 60 FPS renderer after DOM initialization;
- update waveform badges/settings from lightweight metadata and hello messages;
- show a clear disconnected/reset state without stopping module controls.

### Step 5: Remove full snapshots from runtime traffic

Once the browser uses the binary socket:

- stop publishing `waveform.snapshot` from `ReceiverService`;
- remove `waveform.snapshot` from the browser event stream list;
- change `RuntimeServices.snapshot()` and `waveform.status` to return only readiness, counts, selected channels, saturation, markers by absolute sample index, and ACC availability/count;
- keep the existing full `WaveformService.snapshot()` method only if internal tests or diagnostics still need it; it must no longer be placed on either WebSocket;
- update marker publication/status so the browser can place it by absolute sample index.

### Step 6: Run focused frontend and API tests

```bash
node --test tests/web/test_waveform_stream.mjs tests/web/test_waveform_renderer.mjs
pytest tests/web/test_static_assets.py tests/web/test_api.py tests/services/test_receiver.py -q
```

Expected: PASS.

---

## Task 6: Prove recording isolation and performance properties

**Files:**
- Modify: `tests/recording/test_session.py`
- Modify: `tests/services/test_receiver.py`
- Modify: `tests/web/test_api.py`
- Modify: `README.md`

### Step 1: Add recording-isolation regression coverage

Test that a known sequence of EXG batches is fully recorded when:

- no browser is connected;
- a waveform client is connected but does not read;
- the preview capacity-one queue overwrites older pending chunks;
- the preview WebSocket disconnects and reconnects.

The persisted row/sample count and values must match the source sequence in every case.

### Step 2: Add bounded-traffic assertions

For representative batches, assert:

- one incoming EXG batch creates at most one EXG binary frame;
- one incoming ACC batch creates at most one ACC binary frame;
- no timer creates frames when no source batch arrives;
- binary bytes are proportional to new sample count and enabled channel count, not the five-second history size;
- there is no fixed source-packet FPS limiter and no artificial packet duplication for the 60 FPS renderer.

These are deterministic structural tests, not fragile wall-clock benchmarks.

### Step 3: Document the split paths

Update the README with the two WebSockets and their responsibilities:

- `/api/v1/events`: JSON control/module/MediaPipe/status events;
- `/api/v1/waveform`: binary incremental EXG/ACC preview;
- recording: direct server-side batch path, independent of both browser sockets;
- 60 FPS: browser repaint target, not a claim that the sensor produces 60 packets per second.

### Step 4: Run the complete verification set

```bash
pytest -q
node --test tests/web/*.mjs
git diff --check
```

Expected: all tests PASS and no whitespace errors.

### Step 5: Perform a live smoke check when hardware is available

Verify in the browser:

- the waveform motion is visually smooth at the display refresh rate;
- MediaPipe/module controls remain responsive while waveform data flows;
- network inspection shows small binary messages per real batch, not full rolling-window JSON;
- starting/stopping server recording does not change preview cadence;
- disconnecting or backgrounding the browser does not lose server-recorded samples.

If hardware is unavailable, report this step explicitly as pending rather than claiming it passed.
