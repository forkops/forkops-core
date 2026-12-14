// Customize Look and Share Report slide-over drawers for Revenue Pulse.
import { COLOR_TOKENS, DEFAULT_THEME_PRESET, THEME_PRESETS } from './design-system/theme.js';
import { buildLogoControls, buildPresetAndColorControls, copyToClipboardOrFallback, mountSlideDrawer } from './shared/drawers.js';
import { on } from './shared/dom.js';
import { safeInviteUrl } from './shared/format.js';

function mountDrawer(ctx, { id, drawerClass = 'side-drawer', titleText, subtitleText, trigger, onClose, buildBody }) {
  const { document, root, el, setDrawerClose, beforeOpen } = ctx;
  beforeOpen();
  let backdrop;
  const doClose = () => {
    if (!backdrop?.isConnected) return;
    backdrop.remove();
    setDrawerClose(null);
    onClose?.();
    trigger?.focus?.({ preventScroll: true });
  };
  const res = mountSlideDrawer(document, root, { drawerClass, titleId: id, titleText, subText: subtitleText, onClose: doClose });
  backdrop = res.backdrop;
  const body = el('div', undefined, 'drawer-body');
  res.drawer.append(body);
  setDrawerClose(doClose);
  buildBody(body, doClose);
  root.append(backdrop);
  res.heading.focus?.({ preventScroll: true });
}

function textField(el, lbl, type, val, ph, max, hint, attrs) {
  const f = el('label', undefined, 'drawer-field');
  f.append(el('span', lbl, 'drawer-label'));
  const inp = el('input', undefined, 'drawer-input', { ...(max ? { maxlength: String(max) } : {}), ...attrs });
  Object.assign(inp, { type, value: val || '', placeholder: ph || '', autocomplete: 'off' });
  f.append(inp);
  if (hint) f.append(el('span', hint, 'drawer-field-hint'));
  return { f, inp };
}

const showBanner = (box, msg) => { box.textContent = msg; box.hidden = !msg; };

