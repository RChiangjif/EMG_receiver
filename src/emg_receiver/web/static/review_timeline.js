export function nearestFrameIndex(frames, timestampNs) {
  if (!Array.isArray(frames) || frames.length === 0) return -1;
  let low = 0;
  let high = frames.length - 1;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if (Number(frames[middle].timestamp_ns) < Number(timestampNs)) low = middle + 1;
    else high = middle;
  }
  if (low === 0) return 0;
  const before = Math.abs(Number(timestampNs) - Number(frames[low - 1].timestamp_ns));
  const after = Math.abs(Number(frames[low].timestamp_ns) - Number(timestampNs));
  return before <= after ? low - 1 : low;
}

export function mediaTimeForTimestamp(frames, timestampNs, durationSeconds) {
  const index = nearestFrameIndex(frames, timestampNs);
  if (index < 0 || frames.length < 2 || !Number.isFinite(durationSeconds)) return 0;
  return index / (frames.length - 1) * durationSeconds;
}

export function correctedPlaybackRate(frames, durationSeconds) {
  if (!Array.isArray(frames) || frames.length < 2 || !Number.isFinite(durationSeconds)) return 1;
  const recordedSeconds = (
    Number(frames.at(-1).timestamp_ns) - Number(frames[0].timestamp_ns)
  ) / 1_000_000_000;
  if (!(recordedSeconds > 0) || !(durationSeconds > 0)) return 1;
  return durationSeconds / recordedSeconds;
}

export function timestampForMediaTime(frames, mediaTime, durationSeconds) {
  if (!Array.isArray(frames) || frames.length === 0) return null;
  if (frames.length === 1 || !(durationSeconds > 0)) {
    return Number(frames[0].timestamp_ns);
  }
  const position = Math.max(0, Math.min(
    frames.length - 1,
    Number(mediaTime) / durationSeconds * (frames.length - 1),
  ));
  const before = Math.floor(position);
  const after = Math.min(frames.length - 1, before + 1);
  const fraction = position - before;
  const beforeTimestamp = Number(frames[before].timestamp_ns);
  const afterTimestamp = Number(frames[after].timestamp_ns);
  return beforeTimestamp + (afterTimestamp - beforeTimestamp) * fraction;
}

export function timelineX(timestamp, { startNs, endNs, width }) {
  return (Number(timestamp) - startNs) / (endNs - startNs) * width;
}

export function hipAngleTimelineGeometry(rows, range) {
  const segments = [];
  let segment = null;
  for (const row of rows) {
    const timestamp = Number(row.timestamp_ns);
    if (timestamp < range.startNs || timestamp > range.endNs) continue;
    if (row.hip_angle == null) {
      segment = null;
      continue;
    }
    if (segment === null) {
      segment = [];
      segments.push(segment);
    }
    segment.push({
      x: timelineX(timestamp, range),
      y: (1 - Number(row.hip_angle) / 180) * range.height,
    });
  }
  return segments;
}

export function modelTimelineGeometry(series, range) {
  const { startNs, endNs, height } = range;
  const x = (timestamp) => timelineX(timestamp, range);
  const probabilities = [];
  (series.timestamps_ns || []).forEach((timestamp, index) => {
    if (Number(timestamp) < startNs || Number(timestamp) > endNs) return;
    probabilities.push({
      x: x(timestamp),
      y: (1 - Number(series.rising_probabilities[index])) * height,
    });
  });
  return {
    probabilities,
    thresholdY: (1 - Number(series.threshold)) * height,
    triggers: (series.trigger_marker_timestamps_ns || [])
      .filter((timestamp) => Number(timestamp) >= startNs && Number(timestamp) <= endNs)
      .map(x),
  };
}

export function riseLabelGeometry(riseTimestampsNs, range) {
  const { startNs, endNs, width } = range;
  const span = endNs - startNs;
  const bands = [];
  const markers = [];
  for (const value of riseTimestampsNs || []) {
    const timestamp = Number(value);
    const left = Math.max(startNs, timestamp - 100_000_000);
    const right = Math.min(endNs, timestamp);
    if (right > left) {
      bands.push({
        x: timelineX(left, range),
        width: (right - left) / span * width,
      });
    }
    if (timestamp >= startNs && timestamp <= endNs) {
      markers.push(timelineX(timestamp, range));
    }
  }
  return { bands, markers };
}

export function categoricalTimelineGeometry(rows, range, labelKey) {
  const { startNs, endNs, width } = range;
  const visible = (Array.isArray(rows) ? rows : [])
    .filter((row) => Number.isFinite(Number(row.timestamp_ns)))
    .sort((left, right) => Number(left.timestamp_ns) - Number(right.timestamp_ns));
  const runs = [];
  visible.forEach((row) => {
    const label = String(row[labelKey] ?? row.state ?? 'UNKNOWN').toUpperCase();
    const timestamp = Number(row.timestamp_ns);
    const current = runs.at(-1);
    if (current?.label === label) current.endNs = timestamp;
    else runs.push({ label, startNs: timestamp, endNs: timestamp });
  });
  return runs.flatMap((run, index) => {
    const left = Math.max(startNs, run.startNs);
    const right = Math.min(endNs, runs[index + 1]?.startNs ?? run.endNs);
    if (right < startNs || left > endNs) return [];
    return [{
      label: run.label,
      x: timelineX(left, range),
      width: Math.max(1, (right - left) / (endNs - startNs) * width),
    }];
  });
}
