import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { Triangle3 } from '../../lib/cadArtifacts';
import { CADArtifactViewer } from './CADArtifactViewer';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

const TRIANGLE: Triangle3 = {
  a: [0, 0, 0],
  b: [0.12, 0, 0],
  c: [0, 0.08, 0.006],
};

describe('CADArtifactViewer', () => {
  it('renders the shaded canvas viewport with controls and metadata', () => {
    const html = renderToStaticMarkup(
      <CADArtifactViewer triangles={[TRIANGLE]} label="part.stl binary" />,
    );
    expect(html).toContain('data-testid="cad-artifact-viewer"');
    expect(html).toContain('data-testid="cad-viewer-reset"');
    expect(html).toContain('data-testid="cad-viewer-toggle-mode"');
    expect(html).toContain('data-testid="cad-viewer-toggle-projection"');
    expect(html).toContain('<canvas');
    expect(html).toContain('role="img"');
    expect(html).toContain('aria-label="part.stl binary of 1 triangles, shaded perspective mesh preview"');
    expect(html).not.toContain('data-testid="cad-artifact-viewer-empty"');

    const text = strip(html);
    expect(text).toContain('part.stl binary');
    expect(text).toContain('1 triangles');
    expect(text).toContain('bounds 0.120 × 0.080 × 0.006');
    expect(text).toContain('Shaded');
    expect(text).toContain('Perspective');
    expect(text).toContain('Reset view');
    expect(text).toContain('Drag to rotate');
    expect(text).toContain('not a certified geometry viewer');
  });

  it('uses a default label when none is supplied', () => {
    const html = renderToStaticMarkup(<CADArtifactViewer triangles={[TRIANGLE]} />);
    expect(html).toContain('STL mesh');
    expect(html).toContain('shaded perspective mesh preview');
  });

  it('shows the empty state when there are no triangles', () => {
    const html = renderToStaticMarkup(<CADArtifactViewer triangles={[]} label="part.stl" />);
    expect(html).toContain('data-testid="cad-artifact-viewer-empty"');
    expect(html).toContain('No STL triangles to preview.');
    expect(html).not.toContain('data-testid="cad-artifact-viewer"');
  });
});
