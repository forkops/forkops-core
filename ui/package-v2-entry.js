import { App } from './shared/mcp-app-bridge.js';
import { openCustomizeDrawer, openShareDrawer } from './dashboard-chrome.js';
import { renderDashboardCore as renderDashboard } from './dashboard-core.js';
import { createEditController } from './editor/edit-controller.js';
import { mountStandaloneEditor } from './editor/edit-inspector.js';
import { unpackPackageV2Payload } from './package-v2-payload.js';
import { mountGoalsHost, renderPackageV2 } from './package-v2-shell.js';
import { extractPackagesFromToolResult, renderPackageLibrary } from './package-switcher.js';
import { unpackPayload } from './payload.js';
import { baseSectionFlips, createLayoutContextMenu, tweakPrompt } from './shared/context-menu.js';
import { createHostMessenger, extractToolError, extractToolJson, formatRefreshNotice, showPromptCopyBox } from './shared/format.js';

const app = new App({ name: 'ForkOps Package View', version: '2.0.0' }, { availableDisplayModes: ['inline', 'fullscreen'] }, { autoResize: true });
const status = document.getElementById('status');
const root = document.getElementById('package-root');
let delivery = 0;
const nativeCleanups = [];
const clearNative = () => {
  while (nativeCleanups.length) nativeCleanups.pop()?.();
  renderPackageV2?.cleanup?.(root);
  document.body?.classList?.remove('is-package-launcher', 'is-forecast-surface');
};
let lastToolInput = null;

const INTEGRATIONS_URL = 'https://forkops.ai/workspace/integrations';
const PKG_NAME_RE = /^[a-z][a-z0-9_]{0,127}$/;
const PKG_VER_RE = /^v[1-9][0-9]{0,30}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const COMPARE_SET = new Set(['quarter', 'month', 'year']);
const CONNECTOR_AUTH_RE = /reconnect\s+forkops|settings\s*(?:→|->|>)\s*connectors|connector|oauth|session.*(?:expired|revoked|inactive)|no longer active|sign\s*in\s*again|not\s+authorized|unauthorized/i;
const HUBSPOT_ERR_RE = /hubspot|\/workspace\/integrations|crm\s+connection|reconnect.*hubspot/i;

const setStatus = (msg, role = 'status', cls = '', clearRoot = true) => {
  if (clearRoot) { clearNative(); root.replaceChildren(); root.hidden = true; }
  status.className = cls;
  status.hidden = false;
  status.setAttribute('role', role);
  status.textContent = msg;
};

const hasTools = typeof app.callServerTool === 'function';
const notifyHeightChange = () => {
  if (typeof app.sendSizeChanged !== 'function') return;
  const w = Math.ceil(document.defaultView?.innerWidth || document.documentElement?.clientWidth || 0);
  const h = Math.ceil(Math.max(document.body?.getBoundingClientRect?.().height || 0, root?.scrollHeight || 0));
  if (h > 0) Promise.resolve(app.sendSizeChanged({ width: w, height: h })).catch(() => {});
};

function reportAppError(code, runId) {
  if (!hasTools) return;
  const args = { code: String(code || 'render_error'), surface: 'package_v2' };
  if (typeof runId === 'string' && /^[a-f0-9]{8,64}$/.test(runId)) args.run_id = runId;
  try { Promise.resolve(app.callServerTool({ name: 'report_app_error', arguments: args })).catch(() => {}); } catch {}
}

const sendRuntimeMessage = createHostMessenger(app, document);

const updateRuntimeContext = typeof app.updateModelContext === 'function'
  ? async (text) => app.updateModelContext({ content: [{ type: 'text', text: String(text) }] })
  : undefined;

const showLinkError = (err, fallback = 'Could not open link in this host.') => {
  const msg = (err && typeof err === 'object' && 'message' in err && String(err.message).trim()) || fallback;
  setStatus(msg.slice(0, 220), 'alert', 'refresh-error', false);
};
const openLink = typeof app.openLink === 'function'
  ? (url) => Promise.resolve(app.openLink({ url })).then(res => {
      if (res?.isError) showLinkError(null, extractToolError(res, 'Could not open link in this host.'));
    }).catch(err => showLinkError(err, 'Could not open link in this host.'))
  : undefined;

let hostDisplayMode = 'inline';
let hostAvailableDisplayModes = [];
let hostSafeAreaInsets = null;
const displayModeSubs = new Set();

function syncDisplayModeDom() {
  const isFs = hostDisplayMode === 'fullscreen';
  for (const node of [document.documentElement, document.body]) {
    if (!node) continue;
    node.classList?.toggle?.('is-fullscreen', isFs);
    node.setAttribute?.('data-display-mode', hostDisplayMode);
  }
  if (hostSafeAreaInsets && document.documentElement?.style?.setProperty) {
    for (const side of ['top', 'right', 'bottom', 'left']) {
      const n = Number(hostSafeAreaInsets[side]);
      document.documentElement.style.setProperty('--fo-safe-' + side, (Number.isFinite(n) && n > 0 ? Math.round(n) : 0) + 'px');
    }
  }
}

