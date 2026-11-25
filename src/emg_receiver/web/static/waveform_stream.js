const HEADER_BYTES = 40;
const MAGIC = [0x45, 0x57, 0x56, 0x31];

export class OneShotDiagnostic {
  constructor(report) {
    this.reportError = report;
    this.reported = false;
  }

  report(error) {
    if (this.reported) return;
    this.reported = true;
    this.reportError(error);
  }
}

function channelIndices(mask) {
  const indices = [];
  for (let index = 0; index < 4; index += 1) {
    if (mask & (1 << index)) indices.push(index);
  }
  return indices;
}

export function decodeWaveformFrame(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < HEADER_BYTES) {
    throw new Error('waveform frame is shorter than its header');
  }
  const view = new DataView(buffer);
  if (!MAGIC.every((value, index) => view.getUint8(index) === value)) {
    throw new Error('waveform frame has invalid magic');
  }
  const kindCode = view.getUint8(4);
  const mask = view.getUint8(5);
  const samplesPerChannel = view.getUint16(6, true);
  const sequence = view.getUint32(8, true);
  const sampleRate = view.getUint16(12, true);
  const reserved = view.getUint16(14, true);
  const firstSampleIndex = view.getBigUint64(16, true);
  const firstTimestampNs = view.getBigUint64(24, true);
  const hostArrivalNs = view.getBigUint64(32, true);
  if (reserved !== 0 || samplesPerChannel === 0 || sampleRate === 0) {
    throw new Error('waveform frame has invalid header values');
  }

  if (kindCode !== 1) {
    throw new Error('waveform frame kind is unsupported');
  }
  const indices = channelIndices(mask);
  if (mask > 0b1111 || indices.length === 0) {
    throw new Error('EXG frame has invalid channel mask');
  }
  const bytesPerValue = Float32Array.BYTES_PER_ELEMENT;

  const expectedBytes = HEADER_BYTES
    + indices.length * samplesPerChannel * bytesPerValue;
  if (buffer.byteLength !== expectedBytes) {
    throw new Error('waveform frame payload length does not match header');
  }
  const values = [];
  let offset = HEADER_BYTES;
  for (let channel = 0; channel < indices.length; channel += 1) {
    const decoded = new Float32Array(samplesPerChannel);
    for (let sample = 0; sample < samplesPerChannel; sample += 1) {
      decoded[sample] = view.getFloat32(offset, true);
      offset += bytesPerValue;
    }
    values.push(decoded);
  }
  return {
    kind: 'exg',
    kindCode,
    channelMask: mask,
    channelIndices: indices,
    samplesPerChannel,
    sequence,
    sampleRate,
    firstSampleIndex,
    firstTimestampNs,
    hostArrivalNs,
    values,
  };
}

export class TypedRing {
  constructor(capacity, ArrayType, gapValue = 0) {
    if (!Number.isInteger(capacity) || capacity <= 0) {
      throw new Error('ring capacity must be a positive integer');
    }
    this.capacity = capacity;
    this.values = new ArrayType(capacity);
    this.valid = new Uint8Array(capacity);
    this.gapValue = gapValue;
    this.cursor = 0;
    this.length = 0;
  }

  clear() {
    this.cursor = 0;
    this.length = 0;
    this.valid.fill(0);
  }

  append(values, isValid = true) {
    for (let index = 0; index < values.length; index += 1) {
      this.values[this.cursor] = values[index];
      this.valid[this.cursor] = isValid ? 1 : 0;
      this.cursor = (this.cursor + 1) % this.capacity;
      this.length = Math.min(this.length + 1, this.capacity);
    }
  }

  appendGap(count) {
    const bounded = Math.min(count, this.capacity);
    for (let index = 0; index < bounded; index += 1) {
      this.values[this.cursor] = this.gapValue;
      this.valid[this.cursor] = 0;
      this.cursor = (this.cursor + 1) % this.capacity;
      this.length = Math.min(this.length + 1, this.capacity);
    }
  }

  segments() {
    if (this.length === 0) return [];
    if (this.length < this.capacity) {
      return [{
        values: this.values.subarray(0, this.length),
        valid: this.valid.subarray(0, this.length),
      }];
    }
    if (this.cursor === 0) {
      return [{ values: this.values, valid: this.valid }];
    }
    return [
      {
        values: this.values.subarray(this.cursor),
        valid: this.valid.subarray(this.cursor),
      },
      {
        values: this.values.subarray(0, this.cursor),
        valid: this.valid.subarray(0, this.cursor),
      },
    ];
  }

  snapshot() {
    const output = new this.values.constructor(this.length);
    let offset = 0;
    for (const segment of this.segments()) {
      output.set(segment.values, offset);
      offset += segment.values.length;
    }
    return output;
  }

  validSnapshot() {
    const output = new Uint8Array(this.length);
    let offset = 0;
    for (const segment of this.segments()) {
      output.set(segment.valid, offset);
      offset += segment.valid.length;
    }
    return output;
  }

  _physicalIndex(ordinal) {
    return (this.cursor - this.length + ordinal + this.capacity) % this.capacity;
  }

