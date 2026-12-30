import assert from 'node:assert/strict';
import test from 'node:test';
import { gzipSync } from 'node:zlib';
import { parseHTML } from 'linkedom';
import { renderPackageV2 } from '../package-v2-shell.js';
import { buildAutoUndoOps, createEditController } from './edit-controller.js';
import { validateMonthlyWeights } from './edit-assumptions.js';
import { buildFlipLookOp, mountEditInspector, mountStandaloneEditor } from './edit-inspector.js';
import { renderDashboardCore } from '../dashboard-core.js';

function packMeta(payload) {
  return {
    ui: { resourceUri: 'ui://forkops/package-v2-test.html' },
    package_v2_payload: {
      encoding: 'gzip+base64',
      data: gzipSync(JSON.stringify(payload)).toString('base64'),
    },
  };
}

function makeConfigSchema() {
  return {
    type: 'object',
    properties: {
      pacing: {
        type: 'object',
        properties: {
          curve: { type: 'object', properties: { type: { type: 'string', enum: ['linear', 'monthly_weights'] } } },
          run_rate_method: { type: 'string', enum: ['linear', 'curve_scaled'], default: 'linear' },
          show_linear_reference: { type: 'boolean', default: true },
        },
      },
      thresholds: {
        type: 'object',
        properties: {
          coverage_thresholds: {
            type: 'object',
            properties: {
              on_track: { type: 'number', minimum: 0.1, maximum: 20, default: 3.0 },
              watch: { type: 'number', minimum: 0.05, maximum: 20, default: 2.0 },
            },
          },
        },
      },
      coverage: {
        type: 'object',
        properties: {
          weighting: { type: 'string', enum: ['unweighted', 'hubspot_probability', 'stage_weights'], default: 'unweighted' },
        },
      },
      scope: {
        type: 'object',
        properties: {
          min_deal_amount: { type: ['number', 'null'], minimum: 0, default: null },
        },
      },
    },
  };
}

function makeEditorState(overrides = {}) {
  return {
    package: {
      name: 'exec_pulse',
      title: 'Exec Pulse',
      summary: 'Owner test fork',
      version: 'v3',
      active_version: 'v3',
      has_draft: false,
      is_official: false,
      is_shared: false,
      extends: 'sales_analytics@v1',
      ...(overrides.package || {}),
    },
    active_view: overrides.active_view || 'overview',
    views: overrides.views || [
      {
        id: 'overview',
        title: 'Overview',
        mode: 'blocks',
        hidden: false,
        is_virtual_overview: false,
        blocks: [
          { id: 'rep_bar', kind: 'bar', title: 'Won by Rep', subtitle: 'QTD bookings', span: 6, dataset: 'rep_ds', x: 'rep', y: 'won', orientation: 'horizontal' },
          { id: 'pacing', kind: 'native_card', metric: 'pacing', span: 6 },
          { id: 'ed_memo', kind: 'editorial_html', title: 'Executive Memo', subtitle: 'Board notes', span: 12, html: '<p>Memo</p>', css: '', js: '' },
        ],
        datasets_meta: {
          rep_ds: {
            columns: [
              { name: 'rep', type: 'text', label: 'Rep' },
              { name: 'won', type: 'numeric', label: 'Won' },
              { name: 'state', type: 'text', label: 'State' },
            ],
          },
        },
      },
    ],
    config: overrides.config || {
      pacing: { curve: { type: 'linear' }, run_rate_method: 'linear', show_linear_reference: true },
      thresholds: { coverage_thresholds: { on_track: 3.0, watch: 2.0 } },
      coverage: { weighting: 'unweighted' },
      scope: { min_deal_amount: null },
    },
    config_overrides: overrides.config_overrides || {},
    config_schema: overrides.config_schema || makeConfigSchema(),
    recipes: overrides.recipes || [
      { id: 'us_state_heatmap', title: 'US State Heatmap (Closed-Won)', description: 'US choropleth map by state.', category: 'Pipeline & Deals (SQL)', kind: 'geo_map', span: 6, dataset_id: 'us_state_bookings' },
      { id: 'stage_funnel', title: 'Open Pipeline by Stage Funnel', description: 'Ordered stage funnel.', category: 'Pipeline & Deals (SQL)', kind: 'funnel', span: 6, dataset_id: 'open_by_stage' },
      { id: 'rep_coverage', title: 'Rep Coverage vs. 3.0x Target', description: 'Bullet bars from base:coverage.', category: 'Sales Analytics (Base)', kind: 'bar', span: 6, dataset_id: 'base:coverage' },
    ],
  };
}

function makePayload(editorState, pkgOverrides = {}) {
  return {
    schema_version: 2,
    package: {
      name: editorState.package.name,
      title: editorState.package.title,
      summary: editorState.package.summary,
      version: editorState.package.version,
      citation: `${editorState.package.name}@${editorState.package.version}`,
      parent: 'sales_analytics@v1',
      role: 'owner',
      preview: false,
      manage_enabled: true,
      active_view: editorState.active_view,
      ...pkgOverrides,
    },
    extends: 'sales_analytics@v1',
    as_of: '2026-11-20',
    freshness: { hubspot_last_poll_at: '2026-11-20T12:00:00Z', stale: false },
    is_demo: false,
    pipeline_id: 'default',
    pipeline_label: 'Enterprise Sales',
    params_schema: [],
    params: {},
    starter_metrics: {},
    starter_cards: {},
    base_dashboard: {
      schema_version: 1,
      contract: { schema_version: 1, metrics: { pacing: { definition_version: 'sales_analytics@v1:pacing' } } },
      template: { language: 'forkops-slots@v1', layout: 'pulse-grid', slots: [{ metric: 'pacing', display: 'both' }], html: '<main class="pulse-grid"><section data-metric="pacing" data-display="both"></section></main>' },
      header: { title: 'Sales Analytics', pipeline: 'Enterprise Sales', as_of: '20 Nov 2026', source: 'HubSpot · read-only' },
      hero: { eyebrow: 'FY27 Q4', label_role: 'Story', label_subject: 'Quarter pacing', value: '52%', context: 'of goal', ledger: [] },
      executive_kpis: [{ id: 'open_pipeline', label_role: 'Open Pipeline', value: '$1.2M' }],
      cards: {
        pacing: {
          id: 'pacing', title: 'Pacing', headline: 'At 52% of goal', state: 'ready', charts: [],
          table: { columns: [{ key: 'name', label: 'Rep' }], rows: [{ id: 'r1', cells: { name: { value: 'Maya', display: 'Maya' } }, evidence: [] }] },
        },
      },
    },
    datasets: {
      rep_ds: {
        columns: ['rep', 'won', 'state'],
        rows: [
          { rep: 'Maya Chen', won: 420000, state: 'CA' },
          { rep: 'Sam Lee', won: 280000, state: 'NY' },
        ],
      },
      us_state_bookings: {
        columns: ['state', 'won_amount'],
        rows: [{ state: 'CA', won_amount: 420000 }],
      },
    },
    queries: {},
    deals_by_id: {},
    geo_packs: {},
    views: editorState.views.map(v => ({
      id: v.id,
      title: v.title,
      mode: v.mode,
      hidden: v.hidden,
      blocks: v.blocks,
    })),
    ...(editorState.package.has_draft ? { draft: { is_draft: true, base_version: 'v3', note: 'Owner draft' } } : {}),
  };
}

function makeDoc() {
  const { document, window } = parseHTML('<!doctype html><html><body><div id="package-root"></div></body></html>');
  return { document, window, root: document.getElementById('package-root') };
}

const flush = () => new Promise(r => setTimeout(r, 60));
function selectOpt(sel, val, window) {
  for (const o of sel.options) o.selected = false;
  const hit = [...sel.options].find(o => o.value === val);
  assert.ok(hit, `Expected option ${val}`);
  hit.selected = true;
  sel.dispatchEvent(new window.Event('change', { bubbles: true }));
}

