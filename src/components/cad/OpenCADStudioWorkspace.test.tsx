import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { OpenCADStudioWorkspace } from './OpenCADStudioWorkspace';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('OpenCADStudioWorkspace', () => {
  it('renders the optional workspace card without loading the iframe on SSR', () => {
    const html = renderToStaticMarkup(<OpenCADStudioWorkspace />);
    const text = strip(html);
    for (const testId of [
      'ocs-web-panel',
      'ocs-web-status',
      'ocs-web-load',
      'ocs-web-open-tab',
      'ocs-license-notice',
      'ocs-handoff-controls',
      'ocs-handoff-sketch',
      'ocs-handoff-sketch-state',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
    expect(html).not.toContain('data-testid="ocs-web-iframe"');
    expect(html).toContain('href="/app/"');
    expect(text).toContain('OpenCADStudio workspace (full CAD)');
    expect(text).toContain('Third-party license:');
    expect(text).toContain('OpenCADStudio v2026.52');
    expect(text).toContain('GPL-3.0-or-later');
    expect(text).toContain('GNU General Public License v3.0 or later');
    expect(text).toContain('commit a9f1cba740f1cf0665d356f4d4ab710a8258600b');
    expect(text).toContain('/app/LICENSE');
    expect(text).toContain('THIRD-PARTY-NOTICES.md');
    expect(html).toContain('href="https://github.com/HakanSeven12/OpenCADStudio/tree/v2026.52"');
    expect(text).toContain('Desktop-only native plugins are not available');
    expect(text).toContain('Checking for the installed OpenCADStudio web build');
    expect(html).toMatch(/<button[^>]*data-testid="ocs-handoff-sketch"[^>]*disabled/);
    expect(text).not.toContain('Send sketch to OpenCADStudio as an editable drawing');
  });

  it('does not call fetch during server rendering', () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    renderToStaticMarkup(<OpenCADStudioWorkspace />);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
