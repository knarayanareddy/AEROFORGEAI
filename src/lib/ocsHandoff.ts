// Real handoff to the embedded OpenCADStudio web workspace.
//
// The pinned OpenCADStudio web build (v2026.52) accepts drawing bytes through
// its control API when the page is loaded with `automation=1`. This module
// builds the handoff payloads (saved AeroForge sketch -> DXF, manifest-verified
// job drawing artifact -> bytes) and submits them to the same-origin iframe.
// OpenCADStudio opens the drawing as a new editable document.
//
// The embedded web parser accepts drawing files (.dxf/.dwg) only. STEP and STL
// job artifacts cannot be opened through the embed control channel.

import { exportSketchDxf, type CadSketchDocument } from './cadSketch';

export const OCS_OPEN_URL = '/app/';
export const OCS_WORKSPACE_URL = '/app/?embed=1&automation=1';
export const OCS_VERSION_URL = '/app/VERSION.json';
export const OCS_LICENSE_URL = '/app/LICENSE';
export const OCS_SOURCE_URL = 'https://github.com/HakanSeven12/OpenCADStudio/tree/v2026.52';

const OCS_DRAWING_EXTENSIONS = ['dxf', 'dwg'] as const;

export type OcsDrawingFormat = (typeof OCS_DRAWING_EXTENSIONS)[number];

export interface OcsHandoffFile {
  name: string;
  bytes: Uint8Array;
}

export interface OcsHandoffResult {
  name: string;
  bytes: number;
  documentId: number | null;
}

export interface OcsControlResponse {
  ok?: boolean;
  error?: string | null;
  code?: string | null;
  state?: { document_id?: unknown } | null;
  document_id?: unknown;
}

export interface OcsControl {
  ready?: Promise<unknown>;
  request: (
    payload: unknown,
    options?: { timeoutMs?: number; pollMs?: number },
  ) => Promise<unknown>;
}

export interface OpenHandoffOptions {
  timeoutMs?: number;
  pollMs?: number;
  isCancelled?: () => boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function safeSketchBaseName(name: string): string {
  const cleaned = name
    .trim()
    .replace(/\.(dxf|dwg|json)$/i, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60);
  return cleaned || 'sketch';
}

/** Return the lowercase drawing extension accepted by the embed open op. */
export function ocsDrawingFormat(name: string): OcsDrawingFormat | null {
  const match = /\.([A-Za-z0-9]+)$/.exec(name.trim());
  if (!match) return null;
  const ext = match[1].toLowerCase();
  return (OCS_DRAWING_EXTENSIONS as readonly string[]).includes(ext)
    ? (ext as OcsDrawingFormat)
    : null;
}

/** True when the embedded OpenCADStudio can open this file name. */
export function ocsSupportsHandoff(name: string): boolean {
  return ocsDrawingFormat(name) !== null;
}

/** Encode bytes as base64 without a call-stack overflow on larger drawings. */
export function bytesToBase64(bytes: Uint8Array): string {
  const chunkSize = 0x8000;
  let binary = '';
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    const chunk = bytes.subarray(offset, offset + chunkSize);
    binary += String.fromCharCode(...chunk);
  }
  return btoa(binary);
}

let ocsRequestCounter = 0;

/** Generate a unique request id for the OpenCADStudio control protocol. */
export function newOcsRequestId(prefix = 'aeroforge'): string {
  ocsRequestCounter += 1;
  return `${prefix}-${Date.now()}-${ocsRequestCounter}`.slice(0, 128);
}

/** Build the DXF handoff file for a validated AeroForge sketch document. */
export function sketchHandoffFile(doc: CadSketchDocument): OcsHandoffFile {
  const content = exportSketchDxf(doc);
  return {
    name: `${safeSketchBaseName(doc.name)}.dxf`,
    bytes: new TextEncoder().encode(content),
  };
}

/** Read the automation control object from a same-origin iframe window. */
export function getOcsControl(iframe: HTMLIFrameElement | null): OcsControl | null {
  if (!iframe) return null;
  try {
    const win = iframe.contentWindow as (Window & { ocsControl?: unknown }) | null;
    const candidate = win?.ocsControl;
    if (isRecord(candidate) && typeof candidate.request === 'function') {
      return candidate as unknown as OcsControl;
    }
  } catch {
    // A cross-origin or torn-down frame has no readable control object.
  }
  return null;
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    globalThis.setTimeout(resolve, ms);
  });
}

/**
 * Open a drawing file in the embedded OpenCADStudio workspace.
 *
 * Waits for the iframe control API to become ready, then sends the documented
 * `{protocol:1, op:"open", name, data_base64}` request. Resolves only when
 * OpenCADStudio reports `ok: true`.
 */
export async function openHandoffInWorkspace(
  iframe: HTMLIFrameElement,
  file: OcsHandoffFile,
  requestId: string,
  options: OpenHandoffOptions = {},
): Promise<OcsHandoffResult> {
  if (!ocsSupportsHandoff(file.name)) {
    throw new Error(
      `The embedded OpenCADStudio workspace opens drawing files only (.dxf/.dwg). "${file.name}" cannot be opened there.`,
    );
  }
  if (!requestId.trim()) throw new Error('An OpenCADStudio request id is required.');
  if (file.bytes.byteLength === 0) throw new Error(`"${file.name}" is empty and cannot be opened.`);

  const timeoutMs = options.timeoutMs ?? 180_000;
  const pollMs = options.pollMs ?? 100;
  const deadline = Date.now() + timeoutMs;
  const cancelled = () => options.isCancelled?.() === true;

  let control: OcsControl | null = null;
  while (Date.now() < deadline) {
    if (cancelled()) throw new Error('OpenCADStudio handoff was cancelled.');
    control = getOcsControl(iframe);
    if (control) break;
    await delay(pollMs);
  }
  if (!control) {
    throw new Error(
      'The embedded OpenCADStudio workspace did not become ready in time. Wait for it to load, then try again.',
    );
  }
  if (control.ready) {
    await control.ready;
  }
  if (cancelled()) throw new Error('OpenCADStudio handoff was cancelled.');

  const reply = (await control.request(
    {
      protocol: 1,
      op: 'open',
      request_id: requestId,
      name: file.name,
      data_base64: bytesToBase64(file.bytes),
    },
    { timeoutMs: Math.max(5_000, deadline - Date.now()), pollMs: 50 },
  )) as OcsControlResponse | null;

  if (!isRecord(reply)) {
    throw new Error('OpenCADStudio returned an invalid reply to the open request.');
  }
  if (reply.ok !== true) {
    const detail = typeof reply.error === 'string' && reply.error
      ? reply.error
      : typeof reply.code === 'string' && reply.code
        ? reply.code
        : 'open failed';
    throw new Error(`OpenCADStudio rejected "${file.name}": ${detail}.`);
  }

  const stateDoc = isRecord(reply.state) ? reply.state.document_id : undefined;
  const rawDocId = stateDoc ?? reply.document_id;
  const documentId = typeof rawDocId === 'number' && Number.isFinite(rawDocId) ? rawDocId : null;
  return { name: file.name, bytes: file.bytes.byteLength, documentId };
}