test('AC-PLT-32: Edit button is strictly owner-only, omitted for Viewers/Previews/no-tools, and never duplicated in Tab 1', () => {
  const es = makeEditorState();

  // 1. Viewer -> ZERO Edit buttons
  {
    const { document, root } = makeDoc();
    renderPackageV2(document, root, makePayload(es, { role: 'viewer' }), {
      callServerTool: async () => ({ isError: false, structuredContent: {} }),
    });
    assert.equal(root.querySelectorAll('.edit-mode-button').length, 0);
  }

  // 2. Preview -> ZERO Edit buttons
  {
    const { document, root } = makeDoc();
    renderPackageV2(document, root, makePayload(es, { role: 'owner', preview: true }), {
      callServerTool: async () => ({ isError: false, structuredContent: {} }),
    });
    assert.equal(root.querySelectorAll('.edit-mode-button').length, 0);
  }

  // 3. Owner without callServerTool -> ZERO Edit buttons
  {
    const { document, root } = makeDoc();
    renderPackageV2(document, root, makePayload(es, { role: 'owner' }), {});
    assert.equal(root.querySelectorAll('.edit-mode-button').length, 0);
  }

  // 4. Owner with embedded base Tab 1 -> EXACTLY ONE Edit button (zero duplicates inside Tab 1 dashboard-core!)
  {
    const { document, root } = makeDoc();
    renderPackageV2(document, root, makePayload(es, { role: 'owner', active_view: 'sales_analytics' }), {
      callServerTool: async () => ({ isError: false, structuredContent: {} }),
    });
    assert.equal(root.querySelectorAll('.edit-mode-button').length, 1);
    assert.equal(root.querySelectorAll('.native-dashboard-host .edit-mode-button').length, 0);
  }
});

test('AC-PLT-32: Pacing curve validation rejects sum != 100% and submits exact 25/30/45 set_config op', async () => {
  assert.equal(validateMonthlyWeights([25, 30, 30]).ok, false);
  assert.equal(validateMonthlyWeights([25, 30, 45]).ok, true);
  assert.deepEqual(validateMonthlyWeights(['25', '30', '45']).weights, [25, 30, 45]);

  const { document, window, root } = makeDoc();
  let curState = makeEditorState();
  const toolCalls = [];
  const ctxUpdates = [];

  renderPackageV2(document, root, makePayload(curState), {
    callServerTool: async (req) => {
      toolCalls.push(req);
      if (req.name === 'get_package_editor_state') {
        return { isError: false, structuredContent: curState };
      }
      if (req.name === 'apply_package_edit') {
        const op = req.arguments.ops[0];
        if (op.op === 'set_config') {
          curState = makeEditorState({
            config: {
              ...curState.config,
              pacing: { ...curState.config.pacing, ...(op.config?.pacing || {}) },
              thresholds: op.config?.thresholds
                ? { ...curState.config.thresholds, ...op.config.thresholds }
                : curState.config.thresholds,
            },
            config_overrides: op.config || {},
          });
        }
        return {
          isError: false,
          _meta: packMeta(makePayload(curState)),
          structuredContent: {
            ok: true,
            saved: true,
            saved_to: 'published',
            auto_forked: false,
            version: 'v4',
            has_draft: false,
            package: 'exec_pulse',
            edit_summary: 'Updated pacing curve to Monthly Weights [25%, 30%, 45%]',
            editor_state: curState,
          },
        };
      }
      return { isError: false, structuredContent: {} };
    },
    updateModelContext: async (txt) => { ctxUpdates.push(txt); },
  });

  // Enter Edit Mode -> loads get_package_editor_state once (opens in Prompt-First mode)
  root.querySelector('.edit-mode-button').click();
  await flush();
  assert.equal(toolCalls.filter(c => c.name === 'get_package_editor_state').length, 1);
  assert.equal(root.querySelector('.edit-inspector').getAttribute('data-edit-ui-mode'), 'prompt');

  // Switch to All controls -> Assumptions tab
  root.querySelector('[data-edit-mode-toggle="all"]').click();
  await flush();
  root.querySelector('.edit-tab[data-edit-tab="assumptions"]').click();
  await flush();

  // Toggle Monthly Weights and type invalid sum (25 + 30 + 30 = 85) -> blocks Apply!
  root.querySelector('button[data-curve-type="monthly_weights"]').click();
  const m1 = root.querySelector('input[name="weight_m1"]');
  const m2 = root.querySelector('input[name="weight_m2"]');
  const m3 = root.querySelector('input[name="weight_m3"]');
  m1.value = '25'; m1.dispatchEvent(new window.Event('input', { bubbles: true }));
  m2.value = '30'; m2.dispatchEvent(new window.Event('input', { bubbles: true }));
  m3.value = '30'; m3.dispatchEvent(new window.Event('input', { bubbles: true }));

  const badge = root.querySelector('[data-weights-sum]');
  assert.equal(badge.classList.contains('is-invalid'), true);
  assert.match(badge.textContent, /85%/);
  const applyBtn = root.querySelector('[data-edit-action="apply-assumptions"]');
  assert.equal(applyBtn.disabled, true);
  applyBtn.click();
  await flush();
  assert.equal(toolCalls.filter(c => c.name === 'apply_package_edit').length, 0);

  // Click 25 / 30 / 45 preset -> valid green Total: 100%, Apply enabled!
  root.querySelector('[data-pacing-preset="25-30-45"]').click();
  assert.equal(badge.classList.contains('is-valid'), true);
  assert.equal(badge.textContent, 'Total: 100%');
  assert.equal(applyBtn.disabled, false);

  applyBtn.click();
  await flush();

  const editCalls = toolCalls.filter(c => c.name === 'apply_package_edit');
  assert.equal(editCalls.length, 1);
  assert.deepEqual(editCalls[0].arguments.ops, [
    { op: 'set_config', config: { pacing: { curve: { type: 'monthly_weights', weights: [25, 30, 45] } } } },
  ]);
  // Zero extra get_package_editor_state round-trips after save!
  assert.equal(toolCalls.filter(c => c.name === 'get_package_editor_state').length, 1);
  // updateModelContext called with edit summary!
  assert.ok(ctxUpdates.some(t => /25%.*30%.*45%/.test(t)));

  // Schema-driven dynamic control: coverage target -> 3.5 + Reset button enabled
  const covInput = root.querySelector('input[data-config-field="thresholds.coverage_thresholds.on_track"]');
  assert.ok(covInput);
  covInput.value = '3.5';
  covInput.dispatchEvent(new window.Event('input', { bubbles: true }));
  root.querySelector('[data-edit-action="apply-assumptions"]').click();
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'set_config', config: { thresholds: { coverage_thresholds: { on_track: 3.5 } } } },
  ]);
});

