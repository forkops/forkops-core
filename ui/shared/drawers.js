// Shared slide-over drawer, logo encoding, Appearance controls, and invite copy box.
import { HEX_RE, THEME_PRESETS } from '../design-system/theme.js';
import { btn, el, on } from './dom.js';
import { safeInviteUrl, safeLogoDataUri } from './format.js';

const MAX_LOGO_UPLOAD_BYTES = 49_152;

export function encodeLogoFileLocally(doc, view, file, maxBytes = MAX_LOGO_UPLOAD_BYTES) {
  return new Promise((resolve, reject) => {
    if (!file) return reject(new Error('Choose an image file first.'));
    if (file.size > 5 * 1024 * 1024) return reject(new Error('Logo file must be under 5 MB.'));
    const ReaderCtor = view?.FileReader || globalThis.FileReader;
    const ImageCtor = view?.Image || globalThis.Image;
    if (typeof ReaderCtor !== 'function' || typeof ImageCtor !== 'function') {
      return reject(new Error('Logo upload is unavailable in this host.'));
    }
    const reader = new ReaderCtor();
    reader.onerror = () => reject(new Error('Could not read the selected image.'));
    reader.onload = () => {
      const img = new ImageCtor();
      img.onerror = () => reject(new Error('Unsupported or corrupted image file.'));
      img.onload = () => {
        try {
          const w0 = img.naturalWidth || img.width || 0;
          const h0 = img.naturalHeight || img.height || 0;
          if (!w0 || !h0) return reject(new Error('Image has invalid dimensions.'));
          for (const [maxW, maxH] of [[240, 64], [180, 48], [120, 32]]) {
            const scale = Math.min(1, maxW / w0, maxH / h0);
            const canvas = doc.createElement('canvas');
            canvas.width = Math.max(1, Math.round(w0 * scale));
            canvas.height = Math.max(1, Math.round(h0 * scale));
            const ctx = canvas.getContext && canvas.getContext('2d');
            if (!ctx) return reject(new Error('Canvas rendering is unavailable in this host.'));
            ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
            for (const mime of ['image/png', 'image/webp']) {
              const uri = canvas.toDataURL(mime);
              if (uri.length <= maxBytes && safeLogoDataUri(uri)) return resolve(uri);
            }
          }
          reject(new Error('Logo is too large after resizing (must be <= 48 KB).'));
        } catch {
          reject(new Error('Could not process the selected logo.'));
        }
      };
      img.src = String(reader.result || '');
    };
    reader.readAsDataURL(file);
  });
}

export function buildPresetAndColorControls(doc, {
  preset,
  colors,
  busy = false,
  cls = {},
  onPreset,
  onColor,
}) {
  const swatchButtons = [];
  const pickers = {};

  const paletteWrap = el(doc, 'div', '', cls.field || 'drawer-field');
  paletteWrap.append(el(doc, 'span', 'Color palette', cls.label || 'drawer-label'));
  const grid = el(doc, 'div', '', cls.grid || 'preset-grid', {
    role: cls.radioRole ? 'radiogroup' : 'group', 'aria-label': 'Color presets',
  });

  const colorWrap = el(doc, 'div', '', cls.colorWrap || 'color-grid');
  for (const [tok, lbl] of [['accent', 'Accent'], ['ink', 'Ink'], ['surface', 'Surface']]) {
    const field = el(doc, 'label', '', cls.colorField || 'color-field'), lblSpan = el(doc, 'span', lbl, cls.colorLabel || 'filter-label');
    const inp = el(doc, 'input', '', cls.colorInput || 'color-input', { type: 'color', name: tok, 'aria-label': lbl + ' color' });
    inp.value = HEX_RE.test(colors[tok]) ? colors[tok] : '#18231d'; inp.disabled = busy;
    on(inp, 'input', () => { if (HEX_RE.test(inp.value)) onColor(tok, inp.value.toLowerCase()); });
    pickers[tok] = inp;
    field.append(...(cls.colorAfter ? [inp, lblSpan] : [lblSpan, inp]));
    colorWrap.append(field);
  }

  const attr = cls.radioRole ? 'aria-checked' : 'aria-pressed';
  const syncSwatches = activeKey => { for (const item of swatchButtons) item.btn.setAttribute(attr, String(item.key === activeKey)); };

  for (const [key, pal] of Object.entries(THEME_PRESETS)) {
    const sb = btn(doc, '', cls.swatch || 'preset-swatch', { 'data-preset': key, [attr]: String(key === preset), ...(cls.radioRole ? { role: 'radio' } : {}) });
    sb.disabled = busy;
    const dots = el(doc, 'span', '', cls.dots || 'preset-dots');
    for (const tok of ['ink', 'accent', 'surface']) { const d = el(doc, 'span', '', cls.dot || 'preset-dot'); d.style.background = pal[tok]; dots.append(d); }
    sb.append(dots, el(doc, 'span', pal.label));
    on(sb, 'click', () => { for (const t of ['accent', 'ink', 'surface']) pickers[t].value = pal[t]; syncSwatches(key); onPreset(key, pal); });
    swatchButtons.push({ key, btn: sb }); grid.append(sb);
  }
  paletteWrap.append(grid);
  return { paletteWrap, colorWrap, pickers, syncSwatches };
}

