export class DevelopmentReloader {
  constructor(reload) {
    this.reload = reload;
    this.token = null;
  }

  observe(snapshot) {
    const nextToken = snapshot?.development?.reload_token;
    if (!nextToken) return false;
    if (this.token === null) {
      this.token = nextToken;
      return false;
    }
    if (nextToken === this.token) return false;
    this.token = nextToken;
    this.reload();
    return true;
  }
}
