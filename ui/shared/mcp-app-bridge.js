// Zero-dependency SEP-1865 MCP Apps JSON-RPC 2.0 PostMessage bridge.
// Tolerates reshaped or extra host payload fields without strict Zod validation.

export const LATEST_PROTOCOL_VERSION = '2026-01-26';
export const INITIALIZE_METHOD = 'ui/initialize';
export const INITIALIZED_METHOD = 'ui/notifications/initialized';
export const SIZE_CHANGED_METHOD = 'ui/notifications/size-changed';
export const TOOL_INPUT_METHOD = 'ui/notifications/tool-input';
export const TOOL_INPUT_PARTIAL_METHOD = 'ui/notifications/tool-input-partial';
export const TOOL_RESULT_METHOD = 'ui/notifications/tool-result';
export const TOOL_CANCELLED_METHOD = 'ui/notifications/tool-cancelled';
export const HOST_CONTEXT_CHANGED_METHOD = 'ui/notifications/host-context-changed';
export const RESOURCE_TEARDOWN_METHOD = 'ui/resource-teardown';
export const REQUEST_TEARDOWN_METHOD = 'ui/notifications/request-teardown';
export const OPEN_LINK_METHOD = 'ui/open-link';
export const MESSAGE_METHOD = 'ui/message';
export const UPDATE_MODEL_CONTEXT_METHOD = 'ui/update-model-context';
export const REQUEST_DISPLAY_MODE_METHOD = 'ui/request-display-mode';

const CALL_TOOL_METHOD = 'tools/call';
const DEFAULT_TIMEOUT_MS = 60_000;

const NOTIFICATION_EVENTS = {
  [TOOL_INPUT_METHOD]: 'toolinput',
  [TOOL_INPUT_PARTIAL_METHOD]: 'toolinputpartial',
  [TOOL_RESULT_METHOD]: 'toolresult',
  [TOOL_CANCELLED_METHOD]: 'toolcancelled',
  [HOST_CONTEXT_CHANGED_METHOD]: 'hostcontextchanged',
};

const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

export class App {
  constructor(appInfo, capabilities = {}, options = { autoResize: true }) {
    this._appInfo = appInfo || { name: 'ForkOps MCP App', version: '1.0.0' };
    this._capabilities = isObj(capabilities) ? capabilities : {};
    this.options = { autoResize: true, ...(isObj(options) ? options : {}) };
    this._hostCapabilities = undefined;
    this._hostInfo = undefined;
    this._hostContext = undefined;
    this._nextId = 1;
    this._pending = new Map();
    this._handlers = Object.create(null);
    this._listeners = new Map();
    this._connected = false;
    this._initialized = false;
    this._win = null;
    this._sendFn = null;
    this._cleanupTransport = null;
    this._stopAutoResize = null;
    this.onteardown = undefined;
    this.onclose = undefined;
    this.onerror = undefined;
  }

  getHostCapabilities() { return this._hostCapabilities; }
  getHostVersion() { return this._hostInfo; }
  getHostContext() { return this._hostContext; }

  get ontoolinput() { return this._handlers.toolinput; }
  set ontoolinput(fn) { this._handlers.toolinput = fn; }
  get ontoolinputpartial() { return this._handlers.toolinputpartial; }
  set ontoolinputpartial(fn) { this._handlers.toolinputpartial = fn; }
  get ontoolresult() { return this._handlers.toolresult; }
  set ontoolresult(fn) { this._handlers.toolresult = fn; }
  get ontoolcancelled() { return this._handlers.toolcancelled; }
  set ontoolcancelled(fn) { this._handlers.toolcancelled = fn; }
  get onhostcontextchanged() { return this._handlers.hostcontextchanged; }
  set onhostcontextchanged(fn) { this._handlers.hostcontextchanged = fn; }

  addEventListener(name, fn) {
    if (typeof fn !== 'function') return;
    let list = this._listeners.get(name);
    if (!list) { list = []; this._listeners.set(name, list); }
    list.push(fn);
  }

  removeEventListener(name, fn) {
    const list = this._listeners.get(name);
    if (!list) return;
    const idx = list.indexOf(fn);
    if (idx !== -1) list.splice(idx, 1);
  }

  _dispatch(name, params) {
    if (name === 'hostcontextchanged' && isObj(params)) {
      this._hostContext = { ...(this._hostContext || {}), ...params };
    }
    const fns = [];
    if (typeof this._handlers[name] === 'function') fns.push(this._handlers[name]);
    const extra = this._listeners.get(name);
    if (extra?.length) fns.push(...extra);
    for (const fn of fns) {
      try {
        Promise.resolve(fn(params)).catch((err) => this.onerror?.(err));
      } catch (err) {
        this.onerror?.(err);
      }
    }
  }

  _post(message) {
    if (!this._connected || !this._sendFn) throw new Error('Not connected');
    this._sendFn(message);
  }

