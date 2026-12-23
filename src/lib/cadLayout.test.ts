import { describe, expect, it } from 'vitest';
import {
  LAYOUT_SCHEMA,
  buildCadLayout,
  createLayoutSettings,
  generateLayoutPlot,
  layoutToPdf,
  layoutToSvg,
  validateLayoutSettings,
} from './cadLayout';
import {
  applySketchOperation,
  createSketchDocument,
  createSketchState,
  type CadSketchDocument,
} from './cadSketch';

function addEntity(doc: CadSketchDocument, operation: Record<string, unknown>, index = 1): CadSketchDocument {
  const outcome = applySketchOperation(createSketchState(doc), { request_id: `test-${index}`, ...operation });
  if (!outcome.ok) throw new Error(outcome.error ?? 'operation failed');
  return outcome.state.document;
}

function lineDoc(): CadSketchDocument {
  let doc = createSketchDocument('Layout Test');
  doc = addEntity(doc, {
    op: 'add_line',
    layer: '0',
    p1: { x: 0, y: 0 },
    p2: { x: 100, y: 0 },
  });
  return doc;
}

function pdfText(bytes: Uint8Array): string {
  return new TextDecoder('latin1').decode(bytes);
}

describe('CAD layout settings', () => {
  it('creates validated settings and fills omitted text fields', () => {
    const settings = createLayoutSettings({ sheet: 'A3-landscape', scaleDenominator: 10, style: 'monochrome' });
    expect(settings).toEqual({
      sheet: 'A3-landscape',
      scaleDenominator: 10,
      style: 'monochrome',
      title: '',
      drawingNumber: '',
      author: '',
      dateText: '',
    });
    expect(validateLayoutSettings(settings)).toEqual(settings);
  });

  it('rejects invalid settings', () => {
    expect(() => createLayoutSettings({ sheet: 'B5' as never })).toThrow(/sheet/i);
    expect(() => createLayoutSettings({ scaleDenominator: -1 })).toThrow(/scale/i);
    expect(() => createLayoutSettings({ scaleDenominator: 1.5 })).toThrow(/scale/i);
    expect(() => createLayoutSettings({ style: 'plot' as never })).toThrow(/style/i);
    expect(() => createLayoutSettings({ title: 'bad\nline' })).toThrow(/newline/i);
    expect(() => createLayoutSettings({ title: 'x'.repeat(121) })).toThrow(/120/);
    expect(() => validateLayoutSettings({ ...createLayoutSettings(), extra: true })).toThrow(/unknown field/i);
    expect(() => validateLayoutSettings(null)).toThrow(/object/i);
  });
});

