import { describe, expect, it, vi } from 'vitest';
import { createSketchDocument } from './cadSketch';
import {
  OCS_WORKSPACE_URL,
  bytesToBase64,
  getOcsControl,
  ocsDrawingFormat,
  ocsSupportsHandoff,
  openHandoffInWorkspace,
  sketchHandoffFile,
} from './ocsHandoff';

function fakeIframe(control: unknown): HTMLIFrameElement {
  return { contentWindow: { ocsControl: control } } as unknown as HTMLIFrameElement;
}

describe('OpenCADStudio handoff helpers', () => {
  it('uses the automation-enabled embed URL', () => {
    expect(OCS_WORKSPACE_URL).toBe('/app/?embed=1&automation=1');
  });

  it('accepts only drawing files for handoff', () => {
    expect(ocsDrawingFormat('wedge.dxf')).toBe('dxf');
    expect(ocsDrawingFormat('PLAN.DWG')).toBe('dwg');
    expect(ocsSupportsHandoff('part.step')).toBe(false);
    expect(ocsSupportsHandoff('part.stl')).toBe(false);
    expect(ocsSupportsHandoff('sketch.json')).toBe(false);
  });

  it('encodes drawing bytes as base64', () => {
    const bytes = new TextEncoder().encode('LINE 0,0 10,0\n');
    expect(bytesToBase64(bytes)).toBe('TElORSAwLDAgMTAsMAo=');
    const large = new Uint8Array(70_000).fill(65);
    expect(bytesToBase64(large)).toBe(btoa('A'.repeat(70_000)));
  });

  it('builds a DXF handoff file from a sketch document', () => {
    const doc = createSketchDocument('Wing Plan #1');
    const file = sketchHandoffFile(doc);
    expect(file.name).toBe('wing-plan-1.dxf');
    expect(new TextDecoder().decode(file.bytes)).toContain('SECTION');
    expect(new TextDecoder().decode(file.bytes)).toContain('ENTITIES');
  });

  it('returns null for missing or cross-origin controls', () => {
    expect(getOcsControl(null)).toBeNull();
    expect(getOcsControl(fakeIframe(undefined))).toBeNull();
    expect(getOcsControl(fakeIframe({ request: 'no' }))).toBeNull();
  });

  it('opens a DXF in the embedded workspace through the control API', async () => {
    const request = vi.fn(async () => ({
      ok: true,
      state: { document_id: 7 },
    }));
    const iframe = fakeIframe({ ready: Promise.resolve(), request });
    const file = sketchHandoffFile(createSketchDocument('Bracket'));
    const result = await openHandoffInWorkspace(iframe, file, 'handoff-test-1', {
      timeoutMs: 1000,
      pollMs: 5,
    });
    expect(result).toEqual({ name: 'bracket.dxf', bytes: file.bytes.byteLength, documentId: 7 });
    expect(request).toHaveBeenCalledWith(
      {
        protocol: 1,
        op: 'open',
        request_id: 'handoff-test-1',
        name: 'bracket.dxf',
        data_base64: bytesToBase64(file.bytes),
      },
      expect.objectContaining({ timeoutMs: expect.any(Number), pollMs: 50 }),
    );
  });

  it('rejects non-drawing files without touching the iframe', async () => {
    const request = vi.fn();
    const iframe = fakeIframe({ ready: Promise.resolve(), request });
    await expect(openHandoffInWorkspace(
      iframe,
      { name: 'part.step', bytes: new Uint8Array([1, 2, 3]) },
      'handoff-step',
      { timeoutMs: 100 },
    )).rejects.toThrow(/drawing files only/);
    expect(request).not.toHaveBeenCalled();
  });

  it('surfaces an OpenCADStudio error reply', async () => {
    const iframe = fakeIframe({
      ready: Promise.resolve(),
      request: vi.fn(async () => ({ ok: false, code: 'open_failed', error: 'Unsupported file format: .dxf' })),
    });
    await expect(openHandoffInWorkspace(
      iframe,
      { name: 'bad.dxf', bytes: new Uint8Array([1]) },
      'handoff-bad',
      { timeoutMs: 100 },
    )).rejects.toThrow(/OpenCADStudio rejected "bad.dxf": Unsupported file format: .dxf/);
  });

  it('times out clearly when the iframe control never appears', async () => {
    const iframe = fakeIframe(undefined);
    await expect(openHandoffInWorkspace(
      iframe,
      { name: 'plan.dxf', bytes: new Uint8Array([1]) },
      'handoff-timeout',
      { timeoutMs: 30, pollMs: 5 },
    )).rejects.toThrow(/did not become ready in time/);
  });
});
