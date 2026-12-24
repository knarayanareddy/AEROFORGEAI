#!/usr/bin/env node
// Test-only server for the built-in OIDC Authorization Code + PKCE browser E2E.
//
// It serves the production build with its generated `_headers` and adds
// same-origin `/job-service-config.json`, `/oidc/auth`, and `/oidc/token`
// endpoints backed by an in-memory test identity provider. It is not a
// production gateway: the client is public, tokens are synthetic, and grants
// are single-use in memory. Bind it to loopback only.
/* global console, process, URL, URLSearchParams, Buffer */
import { execFileSync } from 'node:child_process';
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:https';
import { createReadStream, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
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

const dir = resolve(root, option('dir', process.env.AEROFORGE_OUT_DIR || 'build/oidc-e2e-dist'));
const ocsDir = resolveOcsWebDir(root, option('ocs-dir', process.env.AEROFORGE_OCS_WEB_DIR || 'vendor/opencadstudio-web'));
const host = option('host', '127.0.0.1');
const port = Number(option('port', '4175'));
// Use HTTPS even in the loopback test so the saved pending PKCE record has an
// https:// redirect URI, matching the production origin contract.
const httpsOptions = (() => {
  const certDir = mkdtempSync(join(tmpdir(), 'aeroforge-oidc-e2e-'));
  const keyPath = join(certDir, 'key.pem');
  const certPath = join(certDir, 'cert.pem');
  try {
    execFileSync('openssl', [
      'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
      '-keyout', keyPath, '-out', certPath, '-days', '1',
      '-subj', '/CN=127.0.0.1',
      '-addext', 'subjectAltName=IP:127.0.0.1',
    ], { stdio: 'ignore' });
    const options = { key: readFileSync(keyPath), cert: readFileSync(certPath) };
    rmSync(certDir, { recursive: true, force: true });
    return options;
  } catch {
    rmSync(certDir, { recursive: true, force: true });
    throw new Error('openssl is required to generate the local test TLS certificate');
  }
})();
const origin = option('origin', `https://${host}:${port}`).replace(/\/+$/, '');
const projectId = '11111111-1111-4111-8111-111111111111';
const clientId = 'aeroforge-web';
const redirectUri = `${origin}/`;
const ACCESS_TOKEN_PREFIX = 'e2e-access-token-';
const SCENARIO_COOKIE = 'aeroforge-e2e-scenario';
const SCENARIOS = new Set(['success', 'bad-state', 'provider-error', 'token-error']);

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

const jobServiceConfig = {
  schemaVersion: 'aeroforge.job-service.v1',
  projectId,
  // The browser only validates that the issuer is an HTTPS URL. The API is not
  // part of this browser-only flow, so this value is not fetched by the app.
  issuer: 'https://id.example.test/oidc',
  clientId,
  audience: 'aeroforge-api',
  scopes: ['openid', 'profile', 'email'],
  authorizationEndpoint: '/oidc/auth',
  tokenEndpoint: '/oidc/token',
  redirectUri,
};

function parseHeaders(text) {
  const headers = {};
  for (const line of text.split(/\r?\n/)) {
    const match = /^\s+([A-Za-z0-9-]+):\s*(.+?)\s*$/.exec(line);
    if (match) headers[match[1]] = match[2];
  }
  return headers;
}

const headers = parseHeaders(await readFile(join(dir, '_headers'), 'utf8'));

function sendJson(res, status, payload, extraHeaders = {}) {
  const body = Buffer.from(`${JSON.stringify(payload)}\n`, 'utf8');
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': body.length,
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    ...extraHeaders,
  });
  if (res.req?.method === 'HEAD') {
    res.end();
    return;
  }
  res.end(body);
}

function sendText(res, status, text, extraHeaders = {}) {
  const body = Buffer.from(text, 'utf8');
  res.writeHead(status, {
    'Content-Type': 'text/plain; charset=utf-8',
    'Content-Length': body.length,
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    ...extraHeaders,
  });
  if (res.req?.method === 'HEAD') {
    res.end();
    return;
  }
  res.end(body);
}

function cookieValue(req, name) {
  const raw = req.headers.cookie;
  if (typeof raw !== 'string' || !raw) return null;
  for (const part of raw.split(';')) {
    const index = part.indexOf('=');
    if (index === -1) continue;
    if (part.slice(0, index).trim() === name) {
      try {
        return decodeURIComponent(part.slice(index + 1).trim());
      } catch {
        return part.slice(index + 1).trim();
      }
    }
  }
  return null;
}

function requestScenario(req) {
  const value = cookieValue(req, SCENARIO_COOKIE);
  return typeof value === 'string' && SCENARIOS.has(value) ? value : 'success';
}

