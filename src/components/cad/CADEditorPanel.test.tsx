import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADEditorPanel from './CADEditorPanel';

const projectId = '11111111-1111-4111-8111-111111111111';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CADEditorPanel', () => {
  it('renders the optional sidecar panel with a disabled open action before readiness', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADEditorPanel />);
    for (const testId of [
      'cad-editor-panel',
      'cad-editor-service-state',
      'cad-editor-ready-state',
      'cad-editor-latest-job',
      'cad-editor-open',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
    expect(html).toContain('OpenCADStudio editor (optional sidecar)');
    expect(html).toContain('No OpenCADStudio code, binary, or plugin is bundled');
    expect(html).toContain('Local dev proxy'.toLowerCase());
    expect(html).toContain('checking readiness');
    expect(html).toMatch(/<button[^>]*data-testid="cad-editor-open"[^>]*disabled/);
    expect(html).not.toContain('cad-editor-apply-move');
  });

  it('shows the signed-in service state and keeps the open action disabled with a valid adapter', () => {
    vi.stubGlobal('window', {
      aeroforgeJobService: {
        projectId,
        getAccessToken: async () => 'header.payload.signature',
      },
    });
    const html = renderToStaticMarkup(<CADEditorPanel />);
    expect(html).toContain('signed-in same-origin service');
    expect(html).toContain(projectId.slice(0, 8));
    expect(html).toContain('checking readiness');
    expect(html).toMatch(/<button[^>]*data-testid="cad-editor-open"[^>]*disabled/);
  });

  it('fails closed with a readable reason for a malformed host adapter', () => {
    vi.stubGlobal('window', { aeroforgeJobService: { projectId: 'not-a-uuid' } });
    const html = renderToStaticMarkup(<CADEditorPanel />);
    expect(html).toContain('Job service unavailable');
    expect(html).toContain('OpenCADStudio editor unavailable');
    expect(html).toContain('valid project UUID');
    expect(html).toMatch(/<button[^>]*data-testid="cad-editor-open"[^>]*disabled/);
  });
});