export function buildLogoUploadInput(doc, view, { busy = false, onUri, onError }) {
  const fileIn = el(doc, 'input', '', 'logo-file-input', { type: 'file', accept: 'image/png,image/jpeg,image/webp,image/svg+xml', 'aria-label': 'Upload logo' });
  fileIn.disabled = busy;
  on(fileIn, 'change', async () => {
    const file = fileIn.files?.[0];
    if (!file) return;
    try { onUri(await encodeLogoFileLocally(doc, view, file)); } catch (err) { onError(err); }
  });
  return fileIn;
}

export async function copyToClipboardOrFallback(view, url, onCopied, onFallback) {
  const safe = safeInviteUrl(url);
  if (!safe) return;
  try {
    if (!view?.navigator?.clipboard?.writeText) throw 0;
    await view.navigator.clipboard.writeText(safe);
    onCopied();
  } catch { onFallback(); }
}

export function mountSlideDrawer(doc, root, {
  backdropClass = 'drawer-backdrop', drawerClass = 'side-drawer', headTag = 'div',
  titleId, titleTag = 'h3', titleText, subTag = 'p', subClass = 'drawer-sub', subText = '', closeClass = 'drawer-close', onClose,
}) {
  const backdrop = el(doc, 'div', '', backdropClass);
  const drawer = el(doc, 'aside', '', drawerClass, { role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId });
  const head = el(doc, headTag, '', headTag === 'div' ? 'drawer-head' : ''), titleWrap = el(doc, 'div');
  const heading = el(doc, titleTag, titleText, '', { id: titleId, tabindex: '-1' });
  titleWrap.append(heading);
  const sub = subText ? el(doc, subTag, subText, subClass) : null;
  if (sub) titleWrap.append(sub);
  const dismiss = el(doc, 'div', '', 'evidence-dismiss');
  dismiss.append(btn(doc, 'Close', closeClass, { 'aria-keyshortcuts': 'Escape' }), el(doc, 'kbd', 'Esc'));
  head.append(titleWrap, dismiss); drawer.append(head); backdrop.append(drawer);
  on(dismiss.firstChild, 'click', () => onClose());
  on(backdrop, 'click', e => { if (e.target === backdrop) onClose(); });
  return { backdrop, drawer, heading, sub };
}

export function buildLogoControls(doc, view, {
  logoUri, busy = false, previewClass = 'logo-preview', rowClass = 'logo-controls', removeClass = 'drawer-link-btn',
  emptyText = '', ariaLabel = 'Upload logo', onUri, onError, onRemove,
}) {
  const fileIn = buildLogoUploadInput(doc, view, { busy, onUri, onError });
  fileIn.setAttribute('aria-label', ariaLabel);
  const removeBtn = btn(doc, 'Remove logo', removeClass); removeBtn.disabled = busy;
  on(removeBtn, 'click', () => { fileIn.value = ''; onRemove(); });
  const row = el(doc, 'div', '', rowClass); row.append(fileIn);
  const preview = previewClass ? el(doc, 'div', '', previewClass) : null;
  const syncPreview = (uri) => {
    const valid = Boolean(uri && safeLogoDataUri(uri));
    if (preview) preview.replaceChildren(valid ? el(doc, 'img', '', '', { src: uri, alt: 'Logo preview' }) : el(doc, 'span', emptyText || 'No custom logo', 'muted'));
    removeBtn.hidden = !valid;
  };
  syncPreview(logoUri); row.append(removeBtn);
  return { preview, row, fileIn, removeBtn, syncPreview };
}