describe('buildCadLayout', () => {
  it('uses sheet presets, viewport, and title block defaults', () => {
    const doc = createSketchDocument('Empty Drawing');
    const model = buildCadLayout(doc, createLayoutSettings());
    expect(model.schema).toBe(LAYOUT_SCHEMA);
    expect(model.sheet.widthMm).toBe(297);
    expect(model.sheet.heightMm).toBe(210);
    expect(model.frame).toEqual({ xMm: 6, yMm: 6, widthMm: 285, heightMm: 198 });
    expect(model.viewport).toEqual({ xMm: 10, yMm: 10, widthMm: 277, heightMm: 166 });
    expect(model.titleBlock.rect).toEqual({ xMm: 201, yMm: 176, widthMm: 90, heightMm: 28 });
    expect(model.titleBlock.fields.title).toBe('Empty Drawing');
    expect(model.titleBlock.fields.scaleLabel).toBe('1:1');
    expect(model.stats).toEqual({ entityCount: 0, lineSegments: 0, clipped: false });
    expect(model.paths).toEqual([]);
  });

  it('maps a 100 mm line to paper at 1:1 and 1:10', () => {
    const doc = lineDoc();
    const atOne = buildCadLayout(doc, createLayoutSettings({ scaleDenominator: 1 }));
    expect(atOne.actualScale).toBe(1);
    expect(atOne.paths).toHaveLength(1);
    const points = atOne.paths[0].points;
    expect(points).toHaveLength(2);
    expect(points[1].xMm - points[0].xMm).toBeCloseTo(100, 6);
    expect(points[0].yMm).toBeCloseTo(points[1].yMm, 6);
    expect(points[0].yMm).toBeCloseTo(10 + 166 / 2, 6);

    const atTen = buildCadLayout(doc, createLayoutSettings({ scaleDenominator: 10 }));
    expect(atTen.actualScale).toBeCloseTo(0.1, 12);
    expect(atTen.paths[0].points[1].xMm - atTen.paths[0].points[0].xMm).toBeCloseTo(10, 6);
    expect(atTen.titleBlock.fields.scaleLabel).toBe('1:10');
  });

  it('fits geometry inside the viewport in fit mode', () => {
    const doc = lineDoc();
    const model = buildCadLayout(doc, createLayoutSettings({ scaleDenominator: 0 }));
    expect(model.actualScale).toBeGreaterThan(0);
    expect(model.titleBlock.fields.scaleLabel).toMatch(/^Fit \(1:/);
    for (const path of model.paths) {
      for (const point of path.points) {
        expect(point.xMm).toBeGreaterThanOrEqual(model.viewport.xMm - 1e-6);
        expect(point.xMm).toBeLessThanOrEqual(model.viewport.xMm + model.viewport.widthMm + 1e-6);
        expect(point.yMm).toBeGreaterThanOrEqual(model.viewport.yMm - 1e-6);
        expect(point.yMm).toBeLessThanOrEqual(model.viewport.yMm + model.viewport.heightMm + 1e-6);
      }
    }
  });

  it('supports circle, ellipse, spline, text, and dimension entities', () => {
    let doc = createSketchDocument('All Entities');
    doc = addEntity(doc, { op: 'add_circle', layer: '0', center: { x: 0, y: 0 }, radius: 20 }, 1);
    doc = addEntity(doc, { op: 'add_ellipse', layer: '0', center: { x: 50, y: 0 }, radiusX: 20, radiusY: 10, rotationDeg: 15 }, 2);
    doc = addEntity(doc, { op: 'add_spline', layer: '0', points: [{ x: 0, y: 30 }, { x: 20, y: 40 }, { x: 40, y: 30 }], closed: false }, 3);
    doc = addEntity(doc, { op: 'add_text', layer: '0', position: { x: 5, y: 5 }, value: 'NOTE', height: 4 }, 4);
    doc = addEntity(doc, { op: 'add_dimension', layer: '0', start: { x: 0, y: 0 }, end: { x: 40, y: 0 }, offset: 8 }, 5);
    const model = buildCadLayout(doc, createLayoutSettings({ scaleDenominator: 0 }));
    expect(model.stats.entityCount).toBe(5);
    expect(model.stats.lineSegments).toBeGreaterThan(50);
    expect(model.paths.some((path) => path.points.length > 20)).toBe(true);
    expect(model.texts.some((text) => text.text === 'NOTE')).toBe(true);
  });

  it('clips geometry that crosses the viewport boundary', () => {
    let doc = createSketchDocument('Clip Test');
    doc = addEntity(doc, { op: 'add_line', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 1000, y: 0 } }, 1);
    const model = buildCadLayout(doc, createLayoutSettings({ scaleDenominator: 1 }));
    expect(model.stats.clipped).toBe(true);
    expect(model.stats.lineSegments).toBe(1);
    expect(model.paths).toHaveLength(1);
    const points = model.paths[0].points;
    expect(points[0].xMm).toBeCloseTo(model.viewport.xMm, 6);
    expect(points[1].xMm).toBeCloseTo(model.viewport.xMm + model.viewport.widthMm, 6);
    expect(points.every((point) => point.yMm >= model.viewport.yMm && point.yMm <= model.viewport.yMm + model.viewport.heightMm)).toBe(true);
  });

  it('applies color, monochrome, and lineweight plot styles', () => {
    let doc = createSketchDocument('Styles');
    doc = addEntity(doc, { op: 'add_circle', layer: '0', color: '#ff0000', center: { x: 0, y: 0 }, radius: 10 }, 1);
    const color = buildCadLayout(doc, createLayoutSettings({ style: 'color' }));
    const mono = buildCadLayout(doc, createLayoutSettings({ style: 'monochrome' }));
    const weights = buildCadLayout(doc, createLayoutSettings({ style: 'lineweight' }));
    expect(color.paths[0].color.toLowerCase()).toBe('#ff0000');
    expect(color.paths[0].strokeWidthMm).toBeCloseTo(0.35, 6);
    expect(mono.paths[0].color).toBe('#000000');
    expect(weights.paths[0].color).toBe('#111111');
    expect(weights.paths[0].strokeWidthMm).toBeCloseTo(0.5, 6);
  });

  it('skips hidden-layer entities', () => {
    const base = lineDoc();
    const doc: CadSketchDocument = {
      ...base,
      layers: base.layers.map((layer, index) => (index === 0 ? { ...layer, visible: false } : layer)),
    };
    const model = buildCadLayout(doc, createLayoutSettings());
    expect(model.stats.entityCount).toBe(1);
    expect(model.paths).toEqual([]);
    expect(model.stats.lineSegments).toBe(0);
  });

  it('rejects an invalid sketch document', () => {
    expect(() => buildCadLayout({ ...createSketchDocument(), entities: [{ type: 'line' }] } as never, createLayoutSettings()))
      .toThrow(/valid CAD document/i);
  });
});