test('AC-PLT-32: Inline canvas title edit (Enter saves, Escape cancels), span, reorder, Adjacent Look flip_look, add_recipe, Undo, and Draft Publish/Discard', async () => {
  const { document, window, root } = makeDoc();
  let curState = makeEditorState();
  const toolCalls = [];
  const ctxUpdates = [];
  const sentMsgs = [];

  const applyMockOp = (op) => {
    const views = structuredClone(curState.views);
    const v = views.find(x => x.id === (op.view_id || 'overview')) || views[0];
    if (op.op === 'patch_block') {
      const b = v.blocks.find(x => x.id === op.block_id);
      if (b) {
        for (const [k, val] of Object.entries(op.patch)) {
          if (val === null) delete b[k];
          else b[k] = val;
        }
      }
    } else if (op.op === 'reorder_blocks') {
      const byId = new Map(v.blocks.map(b => [b.id, b]));
      v.blocks = op.order.map(id => byId.get(id)).filter(Boolean);
    } else if (op.op === 'flip_look') {
      const idx = v.blocks.findIndex(x => x.id === op.block_id);
      if (idx >= 0) {
        v.blocks[idx] = {
          ...v.blocks[idx],
          kind: op.type,
          ...(op.type === 'bar' ? { dataset: 'base:pacing', x: 'day', y: 'bookings' } : {}),
          ...(op.overrides || {}),
        };
      }
    } else if (op.op === 'add_recipe') {
      v.blocks.push({
        id: op.recipe,
        kind: 'geo_map',
        span: 6,
        title: 'Closed-Won Revenue by US State',
        dataset: 'us_state_bookings',
        map: 'us_states',
        region_col: 'state',
        value_col: 'won_amount',
      });
    } else if (op.op === 'remove_block') {
      v.blocks = v.blocks.filter(x => x.id !== op.block_id);
    }
    curState = makeEditorState({
      package: { ...curState.package, has_draft: true, version: 'v3' },
      views,
    });
  };

  renderPackageV2(document, root, makePayload(curState), {
    callServerTool: async (req) => {
      toolCalls.push(req);
      if (req.name === 'get_package_editor_state') {
        return { isError: false, structuredContent: curState };
      }
      if (req.name === 'apply_package_edit') {
        for (const op of req.arguments.ops) applyMockOp(op);
        return {
          isError: false,
          _meta: packMeta(makePayload(curState)),
          structuredContent: {
            ok: true,
            saved: true,
            saved_to: 'draft',
            auto_forked: false,
            version: 'v3',
            has_draft: true,
            package: 'exec_pulse',
            edit_summary: `Applied ${req.arguments.ops[0].op}`,
            editor_state: curState,
          },
        };
      }
      if (req.name === 'publish_package') {
        curState = makeEditorState({ package: { ...curState.package, has_draft: false, version: 'v4', active_version: 'v4' }, views: curState.views });
        return { isError: false, _meta: packMeta(makePayload(curState)), structuredContent: { ok: true, version: 'v4', has_draft: false, editor_state: curState } };
      }
      if (req.name === 'discard_draft') {
        curState = makeEditorState({ package: { ...curState.package, has_draft: false, version: 'v3', active_version: 'v3' }, views: curState.views });
        return { isError: false, _meta: packMeta(makePayload(curState)), structuredContent: { ok: true, version: 'v3', has_draft: false, editor_state: curState } };
      }
      return { isError: false, structuredContent: {} };
    },
    updateModelContext: async (txt) => { ctxUpdates.push(txt); },
    sendMessage: async (msg) => { sentMsgs.push(msg); return {}; },
  });

  // 1. Toggle Edit Mode ON -> first block auto-selected with data-edit-selected="true"
  root.querySelector('.edit-mode-button').click();
  await flush();
  const repBlock = root.querySelector('.fv-block[data-block-id="rep_bar"]');
  assert.equal(repBlock.getAttribute('data-edit-selected'), 'true');
  assert.ok(repBlock.querySelector('.edit-quickbar'));

  // 2. Inline title edit: click title on selected block -> Escape cancels without saving!
  const titleEl = repBlock.querySelector('.fv-title');
  titleEl.click();
  const inlineIn1 = repBlock.querySelector('.edit-inline-input[data-edit-inline="title"]');
  assert.ok(inlineIn1);
  inlineIn1.value = 'Should Not Save';
  const escEv = new window.Event('keydown', { bubbles: true, cancelable: true });
  Object.defineProperty(escEv, 'key', { value: 'Escape' });
  inlineIn1.dispatchEvent(escEv);
  await flush();
  assert.equal(toolCalls.filter(c => c.name === 'apply_package_edit').length, 0);
  assert.equal(titleEl.textContent, 'Won by Rep');

  // 3. Inline title edit: click title -> type new title -> Enter saves via patch_block!
  titleEl.click();
  const inlineIn2 = repBlock.querySelector('.edit-inline-input[data-edit-inline="title"]');
  inlineIn2.value = 'Q4 Rep Bookings';
  const enterEv = new window.Event('keydown', { bubbles: true, cancelable: true });
  Object.defineProperty(enterEv, 'key', { value: 'Enter' });
  inlineIn2.dispatchEvent(enterEv);
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { title: 'Q4 Rep Bookings' } },
  ]);
  assert.equal(root.querySelector('.fv-block[data-block-id="rep_bar"] .fv-title').textContent, 'Q4 Rep Bookings');

  // 4. Width span change via Relevant Tweaks segmented button (span=12) right in Prompt-First mode!
  root.querySelector('.edit-inspector [data-edit-span="12"]').click();
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { span: 12 } },
  ]);

  // Switch to All controls for full manual Inspector checks (Reorder, 12-look grid, Formatting knobs)
  root.querySelector('[data-edit-mode-toggle="all"]').click();
  await flush();

  // 5. Reorder Move Down -> reorder_blocks
  root.querySelector('.edit-inspector [data-edit-action="move-down"]').click();
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'reorder_blocks', view_id: 'overview', order: ['pacing', 'rep_bar', 'ed_memo'] },
  ]);

  // 6. Select native_card (pacing) -> 1-click Adjacent Look flip_look auto-promotes native_card!
  selectOpt(root.querySelector('select[data-edit-block-picker]'), 'pacing', window);
  await flush();
  const flipBtn = root.querySelector('.edit-look-btn[data-flip-look="promote_bar_ranked"]');
  assert.ok(flipBtn, 'Expected native_card promotion look button');
  flipBtn.click();
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'flip_look', view_id: 'overview', block_id: 'pacing', type: 'bar', overrides: { variant: 'ranked', orientation: 'horizontal' } },
  ]);

  // 6b. Formatting knobs on rep_bar (Sort, Density, Show Values, Number Format, Limit, Collapsible)
  selectOpt(root.querySelector('select[data-edit-block-picker]'), 'rep_bar', window);
  await flush();

  selectOpt(root.querySelector('select[data-edit-field="sort"]'), 'value_desc', window);
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { sort: 'value_desc' } },
  ]);

  selectOpt(root.querySelector('select[data-edit-field="density"]'), 'compact', window);
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { density: 'compact' } },
  ]);

  selectOpt(root.querySelector('select[data-edit-field="number_format"]'), 'compactMoney', window);
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { format: 'compactMoney', number_format: null } },
  ]);

  const svCb = root.querySelector('input[data-edit-field="show_values"]');
  svCb.checked = true;
  svCb.dispatchEvent(new window.Event('change', { bubbles: true }));
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { show_values: true } },
  ]);

  const limIn = root.querySelector('input[data-edit-field="limit"]');
  limIn.value = '5';
  limIn.dispatchEvent(new window.Event('change', { bubbles: true }));
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { limit: 5 } },
  ]);

  const colCb = root.querySelector('input[data-edit-field="collapsible"]');
  colCb.checked = true;
  colCb.dispatchEvent(new window.Event('change', { bubbles: true }));
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { collapsible: true } },
  ]);

  // 6c. Title & subtitle editing on editorial_html block works via Inspector inputs!
  selectOpt(root.querySelector('select[data-edit-block-picker]'), 'ed_memo', window);
  await flush();
  const edTitleIn = root.querySelector('input[name="edit-block-title"]');
  edTitleIn.value = 'Q4 Board Takeaway';
  edTitleIn.dispatchEvent(new window.Event('change', { bubbles: true }));
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'patch_block', view_id: 'overview', block_id: 'ed_memo', patch: { title: 'Q4 Board Takeaway' } },
  ]);

  // 7. Add tab -> 1-click + Add us_state_heatmap -> add_recipe
  root.querySelector('.edit-tab[data-edit-tab="add"]').click();
  await flush();
  const addGeoBtn = root.querySelector('[data-add-recipe="us_state_heatmap"]');
  assert.ok(addGeoBtn);
  addGeoBtn.click();
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'add_recipe', view_id: 'overview', recipe: 'us_state_heatmap' },
  ]);
  assert.ok(root.querySelector('.fv-block[data-block-id="us_state_heatmap"]'));

  // 8. Undo removes the newly added us_state_heatmap via remove_block!
  const undoBtn = root.querySelector('.edit-topbar [data-edit-action="undo"]');
  assert.equal(undoBtn.disabled, false);
  undoBtn.click();
  await flush();
  assert.deepEqual(toolCalls.filter(c => c.name === 'apply_package_edit').at(-1).arguments.ops, [
    { op: 'remove_block', view_id: 'overview', block_id: 'us_state_heatmap' },
  ]);

  // 9. Draft pending topbar shows Publish Draft + Discard; test Discard first, re-edit, then Publish Draft!
  const ctxCountBeforeDisc = ctxUpdates.length;
  assert.equal(root.querySelector('.edit-status-pill').textContent, 'Draft pending');
  const discBtn = root.querySelector('.edit-topbar [data-edit-action="discard"]');
  assert.ok(discBtn);
  discBtn.click();
  await flush();
  assert.equal(toolCalls.at(-1).name, 'discard_draft');
  assert.deepEqual(toolCalls.at(-1).arguments, { package: 'exec_pulse' });
  assert.ok(ctxUpdates.length > ctxCountBeforeDisc);
  assert.match(ctxUpdates.at(-1), /Discarded draft/);

  // Re-trigger an edit to get has_draft=true, then click Publish Draft!
  root.querySelector('.edit-tab[data-edit-tab="block"]').click();
  await flush();
  root.querySelector('.edit-inspector [data-edit-span="6"]').click();
  await flush();
  const ctxCountBeforePub = ctxUpdates.length;
  const pubBtn = root.querySelector('.edit-topbar [data-edit-action="publish"]');
  assert.ok(pubBtn);
  pubBtn.click();
  await flush();
  assert.equal(toolCalls.at(-1).name, 'publish_package');
  assert.deepEqual(toolCalls.at(-1).arguments, { package: 'exec_pulse' });
  assert.ok(ctxUpdates.length > ctxCountBeforePub);
  assert.match(ctxUpdates.at(-1), /Published draft/);

  // 10. Ask Claude escalation footer link sends chat message!
  root.querySelector('.edit-claude-link').click();
  await flush();
  assert.equal(sentMsgs.length, 1);
  assert.match(sentMsgs[0], /exec_pulse/);
});