function readFormBody(req, limit = 64 * 1024) {
  return new Promise((resolveBody, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', (chunk) => {
      total += chunk.length;
      if (total > limit) {
        reject(new Error('request body too large'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolveBody(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

function base64UrlSha256(value) {
  return createHash('sha256').update(value, 'utf8').digest('base64url');
}

function safeEqual(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string') return false;
  const a = Buffer.from(left, 'utf8');
  const b = Buffer.from(right, 'utf8');
  if (a.length !== b.length) return false;
  return timingSafeEqual(a, b);
}

// code -> { codeChallenge, redirectUri, clientId, scenario, issuedAt }
const grants = new Map();

function pruneGrants() {
  const cutoff = Date.now() - 5 * 60_000;
  for (const [code, grant] of grants) {
    if (grant.issuedAt < cutoff) grants.delete(code);
  }
}

function redirect(res, location) {
  res.writeHead(302, {
    Location: location,
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
  });
  res.end();
}

const server = createServer(httpsOptions, async (req, res) => {
  let url;
  try {
    url = new URL(req.url ?? '/', origin);
  } catch {
    sendText(res, 400, 'bad request');
    return;
  }

  const pathname = (() => {
    try {
      return decodeURIComponent(url.pathname);
    } catch {
      return null;
    }
  })();
  if (pathname === null) {
    sendText(res, 400, 'bad request');
    return;
  }

  if (pathname === '/healthz') {
    sendText(res, 200, 'ok\n');
    return;
  }

  if (pathname === '/job-service-config.json') {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      sendText(res, 405, 'method not allowed', { Allow: 'GET, HEAD' });
      return;
    }
    sendJson(res, 200, jobServiceConfig, {
      'Cache-Control': 'no-store',
      'Referrer-Policy': 'no-referrer',
    });
    return;
  }

  if (pathname === '/oidc/auth') {
    if (req.method !== 'GET') {
      sendText(res, 405, 'method not allowed', { Allow: 'GET' });
      return;
    }
    const params = url.searchParams;
    const responseType = params.get('response_type');
    const requestedClientId = params.get('client_id');
    const requestedRedirectUri = params.get('redirect_uri');
    const scope = (params.get('scope') ?? '').split(/\s+/).filter(Boolean);
    const state = params.get('state');
    const nonce = params.get('nonce');
    const codeChallenge = params.get('code_challenge');
    const challengeMethod = params.get('code_challenge_method');

    if (
      responseType !== 'code'
      || requestedClientId !== clientId
      || requestedRedirectUri !== redirectUri
      || !scope.includes('openid')
      || typeof state !== 'string' || !state || state.length > 512
      || typeof nonce !== 'string' || !nonce || nonce.length > 512
      || challengeMethod !== 'S256'
      || typeof codeChallenge !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(codeChallenge)
    ) {
      sendJson(res, 400, {
        error: 'invalid_request',
        error_description: 'authorization request failed validation',
      });
      return;
    }

    pruneGrants();
    const code = randomBytes(24).toString('base64url');
    const scenario = requestScenario(req);
    grants.set(code, {
      codeChallenge,
      redirectUri: requestedRedirectUri,
      clientId: requestedClientId,
      scenario,
      issuedAt: Date.now(),
    });

    const callbackParams = new URLSearchParams();
    if (scenario === 'provider-error') {
      callbackParams.set('error', 'access_denied');
      callbackParams.set('state', state);
    } else {
      callbackParams.set('code', code);
      callbackParams.set(
        'state',
        scenario === 'bad-state' ? 'tampered-state-0123456789abcdef' : state,
      );
    }
    redirect(res, `${requestedRedirectUri}?${callbackParams.toString()}`);
    return;
  }

  if (pathname === '/oidc/token') {
    if (req.method !== 'POST') {
      sendText(res, 405, 'method not allowed', { Allow: 'POST' });
      return;
    }
    const contentType = String(req.headers['content-type'] ?? '').toLowerCase();
    if (!contentType.startsWith('application/x-www-form-urlencoded')) {
      sendJson(res, 400, { error: 'invalid_request' });
      return;
    }
    let body;
    try {
      body = await readFormBody(req);
    } catch {
      sendJson(res, 413, { error: 'invalid_request' });
      return;
    }
    const form = new URLSearchParams(body);
    const grantType = form.get('grant_type');
    const code = form.get('code');
    const requestedClientId = form.get('client_id');
    const requestedRedirectUri = form.get('redirect_uri');
    const verifier = form.get('code_verifier');

    if (typeof code !== 'string' || !code) {
      sendJson(res, 400, { error: 'invalid_grant' });
      return;
    }
    const grant = grants.get(code);
    // Authorization codes are single-use. Consume on first presentation,
    // including when validation fails.
    grants.delete(code);
    if (
      !grant
      || grantType !== 'authorization_code'
      || requestedClientId !== clientId
      || requestedRedirectUri !== redirectUri
      || !safeEqual(requestedClientId, grant.clientId)
      || !safeEqual(requestedRedirectUri, grant.redirectUri)
      || form.has('client_secret')
      || grant.scenario === 'token-error'
      || typeof verifier !== 'string'
      || !/^[A-Za-z0-9\-._~]{43,128}$/.test(verifier)
      || !safeEqual(base64UrlSha256(verifier), grant.codeChallenge)
    ) {
      sendJson(res, 400, { error: 'invalid_grant' });
      return;
    }

    sendJson(res, 200, {
      access_token: `${ACCESS_TOKEN_PREFIX}${randomBytes(18).toString('base64url')}`,
      token_type: 'Bearer',
      expires_in: 300,
    }, { Pragma: 'no-cache' });
    return;
  }

  // Serve the optional OpenCADStudio web build at /app and /opencadstudio.
  const ocsRelative = ocsRequestRelativePath(pathname);
  if (ocsRelative !== null) {
    const resolved = await resolveOcsFile(ocsDir, ocsRelative);
    if (!resolved) {
      sendText(res, 404, OCS_MISSING_MESSAGE);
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
    sendText(res, 403, 'forbidden');
    return;
  }
  let body;
  try {
    if (!(await stat(file)).isFile()) throw new Error('not a file');
    body = await readFile(file);
  } catch {
    sendText(res, 404, 'not found');
    return;
  }
  res.writeHead(200, {
    ...headers,
    'Content-Type': CONTENT_TYPES[extname(file)] ?? 'application/octet-stream',
    'Content-Length': body.length,
    'Cache-Control': 'no-store',
  });
  if (req.method === 'HEAD') {
    res.end();
    return;
  }
  res.end(body);
});

server.listen(port, host, () => {
  console.log(`serving ${dir} with test OIDC provider on ${origin}`);
});
