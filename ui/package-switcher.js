// Shared Package Switcher popover & Package Library launcher for ForkOps MCP Apps.
// Pure DOM helpers only (no innerHTML, no eval, no network calls).
import { HEX_RE } from './design-system/theme.js';
import { AH, AL, ap, btn as makeBtn, clT, el as makeEl, isArr, on, pd, positionPopover, rc, sa, stp } from './shared/dom.js';
import { createRefreshIcon } from './shared/header.js';

const safeHex = (val, fb = '#4d5c33') => typeof val === 'string' && HEX_RE.test(val) ? val : fb;
const str = (v, fb = '') => typeof v === 'string' ? v : fb;
const trimStr = (v, fb = '') => typeof v === 'string' && v.trim() ? v.trim() : fb;
const ui = doc => ({
  h: (t, txt, c, a) => makeEl(doc, t, txt, c, a),
  div: (c, a) => makeEl(doc, 'div', '', c, a),
  sp: (t, c, a) => makeEl(doc, 'span', t, c, a),
  pEl: (t, c, a) => makeEl(doc, 'p', t, c, a),
});

export function extractPackagesFromToolResult(res) {
  if (!res || typeof res !== 'object' || res.isError) return [];
  if (isArr(res.structuredContent?.packages)) return res.structuredContent.packages;
  for (const item of isArr(res.content) ? res.content : []) {
    if (typeof item?.text === 'string' && item.text.trim()) {
      try { const p = JSON.parse(item.text); if (isArr(p?.packages)) return p.packages; } catch { /* scan next */ }
    }
  }
  return [];
}

/**
 * Collapse immutable per-version rows into one active entry per package slug,
 * separated into workspace (custom/forked) and official packages.
 */
export function dedupePackages(rawList) {
  const byName = new Map();
  for (const raw of isArr(rawList) ? rawList : []) {
    if (!raw || typeof raw !== 'object' || typeof raw.name !== 'string' || !raw.name) continue;
    const prev = byName.get(raw.name);
    if (!prev) { byName.set(raw.name, { entry: raw, count: 1 }); continue; }
    prev.count += 1;
    const prevActive = prev.entry.active_version && prev.entry.version === prev.entry.active_version;
    if (!prevActive) prev.entry = raw;
  }

  const custom = [], official = [];
  for (const { entry } of byName.values()) {
    const isWs = entry.source === 'workspace';
    (isWs ? custom : official).push({
      name: entry.name,
      title: trimStr(entry.title) || trimStr(entry.display_name) || entry.name,
      version: entry.active_version || entry.version || 'v1',
      source: isWs ? 'workspace' : 'repo',
      template: str(entry.template),
      extends: typeof entry.extends === 'string' ? entry.extends : null,
      views: isArr(entry.views) ? entry.views : [],
      role: str(entry.role, 'owner'),
      accent: safeHex(entry.theme_summary?.accent, isWs ? '#4d5c33' : '#3a4a2a'),
      hasLogo: Boolean(entry.theme_summary?.has_logo),
      hasTheme: Boolean(entry.theme_summary),
      isDefault: Boolean(entry.is_workspace_default),
      updatedAt: str(entry.updated_at),
      runnable: isWs || entry.name === 'sales_analytics' || entry.schema_version === 2,
    });
  }

  custom.sort((a, b) => (Number(b.isDefault) - Number(a.isDefault))
    || (a.updatedAt !== b.updatedAt ? (a.updatedAt < b.updatedAt ? 1 : -1) : a.title.localeCompare(b.title)));
  official.sort((a, b) => a.name === 'sales_analytics' ? -1 : b.name === 'sales_analytics' ? 1 : a.title.localeCompare(b.title));
  return { custom, official };
}

function describePackage(pkg) {
  if (pkg.source !== 'workspace') return pkg.name === 'sales_analytics' ? 'Official template · HubSpot read-only' : 'Official forecast suite · HubSpot read-only';
  const parts = [], n = pkg.views.length;
  if (pkg.extends === 'sales_analytics@v1' || pkg.template === 'sales_analytics') {
    parts.push(n > 0 ? `Sales Analytics + ${n} custom ${n === 1 ? 'view' : 'views'}` : (pkg.hasTheme ? 'Custom Sales Analytics' : 'Workspace Sales Analytics'));
  } else parts.push(n > 0 ? `${n} custom ${n === 1 ? 'view' : 'views'}` : 'Workspace package');
  if (pkg.isDefault) parts.unshift('Default');
  if (pkg.hasLogo) parts.push('Logo');
  if (pkg.role === 'viewer') parts.push('Shared · Viewer');
  return parts.join(' · ');
}

/**
 * Compact header button + popover menu showing custom/forked and official packages.
 */
