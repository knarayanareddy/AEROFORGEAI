import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { CADStudioPanel, shouldPublishSketchChange } from './CADStudioPanel';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('CAD Studio panel', () => {
  const html = renderToStaticMarkup(<CADStudioPanel />);
  const text = strip(html);

  it('renders the required controls and test ids', () => {
    for (const testId of [
      'cad-studio-panel',
      'cad-studio-canvas',
      'cad-studio-tool-select',
      'cad-studio-tool-line',
      'cad-studio-tool-rectangle',
      'cad-studio-tool-circle',
      'cad-studio-tool-ellipse',
      'cad-studio-tool-spline',
      'cad-studio-object-snap',
      'cad-studio-blocks',
      'cad-studio-block-name',
      'cad-studio-block-create',
      'cad-studio-block-count',
      'cad-studio-tool-dimension',
      'cad-studio-undo',
      'cad-studio-redo',
      'cad-studio-command',
      'cad-studio-run-command',
      'cad-studio-prompt',
      'cad-studio-run-prompt',
      'cad-studio-export-dxf',
      'cad-studio-export-svg',
      'cad-studio-export-json',
      'cad-studio-import',
      'cad-studio-entity-count',
      'cad-studio-status',
      'cad-studio-command-log',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
  });

  it('states the real offline scope and does not claim a certified kernel', () => {
    expect(text).toContain('CAD Studio');
    expect(text).toContain('Runs locally in the browser');
    expect(text).toContain('No server or LLM is called');
    expect(text).toContain('not a certified CAD kernel');
    expect(text).toContain('Formats: DXF, SVG, JSON');
    expect(text).toContain('No DWG or STEP editing');
    expect(text).toContain('0 entities · 1 layers');
    expect(text).toContain('Blocks');
    expect(text).toContain('Select entities, name a block, and create a reusable definition.');
    expect(text).toContain('DXF export flattens inserts');
    expect(html).toContain('aria-label="Dimension offset"');
  });

  it('does not publish the hydration sketch as a change event', () => {
    const empty = JSON.stringify({ schema: 'aeroforge.cad.sketch.v1', entities: [] });
    const edited = JSON.stringify({ schema: 'aeroforge.cad.sketch.v1', entities: [{ id: 'ent-1' }] });
    expect(shouldPublishSketchChange(null, empty)).toBe(false);
    expect(shouldPublishSketchChange(empty, empty)).toBe(false);
    expect(shouldPublishSketchChange(empty, edited)).toBe(true);
  });
});