function applyHostContext(ctx) {
  if (!ctx || typeof ctx !== 'object') return;
  let changed = false;
  if (Array.isArray(ctx.availableDisplayModes)) {
    const next = ctx.availableDisplayModes.filter(m => typeof m === 'string');
    if (next.length !== hostAvailableDisplayModes.length || next.some((m, i) => m !== hostAvailableDisplayModes[i])) {
      hostAvailableDisplayModes = next;
      changed = true;
    }
  }
  if (typeof ctx.displayMode === 'string' && ctx.displayMode && ctx.displayMode !== hostDisplayMode) {
    hostDisplayMode = ctx.displayMode;
    changed = true;
  }
  if (ctx.safeAreaInsets && typeof ctx.safeAreaInsets === 'object') {
    hostSafeAreaInsets = ctx.safeAreaInsets;
  }
  if (ctx.theme === 'dark' || ctx.theme === 'light') {
    document.documentElement?.setAttribute?.('data-host-theme', ctx.theme);
  }
  syncDisplayModeDom();
  if (changed) {
    const snap = { mode: hostDisplayMode, availableDisplayModes: hostAvailableDisplayModes, safeAreaInsets: hostSafeAreaInsets };
    for (const fn of [...displayModeSubs]) { try { fn(snap); } catch {} }
  }
}

const displayModeAction = {
  getMode: () => hostDisplayMode,
  getAvailableModes: () => hostAvailableDisplayModes,
  getSafeAreaInsets: () => hostSafeAreaInsets,
  canFullscreen: () => hostAvailableDisplayModes.includes('fullscreen') && typeof app.requestDisplayMode === 'function',
  requestDisplayMode: async ({ mode }) => {
    if (typeof app.requestDisplayMode !== 'function') return { mode: hostDisplayMode };
    const res = await app.requestDisplayMode({ mode });
    if (typeof res?.mode === 'string' && res.mode) applyHostContext({ displayMode: res.mode });
    return res;
  },
  subscribe: (fn) => {
    displayModeSubs.add(fn);
    return () => displayModeSubs.delete(fn);
  },
};

function renderStatusCard({ title = '', message = '', hint = '', actions = [], role = 'alert', clearRoot = true } = {}) {
  if (clearRoot) { clearNative(); root.replaceChildren(); root.hidden = true; }
  status.className = 'fo-status-card'; status.hidden = false; status.setAttribute('role', role);
  const children = [];
  for (const [k, v] of [['title', title], ['body', message], ['hint', hint]]) {
    if (!v) continue;
    const n = document.createElement('span'); n.className = 'fo-status-card__' + k; n.textContent = v; children.push(n);
  }
  if (actions.length) {
    const row = document.createElement('span'); row.className = 'fo-status-card__actions';
    for (const act of actions) {
      if (!act?.label || typeof act.onClick !== 'function') continue;
      const b = document.createElement('button');
      b.type = 'button'; b.className = act.primary ? 'fo-status-card__btn is-primary' : 'fo-status-card__btn'; b.textContent = act.label;
      b.addEventListener('click', () => {
        if (act.disableOnClick) { b.disabled = true; if (act.busyLabel) b.textContent = act.busyLabel; }
        Promise.resolve(act.onClick(b)).catch(() => { b.disabled = false; b.textContent = act.label; });
      });
      row.appendChild(b);
    }
    if (row.childElementCount) children.push(row);
  }
  status.replaceChildren(...children);
}

const objOf = v => (v && typeof v === 'object' && !Array.isArray(v) ? v : null);
const trimS = v => (typeof v === 'string' ? v.trim() : '');

function readContentJson(event) {
  for (const item of Array.isArray(event?.content) ? event.content : []) {
    const t = trimS(item?.text);
    if (t.startsWith('{')) try { const p = objOf(JSON.parse(t)); if (p) return p; } catch {}
  }
  return null;
}

const SA_SLUG = 'sales_analytics', SA_LBL = 'Sales Analytics';
const readContentText = event => (Array.isArray(event?.content) ? event.content : []).map(c => trimS(c?.text)).filter(Boolean).join(' ').trim();

function isPlainErrorContent(event) {
  if (event?.isError !== true && objOf(event?.structuredContent) && !event.structuredContent.error) return '';
  const texts = (Array.isArray(event?.content) ? event.content : []).map(c => trimS(c?.text)).filter(Boolean);
  if (!texts.length || texts.some(t => t.startsWith('{') || t.startsWith('['))) return '';
  const joined = texts.join(' ');
  return /^(Package v2|Sales Analytics)\b.*HTML App included|Package v2 (owner Draft|preview|mutation)/i.test(joined) ? '' : joined.slice(0, 260);
}

