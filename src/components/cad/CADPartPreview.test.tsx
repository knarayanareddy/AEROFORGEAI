import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { BRACKET_DEFAULT_MM } from '../../lib/cadJobRequest';
import type { Triangle3 } from '../../lib/cadArtifacts';
import { CADPartPreview } from './CADPartPreview';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

const TRIANGLE: Triangle3 = {
  a: [0, 0, 0],
  b: [0.12, 0, 0],
  c: [0, 0.08, 0.006],
};

describe('CADPartPreview', () => {
  it('renders a parametric wedge preview with a non-artifact note', () => {
    const html = renderToStaticMarkup(
      <CADPartPreview design={{ template: 'wedge-2d', thetaDeg: 10 }} />,
    );
    expect(html).toContain('data-testid="cad-part-preview"');
    expect(html).toContain('data-testid="cad-part-preview-wedge"');
    expect(html).toContain('data-testid="cad-part-preview-note"');
    expect(html).not.toContain('data-testid="cad-part-preview-stl"');
    const text = strip(html);
    expect(text).toContain('wedge-2d');
    expect(text).toContain('not the manifest artifact');
    expect(text).toContain('no STL');
  });

  it('renders a bracket top-plan preview with four holes when no STL is available', () => {
    const html = renderToStaticMarkup(
      <CADPartPreview
        design={{ template: 'mounting-bracket-3d', bracket: { ...BRACKET_DEFAULT_MM } }}
      />,
    );
    expect(html).toContain('data-testid="cad-part-preview-bracket"');
    expect(html).toContain('data-testid="cad-part-preview-note"');
    expect(html.match(/<circle/g) ?? []).toHaveLength(4);
    const text = strip(html);
    expect(text).toContain('120 × 80 × 6 mm');
    expect(text).toContain('not the manifest artifact');
  });

  it('uses the manifest STL viewer for a bracket when triangles are supplied', () => {
    const html = renderToStaticMarkup(
      <CADPartPreview
        design={{ template: 'mounting-bracket-3d', bracket: { ...BRACKET_DEFAULT_MM } }}
        stlTriangles={[TRIANGLE]}
        stlLabel="part.stl binary"
      />,
    );
    expect(html).toContain('data-testid="cad-part-preview-stl"');
    expect(html).toContain('part.stl binary');
    expect(html).toContain('data-testid="cad-artifact-viewer"');
    expect(html).not.toContain('data-testid="cad-part-preview-bracket"');
  });

  it('shows an empty note for missing or invalid designs', () => {
    const html = renderToStaticMarkup(<CADPartPreview design={null} />);
    expect(html).toContain('data-testid="cad-part-preview-empty"');
    const invalid = renderToStaticMarkup(
      <CADPartPreview design={{ template: 'wedge-2d', thetaDeg: 99 }} />,
    );
    expect(invalid).toContain('data-testid="cad-part-preview-empty"');
  });
});
