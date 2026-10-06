import assert from 'node:assert/strict';
import test from 'node:test';

let dashboardStateModule = null;
try {
  dashboardStateModule = await import('../../src/emg_receiver/web/static/dashboard_state.js');
} catch {
  // The assertion below reports the missing refresh-persistence behavior.
}

test('restores the last dashboard snapshot after a page refresh', () => {
  assert.equal(typeof dashboardStateModule?.DashboardStateHistory, 'function');

  let navigationState = { unrelated: 'preserved' };
  const history = {
    get state() {
      return navigationState;
    },
    replaceState(next) {
      navigationState = structuredClone(next);
    },
  };
  const snapshot = {
    receiver: { state: 'connected', protocol_ready: true, clock_ready: true },
    session: { state: 'idle' },
    waveform: { ready: true, received_samples: 2500 },
    plugins: [{ id: 'camera', state: 'running' }],
  };

  new dashboardStateModule.DashboardStateHistory(history).save(snapshot);

  const refreshedPage = new dashboardStateModule.DashboardStateHistory(history);
  assert.deepEqual(refreshedPage.load(), snapshot);
  assert.equal(navigationState.unrelated, 'preserved');
});

test('does not restore the development reload token into a refreshed page', () => {
  let navigationState = null;
  const history = {
    get state() {
      return navigationState;
    },
    replaceState(next) {
      navigationState = structuredClone(next);
    },
  };
  const dashboardState = new dashboardStateModule.DashboardStateHistory(history);

  dashboardState.save({
    receiver: { state: 'connected' },
    development: { reload_token: 'old-server' },
  });

  assert.deepEqual(dashboardState.load(), {
    receiver: { state: 'connected' },
  });
});

test('live telemetry updates do not repeatedly write browser history', () => {
  assert.equal(typeof dashboardStateModule?.DashboardStateStore, 'function');

  let historyWrites = 0;
  let navigationState = null;
  const history = {
    get state() {
      return navigationState;
    },
    replaceState(next) {
      historyWrites += 1;
      navigationState = structuredClone(next);
    },
  };
  const store = new dashboardStateModule.DashboardStateStore(history);
  store.replace({
    receiver: { state: 'connected', packet_count: 0 },
    waveform: { received_samples: 0 },
    plugins: [],
  });

  for (let index = 1; index <= 200; index += 1) {
    store.update((current) => ({
      ...current,
      receiver: { ...current.receiver, packet_count: index },
    }));
    store.update((current) => ({
      ...current,
      waveform: { ...current.waveform, received_samples: index * 13 },
    }));
  }

  assert.equal(historyWrites, 1);
  assert.equal(store.current.receiver.packet_count, 200);
  assert.equal(store.current.waveform.received_samples, 2600);
  const refreshedStore = new dashboardStateModule.DashboardStateStore(history);
  assert.equal(refreshedStore.restore().receiver.packet_count, 0);
});

test('history rate limiting cannot block the live dashboard state', () => {
  const history = {
    state: null,
    replaceState() {
      throw new DOMException('replaceState called too frequently', 'SecurityError');
    },
  };
  const store = new dashboardStateModule.DashboardStateStore(history);
  const snapshot = {
    receiver: { state: 'connected' },
    waveform: { ready: true },
    plugins: [],
  };

  assert.doesNotThrow(() => store.replace(snapshot));
  assert.deepEqual(store.current, snapshot);
});