export function mountPackageSwitcher(doc, {
  currentSlug = 'sales_analytics', listPackages, onSelect, onOpenLibrary, onError,
  buttonLabel = 'Packages', registerCleanup,
} = {}) {
  const { h, div, sp, pEl } = ui(doc);
  const wrap = div('pkg-switcher');
  const trigger = makeBtn(doc, '', 'pkg-switcher-trigger is-title', {
    'aria-haspopup': 'menu', 'aria-expanded': 'false', title: 'Switch package',
  });
  const labelEl = sp(buttonLabel, 'pkg-switcher-label');
  ap(trigger, labelEl);
  const heading = h('h1', '', 'fo-masthead__title');
  ap(heading, trigger);
  const menu = div('pkg-switcher-menu', { role: 'menu' });
  menu.hidden = true;
  ap(wrap, heading, menu);

  let open = false, busy = false, fetchToken = 0;
  const view = doc.defaultView;
  const reposition = () => positionPopover(trigger, menu, { preferAlign: 'left' });

  function close({ restoreFocus = false } = {}) {
    if (!open) return;
    open = false; menu.hidden = true; menu.style.left = menu.style.right = menu.style.maxWidth = '';
    sa(trigger, 'aria-expanded', 'false');
    if (restoreFocus) trigger.focus?.();
  }

  function renderRows(raw) {
    rc(menu);
    const { custom, official } = dedupePackages(raw), runnableOfficial = official.filter(p => p.runnable);

    const addSection = (heading, items) => {
      if (!items.length) return;
      ap(menu, makeEl(doc, 'div', heading, 'pkg-switcher-section'));
      for (const pkg of items) {
        const isCur = pkg.name === currentSlug;
        const row = makeBtn(doc, '', 'pkg-switcher-item' + (isCur ? ' is-current' : ''), { role: 'menuitem', 'data-package': pkg.name });
        const dot = sp('', 'pkg-switcher-dot', { 'aria-hidden': 'true' });
        dot.style.backgroundColor = pkg.accent;
        const info = sp('', 'pkg-switcher-info'), top = sp('', 'pkg-switcher-top'), desc = describePackage(pkg);
        ap(top, sp(pkg.title, 'pkg-switcher-title', { 'data-full-text': pkg.title }), sp(pkg.source === 'workspace' ? pkg.version : 'Official', 'pkg-switcher-ver'));
        ap(info, top, sp(desc, 'pkg-switcher-meta', { 'data-full-text': desc }));
        ap(row, dot, info);
        if (isCur) ap(row, sp('Active', 'pkg-switcher-active'));
        on(row, 'click', async () => {
          if (busy) return;
          if (isCur) return close({ restoreFocus: true });
          busy = true; sa(row, 'aria-busy', 'true'); sa(trigger, 'aria-busy', 'true'); close();
          try { await onSelect?.(pkg); } catch (err) { onError?.(err?.message || 'Could not switch packages.'); } finally { busy = false; trigger.removeAttribute('aria-busy'); }
        });
        ap(menu, row);
      }
    };

    if (!custom.length && !runnableOfficial.length) {
      if (currentSlug) {
        addSection('Current package', [{
          name: currentSlug,
          title: trimStr(buttonLabel) || currentSlug,
          version: 'v1',
          source: 'repo',
          accent: '#3a4a2a',
          views: [],
          role: 'owner',
          runnable: true,
        }]);
      } else ap(menu, pEl('No packages available yet.', 'pkg-switcher-empty'));
    } else { addSection('Your packages', custom); addSection('Official template', runnableOfficial); }

    if (typeof onOpenLibrary === 'function') {
      const foot = div('pkg-switcher-footer'), allBtn = makeBtn(doc, 'Browse all packages →', 'pkg-switcher-all');
      on(allBtn, 'click', () => { close(); onOpenLibrary(raw); });
      ap(foot, allBtn); ap(menu, foot);
    }
  }

  async function openMenu() {
    open = true; menu.hidden = false; sa(trigger, 'aria-expanded', 'true');
    rc(menu, pEl('Loading packages…', 'pkg-switcher-loading', { role: 'status' }));
    reposition();
    const token = ++fetchToken;
    try {
      const raw = await listPackages();
      if (token === fetchToken && open) { renderRows(raw); reposition(); }
    } catch {
      if (token === fetchToken && open) {
        rc(menu, pEl('Could not load packages. Ask Claude to run list_packages.', 'pkg-switcher-empty', { role: 'alert' }));
        reposition();
      }
    }
  }

  on(trigger, 'click', e => { stp(e); if (open) close(); else void openMenu(); });
  const onDocClick = e => { if (open && !wrap.contains(e.target)) close(); };
  const onDocKey = e => { if (open && e.key === 'Escape') { pd(e); stp(e); close({ restoreFocus: true }); } };
  const onResize = () => { if (open) reposition(); };
  on(doc, 'click', onDocClick); on(doc, 'keydown', onDocKey); view?.addEventListener?.('resize', onResize);
  registerCleanup?.(() => {
    doc.removeEventListener('click', onDocClick);
    doc.removeEventListener('keydown', onDocKey);
    view?.removeEventListener?.('resize', onResize);
  });

  return {
    element: wrap,
    heading,
    setTitle(nextTitle) { if (typeof nextTitle === 'string' && nextTitle.trim()) labelEl.textContent = nextTitle.trim(); },
    setCurrentSlug(nextSlug) { if (typeof nextSlug === 'string' && nextSlug) currentSlug = nextSlug; },
    close,
  };
}