export function openCustomizeDrawer(ctx) {
  const { document, root, view, el, button, announce, actions, pkgSwitcher, trigger, state, applyThemeVisuals } = ctx;
  const savedTheme = { ...state.activeTheme, colors: { ...state.activeTheme.colors } };
  const savedTitle = state.customTitle;
  const savedHasTheme = state.hasThemeApplied;
  let draft = { ...savedTheme, colors: { ...savedTheme.colors }, logoCleared: false };
  let draftTitle = savedTitle;
  let committed = false;
  const preview = () => { state.hasThemeApplied = true; applyThemeVisuals(draft, draftTitle); };

  mountDrawer(ctx, {
    id: 'customize-drawer-title',
    drawerClass: 'side-drawer customize-drawer',
    titleText: 'Customize look',
    subtitleText: 'Live preview applies instantly.',
    trigger,
    onClose: () => {
      if (!committed) {
        state.activeTheme = savedTheme;
        state.customTitle = savedTitle;
        state.hasThemeApplied = savedHasTheme;
        if (!savedHasTheme) for (const k of COLOR_TOKENS) root.style?.removeProperty?.('--' + k);
        applyThemeVisuals(state.activeTheme, state.customTitle);
      }
    },
    buildBody: (body, doClose) => {
      const notice = el('p', '', 'drawer-notice', { role: 'status' }); notice.hidden = true;
      const errBox = el('p', '', 'drawer-error', { role: 'alert' }); errBox.hidden = true;
      const { paletteWrap, colorWrap, pickers, syncSwatches } = buildPresetAndColorControls(document, {
        preset: draft.preset,
        colors: draft.colors,
        cls: {
          field: 'drawer-field', label: 'drawer-label', grid: 'swatch-grid', swatch: 'swatch-button',
          dots: 'swatch-dots', dot: 'swatch-dot', colorWrap: 'color-pickers', colorField: 'color-picker',
          colorLabel: '', colorInput: '', colorAfter: true,
        },
        onPreset: (key, pal) => { draft.preset = key; draft.colors = { ...pal }; preview(); },
        onColor: (tok, hex) => { draft.colors[tok] = hex; preview(); },
      });

      const logoSec = el('div', undefined, 'drawer-field');
      logoSec.append(el('span', 'Logo (PNG, JPEG, WebP or SVG)', 'drawer-label'));
      const logoCtrl = buildLogoControls(document, view, {
        logoUri: draft.logo_data_uri,
        ariaLabel: 'Upload logo image',
        onUri: (uri) => { errBox.hidden = true; draft.logo_data_uri = uri; draft.logoCleared = false; logoCtrl.syncPreview(uri); preview(); },
        onError: (err) => showBanner(errBox, err?.message || 'Could not read image file.'),
        onRemove: () => { draft.logo_data_uri = ''; draft.logoCleared = true; logoCtrl.syncPreview(''); preview(); },
      });
      logoSec.append(logoCtrl.preview, logoCtrl.row);

      const isOfficialNow = Boolean(actions.isOfficialPackage?.());
      const { f: titleField, inp: titleInput } = textField(
        el,
        isOfficialNow ? 'Package name (optional)' : 'Package name',
        'text',
        isOfficialNow && draftTitle.toLowerCase() === 'revenue pulse' ? '' : draftTitle,
        isOfficialNow ? 'e.g. Board Deck or Q4 Revenue Pulse' : 'Custom Revenue Pulse',
        64,
        isOfficialNow ? 'Optional — leave blank to save as Custom Revenue Pulse. You can rename anytime.' : '',
      );
      on(titleInput, 'input', () => { draftTitle = titleInput.value.trim() || 'Revenue Pulse'; preview(); });

      const { f: subField, inp: subInput } = textField(el, 'Subtitle', 'text', draft.subtitle, 'Weekly executive revenue briefing', 120);
      on(subInput, 'input', () => { draft.subtitle = subInput.value.trim(); preview(); });

      const btns = el('div', undefined, 'drawer-actions');
      const saveBtn = button('Save look', 'drawer-primary');
      const resetLookBtn = button('Reset', 'drawer-secondary');
      const cancelBtn = button('Cancel', 'drawer-secondary');

      on(resetLookBtn, 'click', () => {
        const def = THEME_PRESETS[DEFAULT_THEME_PRESET];
        draft = { preset: DEFAULT_THEME_PRESET, colors: {}, brand_name: '', subtitle: '', logo_data_uri: '', logoCleared: Boolean(savedTheme.logo_data_uri) };
        for (const k of COLOR_TOKENS) draft.colors[k] = def[k];
        for (const tok of ['accent', 'ink', 'surface']) pickers[tok].value = def[tok];
        draftTitle = savedTitle; titleInput.value = savedTitle; subInput.value = ''; logoCtrl.fileIn.value = '';
        syncSwatches(DEFAULT_THEME_PRESET); logoCtrl.syncPreview(''); preview();
      });
      on(cancelBtn, 'click', doClose);
      on(saveBtn, 'click', async () => {
        if (saveBtn.disabled) return;
        saveBtn.disabled = true; saveBtn.textContent = 'Saving…'; errBox.hidden = notice.hidden = true;
        try {
          const t = { preset: draft.preset, accent: draft.colors.accent, ink: draft.colors.ink, surface: draft.colors.surface };
          if (draft.brand_name) t.brand_name = draft.brand_name; else if (savedTheme.brand_name) t.brand_name = null;
          if (draft.subtitle) t.subtitle = draft.subtitle; else if (savedTheme.subtitle) t.subtitle = null;
          if (draft.logo_data_uri) t.logo_data_uri = draft.logo_data_uri; else if (draft.logoCleared) t.logo_data_uri = null;
          const pl = { theme: t };
          const nextTitle = titleInput.value.trim();
          if (nextTitle && nextTitle !== savedTitle && nextTitle.toLowerCase() !== 'revenue pulse') pl.title = nextTitle;
          const res = await actions.customize(pl);
          committed = state.hasThemeApplied = true;
          state.activeTheme = { preset: draft.preset, colors: { ...draft.colors }, brand_name: draft.brand_name, subtitle: draft.subtitle, logo_data_uri: draft.logo_data_uri };
          const srvTitle = typeof res?.title === 'string' ? res.title.trim() : '';
          state.customTitle = draftTitle = titleInput.value = pl.title || srvTitle || draftTitle;
          applyThemeVisuals(state.activeTheme, state.customTitle);
          const nextSlug = typeof res?.package === 'string' ? res.package : res?.package?.name;
          if (nextSlug) pkgSwitcher?.setCurrentSlug(nextSlug);
          actions.onPackageChanged?.(res);
          const msg = (typeof res?.message === 'string' && res.message.trim())
            || (res?.auto_forked ? 'Saved as workspace package — you can rename or tweak it anytime in Claude.' : 'Look saved.');
          showBanner(notice, msg); announce.textContent = msg;
        } catch (err) {
          showBanner(errBox, err?.message || 'Could not save look.');
        } finally {
          saveBtn.disabled = false; saveBtn.textContent = 'Save look';
        }
      });
      btns.append(saveBtn, resetLookBtn, cancelBtn);
      body.append(notice, errBox, paletteWrap, colorWrap, logoSec, titleField, subField, btns, el('p', 'Or just tell Claude what colors, logo, or new views you want.', 'drawer-hint'));
    },
  });
}

