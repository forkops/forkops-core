// Canonical ForkOps Design System theme presets, token mapping, and CSS variable helpers.
export const DEFAULT_THEME_PRESET = 'forkops';
export const COLOR_TOKENS = ['ink', 'muted', 'ghost', 'grid', 'line', 'surface', 'accent', 'adverse'];
export const HEX_RE = /^#[0-9a-fA-F]{6}$/;
export const LOGO_RE = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/]+=*$/;

export const DEFAULT_HEX_TO_TOKEN = Object.freeze({
  '#18231d': 'ink',
  '#68716c': 'muted',
  '#cbd1cd': 'ghost',
  '#e8ece8': 'grid',
  '#587a28': 'accent',
  '#b44a3a': 'adverse',
  white: 'white',
});

export const THEME_PRESETS = Object.freeze(
  Object.fromEntries(
    [
      ['forkops', 'ForkOps', '#0c0e12', '#5c5f66', '#888b91', '#e7e5df', '#d6d3cb', '#f6f5f1', '#0c0e12', '#be260b'],
      ['clarity', 'Clarity', '#323130', '#605e5c', '#c8c6c4', '#edebe9', '#e1dfdd', '#f3f2f1', '#0078d4', '#d13438'],
      ['olive', 'Olive', '#18231d', '#68716c', '#cbd1cd', '#e8ece8', '#e8ece8', '#f5f7f3', '#587a28', '#b44a3a'],
      ['navy', 'Navy', '#0f172a', '#526072', '#cbd5e1', '#e2e8f0', '#e2e8f0', '#f1f5f9', '#0f4c81', '#b91c1c'],
      ['indigo', 'Indigo', '#1e1b4b', '#5b5a7a', '#c7d2fe', '#e5e7f5', '#e5e7f5', '#f5f3ff', '#4338ca', '#be123c'],
      ['emerald', 'Emerald', '#0f2922', '#516a64', '#bdd6d0', '#dfece9', '#dfece9', '#f0fdfa', '#0f766e', '#b44a3a'],
      ['terracotta', 'Terracotta', '#231917', '#6f615d', '#d9cdc8', '#ede5e1', '#ede5e1', '#faf5f2', '#b8502c', '#9f1239'],
      ['charcoal', 'Charcoal', '#171717', '#595959', '#cccccc', '#e5e5e5', '#e5e5e5', '#f5f5f5', '#262626', '#b91c1c'],
    ].map(([k, label, ...vals]) => [
      k,
      Object.freeze(Object.assign({ label }, Object.fromEntries(COLOR_TOKENS.map((t, i) => [t, vals[i]])))),
    ]),
  ),
);

export function resolvedThemeColors(theme) {
  const presetKey = theme && typeof theme.preset === 'string' && Object.hasOwn(THEME_PRESETS, theme.preset)
    ? theme.preset
    : DEFAULT_THEME_PRESET;
  const base = THEME_PRESETS[presetKey];
  const src = theme && typeof theme.colors === 'object' && theme.colors ? theme.colors : {};
  const colors = {};
  for (const token of COLOR_TOKENS) {
    const val = src[token] ?? theme?.[token];
    colors[token] = typeof val === 'string' && HEX_RE.test(val) ? val.toLowerCase() : base[token];
  }
  return colors;
}

export function isDefaultForkopsColors(colors) {
  const base = THEME_PRESETS[DEFAULT_THEME_PRESET];
  return Boolean(colors) && COLOR_TOKENS.every(t => colors[t] === base[t]);
}

export function themeCssRule(theme) {
  if (!theme || typeof theme !== 'object') return '';
  const colors = resolvedThemeColors(theme);
  if (isDefaultForkopsColors(colors)) return '';
  const decls = COLOR_TOKENS.map(t => '--' + t + ':' + colors[t]);
  decls.push('--border:' + colors.ghost);
  return ':root{' + decls.join(';') + '}';
}

export function mapThemeColor(hex, colors) {
  const token = DEFAULT_HEX_TO_TOKEN[hex];
  if (!token) return hex;
  if (isDefaultForkopsColors(colors)) return token === 'white' ? 'var(--surface)' : 'var(--' + token + ')';
  if (token === 'white') return hex;
  return colors[token] || hex;
}

export function applyThemeSvgTokens(container, colors) {
  if (!container?.querySelectorAll) return;
  const useVars = isDefaultForkopsColors(colors);
  for (const attr of ['fill', 'stroke']) {
    for (const node of container.querySelectorAll(`svg [data-${attr}-token]`)) {
      const tok = node.getAttribute(`data-${attr}-token`);
      if (tok === 'white') node.setAttribute(attr, useVars ? 'var(--surface)' : 'white');
      else if (tok && colors[tok]) node.setAttribute(attr, useVars ? 'var(--' + tok + ')' : colors[tok]);
    }
  }
}

export function applyThemeVars(targetEl, theme) {
  if (!targetEl?.style?.setProperty) return;
  const colors = resolvedThemeColors(theme), isDefault = isDefaultForkopsColors(colors);
  const setVars = el => {
    for (const t of COLOR_TOKENS) {
      if (isDefault) el.style.removeProperty?.('--' + t);
      else el.style.setProperty('--' + t, colors[t]);
    }
  };
  setVars(targetEl);
  if (isDefault) targetEl.style.removeProperty?.('--border');
  else targetEl.style.setProperty('--border', colors.ghost);
  const nativeHost = targetEl.querySelector?.('.native-dashboard-host');
  if (nativeHost?.style?.setProperty) { setVars(nativeHost); applyThemeSvgTokens(nativeHost, colors); }
}