test('AC-PLT-32: Adaptive layout switches between slide-over drawer (inline) with backdrop/Escape dismiss and docked rail (fullscreen)', async () => {
  const { document, window, root } = makeDoc();
  const es = makeEditorState();
  let mode = 'inline';
  const subs = new Set();
  const displayMode = {
    getMode: () => mode,
    getAvailableModes: () => ['inline', 'fullscreen'],
    canFullscreen: () => true,
    requestDisplayMode: async ({ mode: m }) => {
      mode = m;
      for (const fn of subs) fn({ mode });
      return { mode };
    },
    subscribe: (fn) => { subs.add(fn); return () => subs.delete(fn); },
  };

  renderPackageV2(document, root, makePayload(es), {
    callServerTool: async (req) => (req.name === 'get_package_editor_state' ? { isError: false, structuredContent: es } : { isError: false, structuredContent: {} }),
    displayMode,
  });

  // Inline -> drawer mode with backdrop!
  root.querySelector('.edit-mode-button').click();
  await flush();
  const inspector = root.querySelector('.edit-inspector');
  assert.equal(inspector.getAttribute('data-edit-layout'), 'drawer');
  assert.equal(inspector.hidden, false);
  assert.ok(root.querySelector('.edit-backdrop'));

  // Escape closes slide-over drawer cleanly (keeping Edit Mode topbar active so Inspector can reopen)
  const esc = new window.Event('keydown', { bubbles: true, cancelable: true });
  Object.defineProperty(esc, 'key', { value: 'Escape' });
  document.dispatchEvent(esc);
  assert.equal(inspector.hidden, true);
  assert.equal(root.querySelector('.edit-backdrop'), null);

  // Reopen drawer via topbar Inspector button, then dismiss via backdrop click
  root.querySelector('.edit-topbar [data-edit-action="open-inspector"]').click();
  assert.equal(inspector.hidden, false);
  root.querySelector('.edit-backdrop').click();
  assert.equal(inspector.hidden, true);

  // Switch to fullscreen -> docked side-by-side rail (no backdrop, visible)!
  await displayMode.requestDisplayMode({ mode: 'fullscreen' });
  assert.equal(inspector.getAttribute('data-edit-layout'), 'docked');
  assert.equal(inspector.hidden, false);
  assert.equal(root.querySelector('.edit-workspace').classList.contains('is-edit-docked'), true);
  assert.equal(root.querySelector('.edit-backdrop'), null);
});

test('AC-PLT-32: Standalone run_revenue_pulse Edit opens Inspector and seamlessly hands off on auto-fork', async () => {
  const { document, root } = makeDoc();
  const virtualEs = makeEditorState({
    package: { name: 'sales_analytics', title: 'Sales Analytics', version: 'v1', active_version: 'v1', is_official: true, has_draft: false },
    active_view: 'sales_analytics',
    views: [{
      id: 'sales_analytics',
      title: 'Sales Analytics',
      mode: 'blocks',
      hidden: false,
      is_virtual_overview: true,
      blocks: [
        { id: 'story', kind: 'native_story', span: 12 },
        { id: 'kpis', kind: 'native_kpi_strip', span: 12 },
        { id: 'pacing', kind: 'native_card', metric: 'pacing', span: 12 },
      ],
      datasets_meta: {},
    }],
  });
  const forkedEs = makeEditorState({
    package: { name: 'my_sales_analytics', title: 'My Sales Analytics', version: 'v1', active_version: 'v1', is_official: false, has_draft: false },
    active_view: 'sales_analytics',
    views: [{
      ...virtualEs.views[0],
      is_virtual_overview: false,
      blocks: [
        { id: 'story', kind: 'native_story', span: 12 },
        { id: 'kpis', kind: 'native_kpi_strip', span: 12 },
        { id: 'pacing', kind: 'native_card', metric: 'pacing', title: 'Custom Pacing', span: 12 },
      ],
    }],
  });

  const calls = [];
  const ctxUpdates = [];
  let handoffPayload = null;
  let handoffMeta = null;
  let btnCtrl = null;
  const dashCol = document.createElement('div');
  dashCol.className = 'edit-canvas-col';

  const standalone = mountStandaloneEditor(document, root, {
    createController: createEditController,
    canvasHost: dashCol,
    getPackageName: () => 'sales_analytics',
    getSelection: () => ({}),
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === 'get_package_editor_state') return { isError: false, structuredContent: virtualEs };
      if (req.name === 'apply_package_edit') {
        return {
          isError: false,
          _meta: packMeta(makePayload(forkedEs)),
          structuredContent: {
            ok: true, saved: true, saved_to: 'published', auto_forked: true, version: 'v1',
            has_draft: false, package: 'my_sales_analytics', edit_summary: 'Renamed pacing card', editor_state: forkedEs,
          },
        };
      }
      return { isError: false, structuredContent: {} };
    },
    updateModelContext: async (t) => ctxUpdates.push(t),
    onEditStateChange: (st) => btnCtrl?.sync(st.active, st.loading),
    onPayload: (p, meta) => { handoffPayload = p; handoffMeta = meta; },
  });

  const baseDash = makePayload(virtualEs).base_dashboard;
  renderDashboardCore(document, dashCol, baseDash, {
    onToggleEdit: () => { void standalone.toggle(); },
    isEditActive: () => standalone.controller.getState().active,
    onRegisterEditBtn: (c) => { btnCtrl = c; },
  });

  const editBtn = root.querySelector('.edit-mode-button');
  assert.ok(editBtn);
  editBtn.click();
  await flush();
  assert.equal(calls[0].name, 'get_package_editor_state');
  assert.equal(root.querySelector('.edit-inspector').hidden, false);

  // Clicking native .pulse-card[data-metric="pacing"] selects 'pacing' block!
  root.querySelector('.pulse-card[data-metric="pacing"]').click();
  await flush();
  assert.equal(root.querySelector('.pulse-card[data-metric="pacing"]').getAttribute('data-edit-selected'), 'true');

  // Patching width triggers auto-fork handoff with active Edit Mode preserved!
  root.querySelector('.edit-inspector [data-edit-span="6"]').click();
  await flush();
  assert.equal(calls[1].name, 'apply_package_edit');
  assert.equal(handoffPayload?.package?.name, 'my_sales_analytics');
  assert.equal(handoffMeta?.editorHandoff?.active, true);
  assert.equal(ctxUpdates.length, 1);

  standalone.destroy();
});