function inferReloadRequest(event) {
  const sc = objOf(event?.structuredContent), cj = readContentJson(event), src = sc || cj || {}, inp = objOf(lastToolInput) || {};
  if (src?.package?.preview === true || src?.preview === true) return null;
  let pkgName = '', pkgVersion = '';
  if (typeof src?.package?.name === 'string' && PKG_NAME_RE.test(src.package.name)) {
    pkgName = src.package.name;
    if (PKG_VER_RE.test(src.package.version || '')) pkgVersion = src.package.version;
  } else if (typeof src?.saved_package?.name === 'string' && PKG_NAME_RE.test(src.saved_package.name)) {
    pkgName = src.saved_package.name;
    if (PKG_VER_RE.test(src.saved_package.version || '')) pkgVersion = src.saved_package.version;
  } else if (typeof inp.package === 'string' && PKG_NAME_RE.test(inp.package)) pkgName = inp.package;
  else {
    const m = /\b([a-z][a-z0-9_]{0,127})@(v[1-9][0-9]{0,30})\b/.exec((typeof src?.citation === 'string' ? src.citation : '') || readContentText(event));
    if (m) { pkgName = m[1]; pkgVersion = m[2]; }
  }
  if (!pkgVersion && PKG_VER_RE.test(inp.version || '')) pkgVersion = inp.version;
  const isDraft = Boolean(src?.draft?.is_draft || inp.draft === true), view = trimS(inp.view);
  const scenario = (typeof src?.active_scenario === 'string' && src.active_scenario) || (typeof inp.scenario === 'string' && inp.scenario) || '';
  const params = objOf(inp.params) && Object.keys(inp.params).length ? inp.params : (objOf(src?.params) && Object.keys(src.params).length ? src.params : null);
  const period = trimS(inp.period) || trimS(src?.selection?.period);
  const compare = [inp.compare, src?.selection?.compare, src?.compare].find(c => COMPARE_SET.has(c)) || '';
  const asOf = [inp.as_of, src?.selection?.as_of].find(d => typeof d === 'string' && DATE_RE.test(d)) || '';
  const pipeline = trimS(inp.pipeline), replay = inp.replay === true;

  const hasPkg = Boolean(pkgName) || Boolean(sc && (sc.live_dashboard_url || sc.headlines || sc.as_of || sc.saved_package || sc.schema_version === 2))
    || Boolean(cj && (cj.headlines || cj.as_of || cj.saved_package || cj.package))
    || /Sales Analytics|Package v2/i.test(readContentText(event)) || Object.keys(inp).length > 0;
  if (!hasPkg) return null;
  const targetPkg = pkgName || SA_SLUG;
  const args = {
    package: targetPkg,
    ...(pkgVersion && !isDraft && targetPkg !== SA_SLUG ? { version: pkgVersion } : {}),
    ...(isDraft ? { draft: true } : {}),
    ...(view ? { view } : {}),
    ...(scenario ? { scenario } : {}),
    ...(params ? { params } : {}),
    ...(pipeline ? { pipeline } : {}),
  };
  const sel = replay ? {} : { ...(period ? { period } : {}), ...(compare ? { compare } : {}), ...(asOf ? { as_of: asOf } : {}) };
  if (Object.keys(sel).length) args.selection = sel;
  return { name: 'run_package', arguments: args, label: pkgName || SA_LBL };
}

const RECONN_HINT = 'Refresh or reconnect ForkOps in Claude Settings → Connectors, then run the package again.';
const reconnLower = () => 'r' + RECONN_HINT.slice(1);

function buildRecoveryActions(reloadReq, { preferHubSpot = false, includeOpenForkOps = true } = {}) {
  const actions = [], label = reloadReq?.label || SA_LBL;
  if (preferHubSpot && openLink) actions.push({ label: 'Reconnect HubSpot ↗', primary: true, onClick: () => openLink(INTEGRATIONS_URL) });
  if (hasTools) actions.push({ label: 'Reload view', primary: !preferHubSpot, disableOnClick: true, busyLabel: 'Reloading…', onClick: () => reloadFromCard(reloadReq) });
  if (sendRuntimeMessage) {
    const p = label === SA_LBL ? `Please run ${SA_LBL} in ForkOps again.` : `Please run ForkOps package ${label} again.`;
    actions.push({ label: 'Ask Claude to re-run', primary: !preferHubSpot && !hasTools, disableOnClick: true, busyLabel: 'Sent…', onClick: () => sendRuntimeMessage(p) });
  }
  if (!preferHubSpot && includeOpenForkOps && openLink) actions.push({ label: 'Open ForkOps ↗', onClick: () => openLink(INTEGRATIONS_URL) });
  return actions;
}

function showRecoveryCard({ title, message, hint, reloadReq = null, preferHubSpot = false, includeOpenForkOps = true } = {}) {
  renderStatusCard({
    title: title || "ForkOps couldn't display this package run",
    message: message || "The interactive view couldn't be rendered in this frame.",
    hint: hint || ('Click Reload view below. If this keeps happening, ' + reconnLower()),
    actions: buildRecoveryActions(reloadReq, { preferHubSpot, includeOpenForkOps }),
  });
}

