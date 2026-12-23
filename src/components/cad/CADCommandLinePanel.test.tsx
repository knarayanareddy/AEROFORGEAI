import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADCommandLinePanel from './CADCommandLinePanel';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CADCommandLinePanel', () => {
  it('renders the command line controls and scope note without a window', () => {
    const html = renderToStaticMarkup(<CADCommandLinePanel />);
    for (const testId of [
      'cad-cli-panel',
      'cad-cli-input',
      'cad-cli-run',
      'cad-cli-clear',
      'cad-cli-status',
      'cad-cli-log',
      'cad-cli-issues',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
    const text = strip(html);
    expect(text).toContain('CAD command line');
    expect(text).toContain('No JavaScript, shell, or generated code');
    expect(text).toContain('No commands run yet.');
    expect(text).toContain('Ready. Enter commands and press Run script.');
    expect(html).toMatch(/<button[^>]*data-testid="cad-cli-run"(?![^>]*disabled)/);
  });

  it('renders with a stubbed window and stays SSR-safe', () => {
    vi.stubGlobal('window', {
      aeroforgeCadStudio: {
        request: async () => ({ ok: true, status: 'completed', result: {} }),
      },
    });
    const html = renderToStaticMarkup(<CADCommandLinePanel />);
    expect(html).toContain('data-testid="cad-cli-panel"');
    expect(html).toContain('data-testid="cad-cli-input"');
    expect(html).toContain('data-testid="cad-cli-run"');
    expect(strip(html)).toContain('typed subset');
  });
});
