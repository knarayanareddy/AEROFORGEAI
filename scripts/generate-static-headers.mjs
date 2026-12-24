#!/usr/bin/env node
// Generate static-hosting security headers for the built single-file app.
//
// The production bundle inlines its script and stylesheet, so a fixed CSP
// cannot work: the hashes change on every build. This script hashes the exact
// inline script and style bodies from the built HTML and writes:
//   <outDir>/_headers    (Netlify / Cloudflare Pages syntax)
//   <outDir>/vercel.json (Vercel headers syntax, when the folder is the deploy root)
// Run with --check to verify the generated files still match the HTML.
/* global console, process */
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const outDir = process.env.AEROFORGE_OUT_DIR || 'dist';
const htmlPath = resolve(root, outDir, 'index.html');
const headersPath = resolve(root, outDir, '_headers');
const vercelPath = resolve(root, outDir, 'vercel.json');
const checkOnly = process.argv.includes('--check');

const sha256Base64 = (text) => createHash('sha256').update(text, 'utf8').digest('base64');

function inlineHashes(html, tag) {
  const pattern = new RegExp(`<${tag}\\b([^>]*)>([\\s\\S]*?)<\\/${tag}>`, 'gi');
  const hashes = [];
  for (const match of html.matchAll(pattern)) {
    const attrs = match[1] ?? '';
    const content = match[2] ?? '';
    // External references are not inline and must not be hashed as if they were.
    if (/\b(src|href)\s*=/.test(attrs)) continue;
    if (!content.trim()) continue;
    hashes.push(`'sha256-${sha256Base64(content)}'`);
  }
  return [...new Set(hashes)];
}

export function buildHeaders(html) {
  const scriptHashes = inlineHashes(html, 'script');
  const styleHashes = inlineHashes(html, 'style');
  if (scriptHashes.length === 0) {
    throw new Error('no inline script found in built HTML; refusing to emit a CSP without a script hash');
  }
  if (styleHashes.length === 0) {
    throw new Error('no inline style found in built HTML; refusing to emit a CSP without a style hash');
  }
  const csp = [
    "default-src 'none'",
    // 'wasm-unsafe-eval' permits the same-origin vendored OpenSCAD WebAssembly
    // runtime to compile; it does not enable JavaScript eval or remote scripts.
    `script-src 'self' 'wasm-unsafe-eval' ${scriptHashes.join(' ')}`,
    `style-src ${styleHashes.join(' ')}`,
    // React style attributes are inline style attributes; hashes do not cover them.
    "style-src-attr 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self' data:",
    "connect-src 'self'",
    // Vite wraps the inline solver worker in a blob: URL, with a data: URL fallback.
    "worker-src 'self' blob: data:",
    // The optional OpenCADStudio web build is embedded from the same origin.
    "frame-src 'self'",
    "manifest-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
    "object-src 'none'",
  ].join('; ');

  return {
    'Content-Security-Policy': csp,
    'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
    'Cross-Origin-Opener-Policy': 'same-origin',
    'Cross-Origin-Resource-Policy': 'same-origin',
  };
}

function renderNetlifyHeaders(headers) {
  const lines = Object.entries(headers).map(([key, value]) => `  ${key}: ${value}`);
  return `/*\n${lines.join('\n')}\n`;
}

function renderVercelConfig(headers) {
  return `${JSON.stringify(
    {
      headers: [
        {
          source: '/(.*)',
          headers: Object.entries(headers).map(([key, value]) => ({ key, value })),
        },
      ],
    },
    null,
    2,
  )}\n`;
}

async function main() {
  const html = await readFile(htmlPath, 'utf8');
  const headers = buildHeaders(html);
  const expected = new Map([
    [headersPath, renderNetlifyHeaders(headers)],
    [vercelPath, renderVercelConfig(headers)],
  ]);

  if (checkOnly) {
    const failures = [];
    for (const [path, content] of expected) {
      let actual;
      try {
        actual = await readFile(path, 'utf8');
      } catch {
        failures.push(`${path} is missing`);
        continue;
      }
      if (actual !== content) failures.push(`${path} does not match the current HTML hashes`);
    }
    if (failures.length) {
      console.error('static headers check: FAIL');
      for (const failure of failures) console.error(`- ${failure}`);
      process.exit(1);
    }
    console.log('static headers check: PASS (CSP hashes match the built HTML)');
    return;
  }

  for (const [path, content] of expected) {
    await writeFile(path, content, 'utf8');
  }
  console.log(`static headers: wrote ${outDir}/_headers and ${outDir}/vercel.json (CSP hashes generated from index.html)`);
}

if (process.argv[1] && resolve(process.argv[1]) === resolve(import.meta.filename)) {
  await main();
}
