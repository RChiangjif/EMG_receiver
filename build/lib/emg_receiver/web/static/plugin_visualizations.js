function errorMessage(error) {
  if (error instanceof Error && error.message) return error.message;
  return String(error || 'unknown visualization error');
}

const GLOBAL_VISUALIZATION_EVENTS = new Set(['session.recording']);

export class PluginVisualizationHost {
  constructor({
    container,
    importer = (url) => import(url),
    moduleUrl = (pluginId) => `/api/v1/plugins/${encodeURIComponent(pluginId)}/frontend.js`,
    logger = console,
  } = {}) {
    if (!container) throw new TypeError('visualization container is required');
    this.container = container;
    this.importer = importer;
    this.moduleUrl = moduleUrl;
    this.logger = logger;
    this.records = new Map();
    this.teardowns = new Map();
    this.reconcileVersion = 0;
  }

  async reconcile(plugins) {
    const version = ++this.reconcileVersion;
    const desired = new Map(
      (Array.isArray(plugins) ? plugins : [])
        .filter((plugin) => (
          plugin
          && typeof plugin.id === 'string'
          && plugin.state === 'running'
          && typeof plugin.frontend_module === 'string'
          && plugin.frontend_module.length > 0
        ))
        .map((plugin) => [plugin.id, plugin]),
    );

    const removals = [];
    for (const [pluginId, record] of this.records) {
      const plugin = desired.get(pluginId);
      if (!plugin || plugin.frontend_module !== record.frontendModule) {
        removals.push(this.#teardown(record));
      }
    }
    if (removals.length) await Promise.allSettled(removals);
    if (version !== this.reconcileVersion) return;

    const pendingTeardowns = [...desired.keys()]
      .map((pluginId) => this.teardowns.get(pluginId))
      .filter(Boolean);
    if (pendingTeardowns.length) await Promise.allSettled(pendingTeardowns);
    if (version !== this.reconcileVersion) return;

    const mounts = [];
    for (const plugin of desired.values()) {
      let record = this.records.get(plugin.id);
      if (!record) {
        record = this.#createRecord(plugin);
        this.records.set(plugin.id, record);
        mounts.push(this.#mount(record));
      } else {
        record.plugin = plugin;
        record.produces = new Set(Array.isArray(plugin.produces) ? plugin.produces : []);
      }
      this.container.append(record.root);
    }
    await Promise.allSettled(mounts);
  }

  dispatch(event) {
    if (!event || typeof event.type !== 'string') return;
    for (const record of this.records.values()) {
      if (!GLOBAL_VISUALIZATION_EVENTS.has(event.type)
        && !record.produces.has(event.type)) continue;
      if (record.state === 'loading') {
        record.bufferedEvent = event;
      } else if (record.state === 'mounted' && record.instance) {
        this.#sendEvent(record, event);
      }
    }
  }

  async destroyAll() {
    this.reconcileVersion += 1;
    const records = [...this.records.values()];
    await Promise.allSettled(records.map((record) => this.#teardown(record)));
  }

  #createRecord(plugin) {
    const root = this.container.ownerDocument.createElement('article');
    root.className = 'plugin-visualization';
    root.dataset.pluginId = plugin.id;
    return {
      plugin,
      frontendModule: plugin.frontend_module,
      produces: new Set(Array.isArray(plugin.produces) ? plugin.produces : []),
      root,
      token: Symbol(plugin.id),
      state: 'loading',
      instance: null,
      bufferedEvent: null,
      errorElement: null,
      errorLogged: false,
      teardownPromise: null,
    };
  }

  async #mount(record) {
    const token = record.token;
    try {
      const module = await this.importer(this.moduleUrl(record.plugin.id));
      if (typeof module?.createVisualization !== 'function') {
        throw new TypeError('frontend module must export createVisualization()');
      }
      const instance = await module.createVisualization({
        root: record.root,
        plugin: record.plugin,
      });
      if (!instance
        || typeof instance.onEvent !== 'function'
        || typeof instance.destroy !== 'function') {
        throw new TypeError('createVisualization() must return onEvent() and destroy()');
      }
      if (record.token !== token || this.records.get(record.plugin.id) !== record) {
        await this.#destroyInstance(record, instance);
        return;
      }
      record.instance = instance;
      record.state = 'mounted';
      if (record.bufferedEvent) {
        const latest = record.bufferedEvent;
        record.bufferedEvent = null;
        this.#sendEvent(record, latest);
      }
    } catch (error) {
      if (record.token === token && this.records.get(record.plugin.id) === record) {
        record.state = 'error';
        this.#reportError(record, error);
      }
    }
  }

  #sendEvent(record, event) {
    try {
      Promise.resolve(record.instance.onEvent(event)).catch((error) => {
        this.#reportError(record, error);
      });
    } catch (error) {
      this.#reportError(record, error);
    }
  }

  #teardown(record) {
    if (record.teardownPromise) return record.teardownPromise;
    record.token = Symbol(record.plugin.id);
    if (this.records.get(record.plugin.id) === record) {
      this.records.delete(record.plugin.id);
    }
    record.state = 'destroying';
    record.bufferedEvent = null;
    const teardown = (async () => {
      if (record.instance) {
        await this.#destroyInstance(record, record.instance);
        record.instance = null;
      }
      record.root.remove();
    })();
    record.teardownPromise = teardown;
    this.teardowns.set(record.plugin.id, teardown);
    void teardown.finally(() => {
      if (this.teardowns.get(record.plugin.id) === teardown) {
        this.teardowns.delete(record.plugin.id);
      }
    });
    return teardown;
  }

  async #destroyInstance(record, instance) {
    try {
      await instance.destroy();
    } catch (error) {
      this.#reportError(record, error);
    }
  }

  #reportError(record, error) {
    if (!record.errorElement) {
      record.errorElement = record.root.ownerDocument.createElement('p');
      record.errorElement.className = 'plugin-visualization-error';
      record.root.append(record.errorElement);
    }
    record.errorElement.textContent = `${record.plugin.name}: ${errorMessage(error)}`;
    if (!record.errorLogged && typeof this.logger?.error === 'function') {
      record.errorLogged = true;
      this.logger.error(`PLUGIN VISUALIZATION ${record.plugin.id}:`, error);
    }
  }
}