test('AC-PLT-32: buildFlipLookOp maps native display toggles vs flip_look overrides accurately', () => {
  const nativeOp = buildFlipLookOp('overview', { id: 'pacing', kind: 'native_card' }, { isNative: true, patch: { display: 'chart' } });
  assert.deepEqual(nativeOp, { op: 'patch_block', view_id: 'overview', block_id: 'pacing', patch: { display: 'chart' } });

  const barOp = buildFlipLookOp('overview', { id: 'b1', kind: 'line' }, { kind: 'bar', variant: 'vertical' });
  assert.deepEqual(barOp, { op: 'flip_look', view_id: 'overview', block_id: 'b1', type: 'bar', overrides: { variant: 'vertical', orientation: 'vertical' } });

  const hexOp = buildFlipLookOp('overview', { id: 'm1', kind: 'geo_map' }, { kind: 'geo_map', variant: 'hex' });
  assert.deepEqual(hexOp, { op: 'flip_look', view_id: 'overview', block_id: 'm1', type: 'geo_map', overrides: { variant: 'hex' } });

  const unstackOp = buildFlipLookOp('overview', { id: 'sb1', kind: 'bar', stack: true, variant: 'stacked' }, { kind: 'bar', variant: 'grouped' });
  assert.deepEqual(unstackOp, { op: 'flip_look', view_id: 'overview', block_id: 'sb1', type: 'bar', overrides: { variant: 'grouped', stack: null } });

  const es = makeEditorState();
  const undoFlip = buildAutoUndoOps(es, [{ op: 'flip_look', view_id: 'overview', block_id: 'rep_bar', type: 'bar', overrides: { variant: 'ranked' } }]);
  assert.equal(undoFlip?.[0]?.op, 'upsert_block');
  assert.equal(undoFlip?.[0]?.replace, true);
  assert.equal(undoFlip?.[0]?.block?.id, 'rep_bar');
});

test('AC-PLT-32: sales_trends native_card exposes Chart layout control (auto / stacked / side_by_side) and emits patch_block', async () => {
  const { document } = parseHTML('<!doctype html><html><body><div id="root"></div></body></html>');
  const root = document.getElementById('root');
  const applied = [];
  const es = makeEditorState();
  es.views[0].blocks.unshift({ id: 'sales_trends', kind: 'native_card', card: 'sales_analytics:sales_trends', metric: 'sales_trends', span: 12, display: 'both' });

  const calls = [];
  const callServerTool = async ({ name, arguments: args }) => {
    calls.push({ name, args });
    if (name === 'get_package_editor_state') return { isError: false, content: [{ type: 'text', text: JSON.stringify(es) }], structuredContent: es };
    if (name === 'apply_package_edit') {
      applied.push(args.ops);
      const nextLayout = args.ops?.[0]?.patch?.layout;
      const nextState = JSON.parse(JSON.stringify(es));
      if (nextLayout) nextState.views[0].blocks[0].layout = nextLayout;
      else delete nextState.views[0].blocks[0].layout;
      return {
        isError: false,
        content: [{ type: 'text', text: 'Updated layout' }],
        structuredContent: { ok: true, saved: true, saved_to: 'published', version: 'v4', has_draft: false, edit_summary: 'Updated sales_trends layout', editor_state: nextState },
      };
    }
    return { isError: false, content: [{ type: 'text', text: '{}' }] };
  };

  const ctl = createEditController({ callServerTool, getPackageName: () => 'exec_rev', getActiveViewId: () => 'overview', getParams: () => ({}), getSelection: () => null, onPayload: () => {}, updateModelContext: () => {} });
  const topHost = document.createElement('div');
  const wsHost = document.createElement('div');
  const insHost = document.createElement('div');
  const canvasHost = document.createElement('div');
  wsHost.append(canvasHost, insHost);
  root.append(topHost, wsHost);
  const view = mountEditInspector(document, { root, controller: ctl, topbarHost: topHost, workspaceHost: wsHost, inspectorHost: insHost, canvasHost, getDisplayMode: () => 'fullscreen' });
  await ctl.enter();
  await flush();
  ctl.selectBlock('overview', 'sales_trends', { focusTab: true });
  await flush();

  // Prompt-First default mode immediately surfaces 1-click Stacked tweak on sales_trends!
  const stackedTweak = insHost.querySelector('button[data-tweak-layout="stacked"]');
  assert.ok(stackedTweak, 'Expected 1-click Stacked layout tweak in Prompt-First mode');
  stackedTweak.click();
  await flush();
  assert.deepEqual(applied[0], [{ op: 'patch_block', view_id: 'overview', block_id: 'sales_trends', patch: { layout: 'stacked' } }]);

  // Switch to All controls -> manual Chart layout dropdown also works!
  insHost.querySelector('[data-edit-mode-toggle="all"]').click();
  await flush();
  const layoutSel = insHost.querySelector('select[data-edit-field="layout"]');
  assert.ok(layoutSel, 'Expected Chart layout select on sales_trends native_card');
  assert.equal(layoutSel.value, 'stacked');

  const hit = [...layoutSel.options].find(o => o.value === 'side_by_side');
  assert.ok(hit);
  hit.selected = true;
  layoutSel.dispatchEvent(new document.defaultView.Event('change', { bubbles: true }));
  await flush();
  assert.deepEqual(applied[1], [{ op: 'patch_block', view_id: 'overview', block_id: 'sales_trends', patch: { layout: 'side_by_side' } }]);

  // Non-sales_trends block should NOT show paired Chart layout select.
  ctl.selectBlock('overview', 'rep_bar', { focusTab: true });
  await flush();
  assert.equal(insHost.querySelector('select[data-edit-field="layout"]'), null);
  view.destroy();

  // Verify dashboard-core toggles .is-layout-stacked / .is-layout-side-by-side on paired charts (items.length === 2).
  for (const [lay, expectStacked, expectSide] of [['stacked', true, false], ['side_by_side', false, true], [undefined, false, false]]) {
    const dashHost = document.createElement('div');
    renderDashboardCore(document, dashHost, {
      schema_version: 1,
      contract: { schema_version: 1, metrics: { sales_trends: { definition_version: 'sales_analytics@v1:sales_trends' } } },
      template: { language: 'forkops-slots@v1', layout: 'pulse-grid', slots: [{ metric: 'sales_trends', display: 'both', ...(lay ? { layout: lay } : {}) }], html: '<main class="pulse-grid"><section data-metric="sales_trends" data-display="both"></section></main>' },
      cards: {
        sales_trends: {
          id: 'sales_trends',
          title: 'Sales cycle & deal size',
          headline: 'Deal size jumped',
          state: 'ready',
          charts: [
            { title: 'Median sales cycle', width: 400, height: 120, shapes: [] },
            { title: 'Average deal size', width: 400, height: 120, shapes: [] },
          ],
          table: { columns: [], rows: [] },
        },
      },
    });
    const chartsEl = dashHost.querySelector('.charts.paired-charts');
    assert.ok(chartsEl, `Expected .charts.paired-charts for layout=${lay}`);
    assert.equal(chartsEl.classList.contains('is-layout-stacked'), expectStacked);
    assert.equal(chartsEl.classList.contains('is-layout-side-by-side'), expectSide);
  }
});

