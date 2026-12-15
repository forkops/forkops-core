import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import { renderDashboardCore } from '../dashboard-core.js';
import { renderPackageV2 } from '../package-v2-shell.js';
import { renderBlocksGrid } from '../viz/index.js';
import { VIZ_CSS } from '../viz/styles.js';
import {
  App,
  HOST_CONTEXT_CHANGED_METHOD,
  INITIALIZED_METHOD,
  INITIALIZE_METHOD,
  LATEST_PROTOCOL_VERSION,
  MESSAGE_METHOD,
  OPEN_LINK_METHOD,
  REQUEST_DISPLAY_MODE_METHOD,
  RESOURCE_TEARDOWN_METHOD,
  SIZE_CHANGED_METHOD,
  TOOL_CANCELLED_METHOD,
  TOOL_INPUT_METHOD,
  TOOL_INPUT_PARTIAL_METHOD,
  TOOL_RESULT_METHOD,
  UPDATE_MODEL_CONTEXT_METHOD,
} from './mcp-app-bridge.js';

function createMockHostWindow({ width = 760, height = 500, withResizeObserver = false } = {}) {
  const listeners = new Map();
  const sentToHost = [];
  let curWidth = width;
  let curHeight = height;
  const roCallbacks = [];
  let roDisconnected = 0;

  const parent = {
    postMessage(msg, targetOrigin) {
      sentToHost.push({ msg, targetOrigin });
    },
  };

  const doc = {
    documentElement: {
      style: { height: '' },
      clientWidth: curWidth,
      getBoundingClientRect: () => ({ width: curWidth, height: curHeight }),
    },
    body: {},
  };

  const win = {
    parent,
    document: doc,
    get innerWidth() { return curWidth; },
    addEventListener(type, fn) {
      let set = listeners.get(type);
      if (!set) { set = new Set(); listeners.set(type, set); }
      set.add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    requestAnimationFrame(cb) {
      cb();
      return 1;
    },
    ...(withResizeObserver ? {
      ResizeObserver: class {
        constructor(cb) { roCallbacks.push(cb); }
        observe() {}
        disconnect() { roDisconnected++; }
      },
    } : {}),
  };

  const emitFromHost = (data, source = parent) => {
    for (const fn of [...(listeners.get('message') || [])]) {
      fn({ data, source });
    }
  };

  const setDimensions = (w, h) => {
    curWidth = w;
    curHeight = h;
    doc.documentElement.clientWidth = w;
  };

  const triggerResize = () => {
    for (const cb of roCallbacks) cb();
  };

  return { win, parent, sentToHost, emitFromHost, setDimensions, triggerResize, getRoDisconnected: () => roDisconnected };
}

test('mcp-app-bridge completes SEP-1865 ui/initialize with availableDisplayModes, sends initialized, and tolerates reshaped payloads', async () => {
  const host = createMockHostWindow();
  const app = new App(
    { name: 'ForkOps Package View', version: '2.0.0' },
    { availableDisplayModes: ['inline', 'fullscreen'] },
    { autoResize: false, window: host.win },
  );

  const receivedInputs = [];
  const receivedPartials = [];
  const receivedResults = [];
  const receivedCancels = [];
  const receivedCtx = [];
  app.ontoolinput = (p) => receivedInputs.push(p);
  app.ontoolinputpartial = (p) => receivedPartials.push(p);
  app.ontoolresult = (p) => receivedResults.push(p);
  app.ontoolcancelled = (p) => receivedCancels.push(p);
  app.onhostcontextchanged = (p) => receivedCtx.push(p);

  const connectPromise = app.connect();
  assert.equal(host.sentToHost.length, 1);
  const initReq = host.sentToHost[0].msg;
  assert.equal(initReq.jsonrpc, '2.0');
  assert.equal(initReq.method, INITIALIZE_METHOD);
  assert.equal(initReq.params.protocolVersion, LATEST_PROTOCOL_VERSION);
  assert.deepEqual(initReq.params.appInfo, { name: 'ForkOps Package View', version: '2.0.0' });
  assert.deepEqual(initReq.params.appCapabilities, { availableDisplayModes: ['inline', 'fullscreen'] });

  // Non-JSON-RPC and foreign-source messages are ignored safely.
  host.emitFromHost({ type: 'forkops:ready' });
  host.emitFromHost({ jsonrpc: '2.0', id: initReq.id, result: { protocolVersion: 'bad' } }, { foreign: true });

  host.emitFromHost({
    jsonrpc: '2.0',
    id: initReq.id,
    result: {
      protocolVersion: LATEST_PROTOCOL_VERSION,
      hostInfo: { name: 'Claude Desktop', version: '1.9.0', extraHostFlag: true },
      hostCapabilities: { serverTools: {}, openLinks: {}, message: { text: {} }, updateModelContext: { text: {} } },
      hostContext: {
        theme: 'light',
        displayMode: 'inline',
        availableDisplayModes: ['inline', 'fullscreen'],
        safeAreaInsets: { top: 8, right: 0, bottom: 12, left: 0 },
        unknownFutureField: { nested: 42 },
      },
    },
  });

  await connectPromise;
  assert.equal(host.sentToHost.length, 2);
  assert.deepEqual(host.sentToHost[1].msg, { jsonrpc: '2.0', method: INITIALIZED_METHOD });
  assert.equal(app.getHostVersion().name, 'Claude Desktop');
  assert.deepEqual(app.getHostContext().availableDisplayModes, ['inline', 'fullscreen']);
  assert.equal(app.getHostContext().displayMode, 'inline');

  // Tool lifecycle notifications — including heavily reshaped Claude/Cowork tool-result payloads (no Zod crash!).
  host.emitFromHost({ jsonrpc: '2.0', method: TOOL_INPUT_PARTIAL_METHOD, params: { arguments: { package: 'rev' } } });
  host.emitFromHost({ jsonrpc: '2.0', method: TOOL_INPUT_METHOD, params: { arguments: { package: 'revenue_pulse' } } });
  const reshapedResult = {
    content: 'reshaped-string-content-instead-of-array',
    structuredContent: { ok: true, extra_cowork_key: [1, 2, 3] },
    _meta: { customHostEnvelope: { traceId: 'abc' }, package_v2_payload: { encoding: 'gzip+base64', data: 'H4sI' } },
    hostSpecificBadge: 'claude-desktop-reshaped',
  };
  host.emitFromHost({ jsonrpc: '2.0', method: TOOL_RESULT_METHOD, params: reshapedResult });
  host.emitFromHost({ jsonrpc: '2.0', method: TOOL_CANCELLED_METHOD, params: { reason: 'user action' } });

  assert.deepEqual(receivedPartials, [{ arguments: { package: 'rev' } }]);
  assert.deepEqual(receivedInputs, [{ arguments: { package: 'revenue_pulse' } }]);
  assert.deepEqual(receivedResults, [reshapedResult]);
  assert.deepEqual(receivedCancels, [{ reason: 'user action' }]);

  // Partial host-context-changed merges into getHostContext without clobbering existing fields.
  host.emitFromHost({ jsonrpc: '2.0', method: HOST_CONTEXT_CHANGED_METHOD, params: { displayMode: 'fullscreen' } });
  assert.equal(receivedCtx.length, 1);
  assert.equal(app.getHostContext().displayMode, 'fullscreen');
  assert.deepEqual(app.getHostContext().availableDisplayModes, ['inline', 'fullscreen']);

  // Tolerant tools/call response with reshaped fields.
  const toolPromise = app.callServerTool({ name: 'run_package', arguments: { package: 'exec_board' } });
  const toolReq = host.sentToHost.at(-1).msg;
  assert.equal(toolReq.method, 'tools/call');
  assert.deepEqual(toolReq.params, { name: 'run_package', arguments: { package: 'exec_board' } });
  const reshapedToolResp = { reshaped: true, structuredContent: { rows: 5 }, _meta: { foo: 'bar' } };
  host.emitFromHost({ jsonrpc: '2.0', id: toolReq.id, result: reshapedToolResp });
  assert.deepEqual(await toolPromise, reshapedToolResp);

  // requestDisplayMode, updateModelContext, sendMessage, openLink.
  const dmPromise = app.requestDisplayMode({ mode: 'inline' });
  const dmReq = host.sentToHost.at(-1).msg;
  assert.equal(dmReq.method, REQUEST_DISPLAY_MODE_METHOD);
  assert.deepEqual(dmReq.params, { mode: 'inline' });
  host.emitFromHost({ jsonrpc: '2.0', id: dmReq.id, result: { mode: 'inline', extra: 'ok' } });
  assert.equal((await dmPromise).mode, 'inline');
  assert.equal(app.getHostContext().displayMode, 'inline');

  const ctxPromise = app.updateModelContext({ content: [{ type: 'text', text: 'Active view: overview' }] });
  const ctxReq = host.sentToHost.at(-1).msg;
  assert.equal(ctxReq.method, UPDATE_MODEL_CONTEXT_METHOD);
  host.emitFromHost({ jsonrpc: '2.0', id: ctxReq.id, result: {} });
  assert.deepEqual(await ctxPromise, {});

  const msgPromise = app.sendMessage({ role: 'user', content: [{ type: 'text', text: 'Re-run pulse' }] });
  const msgReq = host.sentToHost.at(-1).msg;
  assert.equal(msgReq.method, MESSAGE_METHOD);
  host.emitFromHost({ jsonrpc: '2.0', id: msgReq.id, result: { isError: false } });
  assert.deepEqual(await msgPromise, { isError: false });

  const linkPromise = app.openLink({ url: 'https://forkops.ai/workspace/integrations' });
  const linkReq = host.sentToHost.at(-1).msg;
  assert.equal(linkReq.method, OPEN_LINK_METHOD);
  host.emitFromHost({ jsonrpc: '2.0', id: linkReq.id, result: {} });
  assert.deepEqual(await linkPromise, {});

  // JSON-RPC error response rejects with message + code.
  const errPromise = app.callServerTool({ name: 'bad_tool', arguments: {} });
  const errReq = host.sentToHost.at(-1).msg;
  host.emitFromHost({ jsonrpc: '2.0', id: errReq.id, error: { code: -32602, message: 'Invalid params', data: { field: 'x' } } });
  await assert.rejects(errPromise, (err) => err.message === 'Invalid params' && err.code === -32602 && err.data.field === 'x');

  app.close();
});

test('mcp-app-bridge reports deduped ResizeObserver size changes and responds to ping and ui/resource-teardown', async () => {
  const host = createMockHostWindow({ width: 760, height: 480, withResizeObserver: true });
  const app = new App({ name: 'ForkOps Test', version: '1.0.0' }, {}, { autoResize: true, window: host.win });

  let teardownCalled = 0;
  app.onteardown = async () => { teardownCalled++; return {}; };

  const connectPromise = app.connect();
  const initReq = host.sentToHost[0].msg;
  host.emitFromHost({
    jsonrpc: '2.0',
    id: initReq.id,
    result: { protocolVersion: LATEST_PROTOCOL_VERSION, hostInfo: { name: 'Host', version: '1' }, hostCapabilities: {}, hostContext: {} },
  });
  await connectPromise;

  const sizeMsgs = () => host.sentToHost.map(x => x.msg).filter(m => m.method === SIZE_CHANGED_METHOD);
  assert.equal(sizeMsgs().length, 1);
  assert.deepEqual(sizeMsgs()[0].params, { width: 760, height: 480 });

  // Unchanged dimensions are deduped.
  host.triggerResize();
  assert.equal(sizeMsgs().length, 1);

  // Changed dimensions emit a new notification.
  host.setDimensions(760, 620);
  host.triggerResize();
  assert.equal(sizeMsgs().length, 2);
  assert.deepEqual(sizeMsgs()[1].params, { width: 760, height: 620 });

  // Host ping receives empty JSON-RPC result {}.
  host.emitFromHost({ jsonrpc: '2.0', id: 'ping-1', method: 'ping', params: {} });
  assert.deepEqual(host.sentToHost.at(-1).msg, { jsonrpc: '2.0', id: 'ping-1', result: {} });

  // Host ui/resource-teardown runs onteardown, disconnects ResizeObserver, and replies {}.
  host.emitFromHost({ jsonrpc: '2.0', id: 99, method: RESOURCE_TEARDOWN_METHOD, params: {} });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(teardownCalled, 1);
  assert.equal(host.getRoDisconnected(), 1);
  assert.deepEqual(host.sentToHost.at(-1).msg, { jsonrpc: '2.0', id: 99, result: {} });

  app.close();
});

test('mcp-app-bridge honors #package-root scrollHeight floor without preventing height shrink (never latches documentElement.scrollHeight)', async () => {
  const host = createMockHostWindow({ width: 860, height: 950, withResizeObserver: true });
  let bodyH = 286;
  let rootScrollH = 302;
  let rootHidden = false;
  host.win.document.documentElement.scrollHeight = 950;
  host.win.document.body.getBoundingClientRect = () => ({ width: 860, height: bodyH });
  host.win.document.getElementById = (id) => (id === 'package-root'
    ? { get hidden() { return rootHidden; }, get scrollHeight() { return rootScrollH; } }
    : null);

  const app = new App({ name: 'ForkOps Test', version: '1.0.0' }, {}, { autoResize: true, window: host.win });
  const connectPromise = app.connect();
  const initReq = host.sentToHost[0].msg;
  host.emitFromHost({
    jsonrpc: '2.0',
    id: initReq.id,
    result: { protocolVersion: LATEST_PROTOCOL_VERSION, hostInfo: { name: 'Host', version: '1' }, hostCapabilities: {}, hostContext: {} },
  });
  await connectPromise;

  const sizeMsgs = () => host.sentToHost.map(x => x.msg).filter(m => m.method === SIZE_CHANGED_METHOD);
  assert.deepEqual(sizeMsgs().at(-1).params, { width: 860, height: 302 });

  // Grow to tall view (950px), then shrink back to compact view (286px): must shrink cleanly!
  bodyH = 950; rootScrollH = 950;
  host.triggerResize();
  assert.deepEqual(sizeMsgs().at(-1).params, { width: 860, height: 950 });

  bodyH = 286; rootScrollH = 286;
  host.triggerResize();
  assert.deepEqual(sizeMsgs().at(-1).params, { width: 860, height: 286 });

  // Hidden #package-root is ignored so status cards measure body height cleanly.
  rootHidden = true; rootScrollH = 900; bodyH = 180;
  host.triggerResize();
  assert.deepEqual(sizeMsgs().at(-1).params, { width: 860, height: 180 });

  app.close();
});

function sampleNativeDashboard() {
  return {
    schema_version: 1,
    contract: { schema_version: 1, metrics: { pacing: { view: 'pacing', fields: ['closed_won'], dimensions: ['team'], definition_version: 'revenue_pulse@v1:pacing' } }, pipeline_id: 'default', as_of: '2026-11-18', periods: {} },
    header: { title: 'Revenue Pulse', pipeline: 'Enterprise Sales', as_of: '18 Nov 2026', period: 'FY27 Q4', source: 'HubSpot · read-only', is_demo: false, stale: false },
    template: {
      language: 'forkops-slots@v1',
      layout: 'pulse-grid',
      html: '<main class="pulse-grid"><section data-metric="pacing" data-display="both"></section></main>',
      slots: [{ metric: 'pacing', display: 'both' }],
    },
    cards: {
      pacing: {
        id: 'pacing', title: 'Pacing', headline: 'Team is at 50% of goal.', full_headline: 'Team is at 50% of goal.',
        state: 'ready', charts: [], notes: [], stats: [{ label: 'of goal', value: '50%' }],
        table_label: '1 row', footer: 'revenue_pulse@v1:pacing',
        table: { columns: [{ key: 'name', label: 'Rep' }], rows: [{ id: 't', cells: { name: { value: 'Team', display: 'Team' } }, evidence: [] }] },
      },
    },
  };
}

function sampleExtendsPayload() {
  return {
    schema_version: 2,
    extends: 'revenue_pulse@v1',
    package: {
      name: 'exec_pulse',
      title: 'Exec Pulse',
      summary: 'Custom fork',
      version: 'v1',
      parent: 'revenue_pulse@v1',
      citation: 'exec_pulse@v1',
      role: 'owner',
      preview: false,
      manage_enabled: false,
      active_view: 'overview',
    },
    as_of: '2026-11-18',
    freshness: { hubspot_last_poll_at: '2026-11-18T14:30:00Z', stale: false },
    is_demo: false,
    pipeline_id: 'default',
    pipeline_label: 'Enterprise Sales',
    params_schema: [],
    params: {},
    base_dashboard: sampleNativeDashboard(),
    views: [
      { id: 'overview', title: 'Overview', kind: 'native_dashboard' },
      { id: 'custom', title: 'Custom Grid', mode: 'blocks', blocks: [{ id: 'c1', kind: 'callout', span: 6, template: 'Left' }, { id: 'c2', kind: 'callout', span: 6, template: 'Right' }] },
    ],
    datasets: {},
    queries: {},
    deals_by_id: {},
  };
}

test('fullscreen toggle is hidden when host omits fullscreen, visible when advertised, toggles cleanly, and never duplicates in embedded Tab 1', async () => {
  // 1. Package v2 shell WITHOUT fullscreen capability -> button absent.
  const { document: docNoFs } = parseHTML('<!doctype html><html><body><main><div id="package-root"></div></main></body></html>');
  const rootNoFs = docNoFs.getElementById('package-root');
  renderPackageV2(docNoFs, rootNoFs, sampleExtendsPayload(), {
    displayMode: { mode: 'inline', availableDisplayModes: ['inline'], requestDisplayMode: async ({ mode }) => ({ mode }) },
  });
  assert.equal(rootNoFs.querySelectorAll('.fullscreen-button').length, 0);

  // 2. Package v2 shell WITH fullscreen capability + embedded native Tab 1 -> strictly ONE button, toggles cleanly, Escape exits.
  const { document: docFs, window: winFs } = parseHTML('<!doctype html><html><body><main><div id="package-root"></div></main></body></html>');
  const rootFs = docFs.getElementById('package-root');
  const requested = [];
  let curMode = 'inline';
  const subs = new Set();
  const dmController = {
    getMode: () => curMode,
    getAvailableModes: () => ['inline', 'fullscreen'],
    getSafeAreaInsets: () => ({ top: 10, right: 4, bottom: 16, left: 4 }),
    canFullscreen: () => true,
    requestDisplayMode: async ({ mode }) => {
      requested.push(mode);
      curMode = mode;
      for (const fn of subs) fn({ mode: curMode });
      return { mode };
    },
    subscribe: (fn) => { subs.add(fn); return () => subs.delete(fn); },
  };
  renderPackageV2(docFs, rootFs, sampleExtendsPayload(), {
    callServerTool: async () => ({ isError: false, structuredContent: {} }),
    displayMode: dmController,
  });

  // Zero duplicate button in embedded Tab 1, and tucked cleanly inside More menu (never duplicating host frame expand icon)!
  const fsBtns = rootFs.querySelectorAll('.fullscreen-button');
  assert.equal(fsBtns.length, 1);
  assert.equal(rootFs.querySelectorAll('.more-menu .fullscreen-button').length, 1);
  assert.equal(rootFs.querySelector('.native-dashboard-host .fullscreen-button'), null);
  const btn = fsBtns[0];
  assert.equal(btn.getAttribute('aria-pressed'), 'false');
  assert.equal(btn.getAttribute('aria-label'), 'Enter fullscreen');
  assert.equal(docFs.documentElement.getAttribute('data-display-mode'), 'inline');
  assert.equal(docFs.documentElement.style.getPropertyValue('--fo-safe-top'), '10px');
  assert.equal(docFs.documentElement.style.getPropertyValue('--fo-safe-bottom'), '16px');

  // Click enters fullscreen.
  btn.click();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(requested, ['fullscreen']);
  assert.equal(btn.getAttribute('aria-pressed'), 'true');
  assert.equal(btn.getAttribute('aria-label'), 'Exit fullscreen');
  assert.equal(docFs.documentElement.classList.contains('is-fullscreen'), true);
  assert.equal(docFs.documentElement.getAttribute('data-display-mode'), 'fullscreen');

  // Pressing Escape while More menu is open closes ONLY the menu and stays in fullscreen.
  const makeEsc = (win) => {
    const ev = new win.Event('keydown', { bubbles: true, cancelable: true });
    ev.key = 'Escape';
    return ev;
  };
  rootFs.querySelector('.more-button').click();
  assert.equal(rootFs.querySelector('.more-menu').hidden, false);
  docFs.dispatchEvent(makeEsc(winFs));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(rootFs.querySelector('.more-menu').hidden, true);
  assert.equal(curMode, 'fullscreen');

  // Pressing Escape when no overlay is open exits fullscreen.
  docFs.dispatchEvent(makeEsc(winFs));
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(requested, ['fullscreen', 'inline']);
  assert.equal(btn.getAttribute('aria-pressed'), 'false');
  assert.equal(docFs.documentElement.classList.contains('is-fullscreen'), false);
  assert.equal(docFs.documentElement.getAttribute('data-display-mode'), 'inline');

  // 3. Standalone dashboard-core.js: hidden when omitted, visible when advertised, hidden when embedded=true.
  const { document: docDash, window: winDash } = parseHTML('<!doctype html><html><body><main><div id="dashboard"></div></main></body></html>');
  const dashRoot = docDash.getElementById('dashboard');
  renderDashboardCore(docDash, dashRoot, sampleNativeDashboard(), {
    displayMode: { mode: 'inline', availableDisplayModes: ['inline'], requestDisplayMode: async ({ mode }) => ({ mode }) },
  });
  assert.equal(dashRoot.querySelectorAll('.fullscreen-button').length, 0);

  const dashModes = [];
  renderDashboardCore(docDash, dashRoot, sampleNativeDashboard(), {
    displayMode: {
      mode: 'inline',
      availableDisplayModes: ['inline', 'fullscreen'],
      requestDisplayMode: async ({ mode }) => { dashModes.push(mode); return { mode }; },
    },
  });
  assert.equal(dashRoot.querySelectorAll('.fullscreen-button').length, 1);
  dashRoot.querySelector('.fullscreen-button').click();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(dashModes, ['fullscreen']);
  assert.equal(dashRoot.querySelector('.fullscreen-button').getAttribute('aria-pressed'), 'true');
  assert.equal(docDash.documentElement.classList.contains('is-fullscreen'), true);

  docDash.dispatchEvent(makeEsc(winDash));
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(dashModes, ['fullscreen', 'inline']);
  assert.equal(docDash.documentElement.classList.contains('is-fullscreen'), false);

  // Embedded dashboard-core NEVER renders fullscreen button even if displayMode is passed.
  renderDashboardCore(docDash, dashRoot, sampleNativeDashboard(), {
    embedded: true,
    displayMode: { mode: 'inline', availableDisplayModes: ['inline', 'fullscreen'], requestDisplayMode: async ({ mode }) => ({ mode }) },
  });
  assert.equal(dashRoot.querySelectorAll('.fullscreen-button').length, 0);
});

test('unified entry point advertises fullscreen capability and imports zero-dep bridge', () => {
  const src = readFileSync(new URL('../package-v2-entry.js', import.meta.url), 'utf8');
  assert.match(src, /from ['"]\.\/shared\/mcp-app-bridge\.js['"]/);
  assert.doesNotMatch(src, /@modelcontextprotocol\/ext-apps/);
  assert.match(src, /availableDisplayModes:\s*\[\s*'inline'\s*,\s*'fullscreen'\s*\]/);
});

test('760px container-query layout rules replace 900px/960px grid collapse across viz and app stylesheets', () => {
  // viz/styles.js source & renderBlocksGrid canvas container
  assert.match(VIZ_CSS, /\.fv-canvas\{container-type:inline-size\}/);
  assert.match(VIZ_CSS, /@container\(max-width:560px\)\{\.fv-grid\{grid-template-columns:1fr\}\.fv-block\{grid-column:span 1!important\}\}/);
  assert.match(VIZ_CSS, /@media\(max-width:560px\)\{\.fv-grid\{grid-template-columns:1fr\}\.fv-block\{grid-column:span 1!important\}\}/);
  assert.doesNotMatch(VIZ_CSS, /max-width:\s*900px|max-width:\s*960px/);

  const { document } = parseHTML('<!doctype html><html><body><div id="host"></div></body></html>');
  const host = document.getElementById('host');
  renderBlocksGrid(host, [
    { id: 'left', kind: 'callout', span: 6, template: 'Left' },
    { id: 'right', kind: 'callout', span: 6, template: 'Right' },
  ], {});
  assert.equal(host.classList.contains('fv-canvas'), true);
  const blocks = [...host.querySelectorAll('.fv-block')];
  assert.equal(blocks.length, 2);
  assert.match(blocks[0].getAttribute('style'), /grid-column:\s*span 6/);
  assert.match(blocks[1].getAttribute('style'), /grid-column:\s*span 6/);

  // Built CSS assets have zero 900px/960px grid collapse and use @container(max-width:560px).
  for (const asset of ['forkops-viz.css', 'forkops.css', 'forkops-inner.css']) {
    const css = readFileSync(new URL(`../dist/${asset}`, import.meta.url), 'utf8');
    assert.doesNotMatch(css, /900px|960px/, `${asset} must not contain 900px/960px collapse breakpoints`);
  }
  const vizCss = readFileSync(new URL('../dist/forkops-viz.css', import.meta.url), 'utf8');
  assert.match(vizCss, /\.fv-canvas\{container-type:inline-size\}/);
  assert.match(vizCss, /@container\(max-width:560px\)/);

  const appCss = readFileSync(new URL('../dist/forkops.css', import.meta.url), 'utf8');
  assert.match(appCss, /container-type:inline-size/);
  assert.match(appCss, /@container\(max-width:560px\)/);
  assert.match(appCss, /@media\(max-width:560px\)/);
  assert.match(appCss, /\.is-fullscreen/);
  assert.match(appCss, /data-display-mode=fullscreen|data-display-mode="fullscreen"/);
  assert.match(appCss, /--fo-safe-top/);
});