  _notify(method, params) {
    try {
      this._post(params !== undefined ? { jsonrpc: '2.0', method, params } : { jsonrpc: '2.0', method });
      return Promise.resolve();
    } catch (err) {
      return Promise.reject(err);
    }
  }

  _request(method, params, opts = {}) {
    if (!this._connected || !this._sendFn) return Promise.reject(new Error('Not connected'));
    const id = this._nextId++;
    const timeoutMs = Number.isFinite(opts?.timeout) ? opts.timeout : (this.options.timeoutMs ?? DEFAULT_TIMEOUT_MS);
    return new Promise((resolve, reject) => {
      const entry = {
        resolve,
        reject,
        timeoutMs,
        resetOnProgress: Boolean(opts?.resetTimeoutOnProgress),
        timer: null,
      };
      const arm = () => {
        if (entry.timer !== null) clearTimeout(entry.timer);
        if (timeoutMs > 0) {
          entry.timer = setTimeout(() => {
            if (!this._pending.delete(id)) return;
            const err = new Error(`Request timed out (${method})`);
            err.code = -32001;
            reject(err);
          }, timeoutMs);
          entry.timer?.unref?.();
        }
      };
      entry.arm = arm;
      this._pending.set(id, entry);
      arm();
      try {
        this._post(params !== undefined ? { jsonrpc: '2.0', id, method, params } : { jsonrpc: '2.0', id, method });
      } catch (err) {
        if (entry.timer !== null) clearTimeout(entry.timer);
        this._pending.delete(id);
        reject(err);
      }
    });
  }

  _reply(id, payload) {
    if (!this._connected || !this._sendFn) return;
    try { this._sendFn({ jsonrpc: '2.0', id, ...payload }); } catch (err) { this.onerror?.(err); }
  }

  _handleMessage(msg) {
    if (!isObj(msg) || msg.jsonrpc !== '2.0') return;
    const hasId = msg.id !== undefined && msg.id !== null;
    const hasMethod = typeof msg.method === 'string';

    // JSON-RPC response to an outgoing request
    if (hasId && !hasMethod && ('result' in msg || 'error' in msg)) {
      const entry = this._pending.get(msg.id);
      if (!entry) return;
      if (entry.timer !== null) clearTimeout(entry.timer);
      this._pending.delete(msg.id);
      if ('error' in msg && msg.error != null) {
        const errObj = isObj(msg.error) ? msg.error : { message: String(msg.error) };
        const err = new Error(typeof errObj.message === 'string' && errObj.message ? errObj.message : 'JSON-RPC error');
        if (errObj.code !== undefined) err.code = errObj.code;
        if (errObj.data !== undefined) err.data = errObj.data;
        entry.reject(err);
      } else {
        entry.resolve(msg.result);
      }
      return;
    }

    // Incoming JSON-RPC request from host
    if (hasMethod && hasId) {
      if (msg.method === 'ping') {
        this._reply(msg.id, { result: {} });
        return;
      }
      if (msg.method === RESOURCE_TEARDOWN_METHOD) {
        Promise.resolve()
          .then(() => (typeof this.onteardown === 'function' ? this.onteardown(msg.params ?? {}) : {}))
          .then((res) => {
            this._stopAutoResize?.();
            this._stopAutoResize = null;
            this._reply(msg.id, { result: isObj(res) ? res : {} });
          })
          .catch((err) => {
            this._reply(msg.id, { error: { code: -32603, message: String(err?.message || 'Teardown failed') } });
          });
        return;
      }
      this._reply(msg.id, { error: { code: -32601, message: 'Method not found' } });
      return;
    }

    // Incoming JSON-RPC notification from host
    if (hasMethod && !hasId) {
      if (msg.method === 'notifications/progress') {
        const token = msg.params?.progressToken;
        const entry = token !== undefined ? this._pending.get(token) : null;
        if (entry?.resetOnProgress) entry.arm();
        return;
      }
      const eventName = NOTIFICATION_EVENTS[msg.method];
      if (eventName) this._dispatch(eventName, msg.params ?? {});
    }
  }

