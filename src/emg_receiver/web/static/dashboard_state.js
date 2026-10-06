const DASHBOARD_STATE_KEY = 'emgReceiverDashboard';

export class DashboardStateHistory {
  constructor(history) {
    this.history = history;
  }

  load() {
    return this.history.state?.[DASHBOARD_STATE_KEY] ?? null;
  }

  save(snapshot) {
    const { development: _development, ...persistentSnapshot } = snapshot;
    this.history.replaceState({
      ...this.history.state,
      [DASHBOARD_STATE_KEY]: persistentSnapshot,
    }, '');
  }
}

export class DashboardStateStore {
  constructor(history) {
    this.persistence = new DashboardStateHistory(history);
    this.current = null;
  }

  restore() {
    this.current = this.persistence.load();
    return this.current;
  }

  replace(snapshot) {
    this.current = snapshot;
    try {
      this.persistence.save(snapshot);
    } catch (error) {
      if (error?.name !== 'SecurityError') throw error;
    }
    return this.current;
  }

  update(updater) {
    this.current = updater(this.current);
    return this.current;
  }
}
