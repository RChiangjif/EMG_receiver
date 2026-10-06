import assert from 'node:assert/strict';
import test from 'node:test';

import { PluginVisualizationHost } from '../../src/emg_receiver/web/static/plugin_visualizations.js';

class FakeElement {
  constructor(tagName, ownerDocument) {
    this.tagName = tagName.toUpperCase();
    this.ownerDocument = ownerDocument;
    this.children = [];
    this.parentNode = null;
    this.className = '';
    this.dataset = {};
    this.textContent = '';
  }

  append(...nodes) {
    nodes.forEach((node) => {
      if (node.parentNode) {
        node.parentNode.children = node.parentNode.children.filter((item) => item !== node);
      }
      this.children.push(node);
      node.parentNode = this;
    });
  }

  remove() {
    if (!this.parentNode) return;
    this.parentNode.children = this.parentNode.children.filter((item) => item !== this);
    this.parentNode = null;
  }
}

class FakeDocument {
  createElement(tagName) {
    return new FakeElement(tagName, this);
  }
}

function createContainer() {
  const document = new FakeDocument();
  return new FakeElement('div', document);
}

function plugin(id, overrides = {}) {
  return {
    id,
    name: id.toUpperCase(),
    state: 'running',
    produces: [`plugin.result.${id}`],
    frontend_module: 'frontend.js',
    ...overrides,
  };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((accept, decline) => {
    resolve = accept;
    reject = decline;
  });
  return { promise, resolve, reject };
}

function tick() {
  return new Promise((resolve) => setImmediate(resolve));
}

test('mounts a running visualization once and preserves plugin order', async () => {
  const container = createContainer();
  let factoryCalls = 0;
  const host = new PluginVisualizationHost({
    container,
    importer: async () => ({
      createVisualization() {
        factoryCalls += 1;
        return { onEvent() {}, destroy() {} };
      },
    }),
  });
  const first = plugin('first');
  const second = plugin('second');
  const headless = plugin('headless', { frontend_module: null });

  await host.reconcile([second, headless, first]);
  await host.reconcile([first, second, headless]);

  assert.equal(factoryCalls, 2);
  assert.deepEqual(container.children.map((item) => item.dataset.pluginId), [
    'first',
    'second',
  ]);
});

test('dispatches only declared event types and supports shared producers', async () => {
  const container = createContainer();
  const received = new Map();
  const host = new PluginVisualizationHost({
    container,
    importer: async (url) => {
      const id = url.split('/').at(-2);
      received.set(id, []);
      return {
        createVisualization() {
          return {
            onEvent(event) { received.get(id).push(event.type); },
            destroy() {},
          };
        },
      };
    },
  });
  await host.reconcile([
    plugin('alpha', { produces: ['shared', 'alpha.only'] }),
    plugin('beta', { produces: ['shared'] }),
  ]);

  host.dispatch({ type: 'shared', payload: {} });
  host.dispatch({ type: 'alpha.only', payload: {} });
  host.dispatch({ type: 'ignored', payload: {} });

  assert.deepEqual(received.get('alpha'), ['shared', 'alpha.only']);
  assert.deepEqual(received.get('beta'), ['shared']);
});

test('broadcasts the recording boundary to every mounted visualization', async () => {
  const container = createContainer();
  const received = new Map();
  const host = new PluginVisualizationHost({
    container,
    importer: async (url) => {
      const id = url.split('/').at(-2);
      received.set(id, []);
      return {
        createVisualization() {
          return {
            onEvent(event) { received.get(id).push(event.type); },
            destroy() {},
          };
        },
      };
    },
  });
  await host.reconcile([plugin('alpha'), plugin('mediapipe_gesture')]);

  host.dispatch({
    type: 'session.recording',
    payload: { started_epoch_ns: 2_500_000_000 },
  });

  assert.deepEqual(received.get('alpha'), ['session.recording']);
  assert.deepEqual(received.get('mediapipe_gesture'), ['session.recording']);
});

test('replays only the latest matching event received while importing', async () => {
  const container = createContainer();
  const loading = deferred();
  const received = [];
  const host = new PluginVisualizationHost({
    container,
    importer: () => loading.promise,
  });

  const mounting = host.reconcile([plugin('slow')]);
  host.dispatch({ type: 'plugin.result.slow', payload: { value: 1 } });
  host.dispatch({ type: 'ignored', payload: { value: 2 } });
  host.dispatch({ type: 'plugin.result.slow', payload: { value: 3 } });
  loading.resolve({
    createVisualization() {
      return {
        onEvent(event) { received.push(event.payload.value); },
        destroy() {},
      };
    },
  });
  await mounting;

  assert.deepEqual(received, [3]);
});