  at(ordinal) {
    return this.values[this._physicalIndex(ordinal)];
  }

  isValidAt(ordinal) {
    return this.valid[this._physicalIndex(ordinal)] === 1;
  }
}

function sampleTimestamps(firstTimestampNs, sampleCount, sampleRate) {
  const timestamps = new BigInt64Array(sampleCount);
  const rate = BigInt(sampleRate);
  for (let index = 0; index < sampleCount; index += 1) {
    timestamps[index] = firstTimestampNs
      + BigInt(index) * 1_000_000_000n / rate;
  }
  return timestamps;
}

function checkedCapacity(value, name) {
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} capacity must be a positive integer`);
  }
  return value;
}

export class WaveformStreamStore {
  constructor(configuration) {
    this.configure(configuration);
  }

  configure(configuration) {
    if (configuration?.protocol !== 'EWV1' || configuration?.version !== 2) {
      throw new Error('unsupported waveform protocol');
    }
    this.configuration = structuredClone(configuration);
    this.windowSeconds = configuration.window_seconds;
    this.exgSampleRate = configuration.exg_sample_rate;
    this.channelMask = configuration.channel_mask;
    const indices = [...configuration.channels].sort((left, right) => left - right);
    if (indices.some((value, index) => value < 0 || value > 3
      || (index > 0 && indices[index - 1] === value))) {
      throw new Error('hello contains invalid EXG channels');
    }
    const computedMask = indices.reduce((mask, index) => mask | (1 << index), 0);
    if (computedMask !== this.channelMask) {
      throw new Error('hello channel mask does not match channels');
    }
    const exgCapacity = checkedCapacity(configuration.capacities.exg, 'EXG');
    this.exgRings = new Map(indices.map((index) => [
      index,
      new TypedRing(exgCapacity, Float32Array, Number.NaN),
    ]));
    this.exgTimestampRing = new TypedRing(exgCapacity, BigInt64Array, 0n);
    this.latestExgSampleIndex = null;
    this.latestExgTimestampNs = null;
    this.latestExgHostArrivalNs = null;
    this.latestArrivalMs = null;
    this.latestExgArrivalMs = null;
    this._nextExgIndex = null;
  }

  reset() {
    for (const ring of this.exgRings.values()) ring.clear();
    this.exgTimestampRing.clear();
    this.latestExgSampleIndex = null;
    this.latestExgTimestampNs = null;
    this.latestExgHostArrivalNs = null;
    this.latestArrivalMs = null;
    this.latestExgArrivalMs = null;
    this._nextExgIndex = null;
  }

  _acceptPosition(firstIndex, nextIndex, capacity, clear) {
    if (nextIndex === null) return { accepted: true, gap: 0 };
    if (firstIndex < nextIndex) return { accepted: false, gap: 0 };
    const gap = firstIndex - nextIndex;
    if (gap >= BigInt(capacity)) {
      clear();
      return { accepted: true, gap: 0 };
    }
    return { accepted: true, gap: Number(gap) };
  }

  append(decoded, arrivalMs = performance.now()) {
    if (decoded.kind === 'exg') return this._appendExg(decoded, arrivalMs);
    return false;
  }

  _appendExg(decoded, arrivalMs) {
    const incomingMask = decoded.channelMask;
    if (decoded.sampleRate !== this.exgSampleRate || incomingMask !== this.channelMask) {
      const channels = decoded.channelIndices;
      this.configure({
        ...this.configuration,
        exg_sample_rate: decoded.sampleRate,
        channels,
        channel_mask: incomingMask,
        capacities: {
          ...this.configuration.capacities,
          exg: decoded.sampleRate * this.windowSeconds,
        },
      });
    }
    const capacity = this.exgRings.values().next().value?.capacity ?? 1;
    const position = this._acceptPosition(
      decoded.firstSampleIndex,
      this._nextExgIndex,
      capacity,
      () => {
        for (const ring of this.exgRings.values()) ring.clear();
        this.exgTimestampRing.clear();
        this._nextExgIndex = null;
      },
    );
    if (!position.accepted) return false;
    for (const ring of this.exgRings.values()) ring.appendGap(position.gap);
    this.exgTimestampRing.appendGap(position.gap);
    decoded.channelIndices.forEach((channel, index) => {
      this.exgRings.get(channel).append(decoded.values[index]);
    });
    this.exgTimestampRing.append(sampleTimestamps(
      decoded.firstTimestampNs,
      decoded.samplesPerChannel,
      decoded.sampleRate,
    ));
    this._nextExgIndex = decoded.firstSampleIndex + BigInt(decoded.samplesPerChannel);
    this.latestExgSampleIndex = this._nextExgIndex - 1n;
    this.latestExgTimestampNs = decoded.firstTimestampNs
      + BigInt(decoded.samplesPerChannel - 1) * 1_000_000_000n
        / BigInt(decoded.sampleRate);
    this.latestExgHostArrivalNs = decoded.hostArrivalNs;
    this.latestArrivalMs = arrivalMs;
    this.latestExgArrivalMs = arrivalMs;
    return true;
  }
}