export function openShareDrawer(ctx) {
  const { view, el, button, announce, actions, pkgSwitcher, trigger, state, applyThemeVisuals } = ctx;
  let role = 'viewer';
  mountDrawer(ctx, {
    id: 'share-drawer-title',
    drawerClass: 'side-drawer share-drawer',
    titleText: 'Share report',
    subtitleText: 'Sharing creates a private copy in your workspace so you can customize or rename it anytime.',
    trigger,
    buildBody: (body) => {
      const notice = el('p', '', 'drawer-notice', { role: 'status' }); notice.hidden = true;
      const errBox = el('p', '', 'drawer-error', { role: 'alert' }); errBox.hidden = true;
      const form = el('form', undefined, 'share-form'); form.noValidate = true;

      let shareTitleInput = null;
      if (actions.isOfficialPackage?.()) {
        const tf = textField(el, 'Package name (optional)', 'text', '', 'e.g. Q4 Board Pulse (optional)', 64,
          'Leave blank to save as Custom Revenue Pulse — you can rename anytime.', { 'aria-label': 'Package name (optional)' });
        shareTitleInput = tf.inp;
        form.append(tf.f);
      }
      const { f: emailField, inp: emailInput } = textField(el, 'Teammate email', 'email', '', 'teammate@company.com', 0, '', { 'aria-label': 'Teammate email' });

      const roleField = el('div', undefined, 'drawer-field');
      roleField.append(el('span', 'Access role', 'drawer-label'));
      const roleToggle = el('div', undefined, 'role-toggle', { role: 'group', 'aria-label': 'Share role' });
      const roleBtns = [['viewer', 'Viewer'], ['owner', 'Owner']].map(([val, lbl]) => {
        const rb = button(lbl, 'role-option', { 'aria-pressed': String(val === role), 'data-role': val });
        on(rb, 'click', () => {
          role = val;
          for (const item of roleBtns) item.btn.setAttribute('aria-pressed', String(item.val === role));
        });
        roleToggle.append(rb);
        return { val, btn: rb };
      });
      roleField.append(roleToggle);

      const submitBtn = button('Send invite', 'drawer-primary');
      const resultBox = el('div', undefined, 'share-result'); resultBox.hidden = true;

      const submitShare = async () => {
        if (submitBtn.disabled) return;
        const email = emailInput.value.trim().toLowerCase();
        errBox.hidden = notice.hidden = true;
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return showBanner(errBox, 'Enter a valid email address.');
        submitBtn.disabled = true; submitBtn.textContent = 'Sharing…';
        try {
          const optionalTitle = shareTitleInput ? shareTitleInput.value.trim() : '';
          const res = await actions.share(optionalTitle ? { email, role, title: optionalTitle } : { email, role });
          const nextSlug = typeof res?.package === 'string' ? res.package : res?.package?.name;
          if (nextSlug) pkgSwitcher?.setCurrentSlug(nextSlug);
          if (res?.auto_forked && typeof res?.title === 'string' && res.title.trim()) {
            state.customTitle = res.title.trim();
            applyThemeVisuals(state.activeTheme, state.customTitle);
            if (shareTitleInput?.parentElement) shareTitleInput.parentElement.hidden = true;
          }
          actions.onPackageChanged?.(res);
          const inviteUrl = safeInviteUrl(res?.invite_url);
          const sent = res?.email_sent === true;
          const msg = (typeof res?.message === 'string' && res.message.trim())
            || (sent ? 'Invite email sent to ' + email + '.' : 'Invite ready for ' + email + '.');
          showBanner(notice, msg);
          emailInput.value = '';
          resultBox.replaceChildren();
          if (inviteUrl) {
            resultBox.append(el('strong', sent ? 'Email sent · Invite link' : 'Invite link ready'));
            const linkRow = el('div', undefined, 'invite-link-row');
            const urlInput = el('input', undefined, 'drawer-input invite-url-input', { 'aria-label': 'Invite link' });
            Object.assign(urlInput, { type: 'text', readOnly: true, value: inviteUrl });
            const copyBtn = button('Copy link', 'drawer-secondary');
            on(copyBtn, 'click', () => copyToClipboardOrFallback(
              view, inviteUrl,
              () => { copyBtn.textContent = 'Copied'; announce.textContent = 'Invite link copied.'; },
              () => { urlInput.focus?.(); urlInput.select?.(); copyBtn.textContent = 'Selected'; },
            ));
            linkRow.append(urlInput, copyBtn);
            resultBox.append(linkRow);
            resultBox.hidden = false;
          } else resultBox.hidden = true;
          announce.textContent = msg;
        } catch (err) {
          showBanner(errBox, err?.message || 'Could not share package.');
        } finally {
          submitBtn.disabled = false; submitBtn.textContent = 'Send invite';
        }
      };
      on(submitBtn, 'click', () => { void submitShare(); });
      on(emailInput, 'keydown', e => { if (e.key === 'Enter') { e.preventDefault(); void submitShare(); } });
      if (shareTitleInput) on(shareTitleInput, 'keydown', e => { if (e.key === 'Enter') { e.preventDefault(); void submitShare(); } });
      on(form, 'submit', e => { e.preventDefault(); void submitShare(); });
      form.append(emailField, roleField, submitBtn);
      body.append(notice, errBox, form, resultBox);
    },
  });
}
