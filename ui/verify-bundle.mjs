// Zero-dependency unified SEP-1865 bundle verification for ForkOps Core.
// Guards against ext-apps/sdk/zod regressions, dynamic eval, network fetches, retired hooks, and CSP breakouts.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { INNER_BOOTSTRAP, INNER_BOOTSTRAP_HASH, VIZ_BUNDLE_HASH } from './package-v2-inner.generated.js';

const FORBIDDEN_INPUT_DEPS = [
  '@modelcontextprotocol/ext-apps',
  '@modelcontextprotocol/sdk',
  'zod',
  'jose',
  'eventsource',
  'eventsource-parser',
  'pkce-challenge',
];
const FORBIDDEN_MARKERS = [
  '@modelcontextprotocol/ext-apps',
  '@modelcontextprotocol/sdk',
  'ZodError',
  'zod/v4',
  'EventSource',
  'SignJWT',
  'generateCodeVerifier',
  'pkce-challenge',
  'XMLHttpRequest',
  'WebSocket',
  'sendBeacon',
  'allow-same-origin',
  'prompt_package_edit',
  'goals_worksheet_url',
  'get_goals_worksheet_url',
  'openGoalsSheet',
  'forkops:open_goals',
  'run_revenue_pulse',
];
const FORBIDDEN_REGEXES = [
  [/\bnew\s+Function\b/, 'new Function'],
  [/(?:^|[^\w$.])eval\s*\(/, 'eval('],
  [/(?:^|[^\w$.])fetch\s*\(/, 'fetch('],
  [/<\/script/i, '</script'],
];

function assertZeroDepInputs(label, inputs) {
  assert(Array.isArray(inputs) && inputs.length > 0, `Missing esbuild metafile inputs for ${label}`);
  assert(
    inputs.some(path => path.endsWith('shared/mcp-app-bridge.js')),
    `${label} must bundle zero-dep shared/mcp-app-bridge.js`,
  );
  for (const dep of FORBIDDEN_INPUT_DEPS) {
    assert(
      !inputs.some(path => path.includes(`node_modules/${dep}/`) || path.includes(`node_modules\\${dep}\\`) || path.includes(dep)),
      `Unexpected ${dep} input in ${label}`,
    );
  }
  assert(
    !inputs.some(path => /(?:^|[\\/])node_modules[\\/]/.test(path)),
    `Unexpected third-party node_modules input in ${label}: ${inputs.find(path => /(?:^|[\\/])node_modules[\\/]/.test(path))}`,
  );
}

function assertStrictSandboxCode(label, code) {
  for (const marker of FORBIDDEN_MARKERS) {
    assert(!code.includes(marker), `Unexpected forbidden marker in ${label}: ${marker}`);
  }
  for (const [re, name] of FORBIDDEN_REGEXES) {
    assert(!re.test(code), `Unexpected forbidden construct in ${label}: ${name}`);
  }
}

const meta = JSON.parse(readFileSync(new URL('./bundle-meta.json', import.meta.url), 'utf8'));
assertZeroDepInputs('forkops-app.js', meta.forkopsAppInputs);

const appBundle = readFileSync(new URL('./dist/forkops-app.js', import.meta.url), 'utf8');
const vizBundle = readFileSync(new URL('./dist/forkops-viz.js', import.meta.url), 'utf8');
const bannerMatch = /^\/\* forkops-inner-sha256:([A-Za-z0-9+/=]{43,44}) \*\/\/\* forkops-viz-sha256:([A-Za-z0-9+/=]{43,44}) \*\//.exec(appBundle);
assert(bannerMatch, 'forkops-app.js missing pinned inner + viz SHA-256 banner');
const computedInnerHash = createHash('sha256').update(INNER_BOOTSTRAP, 'utf8').digest('base64');
const computedVizHash = createHash('sha256').update(vizBundle, 'utf8').digest('base64');
assert.equal(bannerMatch[1], INNER_BOOTSTRAP_HASH, 'forkops-app.js banner inner hash does not match generated bootstrap hash');
assert.equal(bannerMatch[2], VIZ_BUNDLE_HASH, 'forkops-app.js banner viz hash does not match generated viz hash');
assert.equal(computedInnerHash, INNER_BOOTSTRAP_HASH, 'Generated inner bootstrap hash does not match SHA-256 of bootstrap code');
assert.equal(computedVizHash, VIZ_BUNDLE_HASH, 'Shared viz bundle hash does not match generated viz hash');

assertStrictSandboxCode('forkops-app.js', appBundle);
assertStrictSandboxCode('forkops-viz.js', vizBundle);
assertStrictSandboxCode('package-v2-inner.generated.js', INNER_BOOTSTRAP);

for (const adminToken of ['manage_package_access', 'manage_forecast', 'set_package_version', 'rename_package', 'customize_package', 'manage-drawer', 'manage-button', 'apply_package_edit', 'get_package_editor_state', 'edit-inspector']) {
  assert(!vizBundle.includes(adminToken), `Unexpected admin token in shared viz bundle: ${adminToken}`);
  assert(!INNER_BOOTSTRAP.includes(adminToken), `Unexpected admin token in inner bootstrap: ${adminToken}`);
}

const appBytes = Buffer.byteLength(appBundle);
const vizBytes = Buffer.byteLength(vizBundle);
const innerBytes = Buffer.byteLength(INNER_BOOTSTRAP);
assert(appBytes <= 468_000, `forkops-app.js exceeds zero-dep payload budget (${appBytes} bytes > 468,000)`);
assert(vizBytes <= 108_000, `forkops-viz.js exceeds budget (${vizBytes} bytes > 108,000)`);
assert(appBytes + vizBytes <= 568_000, `Unified ForkOps scripts exceed 568,000 byte budget (${appBytes + vizBytes} bytes)`);
assert(innerBytes <= 40_000, `Inner bootstrap exceeds 40,000 byte budget (viz double-bundling regression? ${innerBytes} bytes)`);

const vizCss = readFileSync(new URL('./dist/forkops-viz.css', import.meta.url), 'utf8');
assert(vizCss.includes('.fv-grid'), 'forkops-viz.css missing .fv-grid');
assert(!/<\/(style|script)/i.test(vizCss), 'forkops-viz.css must never contain closing HTML tags');

for (const cssFile of ['forkops-ds.css', 'forkops.css', 'forkops-inner.css']) {
  const css = readFileSync(new URL(`./dist/${cssFile}`, import.meta.url), 'utf8');
  assert(css.length > 0, `${cssFile} must not be empty`);
  assert(!/<\/(style|script)/i.test(css), `${cssFile} must never contain closing HTML tags`);
}

const wordmark = readFileSync(new URL('./dist/forkops-wordmark.txt', import.meta.url), 'utf8');
assert(wordmark.startsWith('data:image/svg+xml,'), 'forkops-wordmark.txt must be an inline SVG data URI');

// F-37: Verify build-time pinned SHA-256 constants in src/forkops_core/mcp/_bundle_hashes.py match disk byte-for-byte.
const pyHashes = readFileSync(new URL('../src/forkops_core/mcp/_bundle_hashes.py', import.meta.url), 'utf8');
const computedAppHash = createHash('sha256').update(appBundle, 'utf8').digest('base64');
const expectPyConst = (name, expected) => {
  const re = new RegExp(`^${name}\\s*=\\s*"([^"]+)"`, 'm');
  const m = re.exec(pyHashes);
  assert(m, `_bundle_hashes.py missing ${name}`);
  assert.equal(m[1], expected, `_bundle_hashes.py ${name} does not match built bundle`);
};
expectPyConst('PINNED_INNER_BOOTSTRAP_SHA256', INNER_BOOTSTRAP_HASH);
expectPyConst('PINNED_VIZ_SCRIPT_SHA256', VIZ_BUNDLE_HASH);
expectPyConst('PINNED_APP_SCRIPT_SHA256', computedAppHash);
for (const filename of [
  'forkops-app.js',
  'forkops-ds.css',
  'forkops-inner.css',
  'forkops-viz.css',
  'forkops-viz.js',
  'forkops-wordmark.txt',
  'forkops.css',
]) {
  const digestHex = createHash('sha256').update(readFileSync(new URL(`./dist/${filename}`, import.meta.url))).digest('hex');
  const entryRe = new RegExp(`"${filename.replace('.', '\\.')}"\\s*:\\s*"([0-9a-f]{64})"`);
  const m = entryRe.exec(pyHashes);
  assert(m, `_bundle_hashes.py missing PINNED_DIST_SHA256_HEX entry for ${filename}`);
  assert.equal(m[1], digestHex, `_bundle_hashes.py SHA-256 mismatch for ${filename}`);
}

console.log(
  `Zero-dep unified SEP-1865 bundle verified: forkops-app=${appBytes} bytes + forkops-viz=${vizBytes} bytes (combined=${appBytes + vizBytes} bytes, inner=${innerBytes} bytes, viz-css=${Buffer.byteLength(vizCss)} bytes); pinned SHA-256 constants match; zero ext-apps/sdk/zod/eval/fetch/retired hooks.`,
);