  setupSizeChangedNotifications() {
    const win = this._win;
    const doc = win?.document;
    if (!doc?.documentElement || typeof win?.ResizeObserver !== 'function') return () => {};
    let scheduled = false;
    let lastW = 0;
    let lastH = 0;
    const raf = typeof win.requestAnimationFrame === 'function'
      ? win.requestAnimationFrame.bind(win)
      : (cb) => setTimeout(cb, 0);
    const report = () => {
      if (scheduled) return;
      scheduled = true;
      raf(() => {
        scheduled = false;
        if (!this._connected) return;
        const el = doc.documentElement;
        const body = doc.body;
        let height;
        if (body && typeof body.getBoundingClientRect === 'function') {
          height = Math.ceil(body.getBoundingClientRect().height);
          const rootEl = typeof doc.getElementById === 'function' ? doc.getElementById('package-root') : null;
          if (rootEl && !rootEl.hidden && typeof rootEl.scrollHeight === 'number' && rootEl.scrollHeight > height) {
            height = Math.ceil(rootEl.scrollHeight);
          }
        } else {
          const prev = el.style.height;
          el.style.height = 'max-content';
          height = Math.ceil(el.getBoundingClientRect().height);
          el.style.height = prev;
        }
        const width = Math.ceil(win.innerWidth || el.clientWidth || 0);
        if (width !== lastW || height !== lastH) {
          lastW = width;
          lastH = height;
          this.sendSizeChanged({ width, height }).catch(() => {});
        }
      });
    };
    report();
    const ro = new win.ResizeObserver(report);
    ro.observe(doc.documentElement);
    if (doc.body) ro.observe(doc.body);
    return () => ro.disconnect();
  }

  async connect(transport, requestOpts) {
    if (this._connected) throw new Error('App is already connected. Call close() before connecting again.');
    this._initialized = false;

    if (transport && typeof transport.send === 'function') {
      transport.onmessage = (msg) => this._handleMessage(msg);
      this._sendFn = (msg) => { Promise.resolve(transport.send(msg)).catch((err) => this.onerror?.(err)); };
      this._cleanupTransport = () => { try { transport.close?.(); } catch {} };
      this._win = this.options.window || globalThis.window || null;
      await transport.start?.();
    } else {
      const cfg = isObj(transport) ? transport : {};
      const win = cfg.window || this.options.window || globalThis.window;
      const target = cfg.target || this.options.target || win?.parent;
      const source = cfg.source !== undefined ? cfg.source : (this.options.source !== undefined ? this.options.source : target);
      if (!win || !target || typeof target.postMessage !== 'function') {
        throw new Error('MCP Apps host window unavailable');
      }
      const onMessage = (event) => {
        if (source && event.source !== source) return;
        this._handleMessage(event.data);
      };
      win.addEventListener('message', onMessage);
      this._win = win;
      this._sendFn = (msg) => target.postMessage(msg, '*');
      this._cleanupTransport = () => win.removeEventListener('message', onMessage);
    }

    this._connected = true;
    try {
      const res = await this._request(
        INITIALIZE_METHOD,
        {
          appCapabilities: this._capabilities,
          appInfo: this._appInfo,
          protocolVersion: LATEST_PROTOCOL_VERSION,
        },
        requestOpts,
      );
      if (!isObj(res)) throw new Error('Host sent invalid ui/initialize result');
      this._hostCapabilities = isObj(res.hostCapabilities) ? res.hostCapabilities : undefined;
      this._hostInfo = isObj(res.hostInfo) ? res.hostInfo : undefined;
      this._hostContext = isObj(res.hostContext) ? { ...res.hostContext } : undefined;
      await this._notify(INITIALIZED_METHOD);
      this._initialized = true;
      if (this.options.autoResize) {
        this._stopAutoResize = this.setupSizeChangedNotifications();
      }
      return res;
    } catch (err) {
      this.close();
      throw err;
    }
  }

  close() {
    this._stopAutoResize?.();
    this._stopAutoResize = null;
    this._cleanupTransport?.();
    this._cleanupTransport = null;
    this._sendFn = null;
    const wasConnected = this._connected;
    this._connected = false;
    this._initialized = false;
    const pending = [...this._pending.values()];
    this._pending.clear();
    const closedErr = new Error('Connection closed');
    for (const entry of pending) {
      if (entry.timer !== null) clearTimeout(entry.timer);
      entry.reject(closedErr);
    }
    if (wasConnected) this.onclose?.();
  }

  callServerTool(params, opts) {
    if (typeof params === 'string') {
      throw new Error(`callServerTool() expects an object as its first argument, got string ("${params}")`);
    }
    return this._request(CALL_TOOL_METHOD, params, { resetTimeoutOnProgress: true, ...opts });
  }

  sendMessage(params, opts) { return this._request(MESSAGE_METHOD, params, opts); }
  openLink(params, opts) { return this._request(OPEN_LINK_METHOD, params, opts); }
  sendOpenLink(params, opts) { return this.openLink(params, opts); }
  updateModelContext(params, opts) { return this._request(UPDATE_MODEL_CONTEXT_METHOD, params, opts); }

  async requestDisplayMode(params, opts) {
    const res = await this._request(REQUEST_DISPLAY_MODE_METHOD, params, opts);
    if (typeof res?.mode === 'string' && res.mode) {
      this._hostContext = { ...(this._hostContext || {}), displayMode: res.mode };
    }
    return res;
  }

  sendSizeChanged(params) { return this._notify(SIZE_CHANGED_METHOD, params); }
  requestTeardown(params = {}) { return this._notify(REQUEST_TEARDOWN_METHOD, params); }
  sendLog(params) { return this._notify('notifications/message', params); }
}
