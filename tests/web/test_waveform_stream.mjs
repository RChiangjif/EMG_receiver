import assert from 'node:assert/strict';
import test from 'node:test';

import {
  OneShotDiagnostic,
  WaveformStreamStore,
  decodeWaveformFrame,
} from '../../src/emg_receiver/web/static/waveform_stream.js';

test('repeated malformed frames report only one diagnostic per connection', () => {
  const reported = [];
  const diagnostic = new OneShotDiagnostic((error) => reported.push(error.message));

  diagnostic.report(new Error('first malformed frame'));
  diagnostic.report(new Error('second malformed frame'));

  assert.deepEqual(reported, ['first malformed frame']);
});

function frame({
  kind = 1,
  mask = 1,
  values = [[1, 2]],
  sequence = 7,
  sampleRate = 250,
  firstIndex = 9_007_199_254_740_999n,
  firstTimestampNs = 1_800_000_000_123_456_789n,
} = {}) {
  const sampleCount = values[0].length;
  const bytesPerValue = kind === 1 ? 4 : 2;
  const buffer = new ArrayBuffer(32 + values.length * sampleCount * bytesPerValue);
  const view = new DataView(buffer);
  [...'EWV1'].forEach((character, index) => view.setUint8(index, character.charCodeAt(0)));
  view.setUint8(4, kind);
  view.setUint8(5, mask);
  view.setUint16(6, sampleCount, true);
  view.setUint32(8, sequence, true);
  view.setUint16(12, sampleRate, true);
  view.setUint16(14, 0, true);
  view.setBigUint64(16, firstIndex, true);
  view.setBigUint64(24, firstTimestampNs, true);
  let offset = 32;
  for (const channel of values) {
    for (const value of channel) {
      if (kind === 1) view.setFloat32(offset, value, true);
      else view.setInt16(offset, value, true);
      offset += bytesPerValue;
    }
  }
  return buffer;
}

test('decodes EXG channel-major float32 and preserves uint64 sample index', () => {
  const decoded = decodeWaveformFrame(frame({
    mask: 0b0101,
    values: [[1.25, -2.5], [3.5, 4.75]],
  }));

  assert.equal(decoded.kind, 'exg');
  assert.deepEqual(decoded.channelIndices, [0, 2]);
  assert.deepEqual(decoded.values.map((values) => [...values]), [
    [1.25, -2.5],
    [3.5, 4.75],
  ]);
  assert.equal(decoded.sequence, 7);
  assert.equal(decoded.firstSampleIndex, 9_007_199_254_740_999n);
  assert.equal(decoded.firstTimestampNs, 1_800_000_000_123_456_789n);
});

test('decodes ACC XYZ channel-major int16', () => {
  const decoded = decodeWaveformFrame(frame({
    kind: 2,
    mask: 0,
    values: [[1, -2], [300, -400], [5, 6]],
    firstIndex: 99n,
    sampleRate: 50,
  }));

  assert.equal(decoded.kind, 'acc');
  assert.deepEqual(decoded.values.map((values) => [...values]), [
    [1, -2],
    [300, -400],
    [5, 6],
  ]);
});

test('rejects malformed headers and payload lengths', () => {
  const malformed = [
    frame().slice(0, 23),
    frame().slice(0, 27),
    frame({ kind: 3 }),
    frame({ kind: 1, mask: 0 }),
    frame({ kind: 2, mask: 1, values: [[1], [2], [3]] }),
  ];
  const badMagic = frame();
  new Uint8Array(badMagic)[0] = 0;
  malformed.push(badMagic);

  for (const input of malformed) {
    assert.throws(() => decodeWaveformFrame(input), Error);
  }
});

function hello(overrides = {}) {
  return {
    type: 'hello',
    protocol: 'EWV1',
    version: 1,
    exg_sample_rate: 250,
    acc_sample_rate: 50,
    channels: [0],
    channel_mask: 1,
    window_seconds: 5,
    capacities: { exg: 1250, acc: 250 },
    filter: { enabled: true, low_hz: 0.5, high_hz: 40 },
    ...overrides,
  };
}

test('allocates fixed five-second typed rings and wraps chronologically', () => {
  const store = new WaveformStreamStore(hello());
  assert.equal(store.exgRings.get(0).capacity, 1250);
  assert.equal(store.accRings[0].capacity, 250);

  store.configure(hello({
    exg_sample_rate: 2,
    acc_sample_rate: 1,
    window_seconds: 2,
    capacities: { exg: 4, acc: 2 },
  }));
  store.append(decodeWaveformFrame(frame({
    values: [[1, 2, 3]], firstIndex: 0n, sampleRate: 2, sequence: 0,
  })), 10);
  store.append(decodeWaveformFrame(frame({
    values: [[4, 5, 6]], firstIndex: 3n, sampleRate: 2, sequence: 1,
  })), 20);

  assert.deepEqual([...store.exgRings.get(0).snapshot()], [3, 4, 5, 6]);
  assert.equal(store.latestExgSampleIndex, 5n);
  assert.equal(store.latestArrivalMs, 20);
  assert.equal(store.exgRings.get(0).values.length, 4);
});

