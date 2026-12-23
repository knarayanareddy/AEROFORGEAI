import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CAMPanel from './CAMPanel';

afterEach(() => {
  vi.unstubAllGlobals();
});

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('CAM panel', () => {
  it('renders the CAM controls and default-part source safely without a browser', () => {
    const html = renderToStaticMarkup(<CAMPanel />);
    const text = strip(html);
    for (const testId of [
      'cam-panel',
      'cam-part-source',
      'cam-generate',
      'cam-tool-diameter',
      'cam-cut-depth',
      'cam-feed-rate',
      'cam-plunge-rate',
      'cam-spindle-rpm',
      'cam-safe-z',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
    expect(text).toContain('Using default mounting bracket');
    expect(text).toContain('Generic G-code only');
    expect(text).toContain('before cutting');
    expect(html).toMatch(/data-testid="cam-generate"/);
    expect(html).not.toContain('data-testid="cam-error"');
    expect(html).not.toContain('data-testid="cam-gcode"');
  });

  it('renders safely with a stubbed window and empty localStorage', () => {
    vi.stubGlobal('window', {
      localStorage: {
        getItem: () => null,
        setItem: () => {},
        removeItem: () => {},
      },
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => true,
    });
    const html = renderToStaticMarkup(<CAMPanel />);
    expect(html).toContain('data-testid="cam-panel"');
    expect(html).toContain('Using default mounting bracket');
    expect(html).toContain('value="6"');
  });
});