/**
 * Minimal, frameless Package Launcher rendered by list_packages inside Claude.
 */
export function renderPackageLibrary(doc, root, rawPackages, { onOpen, onRefresh } = {}) {
  rc(root);
  const bc = doc.body?.classList;
  bc?.remove('is-forecast-surface');
  bc?.add('is-package-launcher');
  const { div, sp, pEl } = ui(doc), AH_T = { [AH]: 'true' };
  const shell = div('pkg-launcher'), bar = div('pkg-launcher-bar'), body = div('pkg-launcher-body');
  const errEl = pEl('', 'pkg-launcher-error', { role: 'alert' }); errEl.hidden = true;
  const setErr = (m) => { errEl.textContent = m; errEl.hidden = !m; };

  const { custom, official } = dedupePackages(rawPackages), runnableOfficial = official.filter(p => p.runnable);
  const tiles = [];
  let busy = false, refBtn = null;
  const clearBusy = (tile) => {
    busy = false;
    if (tile) { clT(tile, 'is-loading', false); tile.removeAttribute('aria-busy'); }
    for (const t of tiles) if (t.isConnected) t.disabled = false;
    if (refBtn?.isConnected) { refBtn.disabled = false; refBtn.removeAttribute('aria-busy'); }
  };

  function buildTile(pkg, isFork) {
    const tile = makeBtn(doc, '', isFork ? 'pkg-tile is-fork' : 'pkg-tile', { 'data-package': pkg.name });
    if (isFork && pkg.hasTheme) tile.style.setProperty('--pkg-accent', pkg.accent);
    const right = sp('', 'pkg-tile-right');
    if (isFork) ap(right, sp(pkg.isDefault ? `Default · ${pkg.version}` : pkg.version, 'pkg-tile-meta'));
    ap(right, sp('→', 'pkg-tile-arrow', AH_T), sp('', 'pkg-tile-spinner', AH_T));
    ap(tile, sp(pkg.title, 'pkg-tile-title'), right);
    if (typeof onOpen === 'function') {
      on(tile, 'click', async () => {
        if (busy) return;
        busy = true; setErr('');
        clT(tile, 'is-loading', true); sa(tile, 'aria-busy', 'true');
        for (const t of tiles) t.disabled = true;
        if (refBtn) refBtn.disabled = true;
        try { await onOpen(pkg); if (tile.isConnected) clearBusy(tile); }
        catch (err) { clearBusy(tile); setErr(trimStr(err?.message) || `Could not open ${pkg.title}.`); }
      });
    } else tile.disabled = true;
    tiles.push(tile);
    return tile;
  }

  const addGroup = (cls, items, isFork) => {
    if (!items.length) return;
    const g = div(cls);
    for (const p of items) ap(g, buildTile(p, isFork));
    ap(body, g);
  };
  addGroup('pkg-tile-grid', runnableOfficial, false);
  addGroup('pkg-fork-list', custom, true);
  if (!runnableOfficial.length) {
    clT(bar, 'is-forks-only', true);
    if (!custom.length) ap(body, pEl('No packages available.', 'pkg-launcher-empty'));
  }

  ap(bar, body);
  if (typeof onRefresh === 'function') {
    refBtn = makeBtn(doc, '', 'icon-btn refresh-button pkg-launcher-refresh', { [AL]: 'Refresh packages', title: 'Refresh packages' });
    ap(refBtn, createRefreshIcon(doc));
    on(refBtn, 'click', async () => {
      if (busy) return;
      busy = true; setErr('');
      refBtn.disabled = true; sa(refBtn, 'aria-busy', 'true');
      try { await onRefresh(); }
      catch (err) { setErr(trimStr(err?.message) || 'Could not refresh packages.'); }
      finally { clearBusy(); }
    });
    ap(bar, refBtn);
  }

  ap(shell, bar, errEl);
  ap(root, shell);
}