test('AC-PLT-32: Inline Edit drawer anchors to selected card in tall auto-sized Claude iframes and switches cards in 1 click', async () => {
  const { document, window } = parseHTML('<!doctype html><html><body><div id="root"></div></body></html>');
  const root = document.getElementById('root');
  const es = makeEditorState({
    views: [{
      id: 'overview',
      title: 'Overview',
      mode: 'blocks',
      hidden: false,
      is_virtual_overview: false,
      blocks: [
        { id: 'rep_bar', kind: 'bar', title: 'Won by Rep', span: 12, dataset: 'rep_ds', x: 'rep', y: 'won' },
        { id: 'sales_trends', kind: 'native_card', card: 'sales_analytics:sales_trends', metric: 'sales_trends', span: 12 },
        { id: 'ed_memo', kind: 'editorial_html', title: 'Footer Memo', span: 12, html: '<p>Memo</p>', css: '', js: '' },
      ],
      datasets_meta: {},
    }],
  });

  const ctl = createEditController({
    callServerTool: async ({ name }) => (name === 'get_package_editor_state' ? { isError: false, structuredContent: es } : { isError: false, structuredContent: {} }),
    getPackageName: () => 'exec_pulse',
    getActiveViewId: () => 'overview',
  });

  const topHost = document.createElement('div');
  const wsHost = document.createElement('div');
  const insHost = document.createElement('aside');
  const canvasHost = document.createElement('div');
  const b1 = document.createElement('section');
  b1.className = 'fv-block'; b1.setAttribute('data-block-id', 'rep_bar');
  const b2 = document.createElement('section');
  b2.className = 'fv-block'; b2.setAttribute('data-block-id', 'sales_trends');
  const b3 = document.createElement('section');
  b3.className = 'fv-block'; b3.setAttribute('data-block-id', 'ed_memo');
  canvasHost.append(b1, b2, b3);
  wsHost.append(canvasHost, insHost);
  root.append(topHost, wsHost);

  // Mock tall Claude inline auto-sized iframe (760px x 3100px, docH == vpH)
  let canvasH = 2900;
  let panelH = 540;
  Object.defineProperty(window, 'innerWidth', { value: 760, configurable: true });
  Object.defineProperty(window, 'innerHeight', { value: 3100, configurable: true });
  Object.defineProperty(document.documentElement, 'scrollHeight', { get: () => canvasH + 200, configurable: true });
  wsHost.getBoundingClientRect = () => ({ top: 120, left: 0, width: 760, height: canvasH, bottom: 120 + canvasH, right: 760 });
  canvasHost.getBoundingClientRect = () => ({ top: 120, left: 0, width: 760, height: canvasH, bottom: 120 + canvasH, right: 760 });
  insHost.getBoundingClientRect = () => ({ top: 0, left: 440, width: 320, height: insHost.hidden ? 0 : panelH, bottom: insHost.hidden ? 0 : panelH, right: 760 });
  b1.getBoundingClientRect = () => ({ top: 136, left: 0, width: 760, height: 420, bottom: 556, right: 760 });
  b2.getBoundingClientRect = () => ({ top: 2020, left: 0, width: 760, height: 640, bottom: 2660, right: 760 });
  b3.getBoundingClientRect = () => ({ top: 2820, left: 0, width: 760, height: 180, bottom: 3000, right: 760 });

  const view = mountEditInspector(document, {
    root, topbarHost: topHost, workspaceHost: wsHost, canvasHost, inspectorHost: insHost, controller: ctl,
    getDisplayMode: () => 'inline',
  });
  await ctl.enter();
  await flush();

  // Initial top card -> anchored near top (136 - 120 = 16px)
  assert.equal(insHost.getAttribute('data-edit-layout'), 'drawer');
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '16px');
  assert.equal(wsHost.style.minHeight, '');

  // Select middle/bottom card (sales_trends at top=2020 -> 2020 - 120 = 1900px)
  ctl.selectBlock('overview', 'sales_trends', { focusTab: true });
  await flush();
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '1900px');

  // Switching tabs to Assumptions / Add preserves anchor right beside sales_trends!
  ctl.setTab('assumptions');
  await flush();
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '1900px');
  ctl.setTab('add');
  await flush();
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '1900px');

  // Very bottom card (ed_memo at top=2820 -> 2700px) clamps to canvasH - panelH - 8 = 2352px
  ctl.selectBlock('overview', 'ed_memo', { focusTab: true });
  await flush();
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '2352px');

  // Smart backdrop handoff: clicking backdrop over a DIFFERENT card switches selection & re-anchors in 1 click!
  const backdrop = root.querySelector('.edit-backdrop');
  assert.ok(backdrop);
  document.elementsFromPoint = (x, y) => (y > 2000 ? [backdrop, b2, canvasHost] : [backdrop, b3, canvasHost]);
  const clickDiff = new window.Event('click', { bubbles: true });
  Object.defineProperty(clickDiff, 'clientX', { value: 120 });
  Object.defineProperty(clickDiff, 'clientY', { value: 2150 });
  backdrop.dispatchEvent(clickDiff);
  await flush();
  assert.equal(ctl.getState().selectedBlockId, 'sales_trends');
  assert.equal(insHost.hidden, false);
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '1900px');

  // Clicking backdrop over the ALREADY-selected card closes the drawer cleanly!
  document.elementsFromPoint = () => [backdrop, b2, canvasHost];
  const clickSame = new window.Event('click', { bubbles: true });
  Object.defineProperty(clickSame, 'clientX', { value: 120 });
  Object.defineProperty(clickSame, 'clientY', { value: 2150 });
  backdrop.dispatchEvent(clickSame);
  await flush();
  assert.equal(insHost.hidden, true);

  // Short dashboard (canvasH=300 < panelH=540) sets minHeight on workspaceHost so nothing clips
  canvasH = 300;
  b1.getBoundingClientRect = () => ({ top: 128, left: 0, width: 760, height: 260, bottom: 388, right: 760 });
  ctl.selectBlock('overview', 'rep_bar', { focusTab: true });
  view.openDrawer();
  await flush();
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top'), '8px');
  assert.equal(wsHost.style.minHeight, '564px');

  // Exiting edit mode clears positioning styles completely
  ctl.exit();
  await flush();
  assert.equal(insHost.style.getPropertyValue('--edit-drawer-top') || '', '');
  assert.equal(wsHost.style.minHeight || '', '');
  view.destroy();
});

