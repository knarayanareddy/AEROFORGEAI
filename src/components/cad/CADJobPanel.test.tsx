import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADJobPanel from './CADJobPanel';

const projectId = '11111111-1111-4111-8111-111111111111';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CADJobPanel job service wiring', () => {
  it('uses a configured same-origin host adapter', () => {
    vi.stubGlobal('window', {
      aeroforgeJobService: {
        projectId,
        getAccessToken: async () => 'header.payload.signature',
      },
    });
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('signed-in same-origin service');
    expect(html).toMatch(/data-testid="cad-submit"(?![^>]*disabled)/);
  });

  it('disables job actions for a malformed host adapter', () => {
    vi.stubGlobal('window', { aeroforgeJobService: { projectId: 'not-a-uuid' } });
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('Job service unavailable');
    expect(html).toMatch(/<button[^>]*data-testid="cad-submit"[^>]*disabled/);
  });
});
