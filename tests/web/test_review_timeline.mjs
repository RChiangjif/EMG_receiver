import assert from 'node:assert/strict';
import test from 'node:test';
import * as timeline from '../../src/emg_receiver/web/static/review_timeline.js';

import {
  categoricalTimelineGeometry,
  correctedPlaybackRate,
  mediaTimeForTimestamp,
  modelTimelineGeometry,
  nearestFrameIndex,
  timestampForMediaTime,
} from '../../src/emg_receiver/web/static/review_timeline.js';


const frames = [
  { frame_id: 10, timestamp_ns: 1_000_000_000 },
  { frame_id: 11, timestamp_ns: 1_100_000_000 },
  { frame_id: 12, timestamp_ns: 1_350_000_000 },
];

test('nearest camera frame uses timestamp distance with deterministic earlier tie', () => {
  assert.equal(nearestFrameIndex(frames, 1_225_000_000), 1);
  assert.equal(nearestFrameIndex(frames, 2_000_000_000), 2);
  assert.equal(nearestFrameIndex([], 2_000_000_000), -1);
});

test('seek maps nearest frame index into MP4 media duration', () => {
  assert.equal(mediaTimeForTimestamp(frames, 1_225_000_000, 6), 3);
  assert.equal(mediaTimeForTimestamp([], 1_225_000_000, 6), 0);
});

test('playback rate corrects MP4 duration against recorded timestamp range', () => {
  assert.equal(correctedPlaybackRate(frames, 7), 20);
  assert.equal(correctedPlaybackRate([], 7), 1);
});

test('video playback interpolates a continuous recorded timestamp between camera frames', () => {
  assert.equal(timestampForMediaTime(frames, 0, 6), 1_000_000_000);
  assert.equal(timestampForMediaTime(frames, 1.5, 6), 1_050_000_000);
  assert.equal(timestampForMediaTime(frames, 3, 6), 1_100_000_000);
  assert.equal(timestampForMediaTime(frames, 4.5, 6), 1_225_000_000);
  assert.equal(timestampForMediaTime(frames, 6, 6), 1_350_000_000);
});

test('model geometry keeps probability at inference time and marker at trigger time', () => {
  const geometry = modelTimelineGeometry({
    timestamps_ns: [4_000_000_000, 5_000_000_000],
    rising_probabilities: [0.25, 0.75],
    trigger_marker_timestamps_ns: [5_100_000_000],
    threshold: 0.6,
  }, { startNs: 2_500_000_000, endNs: 7_500_000_000, width: 500, height: 100 });

  assert.deepEqual(geometry.probabilities, [{ x: 150, y: 75 }, { x: 250, y: 25 }]);
  assert.equal(geometry.thresholdY, 40);
  assert.deepEqual(geometry.triggers, [260]);
});

test('recorded plugin categorical geometry is centered on the review playhead', () => {
  const geometry = categoricalTimelineGeometry([
    { timestamp_ns: 3_000_000_000, gesture: 'OPEN' },
    { timestamp_ns: 4_000_000_000, gesture: 'OPEN' },
    { timestamp_ns: 5_000_000_000, gesture: 'FIST' },
  ], { startNs: 2_500_000_000, endNs: 7_500_000_000, width: 500 }, 'gesture');

  assert.deepEqual(geometry, [
    { label: 'OPEN', x: 50, width: 200 },
    { label: 'FIST', x: 250, width: 1 },
  ]);
});

test('camera rising label marks only the 100 ms before rise onset', () => {
  const geometry = timeline.riseLabelGeometry(
    [950_000_000, 1_100_000_000, 1_450_000_000],
    { startNs: 900_000_000, endNs: 1_400_000_000, width: 500 },
  );

  assert.deepEqual(geometry.bands, [
    { x: 0, width: 50 },
    { x: 100, width: 100 },
    { x: 450, width: 50 },
  ]);
  assert.deepEqual(geometry.markers, [50, 200]);
});

test('review keeps past left and future right and moves events left as playback advances', () => {
  const range = {
    startNs: 2_500_000_000, endNs: 7_500_000_000, width: 500, height: 100,
  };
  assert.equal(timeline.timelineX(7_500_000_000, range), 500);
  assert.equal(timeline.timelineX(5_000_000_000, range), 250);
  assert.equal(timeline.timelineX(2_500_000_000, range), 0);
  assert.equal(timeline.timelineX(5_000_000_000, {
    ...range, startNs: 3_500_000_000, endNs: 8_500_000_000,
  }), 150);
  const geometry = modelTimelineGeometry({
    timestamps_ns: [4_000_000_000, 6_000_000_000],
    rising_probabilities: [0.25, 0.75],
    trigger_marker_timestamps_ns: [5_100_000_000],
    threshold: 0.6,
  }, range);
  assert.deepEqual(geometry.probabilities, [{ x: 150, y: 75 }, { x: 350, y: 25 }]);
  assert.deepEqual(geometry.triggers, [260]);
});

test('review bands retain positive widths and rising remains before its onset', () => {
  const range = { startNs: 900_000_000, endNs: 1_400_000_000, width: 500 };
  const geometry = timeline.riseLabelGeometry([950_000_000, 1_100_000_000, 1_450_000_000], range);
  assert.deepEqual(geometry.bands, [
    { x: 0, width: 50 }, { x: 100, width: 100 }, { x: 450, width: 50 },
  ]);
  assert.deepEqual(geometry.markers, [50, 200]);
  assert.deepEqual(categoricalTimelineGeometry([
    { timestamp_ns: 900_000_000, state: 'SITTING' },
    { timestamp_ns: 1_100_000_000, state: 'STANDING' },
    { timestamp_ns: 1_400_000_000, state: 'STANDING' },
  ], range, 'state'), [
    { label: 'SITTING', x: 0, width: 200 },
    { label: 'STANDING', x: 200, width: 300 },
  ]);
});

test('hip angle uses the full 0–180 degree axis and breaks the curve at missing poses', () => {
  const rows = [
    { timestamp_ns: 0, hip_angle: 0 },
    { timestamp_ns: 1_000_000_000, hip_angle: 90 },
    { timestamp_ns: 2_000_000_000, hip_angle: null },
    { timestamp_ns: 3_000_000_000, hip_angle: 180 },
  ];
  const range = { startNs: 0, endNs: 5_000_000_000, width: 500, height: 180 };
  assert.deepEqual(timeline.hipAngleTimelineGeometry(rows, range), [
    [{ x: 0, y: 180 }, { x: 100, y: 90 }], [{ x: 300, y: 0 }],
  ]);
});
