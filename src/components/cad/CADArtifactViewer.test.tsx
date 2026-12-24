import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { Triangle3 } from '../../lib/cadArtifacts';
import { MAX_PREVIEW_TRIANGLES, STL_VIEWER_THEMES } from '../../lib/stlViewer';
import { CADArtifactViewer } from './CADArtifactViewer';

const triangle: Triangle3 = { a: [0, 0, 0], b: [1, 0, 0], c: [0, 2, 1] };

describe('CADArtifactViewer', () => {
  it('renders the empty state when there are no triangles', () => {
    const html = renderToStaticMarkup(<CADArtifactViewer triangles={[]} />);
    expect(html).toContain('data-testid="cad-artifact-viewer-empty"');
    expect(html).toContain('No STL triangles to preview.');
    expect(html).not.toContain('data-testid="cad-artifact-viewer"');
  });

  it('renders a themed shaded canvas, bounds, controls, and catalog attribution', () => {
    const html = renderToStaticMarkup(<CADArtifactViewer triangles={[triangle]} label="model.stl binary" />);
    expect(html).toContain('data-testid="cad-artifact-viewer"');
    expect(html).toContain('data-testid="cad-artifact-viewer-canvas"');
    expect(html).toContain('data-testid="cad-artifact-viewer-theme"');
    expect(html).toContain('data-testid="cad-artifact-viewer-reset"');
    expect(html).toContain('data-testid="cad-artifact-viewer-catalog"');
    expect(html).toContain('aria-label="model.stl binary of 1 triangles"');
    expect(html).toContain('role="img"');
    expect(html).toContain('model.stl binary · 1 triangles · bounds 1.000 × 2.000 × 1.000');
    expect(html).toContain('width="640"');
    expect(html).toContain('height="420"');
    expect(html).toContain('Drag to orbit');
    expect(html).toContain('Reset view');
    for (const theme of STL_VIEWER_THEMES) {
      expect(html).toContain(`value="${theme.id}"`);
      expect(html).toContain(theme.name);
    }
    expect(html).toContain('MAT-001 Mirror-polished stainless steel');
    expect(html).toContain('LUZ-003 Three-point product');
    expect(html).toContain('Q-001 Interactive Draft');
    expect(html).toContain('Simplified Canvas shading');
    expect(html).not.toContain('data-testid="cad-artifact-viewer-truncated"');
  });

  it('reports skipped non-finite and degenerate triangles', () => {
    const mixed = renderToStaticMarkup(
      <CADArtifactViewer
        triangles={[
          triangle,
          { a: [0, 0, 0], b: [1, 0, 0], c: [2, 0, 0] },
          { a: [Number.NaN, 0, 0], b: [1, 0, 0], c: [0, 1, 0] },
        ]}
      />,
    );
    expect(mixed).toContain('data-testid="cad-artifact-viewer-skipped"');
    expect(mixed).toContain('2 non-finite or degenerate triangle(s) skipped.');
    expect(mixed).toContain('3 triangles');

    const invalidOnly = renderToStaticMarkup(
      <CADArtifactViewer triangles={[{ a: [0, 0, 0], b: [1, 0, 0], c: [2, 0, 0] }]} />,
    );
    expect(invalidOnly).toContain('data-testid="cad-artifact-viewer-empty"');
    expect(invalidOnly).toContain('1 non-finite or degenerate triangle(s) skipped.');
  });

  it('shows a visible bounded-sampling warning for huge meshes', () => {
    const huge: Triangle3[] = Array.from({ length: MAX_PREVIEW_TRIANGLES + 5 }, () => triangle);
    const html = renderToStaticMarkup(<CADArtifactViewer triangles={huge} />);
    expect(html).toContain('data-testid="cad-artifact-viewer-truncated"');
    expect(html).toContain(`Preview omits 5 of ${MAX_PREVIEW_TRIANGLES + 5} drawable triangles`);
    expect(html).toContain(`showing ${MAX_PREVIEW_TRIANGLES}`);
    expect(html).toContain(`showing ${MAX_PREVIEW_TRIANGLES} of ${MAX_PREVIEW_TRIANGLES + 5} drawable triangles`);
    expect(html).toContain(`${MAX_PREVIEW_TRIANGLES + 5} triangles`);
  });
});
