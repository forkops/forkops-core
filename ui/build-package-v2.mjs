// Deterministic three-pass esbuild bundler for the unified ForkOps Core SEP-1865 MCP App.
// Pass 1: bundle shared ui/viz runtime ONCE -> ./dist/forkops-viz.js (SHA-256 pinned).
// Pass 2: minify package-v2-inner.js referencing shared viz runtime -> package-v2-inner.generated.js (SHA-256 pinned).
// Pass 3: bundle package-v2-entry.js referencing shared viz runtime -> ./dist/forkops-app.js with dual pinned hash banner.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as esbuild from 'esbuild';

const uiDir = fileURLToPath(new URL('.', import.meta.url));
const distDir = fileURLToPath(new URL('./dist/', import.meta.url));
mkdirSync(distDir, { recursive: true });
const vizIndexPath = fileURLToPath(new URL('./viz/index.js', import.meta.url));
const vizFormatPath = fileURLToPath(new URL('./viz/format.js', import.meta.url));
const sharedCurrencyPath = fileURLToPath(new URL('./shared/currency.js', import.meta.url));
const vizOutfile = fileURLToPath(new URL('./dist/forkops-viz.js', import.meta.url));
const innerEntry = fileURLToPath(new URL('./package-v2-inner.js', import.meta.url));
const generatedInnerPath = fileURLToPath(new URL('./package-v2-inner.generated.js', import.meta.url));
const outerEntry = fileURLToPath(new URL('./package-v2-entry.js', import.meta.url));
const outerOutfile = fileURLToPath(new URL('./dist/forkops-app.js', import.meta.url));
const bundleMetaPath = fileURLToPath(new URL('./bundle-meta.json', import.meta.url));
const pythonBundleHashesPath = fileURLToPath(new URL('../src/forkops_core/mcp/_bundle_hashes.py', import.meta.url));
const DIST_ASSET_FILES = [
  'forkops-app.js',
  'forkops-ds.css',
  'forkops-inner.css',
  'forkops-viz.css',
  'forkops-viz.js',
  'forkops-wordmark.txt',
  'forkops.css',
];

