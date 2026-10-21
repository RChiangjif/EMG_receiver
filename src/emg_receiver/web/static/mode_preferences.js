const STORAGE_KEY = 'emgReceiverModePreferences';

export class ModePreferences {
  constructor(storage) {
    this.storage = storage;
    this.current = JSON.parse(storage.getItem(STORAGE_KEY) || '{}');
  }

  get(mode) {
    return this.current[mode] ?? {};
  }

  save(mode, settings) {
    this.current[mode] = { ...this.get(mode), ...settings };
    this.persist();
  }

  persist() {
    this.storage.setItem(STORAGE_KEY, JSON.stringify(this.current));
  }
}
