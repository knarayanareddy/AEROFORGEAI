import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADLayoutPanel from './CADLayoutPanel';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CADLayoutPanel', () => {
  it('renders controls and an empty state without a saved sketch', () => {
    const html = renderToStaticMarkup(<CADLayoutPanel />);
    const text = strip(html);
    for (const testId of [
      'cad-layout-panel',
      'cad-layout-sheet',
      'cad-layout-scale',
      'cad-layout-style',
      'cad-layout-title',
      'cad-layout-number',
      'cad-layout-author',
      'cad-layout-date',
      'cad-layout-preview',
      'cad-layout-empty',
      'cad-layout-export-svg',
      'cad-layout-export-pdf',
      'cad-layout-status',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
    expect(html).toMatch(/<button[^>]*data-testid="cad-layout-export-svg"[^>]*disabled/);
    expect(html).toMatch(/<button[^>]*data-testid="cad-layout-export-pdf"[^>]*disabled/);
    expect(text).toContain('Paper-space layout and plot');
    expect(text).toContain('No saved CAD Studio sketch yet');
    expect(text).toContain('A4 landscape');
    expect(text).toContain('1:1');
    expect(text).toContain('Fit to viewport');
    expect(text).toContain('Monochrome');
    expect(text).toContain('Lineweight');
  });

  it('states the honest plotting scope and limits', () => {
    const text = strip(renderToStaticMarkup(<CADLayoutPanel />));
    expect(text).toContain('Browser paper-space preview and vector plot');
    expect(text).toContain('Not DWG paper space');
    expect(text).toContain('CTB/STB plot style tables');
    expect(text).toContain('Not certified plotting');
  });

  it('does not throw with a stub window that has no localStorage', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADLayoutPanel />);
    expect(html).toContain('data-testid="cad-layout-empty"');
  });
});