test('preserves gaps and ignores duplicate or older frames', () => {
  const store = new WaveformStreamStore(hello({
    exg_sample_rate: 2,
    capacities: { exg: 10, acc: 250 },
  }));
  store.append(decodeWaveformFrame(frame({
    values: [[1, 2]], firstIndex: 10n, sampleRate: 2, sequence: 0,
  })), 10);
  store.append(decodeWaveformFrame(frame({
    values: [[5]], firstIndex: 14n, sampleRate: 2, sequence: 1,
  })), 20);
  store.append(decodeWaveformFrame(frame({
    values: [[99]], firstIndex: 11n, sampleRate: 2, sequence: 2,
  })), 30);

  const values = [...store.exgRings.get(0).snapshot()];
  assert.deepEqual(values.slice(0, 2), [1, 2]);
  assert.ok(Number.isNaN(values[2]));
  assert.ok(Number.isNaN(values[3]));
  assert.equal(values[4], 5);
  assert.equal(store.latestArrivalMs, 20);
});

test('ACC gaps use validity masks instead of false samples', () => {
  const store = new WaveformStreamStore(hello({
    acc_sample_rate: 2,
    capacities: { exg: 1250, acc: 10 },
  }));
  store.append(decodeWaveformFrame(frame({
    kind: 2, mask: 0, values: [[1], [2], [3]], firstIndex: 5n,
    sampleRate: 2, sequence: 0,
  })), 10);
  store.append(decodeWaveformFrame(frame({
    kind: 2, mask: 0, values: [[7], [8], [9]], firstIndex: 8n,
    sampleRate: 2, sequence: 1,
  })), 20);

  assert.deepEqual([...store.accRings[0].snapshot()], [1, 0, 0, 7]);
  assert.deepEqual([...store.accRings[0].validSnapshot()], [1, 0, 0, 1]);
});

test('tracks EXG and ACC arrival clocks independently', () => {
  const store = new WaveformStreamStore(hello());
  store.append(decodeWaveformFrame(frame({ firstIndex: 0n })), 10);
  store.append(decodeWaveformFrame(frame({
    kind: 2, mask: 0, values: [[1], [2], [3]], firstIndex: 0n,
    sampleRate: 50, sequence: 1,
  })), 25);

  assert.equal(store.latestExgArrivalMs, 10);
  assert.equal(store.latestAccArrivalMs, 25);
});

test('tracks the latest source timestamp for EXG and ACC independently', () => {
  const store = new WaveformStreamStore(hello({
    exg_sample_rate: 2,
    acc_sample_rate: 2,
    capacities: { exg: 10, acc: 10 },
  }));
  store.append(decodeWaveformFrame(frame({
    values: [[1, 2, 3]],
    firstIndex: 0n,
    firstTimestampNs: 1_000_000_000n,
    sampleRate: 2,
  })), 10);
  store.append(decodeWaveformFrame(frame({
    kind: 2,
    mask: 0,
    values: [[1, 2], [3, 4], [5, 6]],
    firstIndex: 0n,
    firstTimestampNs: 2_000_000_000n,
    sampleRate: 2,
    sequence: 1,
  })), 20);

  assert.equal(store.latestExgTimestampNs, 2_000_000_000n);
  assert.equal(store.latestAccTimestampNs, 2_500_000_000n);
});

test('retains every source timestamp when received indexes are contiguous across a time gap', () => {
  const store = new WaveformStreamStore(hello({
    exg_sample_rate: 2,
    capacities: { exg: 10, acc: 10 },
  }));
  store.append(decodeWaveformFrame(frame({
    values: [[1, 2]],
    firstIndex: 0n,
    firstTimestampNs: 0n,
    sampleRate: 2,
  })), 10);
  store.append(decodeWaveformFrame(frame({
    values: [[3, 4]],
    firstIndex: 2n,
    firstTimestampNs: 3_000_000_000n,
    sampleRate: 2,
    sequence: 1,
  })), 20);

  assert.deepEqual([...store.exgTimestampRing.snapshot()], [
    0n,
    500_000_000n,
    3_000_000_000n,
    3_500_000_000n,
  ]);
  assert.deepEqual([...store.exgTimestampRing.validSnapshot()], [1, 1, 1, 1]);
});

test('reconfigure and incompatible frame reset bounded state', () => {
  const store = new WaveformStreamStore(hello());
  store.append(decodeWaveformFrame(frame({ values: [[1]], firstIndex: 0n })), 10);

  store.configure(hello({
    type: 'reset', channels: [2], channel_mask: 4,
  }));

  assert.equal(store.exgRings.has(0), false);
  assert.equal(store.exgRings.get(2).length, 0);
  assert.equal(store.latestExgSampleIndex, null);
});
