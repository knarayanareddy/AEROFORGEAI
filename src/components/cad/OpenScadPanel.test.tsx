import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { OpenScadPanel } from './OpenScadPanel';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('OpenSCAD 3-D modelling panel', () => {
  const html = renderToStaticMarkup(<OpenScadPanel />);
  const text = strip(html);

  it('renders the source editor, examples, build, and download controls', () => {
    for (const testId of [
      'open-scad-panel',
      'open-scad-runtime-badge',
      'open-scad-example-cube',
      'open-scad-example-bracket',
      'open-scad-example-flange',
      'open-scad-source',
      'open-scad-run',
      'open-scad-download-scad',
      'open-scad-download-stl',
      'open-scad-status',
      'open-scad-preview-empty',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
  });

  it('starts with the deterministic block example and no compile result', () => {
    expect(text).toContain('cube([40, 30, 10], center = false);');
    expect(text).toContain('Build 3-D model');
    expect(text).toContain('Ready. Pick an example');
    expect(text).toContain('CADAM OpenSCAD WASM');
    expect(text).not.toContain('data-testid="open-scad-error"');
  });
});
