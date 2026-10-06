import assert from 'node:assert/strict';
import test from 'node:test';

import { DevelopmentReloader } from '../../src/emg_receiver/web/static/development_reload.js';

test('reloads once only when the development server instance changes', () => {
  let reloads = 0;
  const reloader = new DevelopmentReloader(() => { reloads += 1; });

  assert.equal(reloader.observe({}), false);
  assert.equal(reloader.observe({ development: { reload_token: 'first' } }), false);
  assert.equal(reloader.observe({ development: { reload_token: 'first' } }), false);
  assert.equal(reloader.observe({ development: { reload_token: 'second' } }), true);
  assert.equal(reloads, 1);
  assert.equal(reloader.observe({ development: { reload_token: 'second' } }), false);
  assert.equal(reloads, 1);
});