test('AC-PLT-32: Edit Mode Tabs tab supports rename, reorder, hide/show with Undo, 2-click delete confirm, and base/last-tab guards', async () => {
  const { document, window, root } = makeDoc();
  let curState = makeEditorState({
    active_view: 'sales_analytics',
    views: [
      { id: 'sales_analytics', title: 'Sales Analytics', mode: 'blocks', hidden: false, is_virtual_overview: true, blocks: [{ id: 'story', kind: 'native_story', span: 12 }], datasets_meta: {} },
      { id: 'win_matrix', title: 'Win Matrix', mode: 'blocks', hidden: false, is_virtual_overview: false, blocks: [{ id: 'rep_bar', kind: 'bar', title: 'Won by Rep', span: 12, dataset: 'rep_ds', x: 'rep', y: 'won' }], datasets_meta: {} },
      { id: 'path_to_plan', title: 'Path to Plan', mode: 'editorial', hidden: false, is_virtual_overview: false, blocks: [], datasets_meta: {} },
    ],
  });
  const opsLog = [];
  const switched = [];

  const ctl = createEditController({
    callServerTool: async ({ name, arguments: args }) => {
      if (name === 'get_package_editor_state') return { isError: false, structuredContent: curState };
      if (name === 'apply_package_edit') {
        opsLog.push(args.ops);
        const next = JSON.parse(JSON.stringify(curState));
        for (const op of args.ops) {
          if (op.op === 'upsert_view' && op.view?.id) {
            const v = next.views.find(x => x.id === op.view.id);
            if (v) Object.assign(v, op.view);
          } else if (op.op === 'reorder_views' && Array.isArray(op.order)) {
            const byId = new Map(next.views.map(v => [v.id, v]));
            next.views = op.order.map(id => byId.get(id)).filter(Boolean);
          } else if (op.op === 'remove_view') {
            next.views = next.views.filter(v => v.id !== op.id);
          }
        }
        curState = next;
        return {
          isError: false,
          structuredContent: { ok: true, saved: true, saved_to: 'published', version: 'v7', has_draft: false, edit_summary: 'Updated tabs', editor_state: curState },
        };
      }
      return { isError: false, structuredContent: {} };
    },
    getPackageName: () => 'exec_pulse',
    getActiveViewId: () => 'sales_analytics',
  });

  const topHost = document.createElement('div');
  const wsHost = document.createElement('div');
  const insHost = document.createElement('aside');
  const canvasHost = document.createElement('div');
  wsHost.append(canvasHost, insHost);
  root.append(topHost, wsHost);

  const view = mountEditInspector(document, {
    root, topbarHost: topHost, workspaceHost: wsHost, canvasHost, inspectorHost: insHost, controller: ctl,
    getDisplayMode: () => 'fullscreen',
    onSwitchView: (vid) => switched.push(vid),
  });
  await ctl.enter();
  await flush();

  // Open All controls -> Tabs tab inside Inspector
  insHost.querySelector('[data-edit-mode-toggle="all"]').click();
  await flush();
  insHost.querySelector('.edit-tab[data-edit-tab="tabs"]').click();
  await flush();
  assert.equal(insHost.querySelectorAll('[data-edit-view-card]').length, 3);

  // Base Sales Analytics tab disables Delete (can still hide/rename/reorder)
  assert.equal(insHost.querySelector('[data-tab-action="delete"][data-tab-id="sales_analytics"]').disabled, true);
  assert.equal(insHost.querySelector('[data-tab-action="toggle-hidden"][data-tab-id="sales_analytics"]').disabled, false);

  // Open button switches active view
  insHost.querySelector('[data-tab-action="open"][data-tab-id="win_matrix"]').click();
  assert.deepEqual(switched, ['win_matrix']);

  // Rename Win Matrix -> emits upsert_view and Undo restores original title
  const titleIn = insHost.querySelector('input[data-tab-title="win_matrix"]');
  titleIn.value = 'Enterprise Win Matrix';
  titleIn.dispatchEvent(new window.Event('change', { bubbles: true }));
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'upsert_view', view: { id: 'win_matrix', title: 'Enterprise Win Matrix' } }]);
  await ctl.undo();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'upsert_view', view: { id: 'win_matrix', title: 'Win Matrix' } }]);

  // Reorder Path to Plan up -> emits reorder_views and Undo restores order
  insHost.querySelector('[data-tab-action="move-up"][data-tab-id="path_to_plan"]').click();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'reorder_views', order: ['sales_analytics', 'path_to_plan', 'win_matrix'] }]);
  await ctl.undo();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'reorder_views', order: ['sales_analytics', 'win_matrix', 'path_to_plan'] }]);

  // Hide Win Matrix -> emits upsert_view { hidden: true }, card gets .is-hidden, Undo restores hidden: false
  insHost.querySelector('[data-tab-action="toggle-hidden"][data-tab-id="win_matrix"]').click();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'upsert_view', view: { id: 'win_matrix', hidden: true } }]);
  assert.equal(insHost.querySelector('[data-edit-view-card="win_matrix"]').classList.contains('is-hidden'), true);
  await ctl.undo();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'upsert_view', view: { id: 'win_matrix', hidden: false } }]);

  // 2-click Delete confirm on Win Matrix: first click arms Confirm, Escape cancels cleanly, then 2 clicks remove_view!
  const delBtn1 = insHost.querySelector('[data-tab-action="delete"][data-tab-id="win_matrix"]');
  const opsBeforeDel = opsLog.length;
  delBtn1.click();
  assert.equal(opsLog.length, opsBeforeDel);
  assert.equal(insHost.querySelector('[data-tab-action="delete"][data-tab-id="win_matrix"]').textContent, 'Confirm');
  assert.equal(view.handleEscape(), true);
  assert.equal(insHost.querySelector('[data-tab-action="delete"][data-tab-id="win_matrix"]').textContent, 'Delete');

  insHost.querySelector('[data-tab-action="delete"][data-tab-id="win_matrix"]').click();
  insHost.querySelector('[data-tab-action="delete"][data-tab-id="win_matrix"]').click();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'remove_view', id: 'win_matrix' }]);
  assert.equal(insHost.querySelector('[data-edit-view-card="win_matrix"]'), null);

  // Delete Path to Plan too -> Sales Analytics is now the last visible tab, so its Hide button disables!
  insHost.querySelector('[data-tab-action="delete"][data-tab-id="path_to_plan"]').click();
  insHost.querySelector('[data-tab-action="delete"][data-tab-id="path_to_plan"]').click();
  await flush();
  assert.deepEqual(opsLog.at(-1), [{ op: 'remove_view', id: 'path_to_plan' }]);
  assert.equal(insHost.querySelectorAll('[data-edit-view-card]').length, 1);
  assert.equal(insHost.querySelector('[data-tab-action="toggle-hidden"][data-tab-id="sales_analytics"]').disabled, true);

  view.destroy();
});

test('AC-PLT-32: Prompt-First Edit Mode uses zero server-side LLM calls and hands off directly to host assistant (BYO-token)', async () => {
  const { document, window, root } = makeDoc();
  const curState = makeEditorState({
    active_view: 'sales_analytics',
    views: [
      { id: 'sales_analytics', title: 'Sales Analytics', mode: 'blocks', hidden: false, is_virtual_overview: true, blocks: [{ id: 'story', kind: 'native_story', span: 12 }, { id: 'sales_trends', kind: 'native_card', card: 'sales_analytics:sales_trends', metric: 'sales_trends', span: 12 }], datasets_meta: {} },
      { id: 'win_matrix', title: 'Win Matrix', mode: 'blocks', hidden: false, is_virtual_overview: false, blocks: [{ id: 'rep_bar', kind: 'bar', title: 'Won by Rep', span: 12, dataset: 'rep_ds', x: 'rep', y: 'won' }], datasets_meta: {} },
      { id: 'path_to_plan', title: 'Path to Plan', mode: 'editorial', hidden: false, is_virtual_overview: false, blocks: [], datasets_meta: {} },
    ],
  });
  const toolCalls = [];
  const claudeMessages = [];

  renderPackageV2(document, root, makePayload(curState), {
    callServerTool: async (req) => {
      toolCalls.push(req);
      if (req.name === 'get_package_editor_state') return { isError: false, structuredContent: curState };
      return { isError: false, structuredContent: {} };
    },
    sendMessage: async (msg) => { claudeMessages.push(msg); },
  });

  // Open Edit Mode -> defaults to Prompt-First mode with textarea + starter chips, NOT the 4-tab sidebar
  root.querySelector('.edit-mode-button').click();
  await flush();
  const ins = root.querySelector('.edit-inspector');
  assert.equal(ins.getAttribute('data-edit-ui-mode'), 'prompt');
  assert.equal(ins.querySelector('.edit-tabs'), null);
  const promptInput = ins.querySelector('[data-edit-prompt-input]');
  assert.ok(promptInput, 'Expected primary prompt input on default Edit Mode open');
  assert.ok(ins.querySelectorAll('[data-prompt-chip]').length >= 2, 'Expected context-aware starter chips');

  // Typing a plain-English prompt hands off directly to the BYO-token host chat via sendMessage (ZERO server-side LLM tool calls!)
  promptInput.value = 'Remove Win Matrix and Path to Plan tabs';
  promptInput.dispatchEvent(new window.Event('input', { bubbles: true }));
  const enterEv = new window.Event('keydown', { bubbles: true, cancelable: true });
  Object.defineProperty(enterEv, 'key', { value: 'Enter' });
  promptInput.dispatchEvent(enterEv);
  await flush();

  assert.equal(toolCalls.filter(c => c.name !== 'get_package_editor_state').length, 0);
  assert.equal(claudeMessages.length, 1);
  assert.match(claudeMessages[0], /exec_pulse.*Remove Win Matrix and Path to Plan tabs/i);
  assert.ok(ins.querySelector('[data-ai-result="handoff"]'));

  // Custom SQL prompt also routes cleanly via sendMessage with scoped package & view context
  const p2 = ins.querySelector('[data-edit-prompt-input]');
  p2.value = 'Build a custom SQL cohort retention waterfall';
  p2.dispatchEvent(new window.Event('input', { bubbles: true }));
  ins.querySelector('[data-edit-prompt-submit]').click();
  await flush();
  assert.equal(claudeMessages.length, 2);
  assert.match(claudeMessages[1], /exec_pulse.*custom SQL cohort retention waterfall/i);
  assert.ok(ins.querySelector('[data-ai-result="handoff"]'));
});