describe('layout SVG and PDF output', () => {
  it('produces deterministic SVG with escaped text and frame/title block', () => {
    let doc = createSketchDocument('Plot <Title> & "Test"');
    doc = addEntity(doc, { op: 'add_line', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 50, y: 25 } }, 1);
    doc = addEntity(doc, { op: 'add_text', layer: '0', position: { x: 10, y: 10 }, value: 'A < B & (C)', height: 5 }, 2);
    const settings = createLayoutSettings({ title: 'TITLE (1) <ok>', drawingNumber: 'AF-001', author: 'QA', dateText: '2026-12-23' });
    const first = generateLayoutPlot(doc, settings);
    const second = generateLayoutPlot(doc, settings);
    expect(first.svg).toBe(second.svg);
    expect(first.svg).toContain('<?xml version="1.0" encoding="UTF-8"?>');
    expect(first.svg).toContain('viewBox="0 0 297 210"');
    expect(first.svg).toContain('TITLE (1) &lt;ok&gt;');
    expect(first.svg).toContain('A &lt; B &amp; (C)');
    expect(first.svg).not.toContain('A < B & (C)');
    expect(first.svg).toContain('<polyline');
    expect(first.svg).toContain('AF-001');
    expect(first.svg).toContain('2026-12-23');
    expect(first.svg).toContain('PLOT');
    expect(layoutToSvg(first.model)).toBe(first.svg);
    expect(Array.from(first.pdf)).toEqual(Array.from(second.pdf));
  });

  it('builds a well-formed minimal PDF with correct xref offsets', () => {
    let doc = createSketchDocument('PDF Test');
    doc = addEntity(doc, { op: 'add_line', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 80, y: 40 } }, 1);
    doc = addEntity(doc, { op: 'add_text', layer: '0', position: { x: 5, y: 5 }, value: 'ESC (test) \\ ok', height: 4 }, 2);
    const plot = generateLayoutPlot(doc, createLayoutSettings({ title: 'PDF TITLE', drawingNumber: 'PDF-1', author: 'A', dateText: '2026-12-23' }));
    const bytes = layoutToPdf(plot.model);
    const text = pdfText(bytes);
    expect(text.startsWith('%PDF-1.4\n')).toBe(true);
    expect(text.endsWith('%%EOF\n')).toBe(true);
    expect(text).toContain('/Type /Catalog');
    expect(text).toContain('/Type /Page');
    expect(text).toContain('/MediaBox [0 0 841.89 595.276]');
    expect(text).toContain('/BaseFont /Helvetica');
    expect(text).toContain('PDF TITLE');
    expect(text).toContain('ESC \\(test\\) \\\\ ok');

    const startxrefMatch = /startxref\n(\d+)\n%%EOF/.exec(text);
    expect(startxrefMatch).not.toBeNull();
    const xrefOffset = Number(startxrefMatch![1]);
    expect(text.slice(xrefOffset, xrefOffset + 4)).toBe('xref');
    const xrefSection = text.slice(xrefOffset, text.indexOf('trailer'));
    const entryMatches = [...xrefSection.matchAll(/^(\d{10}) 00000 n \n/gm)];
    expect(entryMatches).toHaveLength(5);
    entryMatches.forEach((match, index) => {
      const offset = Number(match[1]);
      expect(text.slice(offset, offset + `${index + 1} 0 obj`.length)).toBe(`${index + 1} 0 obj`);
    });
  });

  it('uses portrait and A3 sheet dimensions', () => {
    const doc = createSketchDocument('Sheets');
    const a3 = buildCadLayout(doc, createLayoutSettings({ sheet: 'A3-portrait' }));
    expect(a3.sheet.widthMm).toBe(297);
    expect(a3.sheet.heightMm).toBe(420);
    const letter = buildCadLayout(doc, createLayoutSettings({ sheet: 'Letter-landscape' }));
    expect(letter.sheet.widthMm).toBeCloseTo(279.4, 6);
    expect(letter.sheet.heightMm).toBeCloseTo(215.9, 6);
    const svg = layoutToSvg(a3);
    expect(svg).toContain('width="297mm"');
    expect(svg).toContain('height="420mm"');
  });
});
