#!/usr/bin/env node
// Render an nginx `add_header` include from the build-specific static `_headers`.
//
// `scripts/generate-static-headers.mjs` writes the CSP hashes for the exact
// built index.html into dist-production/_headers. nginx must use those same
// values, so the web image runs this script during the image build. It fails
// closed if the CSP is missing, has no build hash, or lost the same-origin
// connect/frame directives required by the job service and OpenCADStudio.
/* global console, process */
import { readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';

const HEADER_NAME = /^[A-Za-z0-9-]+$/;

function fail(message) {
  console.error(`render-nginx-security-headers: FAIL - ${message}`);
  process.exit(1);
}

function escapeNginxValue(value) {
  if (/[\r\n]/.test(value)) throw new Error('header value contains a newline');
  return value.replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\$/g, '\\$');
}

function parseHeaders(text) {
  const headers = [];
  let sawBlock = false;
  for (const line of text.split(/\r?\n/)) {
    if (line.trim() === '/*') {
      sawBlock = true;
      continue;
    }
    if (!sawBlock || !line.trim()) continue;
    const match = /^\s+([A-Za-z0-9-]+):\s*(.+?)\s*$/.exec(line);
    if (!match) {
      if (line.trim().startsWith('#')) continue;
      throw new Error(`unrecognized _headers line: ${line}`);
    }
    headers.push([match[1], match[2]]);
  }
  if (!sawBlock || headers.length === 0) throw new Error('_headers has no /* header block');
  return headers;
}

const headersPath = resolve(process.argv[2] ?? 'dist-production/_headers');
const outputPath = resolve(process.argv[3] ?? 'build/aeroforge-security-headers.conf');

let headers;
try {
  headers = parseHeaders(await readFile(headersPath, 'utf8'));
} catch (error) {
  fail(`cannot read ${headersPath}: ${error instanceof Error ? error.message : String(error)}`);
}

const csp = headers.find(([name]) => name.toLowerCase() === 'content-security-policy')?.[1];
if (!csp) fail('_headers has no Content-Security-Policy');
if (!/sha256-[A-Za-z0-9+/=]+/.test(csp)) {
  fail('_headers CSP has no build-specific script/style hash');
}
for (const directive of ["connect-src 'self'", "frame-src 'self'", "default-src 'none'"]) {
  if (!csp.includes(directive)) fail(`_headers CSP is missing required directive: ${directive}`);
}
if (/https?:\/\//.test(csp)) fail('_headers CSP must not allow remote script or connect sources');
if (/unsafe-eval/.test(csp) && !/wasm-unsafe-eval/.test(csp)) {
  fail('_headers CSP must not allow JavaScript unsafe-eval');
}

const lines = [];
for (const [name, value] of headers) {
  if (!HEADER_NAME.test(name)) fail(`invalid header name in _headers: ${name}`);
  lines.push(`add_header ${name} "${escapeNginxValue(value)}" always;`);
}
lines.push('add_header Cache-Control "no-store" always;');

try {
  await writeFile(outputPath, `${lines.join('\n')}\n`, 'utf8');
} catch (error) {
  fail(`cannot write ${outputPath}: ${error instanceof Error ? error.message : String(error)}`);
}
console.log(`render-nginx-security-headers: wrote ${headers.length} security headers to ${outputPath}`);