test('AC-PLT-32: Host assistant patch_package -> run_package auto-surfaces slim owner-only recent-edit-bar (absent for Viewers/Previews)', async () => {
  const es = makeEditorState();
  const recentEdit = {
    id: 'claude-edit-99',
    source: 'claude',
    summary: 'Added US State Heatmap',
    scope: 'block',
    view_id: 'overview',
    block_id: 'rep_bar',
    controls: ['looks', 'span', 'display'],
    context: {
      block: { id: 'rep_bar', kind: 'bar', title: 'Won by Rep', span: 6, dataset: 'rep_ds', x: 'rep', y: 'won' },
    },
  };

  // 1. Viewer & Preview NEVER see .recent-edit-bar even if recent_edit were injected!
  for (const overrides of [{ role: 'viewer', manage_enabled: false }, { role: 'owner', preview: true, manage_enabled: false }]) {
    const { document, root } = makeDoc();
    renderPackageV2(document, root, { ...makePayload(es, overrides), recent_edit: recentEdit }, {
      callServerTool: async () => ({ isError: false, structuredContent: {} }),
    });
    const bar = root.querySelector('.recent-edit-bar');
    assert.equal(bar.hidden, true, `recent-edit-bar must remain hidden for ${JSON.stringify(overrides)}`);
  }

  // 2. Owner-live render auto-surfaces slim non-blocking bar with 1-click tweaks + inline BYO-token Refine input!
  const { document, window, root } = makeDoc();
  const calls = [];
  const sent = [];
  renderPackageV2(document, root, { ...makePayload(es), recent_edit: recentEdit }, {
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === 'apply_package_edit') {
        return {
          isError: false,
          _meta: packMeta({ ...makePayload(es), recent_edit: { ...recentEdit, id: 'manual-2', source: 'manual', summary: 'Resized rep_bar to full width' } }),
          structuredContent: { ok: true, saved: true, saved_to: 'published', version: 'v4', edit_summary: 'Resized rep_bar to full width', editor_state: es },
        };
      }
      return { isError: false, structuredContent: es };
    },
    sendMessage: async (msg) => { sent.push(msg); },
  });

  const bar = root.querySelector('.recent-edit-bar');
  assert.equal(bar.hidden, false);
  assert.match(bar.textContent, /Updated by Claude/);
  assert.match(bar.textContent, /Added US State Heatmap/);
  assert.ok(bar.querySelector('[data-tweak-control="looks"]'), 'Expected inline Look tweak chips');
  assert.ok(bar.querySelector('[data-edit-span="12"]'), 'Expected inline Width Full tweak');

  // Clicking Full width directly on the slim bar calls deterministic apply_package_edit in-place!
  bar.querySelector('[data-edit-span="12"]').click();
  await flush();
  assert.equal(calls.filter(c => c.name === 'apply_package_edit').length, 1);
  assert.deepEqual(calls[0].arguments.ops, [{ op: 'patch_block', view_id: 'overview', block_id: 'rep_bar', patch: { span: 12 } }]);

  // Typing a follow-up in the inline Refine input sends directly to host assistant (BYO-token)!
  const refineIn = bar.querySelector('[data-recent-refine-input]');
  refineIn.value = 'Sort top 10 reps';
  refineIn.dispatchEvent(new window.Event('input', { bubbles: true }));
  bar.querySelector('form.recent-edit-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  await flush();
  assert.equal(sent.length, 1);
  assert.match(sent[0], /Sort top 10 reps/);

  // Dismissing hides the bar cleanly
  bar.querySelector('[data-recent-action="dismiss"]').click();
  assert.equal(bar.hidden, true);
});

test('AC-UX-1: edit-assumptions folds tier="advanced" fields into collapsed <details> with plain-English descriptions while keeping tier="basic" upfront', async () => {
  const { renderAssumptionsTab } = await import('./edit-assumptions.js');
  const forecastSchema = {
    type: 'object',
    properties: {
      primary_call_category: {
        type: 'string', enum: ['commit', 'most_likely', 'best_case'], default: 'most_likely',
        tier: 'basic', description: 'Primary call tier shown across the weekly roll-up.',
      },
      include_create_and_close: {
        type: 'boolean', default: true,
        tier: 'basic', description: 'Include in-quarter create-and-close velocity in model landing.',
      },
      min_deal_amount: {
        type: ['number', 'null'], minimum: 0, default: null,
        tier: 'basic', description: 'Ignore deals smaller than this dollar threshold.',
      },
      stage_prior_strength: {
        type: 'number', minimum: 0, maximum: 50, default: 5.0,
        tier: 'advanced', description: 'Empirical Bayes prior weight for sparse stages.',
      },
      stagnation_days: {
        type: 'integer', minimum: 5, maximum: 180, default: 21,
        tier: 'advanced', description: 'Days in stage before flagging a deal as stalled.',
      },
      agenda_weights: {
        type: 'object', tier: 'advanced',
        properties: {
          model_gap_weight: { type: 'number', minimum: 0, default: 1.0, description: 'Weight applied to Human vs. Model gap.' },
          overdue_bonus: { type: 'number', minimum: 0, default: 50000, description: 'Priority boost for overdue submissions.' },
        },
      },
      deal_filter_query: {
        type: ['string', 'null'], default: null,
        tier: 'advanced', description: 'Legacy SQL hook slug (skipped from assumptions inputs).',
      },
    },
  };

  const { document, window, root } = makeDoc();
  const patches = [];
  renderAssumptionsTab(document, root, {
    config: {
      primary_call_category: 'most_likely',
      include_create_and_close: true,
      min_deal_amount: 10000,
      stage_prior_strength: 5.0,
      stagnation_days: 21,
      agenda_weights: { model_gap_weight: 1.0, overdue_bonus: 50000 },
    },
    configOverrides: { min_deal_amount: 10000 },
    configSchema: forecastSchema,
    onApply: p => patches.push(p),
  });

  // Forecast schema without pacing.curve omits Quarterly Pacing Curve UI
  assert.equal(root.querySelector('[data-curve-type="linear"]'), null);

  // Basic fields render upfront (outside <details>) with plain-English descriptions
  const basicSec = root.querySelector('section[data-settings-tier="basic"]');
  assert.ok(basicSec, 'Basic settings section must render upfront');
  assert.ok(basicSec.querySelector('[data-config-field="primary_call_category"]'));
  assert.ok(basicSec.querySelector('[data-config-field="include_create_and_close"]'));
  assert.ok(basicSec.querySelector('[data-config-field="min_deal_amount"]'));
  assert.match(basicSec.textContent, /Primary call tier shown across the weekly roll-up/);
  assert.match(basicSec.textContent, /Include in-quarter create-and-close velocity/);
  assert.match(basicSec.textContent, /Ignore deals smaller than this dollar threshold/);

  // Advanced fields (including nested agenda_weights.*) sit inside collapsed <details>
  const advDet = root.querySelector('details.edit-advanced[data-settings-tier="advanced"]');
  assert.ok(advDet, 'Advanced settings must render in a <details> disclosure');
  assert.equal(advDet.hasAttribute('open'), false, 'Advanced settings <details> must be collapsed by default');
  assert.match(advDet.querySelector('summary').textContent, /Advanced settings \(4\)/);
  assert.ok(advDet.querySelector('[data-config-field="stage_prior_strength"]'));
  assert.ok(advDet.querySelector('[data-config-field="stagnation_days"]'));
  assert.ok(advDet.querySelector('[data-config-field="agenda_weights.model_gap_weight"]'));
  assert.ok(advDet.querySelector('[data-config-field="agenda_weights.overdue_bonus"]'));
  assert.equal(root.querySelector('[data-config-field="deal_filter_query"]'), null, 'SQL query ref must stay skipped');
  assert.match(advDet.textContent, /Empirical Bayes prior weight for sparse stages/);
  assert.match(advDet.textContent, /Weight applied to Human vs\. Model gap/);
  assert.equal(basicSec.querySelector('[data-config-field="stage_prior_strength"]'), null, 'Advanced field must not leak into basic section');

  // Editing basic + advanced fields emits clean patch without spurious pacing.curve
  const minIn = root.querySelector('[data-config-field="min_deal_amount"]');
  minIn.value = '25000';
  minIn.dispatchEvent(new window.Event('input', { bubbles: true }));
  const stagIn = root.querySelector('[data-config-field="stagnation_days"]');
  stagIn.value = '30';
  stagIn.dispatchEvent(new window.Event('input', { bubbles: true }));
  root.querySelector('[data-edit-action="apply-assumptions"]').click();
  assert.deepEqual(patches, [{ min_deal_amount: 25000, stagnation_days: 30 }]);
});