function showToolError(errText, reloadReq = null) {
  const isAuth = CONNECTOR_AUTH_RE.test(errText), isHs = !isAuth && HUBSPOT_ERR_RE.test(errText);
  showRecoveryCard({
    title: isAuth ? 'Reconnect ForkOps in Claude' : isHs ? 'HubSpot connection needs attention' : "ForkOps couldn't run this package",
    message: errText,
    hint: isAuth ? 'Open Claude Settings → Connectors → ForkOps and reconnect, then click Reload view.'
      : isHs ? 'Reconnect HubSpot in ForkOps Integrations, then click Reload view.'
      : `Click Reload view below, or ${reconnLower()}`,
    reloadReq, preferHubSpot: isHs, includeOpenForkOps: isAuth || isHs,
  });
}

async function reloadFromCard(reloadReq) {
  if (!hasTools) return;
  const req = reloadReq || { name: 'run_package', arguments: { package: SA_SLUG }, label: SA_LBL }, start = ++delivery;
  setStatus(`Reloading ${req.label || 'ForkOps'}…`, 'status', '', true);
  try {
    const res = await app.callServerTool({ name: req.name, arguments: req.arguments });
    if (start !== delivery) return;
    if (!res) { reportAppError('rehydrate_failed'); return showRecoveryCard({ reloadReq: req, title: "ForkOps couldn't reload this view", message: 'No response came back from the ForkOps connector.', hint: RECONN_HINT }); }
    if (res.isError) { reportAppError('rehydrate_failed', res?.structuredContent?.run_id); return showToolError(extractToolError(res, "ForkOps couldn't reload this package."), req); }
    await renderEvent(res, { allowRehydrate: false });
  } catch (err) {
    if (start !== delivery) return;
    reportAppError('rehydrate_failed');
    const detail = (err && typeof err === 'object' && 'message' in err && String(err.message).trim()) || '';
    showRecoveryCard({ reloadReq: req, title: "ForkOps couldn't reload this view", message: detail ? `Reload failed: ${detail.slice(0, 180)}` : "The ForkOps connector didn't respond to reload.", hint: RECONN_HINT });
  }
}

const SWITCH_CACHE_TTL_MS = 90_000, switchCache = new Map(), inFlightSwitches = new Map();
let listCache = null, listInFlight = null;
const MUTATING_TOOLS = new Set('manage_forecast,patch_package,update_package_layout,customize_package,rename_package,set_package_version,apply_package_edit,manage_package_access,fork_package,save_package,set_goals,save_goals_slice'.split(','));
const fresh = (entry) => entry && Date.now() - entry.at < SWITCH_CACHE_TTL_MS;

const fetchPackages = (force = false) => {
  if (!force && fresh(listCache)) return Promise.resolve(listCache.pkgs);
  if (!force && listInFlight) return listInFlight;
  const p = app.callServerTool({ name: 'list_packages', arguments: {} }).then(res => {
    if (!res || res.isError) throw new Error(extractToolError(res, 'Could not refresh packages.'));
    const pkgs = extractPackagesFromToolResult(res);
    listCache = { pkgs, at: Date.now() };
    return pkgs;
  }).finally(() => { if (listInFlight === p) listInFlight = null; });
  return (listInFlight = p);
};

const listPackages = hasTools ? () => fetchPackages(false) : undefined;

async function openLibrary(cachedRaw, force = false) {
  const current = ++delivery;
  if (Array.isArray(cachedRaw)) return mountLibrary(cachedRaw);
  if (!hasTools) return;
  const pkgs = await fetchPackages(force);
  if (current === delivery) mountLibrary(pkgs);
}

function callServerToolTracked(params) {
  const name = params?.name, args = params?.arguments;
  if (MUTATING_TOOLS.has(name) || args?.refresh === true || args?.scenario) {
    switchCache.clear(); inFlightSwitches.clear(); listCache = null;
  }
  return app.callServerTool(params);
}

async function selectPackage(pkg) {
  if (!hasTools) return;
  lastToolInput = null;
  const startDelivery = delivery, key = pkg?.name || '', hit = key ? switchCache.get(key) : null;
  if (fresh(hit)) return renderEvent(hit.event, { keepExistingOnError: true, preUnpacked: hit.payload });
  let req = key ? inFlightSwitches.get(key) : null;
  if (!req) {
    req = app.callServerTool({ name: 'run_package', arguments: { package: pkg.name } })
      .finally(() => { if (key && inFlightSwitches.get(key) === req) inFlightSwitches.delete(key); });
    if (key) inFlightSwitches.set(key, req);
  }
  const res = await req;
  if (startDelivery !== delivery) return;
  if (!res || res.isError) throw new Error(extractToolError(res, `Could not open ${pkg.title || pkg.name}.`));
  await renderEvent(res, { keepExistingOnError: true, cacheKey: key });
}

