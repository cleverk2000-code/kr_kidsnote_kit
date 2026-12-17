if (!customElements.get('kr-kidsnote-kit-panel')) {
  customElements.define('kr-kidsnote-kit-panel', class extends HTMLElement {
    connectedCallback() {
      if (this._initialized) return;
      this._initialized = true;
      // ha-panel-custom has no fixed height, so height:100% collapsed to the
      // iframe default (150px) and only the header was visible. Size to the viewport.
      this.style.cssText = 'display:block;width:100%;height:100vh;height:100dvh;overflow:hidden;background:var(--primary-background-color,#fff);';
      this._iframe = document.createElement('iframe');
      this._iframe.src = '/api/kr_kidsnote_kit/panel/index.html?v=' + Date.now();
      this._iframe.style.cssText = 'width:100%;height:100%;border:0;display:block;';
      this._iframe.setAttribute('title', 'KR Kidsnote Kit');
      this._onMessage = (ev) => {
        if (ev.origin !== window.location.origin || ev.source !== this._iframe?.contentWindow) return;
        if (ev.data?.type === 'kr-kidsnote-toggle-sidebar') {
          this.dispatchEvent(new CustomEvent('hass-toggle-menu', { bubbles: true, composed: true }));
          return;
        }
        if (ev.data && (ev.data.type === 'kr-kidsnote-ready' ||
            ev.data.type === 'kr-kidsnote-token-request')) {
          this._pushAuth();
        }
      };
      window.addEventListener('message', this._onMessage);
      // HA access tokens expire after ~30 minutes. Re-push a fresh one every
      // minute and when the tab becomes visible again, so the viewer never
      // sends an expired token (each 401 counts toward http ip_ban).
      this._authTimer = setInterval(() => this._pushAuth(), 60 * 1000);
      this._onVisible = () => {
        if (document.visibilityState === 'visible') this._pushAuth();
      };
      document.addEventListener('visibilitychange', this._onVisible);
      this._iframe.addEventListener('load', () => this._pushAuth());
      this.appendChild(this._iframe);
    }
    disconnectedCallback() {
      if (this._onMessage) {
        window.removeEventListener('message', this._onMessage);
      }
      if (this._authTimer) clearInterval(this._authTimer);
      if (this._onVisible) {
        document.removeEventListener('visibilitychange', this._onVisible);
      }
      this._iframe?.remove();
      this._initialized = false;
    }
    set hass(hass) {
      this._hass = hass;
      this._pushAuth();
    }
    async _freshToken() {
      const auth = this._hass && this._hass.auth;
      if (!auth || !auth.data) return null;
      const expires = auth.data.expires || 0;
      // Refresh when expired or within 2 minutes of expiry.
      if (!expires || Date.now() > expires - 120 * 1000) {
        if (!this._refreshing) {
          this._refreshing = Promise.resolve()
            .then(() => auth.refreshAccessToken())
            .catch(() => {})
            .finally(() => { this._refreshing = null; });
        }
        await this._refreshing;
      }
      const data = auth.data;
      if (!data || !data.access_token) return null;
      if (data.expires && Date.now() > data.expires) return null;
      return { token: data.access_token, expires: data.expires || 0 };
    }
    async _pushAuth() {
      if (!this._iframe || !this._iframe.contentWindow) return;
      const fresh = await this._freshToken();
      if (!fresh || !this._iframe || !this._iframe.contentWindow) return;
      this._iframe.contentWindow.postMessage(
        { type: 'kr-kidsnote-auth', token: fresh.token, expires: fresh.expires },
        window.location.origin
      );
    }
  });
}
