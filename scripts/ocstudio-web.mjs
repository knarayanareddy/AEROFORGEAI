/* global process */
// Shared serving helpers for the optional OpenCADStudio web build.
//
// The upstream web release expects to live at `/app/` (its index.html loads
// `/app/OpenCADStudio-*.js` and `/app/OpenCADStudio-*_bg.wasm`). We serve the
// gitignored `vendor/opencadstudio-web/` directory at both `/app/` (canonical,
// matches upstream paths) and `/opencadstudio/` (alias). Assets are served
// without AeroForge's single-file CSP because the upstream index.html carries
// its own Content-Security-Policy meta tag.
import { readFile, realpath, stat } from 'node:fs/promises';
import { basename, extname, resolve, sep } from 'node:path';

export const OCS_MISSING_MESSAGE =
  'OpenCADStudio web build is not installed; run npm run fetch:opencadstudio-web';

export const OCS_ROUTE_PREFIXES = ['/app', '/opencadstudio'];

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
  '.wasm': 'application/wasm',
  '.data': 'application/octet-stream',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.otf': 'font/otf',
  '.txt': 'text/plain; charset=utf-8',
  '.md': 'text/markdown; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.xml': 'application/xml; charset=utf-8',
};

export function resolveOcsWebDir(root, override) {
  return resolve(root, override || process.env.AEROFORGE_OCS_WEB_DIR || 'vendor/opencadstudio-web');
}

/**
 * Return the path relative to the OpenCADStudio web root, or null when the
 * pathname is not under `/app` or `/opencadstudio`.
 */
export function ocsRequestRelativePath(pathname) {
  if (typeof pathname !== 'string') return null;
  for (const prefix of OCS_ROUTE_PREFIXES) {
    if (pathname === prefix || pathname === `${prefix}/`) return 'index.html';
    if (pathname.startsWith(`${prefix}/`)) {
      const relative = pathname.slice(prefix.length + 1);
      return relative === '' || relative.endsWith('/') ? `${relative}index.html` : relative;
    }
  }
  return null;
}

export function ocsContentType(file) {
  if (basename(file).toLowerCase() === 'license') return 'text/plain; charset=utf-8';
  return CONTENT_TYPES[extname(file).toLowerCase()] ?? 'application/octet-stream';
}

/** Resolve a file inside the web build root, rejecting traversal and symlinks out. */
export async function resolveOcsFile(dir, relativePath) {
  if (typeof relativePath !== 'string' || relativePath.includes('\0')) return null;
  const root = resolve(dir);
  const candidate = resolve(root, relativePath.replace(/^\/+/, ''));
  if (candidate !== root && !candidate.startsWith(root + sep)) return null;
  try {
    const realRoot = await realpath(root);
    const realFile = await realpath(candidate);
    if (realFile !== realRoot && !realFile.startsWith(realRoot + sep)) return null;
    const info = await stat(realFile);
    if (!info.isFile()) return null;
    return { file: realFile, size: info.size, contentType: ocsContentType(realFile) };
  } catch {
    return null;
  }
}

export function ocsResponseHeaders(resolved) {
  const headers = {
    'Content-Type': resolved.contentType,
    'Content-Length': resolved.size,
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
  };
  if (resolved.file.toLowerCase().endsWith('.wasm')) {
    headers['Content-Type'] = 'application/wasm';
  }
  return headers;
}

/** Read a small metadata file from the web build root (used by checks/tests). */
export async function readOcsVersion(dir) {
  try {
    const resolved = await resolveOcsFile(dir, 'VERSION.json');
    if (!resolved) return null;
    return JSON.parse(await readFile(resolved.file, 'utf8'));
  } catch {
    return null;
  }
}