function mountLibrary(rawPackages) {
  clearNative();
  if (Array.isArray(rawPackages)) listCache = { pkgs: rawPackages, at: Date.now() };
  renderPackageLibrary(document, root, rawPackages, {
    onOpen: hasTools ? selectPackage : undefined,
    onRefresh: hasTools ? () => openLibrary(null, true) : undefined,
  });
  root.hidden = false;
  setStatus('ForkOps packages ready.', 'status', 'sr-only', false);
  notifyHeightChange();
}

const handleRenderErr = (err, keepExistingOnError, current, event) => {
  if (keepExistingOnError) throw err;
  if (current === delivery) {
    const msg = String(err?.message || '');
    const code = /missing package metadata|missing package_v2_payload|missing dashboard/i.test(msg)
      ? 'missing_meta'
      : /payload/i.test(msg) ? 'unpack_failed' : 'render_error';
    reportAppError(code, event?.structuredContent?.run_id);
    showRecoveryCard({
      reloadReq: inferReloadRequest(event),
      title: "ForkOps couldn't display this package run",
      message: "The interactive view couldn't be rendered in this frame.",
      hint: `Try Reload view below. If this keeps happening, ${reconnLower()}`,
    });
  }
};

async function renderEvent(event, { keepExistingOnError = false, updatedNotice = '', initialToast = null, allowRehydrate = true, preUnpacked = null, cacheKey = '' } = {}) {
  applyHostContext(typeof app.getHostContext === 'function' ? app.getHostContext() : null);
  const scStatus = event?.structuredContent?.status;
  if (scStatus === 'syncing' || scStatus === 'pipeline_unavailable') {
    delivery++;
    const pending = scStatus === 'syncing';
    return setStatus(
      pending ? `${SA_LBL} is getting ready. Try again shortly.` : 'This package’s saved pipeline is not synced. Select it in Settings / Packages, or ask for a historical replay.',
      pending ? 'status' : 'alert',
    );
  }
  const current = ++delivery;
  if (!keepExistingOnError) { clearNative(); root.replaceChildren(); root.hidden = true; }
  if (event?.isError) {
    const errText = extractToolError(event, "ForkOps couldn't run this package. Please check the package and try again.");
    if (keepExistingOnError) throw new Error(errText);
    return showToolError(errText, inferReloadRequest(event));
  }

  // 1. Package Library launcher (from list_packages)
  if (!event?._meta?.package_v2_payload && !event?._meta?.dashboard_payload && Array.isArray(event?.structuredContent?.packages)) {
    return mountLibrary(event.structuredContent.packages);
  }

  const refreshOutcome = event?._meta?.refresh_outcome ?? event?.structuredContent?.refresh_outcome ?? null;
  const refreshNotice = formatRefreshNotice(refreshOutcome);

  // 2. Native Sales Analytics dashboard (official sales_analytics or legacy SavedPulse)
  if (!event?._meta?.package_v2_payload && event?._meta?.dashboard_payload) {
    try {
      const embedded = preUnpacked || await unpackPayload(event._meta);
      if (current !== delivery) return;
      if (keepExistingOnError) clearNative();
      const result = event?.structuredContent || {};
      let activePkg = typeof result?.saved_package?.name === 'string' && result.saved_package.name ? result.saved_package.name : SA_SLUG;
      const compareArg = typeof result?.compare === 'string' && ['month', 'year'].includes(result.compare) ? result.compare : null;
      const cKey = cacheKey || (!compareArg && !lastToolInput?.version ? activePkg : '');
      if (cKey && event?._meta?.dashboard_payload) switchCache.set(cKey, { event, payload: embedded, at: Date.now() });
      const isOwner = result?.is_owner !== false && embedded.dashboard_data?.is_owner !== false;
      const isPublicDemo = embedded.dashboard_data?.demo_public === true || result?.demo_public === true;
      const extractSlug = (info) => (
        typeof info?.package === 'string' && info.package
          ? info.package
          : (typeof info?.package?.name === 'string' && info.package.name ? info.package.name : '')
      );
      const runPulse = async (extra, renderOpts, errMsg, tracked) => {
        const startDelivery = delivery, args = { package: activePkg, ...extra };
        if (compareArg) args.selection = { ...(args.selection || {}), compare: compareArg };
        const req = { name: 'run_package', arguments: args };
        const res = await (tracked ? callServerToolTracked(req) : app.callServerTool(req));
        if (startDelivery !== delivery) return;
        if (!res || res.isError) throw new Error(tracked ? errMsg : extractToolError(res, errMsg));
        await renderEvent(res, { keepExistingOnError: true, ...renderOpts });
      };
      const runRefresh = hasTools && !isPublicDemo ? () => runPulse({ refresh: true }, {}, `Could not refresh ${SA_LBL}.`) : undefined;
      const checkSyncStatus = hasTools ? async (runId) => {
        const res = await app.callServerTool({ name: 'get_sync_status', arguments: runId ? { run_id: runId } : {} });
        return extractToolJson(res, 'Could not check sync status.');
      } : undefined;
      const reloadData = hasTools ? () => {
        const extra = {};
        if (lastToolInput?.params && typeof lastToolInput.params === 'object') extra.params = lastToolInput.params;
        if (lastToolInput?.selection && typeof lastToolInput.selection === 'object') extra.selection = { ...lastToolInput.selection };
        return runPulse(extra, { updatedNotice: 'Updated just now.' }, `Could not reload ${SA_LBL}.`, true);
      } : undefined;
      const runCustomize = hasTools && isOwner ? async (payload) => {
        const toolArgs = { ...payload };
        if (activePkg && activePkg !== SA_SLUG) toolArgs.package = activePkg;
        const res = await app.callServerTool({ name: 'customize_package', arguments: toolArgs });
        const info = extractToolJson(res, 'Could not save look. Ask Claude to customize this package.');
        const nextSlug = extractSlug(info);
        if (nextSlug) activePkg = nextSlug;
        return info;
      } : undefined;
      const runShare = hasTools && isOwner ? async ({ email, role, title }) => {
        const toolArgs = { package: activePkg, action: 'add', email, role };
        if (typeof title === 'string' && title.trim()) toolArgs.title = title.trim();
        const res = await app.callServerTool({ name: 'manage_package_access', arguments: toolArgs });
        const info = extractToolJson(res, 'Could not share package. Ask Claude to share it.');
        const nextSlug = extractSlug(info);
        if (nextSlug) activePkg = nextSlug;
        return info;
      } : undefined;
      const loadMovementRange = hasTools ? async ({ start_date, end_date, period }) => {
        const toolArgs = { start_date, end_date };
        if (typeof period === 'string' && period) toolArgs.period = period;
        if (activePkg && activePkg !== SA_SLUG) toolArgs.package = activePkg;
        const res = await app.callServerTool({ name: 'get_pipeline_movement_range', arguments: toolArgs });
        return extractToolJson(res, 'Could not load custom date range.');
      } : undefined;
      const saveCalibration = hasTools && isOwner ? async (patch) => {
        const saveRes = await app.callServerTool({ name: 'save_workspace_profile', arguments: { ...patch, confirm: true } });
        extractToolJson(saveRes, 'Could not save calibration.');
        await runPulse({}, {}, `Could not reload ${SA_LBL}.`);
      } : undefined;
      let standaloneEd = null, standaloneEditBtn = null, dashTarget = root, nativeGoals = null;
      const canStandaloneEdit = isOwner && hasTools && typeof mountStandaloneEditor === 'function' && typeof createEditController === 'function';
      if (hasTools && typeof mountGoalsHost === 'function') {
        root.replaceChildren();
        nativeGoals = mountGoalsHost(document, root, [], {
          callServerTool: callServerToolTracked, sendMessage: sendRuntimeMessage, onHeightChange: notifyHeightChange,
          currencyCode: embedded.dashboard_data?.semantic_profile?.currency_code,
          packageName: activePkg, packageLabel: result.saved_package?.display_name || SA_LBL,
          getDefaults: () => {
            const ep = embedded.dashboard_data?.goals_entry_points || {};
            return { period: ep.period, pipelineId: ep.pipeline_id, metric: ep.metric || 'closed_won', packageName: activePkg };
          },
          onAfterSave: reloadData,
        });
        dashTarget = nativeGoals.side;
        nativeCleanups.push(() => { nativeGoals?.destroy(); nativeGoals = null; });
      }
      if (canStandaloneEdit) {
        const editHost = dashTarget;
        dashTarget = document.createElement('div');
        dashTarget.className = 'edit-canvas-col';
        standaloneEd = mountStandaloneEditor(document, editHost, {
          createController: createEditController,
          displayMode: displayModeAction,
          canvasHost: dashTarget,
          getPackageName: () => activePkg,
          getSelection: () => (compareArg ? { compare: compareArg } : {}),
          callServerTool: callServerToolTracked,
          updateModelContext: updateRuntimeContext,
          sendMessage: sendRuntimeMessage,
          onEditStateChange: (st) => standaloneEditBtn?.sync(st.active, st.loading),
          onPayload: (nextPayload, meta) => {
            if (current !== delivery) return;
            delivery++;
            clearNative();
            renderPackageV2(document, root, nextPayload, {
              callServerTool: callServerToolTracked, openLink, sendMessage: sendRuntimeMessage,
              updateModelContext: updateRuntimeContext, listPackages, onHeightChange: notifyHeightChange,
              selectPackage: hasTools ? selectPackage : undefined, openLibrary: hasTools ? openLibrary : undefined,
              displayMode: displayModeAction,
              initialEditState: meta?.editorHandoff || null,
            });
            root.hidden = false;
            setStatus(`${nextPayload.package.title} · ${nextPayload.package.citation}`, 'status', 'sr-only', false);
          },
        });
        nativeCleanups.push(() => standaloneEd?.destroy());
      }
      renderDashboard(document, dashTarget, embedded.dashboard_data, {
        openLink, refresh: runRefresh, refreshOutcome, refreshNotice, updatedNotice,
        checkSyncStatus, reloadData, customize: runCustomize, share: runShare,
        saveCalibration, openGoals: nativeGoals ? (opts) => nativeGoals.open(opts) : undefined,
        chrome: { openCustomizeDrawer, openShareDrawer },
        isOfficialPackage: () => activePkg === SA_SLUG,
        sendMessage: sendRuntimeMessage, loadMovementRange, currentSlug: activePkg, listPackages,
        selectPackage: hasTools ? selectPackage : undefined, openLibrary: hasTools ? openLibrary : undefined,
        displayMode: displayModeAction,
        ...(standaloneEd ? {
          onToggleEdit: () => { void standaloneEd.toggle(); },
          isEditActive: () => standaloneEd.controller.getState().active,
          onRegisterEditBtn: (ctrl) => { standaloneEditBtn = ctrl; },
        } : {}),
      });
      if (isOwner && (hasTools || sendRuntimeMessage)) {
        let busy = false;
        const runNativeLayout = async (ch, t) => {
          if (busy || !hasTools) return;
          busy = true;
          const prev = ch.hidden ? t.node.hidden : null;
          if (ch.hidden) t.node.hidden = true;
          try {
            const startDelivery = delivery;
            const res = await app.callServerTool({ name: 'update_package_layout', arguments: { package: activePkg, changes: [ch], ...(compareArg ? { selection: { compare: compareArg } } : {}) } });
            if (startDelivery !== delivery) return;
            if (!res || res.isError) throw new Error(extractToolError(res, 'Could not update layout.'));
            if (res._meta?.package_v2_payload) {
              const pfx = (ch.hidden ? 'Hid “' : 'Updated “') + t.label + '”';
              await renderEvent(res, { keepExistingOnError: true, initialToast: { message: res.structuredContent?.auto_forked ? `${pfx} · Saved to your ${SA_LBL}` : pfx, ...(ch.hidden ? { undoChanges: [{ ...ch, hidden: false }] } : {}), label: t.label } });
            }
          } catch (err) {
            if (prev !== null) t.node.hidden = prev;
            const errEl = root.querySelector('.refresh-error');
            if (errEl) { errEl.textContent = err?.message || 'Could not update layout.'; errEl.hidden = false; }
          } finally { busy = false; }
        };
        const ctx = createLayoutContextMenu(document, root, {
          isDisabled: () => busy || Boolean(standaloneEd?.controller?.getState?.().active || nativeGoals?.isOpen?.()),
          canHideTarget: (t) => hasTools && (t.kind === 'base_story' || t.kind === 'base_kpi' || (t.kind === 'base_section' && root.querySelectorAll('.pulse-card:not([hidden])').length > 1)),
          getQuickFlips: (t) => hasTools ? baseSectionFlips(t, ch => runNativeLayout(ch, t)) : null,
          onHide: (t) => runNativeLayout(t.kind === 'base_story' ? { kind: 'base_story', hidden: true } : { kind: t.kind, id: t.id, hidden: true }, t),
          onTweak: sendRuntimeMessage ? (t, note) => {
            const prompt = tweakPrompt(activePkg !== SA_SLUG ? `ForkOps package '${activePkg}'` : `my ${SA_LBL}`, t, note);
            void Promise.resolve(sendRuntimeMessage(prompt)).then((out) => {
              if (out?.delivery === 'copied') setStatus('Copied prompt — paste in Claude chat.', 'status', 'refresh-notice', false);
              else if (out?.delivery === 'manual') showPromptCopyBox(document, root, out.text || prompt);
            }).catch(() => {});
          } : undefined,
        });
        nativeCleanups.push(() => ctx.destroy());
      }
      if (updateRuntimeContext && embedded.dashboard_data?.calibration?.show_banner === true && embedded.dashboard_data.calibration.summary) {
        updateRuntimeContext(`ForkOps workspace calibration note: ${embedded.dashboard_data.calibration.summary}`).catch(() => {});
      }
      root.hidden = false;
      const parts = [result.saved_package?.display_name ?? SA_LBL];
      if (result.pipeline_label) parts.push(result.pipeline_label);
      if (result.as_of) parts.push(`as of ${result.as_of}`);
      if (result.is_demo) parts.push('demo data');
      if (result.freshness?.stale) parts.push('source data is stale');
      if (refreshNotice) parts.push(refreshNotice);
      setStatus(parts.join(' · '), 'status', 'sr-only', false);
      notifyHeightChange();
    } catch (err) { handleRenderErr(err, keepExistingOnError, current, event); }
    return;
  }

  // 3. Plain status message (e.g., rename_package / set_package_version / manage_package_access)
  if (!event?._meta?.package_v2_payload && typeof event?.structuredContent?.message === 'string' && event.structuredContent.message.trim()) {
    return setStatus(event.structuredContent.message.trim().slice(0, 280), 'status', '', false);
  }

  // 3.5 Missing _meta payload (e.g., stripped on chat reload / cross-client reopen or oversized response)
  if (!event?._meta?.package_v2_payload && !event?._meta?.dashboard_payload) {
    const sc = objOf(event?.structuredContent) || readContentJson(event);
    if (sc?.include_ui === false && !event?.isError && !sc.error) {
      const headline = trimS(sc.headline);
      const citation = trimS(sc.citation) || trimS(sc.package?.citation) || trimS(sc.package?.title) || trimS(sc.package?.name);
      return setStatus((headline || citation || 'Package run completed.').slice(0, 280), 'status', '', false);
    }
    const reloadReq = inferReloadRequest(event);
    const plainErr = isPlainErrorContent(event);
    if (plainErr) {
      if (keepExistingOnError) throw new Error(plainErr);
      return showToolError(plainErr, reloadReq);
    }
    if (!keepExistingOnError && allowRehydrate && hasTools && reloadReq) {
      setStatus(`Reloading ${reloadReq.label || 'ForkOps'}…`, 'status', '', true);
      try {
        const res = await app.callServerTool({ name: reloadReq.name, arguments: reloadReq.arguments });
        if (current !== delivery) return;
        if (res && !res.isError && (res._meta?.package_v2_payload || res._meta?.dashboard_payload)) {
          return renderEvent(res, { keepExistingOnError, updatedNotice, initialToast, allowRehydrate: false });
        }
        if (res?.isError) {
          reportAppError('rehydrate_failed', res?.structuredContent?.run_id || event?.structuredContent?.run_id);
          return showToolError(extractToolError(res, "ForkOps couldn't reload this package."), reloadReq);
        }
        reportAppError('rehydrate_failed', event?.structuredContent?.run_id);
      } catch {
        if (current !== delivery) return;
        reportAppError('rehydrate_failed', event?.structuredContent?.run_id);
      }
      return showRecoveryCard({
        reloadReq,
        title: "ForkOps couldn't load this view",
        message: "This chat didn't include the interactive ForkOps payload, and automatic reload couldn't fetch it.",
        hint: `Click Reload view below. If that fails, ${reconnLower()}`,
      });
    }
    if (keepExistingOnError) throw new Error('Missing package metadata');
    reportAppError('missing_meta', event?.structuredContent?.run_id);
    return showRecoveryCard({
      reloadReq,
      title: "ForkOps couldn't load this view",
      message: "This chat doesn't include the interactive ForkOps data.",
      hint: `Click Reload view below, or ${reconnLower()}`,
    });
  }

  // 4. Package v2 sandboxed app
  try {
    const payload = preUnpacked || await unpackPackageV2Payload(event?._meta);
    if (current !== delivery) return;
    if (keepExistingOnError) clearNative();
    const cKey = cacheKey || (
      payload?.package?.name && !payload.package.preview
      && !payload.draft?.is_draft && !payload.active_scenario && !Object.keys(payload.params || {}).length
      && !lastToolInput?.version
        ? payload.package.name : ''
    );
    if (cKey && event?._meta?.package_v2_payload) switchCache.set(cKey, { event, payload, at: Date.now() });
    const payloadWithOutcome = refreshOutcome ? { ...payload, refresh_outcome: refreshOutcome } : payload;
    renderPackageV2(document, root, payloadWithOutcome, {
      callServerTool: callServerToolTracked, openLink, sendMessage: sendRuntimeMessage,
      updateModelContext: updateRuntimeContext, listPackages, refreshNotice, onHeightChange: notifyHeightChange,
      selectPackage: hasTools ? selectPackage : undefined, openLibrary: hasTools ? openLibrary : undefined,
      displayMode: displayModeAction,
      pinnedVersion: Boolean(typeof lastToolInput?.version === 'string' && PKG_VER_RE.test(lastToolInput.version)),
      ...(initialToast ? { initialToast } : {}),
    });
    root.hidden = false;
    setStatus(`${payload.package.title} · ${payload.package.citation}${payload.as_of ? ` · as of ${payload.as_of}` : ''}${refreshNotice ? ` · ${refreshNotice}` : ''}`, 'status', 'sr-only', false);
    notifyHeightChange();
  } catch (err) { handleRenderErr(err, keepExistingOnError, current, event); }
}

app.ontoolinput = (params) => {
  lastToolInput = params && typeof params.arguments === 'object' && !Array.isArray(params.arguments) ? params.arguments : null;
};

app.ontoolresult = (event) => renderEvent(event);

app.ontoolcancelled = () => {
  delivery++;
  clearNative();
  setStatus('Package view was cancelled. Run it again when you are ready.');
};

app.onhostcontextchanged = (ctx) => applyHostContext(ctx);

app.connect().then(() => applyHostContext(typeof app.getHostContext === 'function' ? app.getHostContext() : null)).catch(() => {
  renderStatusCard({
    title: "Couldn't connect to the ForkOps connector",
    message: "Claude couldn't initialize this ForkOps view.",
    hint: RECONN_HINT,
  });
});
