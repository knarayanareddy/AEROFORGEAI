#!/usr/bin/env node
// Serve a built single-file app with the generated `_headers` applied.
// The Vite preview server does not read `_headers`, so the production
// Playwright project uses this server to enforce the same CSP as static
// hosting.
/* global console, process, URL */
import { createServer } from 'node:http';
import { createReadStream } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import { extname, join, normalize, resolve, sep } from 'node:path';
import {
  OCS_MISSING_MESSAGE,
  ocsRequestRelativePath,
  ocsResponseHeaders,
  resolveOcsFile,
  resolveOcsWebDir,
} from './ocstudio-web.mjs';

const root = resolve(import.meta.dirname, '..');
const args = process.argv.slice(2);
const option = (name, fallback) => {
  const flag = `--${name}`;
  const index = args.findIndex((arg) => arg === flag || arg.startsWith(`${flag}=`));
  if (index === -1) return fallback;
  if (args[index].includes('=')) return args[index].slice(flag.length + 1);
  return args[index + 1] ?? fallback;
};
const dir = resolve(root, option('dir', process.env.AEROFORGE_OUT_DIR || 'dist-production'));
const ocsDir = resolveOcsWebDir(root, option('ocs-dir', process.env.AEROFORGE_OCS_WEB_DIR || 'vendor/opencadstudio-web'));
const port = Number(option('port', '4174'));
const host = option('host', '127.0.0.1');

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.wasm': 'application/wasm',
  '.stl': 'model/stl',
  '.scad': 'text/plain; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
};

// Read the generated `_headers` file: indented `Name: value` lines under the
// `/*` path block. The generator writes one block, so every header applies.
function parseHeaders(text) {
  const headers = {};
  for (const line of text.split(/\r?\n/)) {
    const match = /^\s+([A-Za-z0-9-]+):\s*(.+?)\s*$/.exec(line);
    if (match) headers[match[1]] = match[2];
  }
  return headers;
}

const headers = parseHeaders(await readFile(join(dir, '_headers'), 'utf8'));

const server = createServer(async (req, res) => {
  let pathname;
  try {
    pathname = decodeURIComponent(new URL(req.url ?? '/', 'http://127.0.0.1').pathname);
  } catch {
    res.writeHead(400).end('bad request');
    return;
  }
  // Optional OpenCADStudio web build at /app/ (upstream path) and
  // /opencadstudio/. It carries its own CSP meta tag, so AeroForge's single-file
  // headers do not apply to these assets.
  const ocsRelative = ocsRequestRelativePath(pathname);
  if (ocsRelative !== null) {
    const resolved = await resolveOcsFile(ocsDir, ocsRelative);
    if (!resolved) {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(OCS_MISSING_MESSAGE);
      return;
    }
    res.writeHead(200, ocsResponseHeaders(resolved));
    if (req.method === 'HEAD') {
      res.end();
      return;
    }
    createReadStream(resolved.file).on('error', () => res.end()).pipe(res);
    return;
  }
  const rel = normalize(pathname === '/' ? 'index.html' : pathname.replace(/^\/+/, ''));
  const file = resolve(dir, rel);
  if (file !== dir && !file.startsWith(dir + sep)) {
    res.writeHead(403).end('forbidden');
    return;
  }
  let body;
  try {
    if (!(await stat(file)).isFile()) throw new Error('not a file');
    body = await readFile(file);
  } catch {
    res.writeHead(404).end('not found');
    return;
  }
  res.writeHead(200, {
    ...headers,
    'Content-Type': CONTENT_TYPES[extname(file)] ?? 'application/octet-stream',
    'Content-Length': body.length,
    'Cache-Control': 'no-store',
  });
  res.end(body);
});

server.listen(port, host, () => {
  console.log(`serving ${dir} with _headers on http://${host}:${port}`);
  console.log(`OpenCADStudio web build directory: ${ocsDir}`);
});
