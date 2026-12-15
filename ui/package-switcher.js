// Shared Package Switcher popover & Package Library launcher for ForkOps MCP Apps.
// Pure DOM helpers only (no innerHTML, no eval, no network calls).
import { HEX_RE } from './design-system/theme.js';
import { btn as makeBtn, el as makeEl, on, positionPopover } from './shared/dom.js';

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
  if (Array.isArray(res.structuredContent?.packages)) return res.structuredContent.packages;
  for (const item of Array.isArray(res.content) ? res.content : []) {
    if (typeof item?.text === 'string' && item.text.trim()) {
      try { const p = JSON.parse(item.text); if (Array.isArray(p?.packages)) return p.packages; } catch { /* scan next */ }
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
  for (const raw of Array.isArray(rawList) ? rawList : []) {
    if (!raw || typeof raw !== 'object' || typeof raw.name !== 'string' || !raw.name) continue;
    const prev = byName.get(raw.name);
    if (!prev) { byName.set(raw.name, { entry: raw, count: 1 }); continue; }
    prev.count += 1;
    const prevActive = prev.entry.active_version && prev.entry.version === prev.entry.active_version;
    if (!prevActive) prev.entry = raw;
  }

  const custom = [], official = [];
  for (const { entry, count } of byName.values()) {
    const isWs = entry.source === 'workspace';
    const item = {
      name: entry.name,
      title: trimStr(entry.title) || trimStr(entry.display_name) || entry.name,
      summary: str(entry.summary),
      version: entry.active_version || entry.version || 'v1',
      versionCount: count,
      source: isWs ? 'workspace' : 'repo',
      schemaVersion: entry.schema_version === 2 ? 2 : 1,
      template: str(entry.template),
      extends: typeof entry.extends === 'string' ? entry.extends : null,
      views: Array.isArray(entry.views) ? entry.views : [],
      role: str(entry.role, 'owner'),
      accent: safeHex(entry.theme_summary?.accent, isWs ? '#4d5c33' : '#3a4a2a'),
      hasLogo: Boolean(entry.theme_summary?.has_logo),
      hasTheme: Boolean(entry.theme_summary),
      isDefault: Boolean(entry.is_workspace_default),
      updatedAt: str(entry.updated_at),
      tool: 'run_package',
      runnable: isWs || entry.name === 'revenue_pulse' || entry.schema_version === 2,
    };
    (isWs ? custom : official).push(item);
  }

  custom.sort((a, b) => a.updatedAt !== b.updatedAt ? (a.updatedAt < b.updatedAt ? 1 : -1) : a.title.localeCompare(b.title));
  official.sort((a, b) => a.name === 'revenue_pulse' ? -1 : b.name === 'revenue_pulse' ? 1 : a.title.localeCompare(b.title));
  return { custom, official };
}

function describePackage(pkg) {
  if (pkg.source !== 'workspace') return pkg.name === 'revenue_pulse' ? 'Official template · HubSpot read-only' : 'Official metric definition';
  const parts = [], n = pkg.views.length;
  if (pkg.extends === 'revenue_pulse@v1' || pkg.template === 'revenue_pulse') {
    parts.push(n > 0 ? `Revenue Pulse + ${n} custom ${n === 1 ? 'view' : 'views'}` : (pkg.hasTheme ? 'Custom Revenue Pulse' : 'Workspace Revenue Pulse'));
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
  currentSlug = 'revenue_pulse', listPackages, onSelect, onOpenLibrary, onError,
  buttonLabel = 'Packages', registerCleanup,
} = {}) {
  const { h, div, sp, pEl } = ui(doc);
  const wrap = div('pkg-switcher');
  const trigger = makeBtn(doc, '', 'pkg-switcher-trigger is-title', {
    'aria-haspopup': 'menu', 'aria-expanded': 'false', title: 'Switch package',
  });
  const labelEl = sp(buttonLabel, 'pkg-switcher-label');
  trigger.append(labelEl);
  const heading = h('h1', '', 'fo-masthead__title');
  heading.append(trigger);
  const menu = div('pkg-switcher-menu', { role: 'menu' });
  menu.hidden = true;
  wrap.append(heading, menu);

  let open = false, busy = false, fetchToken = 0;
  const view = doc.defaultView;
  const reposition = () => positionPopover(trigger, menu, { preferAlign: 'left' });

  function close({ restoreFocus = false } = {}) {
    if (!open) return;
    open = false; menu.hidden = true; menu.style.left = menu.style.right = menu.style.maxWidth = '';
    trigger.setAttribute('aria-expanded', 'false');
    if (restoreFocus) trigger.focus?.();
  }

  function renderRows(raw) {
    menu.replaceChildren();
    const { custom, official } = dedupePackages(raw), runnableOfficial = official.filter(p => p.runnable);

    const addSection = (heading, items) => {
      if (!items.length) return;
      menu.append(makeEl(doc, 'div', heading, 'pkg-switcher-section'));
      for (const pkg of items) {
        const isCur = pkg.name === currentSlug;
        const row = makeBtn(doc, '', 'pkg-switcher-item' + (isCur ? ' is-current' : ''), { role: 'menuitem', 'data-package': pkg.name });
        const dot = sp('', 'pkg-switcher-dot', { 'aria-hidden': 'true' });
        dot.style.backgroundColor = pkg.accent;
        const info = sp('', 'pkg-switcher-info'), top = sp('', 'pkg-switcher-top'), desc = describePackage(pkg);
        top.append(sp(pkg.title, 'pkg-switcher-title', { 'data-full-text': pkg.title }), sp(pkg.source === 'workspace' ? pkg.version : 'Official', 'pkg-switcher-ver'));
        info.append(top, sp(desc, 'pkg-switcher-meta', { 'data-full-text': desc }));
        row.append(dot, info);
        if (isCur) row.append(sp('Active', 'pkg-switcher-active'));
        on(row, 'click', async () => {
          if (busy) return;
          if (isCur) return close({ restoreFocus: true });
          busy = true; row.setAttribute('aria-busy', 'true'); close();
          try { await onSelect?.(pkg); } catch (err) { onError?.(err?.message || 'Could not switch packages.'); } finally { busy = false; }
        });
        menu.append(row);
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
      } else menu.append(pEl('No packages available yet.', 'pkg-switcher-empty'));
    } else { addSection('Your packages', custom); addSection('Official template', runnableOfficial); }

    if (typeof onOpenLibrary === 'function') {
      const foot = div('pkg-switcher-footer'), allBtn = makeBtn(doc, 'Browse all packages →', 'pkg-switcher-all');
      on(allBtn, 'click', () => { close(); onOpenLibrary(raw); });
      foot.append(allBtn); menu.append(foot);
    }
  }

  async function openMenu() {
    open = true; menu.hidden = false; trigger.setAttribute('aria-expanded', 'true');
    menu.replaceChildren(pEl('Loading packages…', 'pkg-switcher-loading', { role: 'status' }));
    reposition();
    const token = ++fetchToken;
    try {
      const raw = await listPackages();
      if (token === fetchToken && open) { renderRows(raw); reposition(); }
    } catch {
      if (token === fetchToken && open) {
        menu.replaceChildren(pEl('Could not load packages. Ask Claude to run list_packages.', 'pkg-switcher-empty', { role: 'alert' }));
        reposition();
      }
    }
  }

  on(trigger, 'click', e => { e.stopPropagation(); if (open) close(); else void openMenu(); });
  const onDocClick = e => { if (open && !wrap.contains(e.target)) close(); };
  const onDocKey = e => { if (open && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close({ restoreFocus: true }); } };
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
 * Interactive Package Library card grid rendered by list_packages inside Claude.
 */
export function renderPackageLibrary(doc, root, rawPackages, { onOpen, onRefresh } = {}) {
  root.replaceChildren();
  const { h, div, sp, pEl } = ui(doc);
  const shell = div('pkg-library'), header = h('header', '', 'pkg-library-header'), brandRow = div('brand-row');
  brandRow.append(sp('forkops', 'wordmark'), sp('PACKAGES', 'eyebrow'));
  if (typeof onRefresh === 'function') {
    const acts = div('header-actions'), refBtn = makeBtn(doc, 'Refresh', 'refresh-button');
    on(refBtn, 'click', async () => {
      if (refBtn.disabled) return;
      refBtn.disabled = true; refBtn.textContent = 'Refreshing…';
      try { await onRefresh(); } finally { if (refBtn.isConnected) { refBtn.disabled = false; refBtn.textContent = 'Refresh'; } }
    });
    acts.append(refBtn); brandRow.append(acts);
  }
  const titleRow = div('title-row'); titleRow.append(h('h1', 'Your packages'));
  header.append(brandRow, titleRow, pEl('Pick a custom, forked, or official package to open live against your synced HubSpot data.', 'pkg-summary'));
  const errEl = pEl('', 'pkg-library-error', { role: 'alert' }); errEl.hidden = true;
  shell.append(header, errEl);

  const { custom, official } = dedupePackages(rawPackages);
  let opening = false;
  const secGrid = (title, items) => {
    const sec = h('section', '', 'pkg-library-section'), grid = div('pkg-card-grid');
    sec.append(h('h2', title, 'pkg-library-heading'), grid);
    for (const pkg of items) grid.append(buildCard(pkg));
    return sec;
  };

  function buildCard(pkg) {
    const card = h('article', '', 'pkg-card', { 'data-package': pkg.name });
    card.style.borderLeftColor = pkg.accent;
    const head = div('pkg-card-head'), titleWrap = div('pkg-card-title-wrap'), dot = sp('', 'pkg-switcher-dot', { 'aria-hidden': 'true' });
    dot.style.backgroundColor = pkg.accent;
    titleWrap.append(dot, h('h2', pkg.title, 'pkg-card-title'));
    const pillText = pkg.source === 'workspace' ? (pkg.versionCount > 1 ? `${pkg.version} · ${pkg.versionCount} versions` : pkg.version) : 'Official';
    head.append(titleWrap, sp(pillText, 'version-pill'));
    card.append(head, pEl(describePackage(pkg), 'pkg-card-meta'));
    if (pkg.summary && pkg.summary !== 'Customized workspace Revenue Pulse.') card.append(pEl(pkg.summary, 'pkg-card-summary'));

    const foot = div('pkg-card-foot');
    if (pkg.runnable && typeof onOpen === 'function') {
      const openBtn = makeBtn(doc, 'Open →', 'pkg-card-open');
      on(openBtn, 'click', async () => {
        if (opening) return;
        opening = true; errEl.hidden = true; errEl.textContent = '';
        openBtn.disabled = true; openBtn.setAttribute('aria-busy', 'true'); openBtn.textContent = 'Opening…';
        try { await onOpen(pkg); }
        catch (err) {
          opening = false;
          if (openBtn.isConnected) { openBtn.disabled = false; openBtn.removeAttribute('aria-busy'); openBtn.textContent = 'Open →'; }
          errEl.textContent = trimStr(err?.message) || 'Could not open this package. Try again or ask Claude to run it.';
          errEl.hidden = false;
        }
      });
      foot.append(openBtn);
    } else foot.append(sp('Ask Claude to query this metric definition', 'pkg-card-hint'));
    card.append(foot);
    return card;
  }

  if (custom.length) shell.append(secGrid('Custom & forked', custom));
  const runnableOfficial = official.filter(p => p.runnable);
  if (runnableOfficial.length) {
    const sec = secGrid(custom.length ? 'Official templates' : 'Get started', runnableOfficial);
    if (!custom.length) sec.append(pEl('Tip: Open Revenue Pulse to customize colors or logo, share with teammates, or ask Claude to add any custom view.', 'pkg-library-tip'));
    shell.append(sec);
  } else if (!custom.length) shell.append(pEl('No packages have been shared with your account yet.', 'pkg-library-tip'));

  root.append(shell);
}