const FORBIDDEN_INPUT_PATTERNS = [
  /node_modules[\\/]@modelcontextprotocol[\\/]ext-apps[\\/]/,
  /node_modules[\\/]@modelcontextprotocol[\\/]sdk[\\/]/,
  /node_modules[\\/]zod[\\/]/,
  /(?:^|[\\/])node_modules[\\/]/,
];
const FORBIDDEN_CODE_MARKERS = [
  'EventSource',
  'SignJWT',
  'generateCodeVerifier',
  'pkce-challenge',
  'XMLHttpRequest',
  'WebSocket',
  'sendBeacon',
  'allow-same-origin',
];
const FORBIDDEN_CODE_REGEXES = [
  [/\bnew\s+Function\b/, 'new Function'],
  [/(?:^|[^\w$.])eval\s*\(/, 'eval('],
  [/(?:^|[^\w$.])fetch\s*\(/, 'fetch('],
];

function assertZeroDepBundle(label, inputs, code) {
  for (const input of inputs) {
    for (const pat of FORBIDDEN_INPUT_PATTERNS) {
      assert(!pat.test(input), `Unexpected third-party dependency input in ${label}: ${input}`);
    }
  }
  for (const marker of FORBIDDEN_CODE_MARKERS) {
    assert(!code.includes(marker), `Unexpected forbidden token in ${label}: ${marker}`);
  }
  for (const [re, name] of FORBIDDEN_CODE_REGEXES) {
    assert(!re.test(code), `Unexpected forbidden construct in ${label}: ${name}`);
  }
}

const externalizeVizStylesPlugin = {
  name: 'externalize-viz-styles',
  setup(build) {
    build.onResolve({ filter: /^\.\/styles\.js$/ }, (args) => {
      if (/[\\/]viz[\\/]/.test(args.importer)) {
        return { path: 'viz-styles-stub', namespace: 'forkops-viz-stub' };
      }
      return undefined;
    });
    build.onLoad({ filter: /^viz-styles-stub$/, namespace: 'forkops-viz-stub' }, () => ({
      contents: 'export const VIZ_CSS="";export function ensureVizStyles(){}',
      loader: 'js',
    }));
  },
};

const [vizIndexMod, vizFormatMod] = await Promise.all([
  import('./viz/index.js'),
  import('./viz/format.js'),
]);
const vizIndexExports = Object.keys(vizIndexMod).sort();
const vizFormatExports = Object.keys(vizFormatMod).sort();
assert(!vizIndexExports.includes('default') && !vizFormatExports.includes('default'), 'Viz runtime modules must use named exports only');
assert(vizIndexExports.includes('renderBlocksGrid') && vizIndexExports.includes('renderBlock'), 'Unexpected viz/index.js exports');
assert(vizFormatExports.includes('setDefaultCurrency') && vizFormatExports.includes('currencySymbol'), 'Unexpected viz/format.js exports');

const vizRuntimeEntrySource = [
  `import { ${vizIndexExports.map((k, i) => `${k} as _i${i}`).join(',')} } from './viz/index.js';`,
  `import { ${vizFormatExports.map((k, i) => `${k} as _f${i}`).join(',')} } from './viz/format.js';`,
  `Object.defineProperty(globalThis, '__FORKOPS_VIZ__', {`,
  `  value: Object.freeze({`,
  `    index: Object.freeze({ ${vizIndexExports.map((k, i) => `${k}:_i${i}`).join(',')} }),`,
  `    format: Object.freeze({ ${vizFormatExports.map((k, i) => `${k}:_f${i}`).join(',')} }),`,
  `  }),`,
  `  configurable: true,`,
  `  enumerable: false,`,
  `  writable: false,`,
  `});`,
].join('\n');

const vizBuild = await esbuild.build({
  stdin: {
    contents: vizRuntimeEntrySource,
    resolveDir: uiDir,
    sourcefile: 'forkops-viz-runtime-entry.js',
    loader: 'js',
  },
  absWorkingDir: uiDir,
  bundle: true,
  format: 'iife',
  minify: true,
  charset: 'utf8',
  target: 'es2022',
  legalComments: 'none',
  metafile: true,
  plugins: [externalizeVizStylesPlugin],
  write: false,
});

assert.equal(vizBuild.outputFiles.length, 1, 'Expected single shared viz bundle');
const vizCode = vizBuild.outputFiles[0].text.trim();
assert(!/<\/script/i.test(vizCode), 'Shared viz bundle must never contain </script');
assert(!vizCode.includes('\r'), 'Shared viz bundle must not contain CR characters');
assertZeroDepBundle('shared viz bundle', Object.keys(vizBuild.metafile.inputs), vizCode);
for (const adminToken of ['manage_package_access', 'set_package_version', 'rename_package', 'customize_package', 'manage-drawer', 'manage-button', 'apply_package_edit', 'get_package_editor_state', 'edit-inspector']) {
  assert(!vizCode.includes(adminToken), `Unexpected admin token in shared viz bundle: ${adminToken}`);
}
const vizHash = createHash('sha256').update(vizCode, 'utf8').digest('base64');
writeFileSync(vizOutfile, vizCode, 'utf8');

function collectImportedNames(filePaths, targetSuffix) {
  const names = new Set();
  const re = new RegExp(`import\\s*\\{([^}]+)\\}\\s*from\\s*['"][^'"]*${targetSuffix.replace('.', '\\.')}['"]`, 'g');
  for (const fp of filePaths) {
    const src = readFileSync(fp, 'utf8');
    let m;
    while ((m = re.exec(src)) !== null) {
      for (const part of m[1].split(',')) {
        const cleaned = part.trim().split(/\s+as\s+/)[0].trim();
        if (cleaned) names.add(cleaned);
      }
    }
  }
  return names;
}

function makeSharedVizRuntimePlugin(importerFiles) {
  const usedIdx = collectImportedNames(importerFiles, 'viz/index.js');
  const usedFmt = collectImportedNames(importerFiles, 'viz/format.js');
  const idxList = usedIdx.size ? vizIndexExports.filter(k => usedIdx.has(k)) : vizIndexExports;
  const fmtList = usedFmt.size ? vizFormatExports.filter(k => usedFmt.has(k)) : vizFormatExports;
  return {
    name: 'shared-viz-runtime',
    setup(build) {
      build.onResolve({ filter: /^forkops-viz-ref$/ }, () => ({
        path: 'forkops-viz-ref',
        namespace: 'forkops-viz-rt',
      }));
      build.onResolve({ filter: /\.js$/ }, (args) => {
        if (!args.path.startsWith('.') || !args.resolveDir || args.namespace === 'forkops-viz-rt') return undefined;
        const resolved = resolve(args.resolveDir, args.path);
        if (resolved === vizIndexPath) return { path: 'viz-index', namespace: 'forkops-viz-rt', sideEffects: false };
        if (resolved === vizFormatPath) return { path: 'viz-format', namespace: 'forkops-viz-rt', sideEffects: false };
        if (resolved === sharedCurrencyPath) return { path: 'shared-currency', namespace: 'forkops-viz-rt', sideEffects: false };
        return undefined;
      });
      build.onLoad({ filter: /^forkops-viz-ref$/, namespace: 'forkops-viz-rt' }, () => ({
        contents: (
          'export const VIZ_RT = globalThis.__FORKOPS_VIZ__;\n'
          + 'if (!VIZ_RT) throw new Error("ForkOps viz runtime not loaded");\n'
          + 'try { delete globalThis.__FORKOPS_VIZ__; } catch {}\n'
        ),
        loader: 'js',
      }));
      build.onLoad({ filter: /^viz-index$/, namespace: 'forkops-viz-rt' }, () => ({
        contents: (
          'import { VIZ_RT } from "forkops-viz-ref";\n'
          + `export const { ${idxList.join(', ')} } = VIZ_RT.index;\n`
        ),
        loader: 'js',
      }));
      build.onLoad({ filter: /^viz-format$/, namespace: 'forkops-viz-rt' }, () => ({
        contents: (
          'import { VIZ_RT } from "forkops-viz-ref";\n'
          + `export const { ${fmtList.join(', ')} } = VIZ_RT.format;\n`
        ),
        loader: 'js',
      }));
      build.onLoad({ filter: /^shared-currency$/, namespace: 'forkops-viz-rt' }, () => ({
        contents: (
          'import { VIZ_RT } from "forkops-viz-ref";\n'
          + 'export const { currencySymbol, setDefaultCurrency } = VIZ_RT.format;\n'
        ),
        loader: 'js',
      }));
    },
  };
}

const innerBuild = await esbuild.build({
  entryPoints: [innerEntry],
  absWorkingDir: uiDir,
  bundle: true,
  format: 'iife',
  minify: true,
  charset: 'utf8',
  target: 'es2022',
  legalComments: 'none',
  metafile: true,
  plugins: [makeSharedVizRuntimePlugin([innerEntry]), externalizeVizStylesPlugin],
  write: false,
});

assert.equal(innerBuild.outputFiles.length, 1, 'Expected single inner bootstrap bundle');
const innerInputs = Object.keys(innerBuild.metafile.inputs);
assert(
  !innerInputs.some(p => /(?:^|[\\/])viz[\\/]/.test(p)),
  'Inner bootstrap must not bundle ui/viz/ directly (use shared forkops-viz.js)',
);
const innerCode = innerBuild.outputFiles[0].text.trim();
assert(!/<\/script/i.test(innerCode), 'Inner bootstrap must never contain </script');
assert(!innerCode.includes('\r'), 'Inner bootstrap must not contain CR characters');
assertZeroDepBundle('inner bootstrap', innerInputs, innerCode);
const innerHash = createHash('sha256').update(innerCode, 'utf8').digest('base64');
const escapedInnerCode = innerCode
  .replace(/\\/g, '\\\\')
  .replace(/`/g, '\\`')
  .replace(/\$\{/g, '\\${');

const generatedSource = [
  '// Auto-generated by build-package-v2.mjs. Do not edit manually.',
  `export const VIZ_BUNDLE_HASH = ${JSON.stringify(vizHash)};`,
  `export const INNER_BOOTSTRAP_HASH = ${JSON.stringify(innerHash)};`,
  `export const INNER_BOOTSTRAP = \`${escapedInnerCode}\`;`,
  '',
].join('\n');
writeFileSync(generatedInnerPath, generatedSource, 'utf8');

const outerBuild = await esbuild.build({
  entryPoints: [outerEntry],
  absWorkingDir: uiDir,
  bundle: true,
  format: 'iife',
  minify: true,
  charset: 'utf8',
  target: 'es2022',
  legalComments: 'none',
  metafile: true,
  outfile: outerOutfile,
  write: false,
  plugins: [makeSharedVizRuntimePlugin([fileURLToPath(new URL('./package-v2-shell.js', import.meta.url))]), externalizeVizStylesPlugin],
  banner: {
    js: `/* forkops-inner-sha256:${innerHash} *//* forkops-viz-sha256:${vizHash} */`,
  },
});

const jsFile = outerBuild.outputFiles.find(f => f.path.endsWith('.js'));
assert(jsFile, 'Expected outer JS output file');
const outerCode = jsFile.text;
assert(!/<\/script/i.test(outerCode), 'Outer app bundle must never contain </script');

// Guard against third-party SDK/Zod/OAuth/SSE/viz double-bundle regressions directly from the esbuild metafile.
const inputs = Object.keys(outerBuild.metafile.inputs);
assert(
  !inputs.some(p => /(?:^|[\\/])viz[\\/]/.test(p)),
  'Outer bundle must not bundle ui/viz/ directly (use shared forkops-viz.js)',
);
assert(
  inputs.some(p => p.endsWith('shared/mcp-app-bridge.js')),
  'Unified ForkOps app bundle must use zero-dep shared/mcp-app-bridge.js',
);
assertZeroDepBundle('ForkOps app bundle', inputs, outerCode);

for (const file of outerBuild.outputFiles) {
  writeFileSync(file.path, file.text, 'utf8');
}
const appHash = createHash('sha256').update(outerCode, 'utf8').digest('base64');
const distHashesHex = {};
for (const filename of DIST_ASSET_FILES) {
  const bytes = readFileSync(resolve(distDir, filename));
  distHashesHex[filename] = createHash('sha256').update(bytes).digest('hex');
}
const pyHashLines = [
  '"""Auto-generated build-time pinned SHA-256 hashes for ForkOps Core UI assets (F-37).',
  '',
  'Generated by `ui/build-package-v2.mjs` and verified by `ui/verify-bundle.mjs` in CI',
  'and by `forkops_core.mcp.app_shell.verify_bundle_integrity()` at startup.',
  'Do not edit manually; run `npm --prefix ui run build`.',
  '"""',
  '',
  'from __future__ import annotations',
  '',
  `PINNED_INNER_BOOTSTRAP_SHA256 = ${JSON.stringify(innerHash)}`,
  `PINNED_VIZ_SCRIPT_SHA256 = ${JSON.stringify(vizHash)}`,
  `PINNED_APP_SCRIPT_SHA256 = ${JSON.stringify(appHash)}`,
  '',
  'PINNED_DIST_SHA256_HEX: dict[str, str] = {',
  ...DIST_ASSET_FILES.map(f => `    ${JSON.stringify(f)}: ${JSON.stringify(distHashesHex[f])},`),
  '}',
  '',
];
writeFileSync(pythonBundleHashesPath, pyHashLines.join('\n'), 'utf8');
writeFileSync(
  bundleMetaPath,
  JSON.stringify({
    forkopsAppInputs: inputs,
    forkopsVizInputs: Object.keys(vizBuild.metafile.inputs),
    forkopsInnerInputs: innerInputs,
  }),
  'utf8',
);
console.log(
  `Unified ForkOps app bundle: ${Buffer.byteLength(outerCode)} bytes + shared viz: ${Buffer.byteLength(vizCode)} bytes = ${Buffer.byteLength(outerCode) + Buffer.byteLength(vizCode)} bytes total (inner bootstrap: ${Buffer.byteLength(innerCode)} bytes, inner sha256-${innerHash}, viz sha256-${vizHash}, app sha256-${appHash}).`,
);