test('disable and removal destroy each mounted visualization once', async () => {
  const container = createContainer();
  const destroys = new Map();
  const host = new PluginVisualizationHost({
    container,
    importer: async (url) => {
      const id = url.split('/').at(-2);
      destroys.set(id, 0);
      return {
        createVisualization() {
          return {
            onEvent() {},
            destroy() { destroys.set(id, destroys.get(id) + 1); },
          };
        },
      };
    },
  });
  const alpha = plugin('alpha');
  const beta = plugin('beta');
  await host.reconcile([alpha, beta]);

  await host.reconcile([{ ...alpha, state: 'disabled' }, beta]);
  await host.reconcile([]);

  assert.equal(destroys.get('alpha'), 1);
  assert.equal(destroys.get('beta'), 1);
  assert.equal(container.children.length, 0);
});

test('disable during an asynchronous factory destroys the stale instance', async () => {
  const container = createContainer();
  const factoryResult = deferred();
  let destroys = 0;
  const host = new PluginVisualizationHost({
    container,
    importer: async () => ({
      createVisualization: () => factoryResult.promise,
    }),
  });

  const mounting = host.reconcile([plugin('slow')]);
  await tick();
  await host.reconcile([{ ...plugin('slow'), state: 'disabled' }]);
  factoryResult.resolve({
    onEvent() {},
    destroy() { destroys += 1; },
  });
  await mounting;

  assert.equal(destroys, 1);
  assert.equal(container.children.length, 0);
});

test('a stale reconcile cannot remount plugins after a newer snapshot disables them', async () => {
  const container = createContainer();
  const destroyingAlpha = deferred();
  const host = new PluginVisualizationHost({
    container,
    importer: async (url) => {
      const id = url.split('/').at(-2);
      return {
        createVisualization() {
          return {
            onEvent() {},
            destroy() {
              return id === 'alpha' ? destroyingAlpha.promise : undefined;
            },
          };
        },
      };
    },
  });
  await host.reconcile([plugin('alpha')]);

  const stale = host.reconcile([plugin('beta')]);
  await tick();
  await host.reconcile([]);
  destroyingAlpha.resolve();
  await stale;

  assert.equal(container.children.length, 0);
});

test('import and factory failures stay in one panel and do not retry while running', async () => {
  const container = createContainer();
  let brokenImports = 0;
  const host = new PluginVisualizationHost({
    container,
    logger: { error() {} },
    importer: async (url) => {
      if (url.includes('/broken/')) {
        brokenImports += 1;
        throw new Error('download failed');
      }
      return {};
    },
  });
  const broken = plugin('broken');
  const invalid = plugin('invalid');

  await host.reconcile([broken, invalid]);
  await host.reconcile([broken, invalid]);

  assert.equal(brokenImports, 1);
  container.children.forEach((panel) => {
    assert.equal(
      panel.children.filter((item) => item.className === 'plugin-visualization-error').length,
      1,
    );
  });
});

test('event and destroy failures do not interrupt healthy visualizations', async () => {
  const container = createContainer();
  const healthyEvents = [];
  let healthyDestroyed = false;
  const host = new PluginVisualizationHost({
    container,
    logger: { error() {} },
    importer: async (url) => {
      const id = url.split('/').at(-2);
      return {
        createVisualization() {
          if (id === 'broken') {
            return {
              async onEvent() { throw new Error('render failed'); },
              destroy() { throw new Error('cleanup failed'); },
            };
          }
          return {
            onEvent(event) { healthyEvents.push(event.type); },
            destroy() { healthyDestroyed = true; },
          };
        },
      };
    },
  });
  const produced = { produces: ['shared'] };
  await host.reconcile([plugin('broken', produced), plugin('healthy', produced)]);

  host.dispatch({ type: 'shared', payload: {} });
  await tick();
  await host.destroyAll();

  assert.deepEqual(healthyEvents, ['shared']);
  assert.equal(healthyDestroyed, true);
  assert.equal(container.children.length, 0);
});

test('repeated event failures update one diagnostic without flooding the logger', async () => {
  const container = createContainer();
  const logged = [];
  const host = new PluginVisualizationHost({
    container,
    logger: { error(...args) { logged.push(args); } },
    importer: async () => ({
      createVisualization() {
        return {
          onEvent() { throw new Error('render failed'); },
          destroy() {},
        };
      },
    }),
  });
  await host.reconcile([plugin('broken')]);

  for (let index = 0; index < 100; index += 1) {
    host.dispatch({ type: 'plugin.result.broken', payload: { index } });
  }

  const panel = container.children[0];
  assert.equal(logged.length, 1);
  assert.equal(
    panel.children.filter((item) => item.className === 'plugin-visualization-error').length,
    1,
  );
});
