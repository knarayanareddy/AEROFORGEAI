// Browser paper-space layout and plot generation for CAD Studio sketches.
//
// This module turns a validated `aeroforge.cad-sketch.v1` document into a
// sheet layout model and deterministic SVG / minimal PDF vector output. It is
// a review plot only: it does not implement DWG paper space, CTB/STB plot
// style tables, raster images, or certified plotting.

import {
  arcPoint,
  arcSweepDeg,
  documentBounds,
  ellipsePolyline,
  formatNumber,
  rectangleCorners,
  splinePoints,
  validateSketchDocument,
  type CadSketchDocument,
  type Point,
  type SketchEntity,
  type SketchLayer,
} from './cadSketch';

export const LAYOUT_SCHEMA = 'aeroforge.cad-layout.v1' as const;

export type SheetPreset =
  | 'A4-portrait'
  | 'A4-landscape'
  | 'A3-portrait'
  | 'A3-landscape'
  | 'Letter-landscape';

export type PlotStyle = 'color' | 'monochrome' | 'lineweight';

export interface CadLayoutSettings {
  sheet: SheetPreset;
  /** 0 selects fit-to-viewport; otherwise a positive 1:N denominator. */
  scaleDenominator: number;
  style: PlotStyle;
  title: string;
  drawingNumber: string;
  author: string;
  dateText: string;
}

export interface SheetSize {
  preset: SheetPreset;
  name: string;
  widthMm: number;
  heightMm: number;
}

export const SHEET_PRESETS: Record<SheetPreset, SheetSize> = {
  'A4-portrait': { preset: 'A4-portrait', name: 'A4 portrait', widthMm: 210, heightMm: 297 },
  'A4-landscape': { preset: 'A4-landscape', name: 'A4 landscape', widthMm: 297, heightMm: 210 },
  'A3-portrait': { preset: 'A3-portrait', name: 'A3 portrait', widthMm: 297, heightMm: 420 },
  'A3-landscape': { preset: 'A3-landscape', name: 'A3 landscape', widthMm: 420, heightMm: 297 },
  'Letter-landscape': { preset: 'Letter-landscape', name: 'Letter landscape', widthMm: 279.4, heightMm: 215.9 },
};

export const PLOT_SCALE_OPTIONS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 1, label: '1:1' },
  { value: 2, label: '1:2' },
  { value: 5, label: '1:5' },
  { value: 10, label: '1:10' },
  { value: 20, label: '1:20' },
  { value: 0, label: 'Fit to viewport' },
];

export const PLOT_STYLE_OPTIONS: ReadonlyArray<{ value: PlotStyle; label: string }> = [
  { value: 'color', label: 'Color' },
  { value: 'monochrome', label: 'Monochrome' },
  { value: 'lineweight', label: 'Lineweight' },
];

export const DEFAULT_LAYOUT_SETTINGS: CadLayoutSettings = {
  sheet: 'A4-landscape',
  scaleDenominator: 1,
  style: 'color',
  title: '',
  drawingNumber: '',
  author: '',
  dateText: '',
};

export interface LayoutRect {
  xMm: number;
  yMm: number;
  widthMm: number;
  heightMm: number;
}

export interface LayoutPath {
  points: Array<{ xMm: number; yMm: number }>;
  closed: boolean;
  color: string;
  strokeWidthMm: number;
}

export interface LayoutText {
  xMm: number;
  yMm: number;
  text: string;
  sizeMm: number;
  color: string;
  rotationDeg: number;
}

export interface LayoutTitleBlock {
  title: string;
  drawingNumber: string;
  author: string;
  dateText: string;
  sheetName: string;
  scaleLabel: string;
  styleLabel: string;
}

export interface CadLayoutModel {
  schema: typeof LAYOUT_SCHEMA;
  documentName: string;
  sheet: SheetSize;
  frame: LayoutRect;
  viewport: LayoutRect;
  titleBlock: {
    rect: LayoutRect;
    fields: LayoutTitleBlock;
  };
  scaleDenominator: number;
  actualScale: number;
  style: PlotStyle;
  paths: LayoutPath[];
  texts: LayoutText[];
  stats: {
    entityCount: number;
    lineSegments: number;
    clipped: boolean;
  };
}

const MARGIN_MM = 6;
const VIEWPORT_PADDING_MM = 10;
const TITLE_BLOCK_WIDTH_MM = 90;
const TITLE_BLOCK_HEIGHT_MM = 28;
const BOTTOM_BAND_MM = 34;
const MIN_TEXT_MM = 2.4;
const MM_TO_PT = 72 / 25.4;
const MAX_TEXT_LENGTH = 120;

const SHEET_KEYS = new Set<string>(Object.keys(SHEET_PRESETS));
const STYLE_KEYS = new Set<string>(PLOT_STYLE_OPTIONS.map((item) => item.value));

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function layoutError(message: string): Error {
  return new Error(message);
}

function requireText(value: unknown, label: string): string {
  if (value === undefined) return '';
  if (typeof value !== 'string') throw layoutError(`${label} must be a string.`);
  const trimmed = value.trim();
  if (trimmed.length > MAX_TEXT_LENGTH) throw layoutError(`${label} exceeds ${MAX_TEXT_LENGTH} characters.`);
  if (/[\r\n]/.test(trimmed)) throw layoutError(`${label} must not contain a newline.`);
  return trimmed;
}

/** Validate layout settings strictly; text fields may be omitted and default to empty. */
export function validateLayoutSettings(value: unknown): CadLayoutSettings {
  if (!isRecord(value)) throw layoutError('Layout settings must be an object.');
  const allowed = new Set(['sheet', 'scaleDenominator', 'style', 'title', 'drawingNumber', 'author', 'dateText']);
  for (const key of Object.keys(value)) {
    if (!allowed.has(key)) throw layoutError(`Layout settings contain unknown field "${key}".`);
  }
  const sheet = value.sheet;
  if (typeof sheet !== 'string' || !SHEET_KEYS.has(sheet)) {
    throw layoutError('Layout sheet is not a supported sheet preset.');
  }
  const scale = value.scaleDenominator;
  if (typeof scale !== 'number' || !Number.isFinite(scale) || !Number.isInteger(scale) || scale < 0 || scale > 1000) {
    throw layoutError('Layout scaleDenominator must be an integer between 0 and 1000 (0 = fit).');
  }
  const style = value.style;
  if (typeof style !== 'string' || !STYLE_KEYS.has(style)) {
    throw layoutError('Layout style must be color, monochrome, or lineweight.');
  }
  return {
    sheet: sheet as SheetPreset,
    scaleDenominator: scale,
    style: style as PlotStyle,
    title: requireText(value.title, 'title'),
    drawingNumber: requireText(value.drawingNumber, 'drawingNumber'),
    author: requireText(value.author, 'author'),
    dateText: requireText(value.dateText, 'dateText'),
  };
}

/** Merge overrides into the defaults and validate the result. */
export function createLayoutSettings(overrides: Partial<CadLayoutSettings> = {}): CadLayoutSettings {
  return validateLayoutSettings({ ...DEFAULT_LAYOUT_SETTINGS, ...overrides });
}

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function formatMm(value: number): string {
  return formatNumber(value, 3);
}

function hexToRgb(hex: string): [number, number, number] {
  const clean = /^#[0-9a-fA-F]{6}$/.test(hex) ? hex.slice(1) : '000000';
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function sampleCircle(center: Point, radius: number, segments = 64): Point[] {
  const points: Point[] = [];
  for (let index = 0; index < segments; index += 1) {
    const angle = (index / segments) * Math.PI * 2;
    points.push({ x: center.x + radius * Math.cos(angle), y: center.y + radius * Math.sin(angle) });
  }
  return points;
}

function strokeWidthFor(entity: SketchEntity, style: PlotStyle): number {
  if (style !== 'lineweight') {
    return entity.type === 'dimension' ? 0.18 : 0.35;
  }
  switch (entity.type) {
    case 'circle':
    case 'arc':
    case 'ellipse':
      return 0.5;
    case 'dimension':
      return 0.18;
    case 'text':
      return 0.25;
    default:
      return 0.35;
  }
}

interface PaperPoint {
  xMm: number;
  yMm: number;
}

interface ClipResult {
  a: PaperPoint;
  b: PaperPoint;
  clipped: boolean;
}

/** Liang-Barsky segment clip against the viewport rectangle (sheet mm). */
function clipSegment(a: PaperPoint, b: PaperPoint, rect: LayoutRect): ClipResult | null {
  const dx = b.xMm - a.xMm;
  const dy = b.yMm - a.yMm;
  const xMin = rect.xMm;
  const xMax = rect.xMm + rect.widthMm;
  const yMin = rect.yMm;
  const yMax = rect.yMm + rect.heightMm;
  const p = [-dx, dx, -dy, dy];
  const q = [a.xMm - xMin, xMax - a.xMm, a.yMm - yMin, yMax - a.yMm];
  let t0 = 0;
  let t1 = 1;
  for (let index = 0; index < 4; index += 1) {
    if (p[index] === 0) {
      if (q[index] < 0) return null;
      continue;
    }
    const ratio = q[index] / p[index];
    if (p[index] < 0) {
      if (ratio > t1) return null;
      if (ratio > t0) t0 = ratio;
    } else {
      if (ratio < t0) return null;
      if (ratio < t1) t1 = ratio;
    }
  }
  return {
    a: { xMm: a.xMm + t0 * dx, yMm: a.yMm + t0 * dy },
    b: { xMm: a.xMm + t1 * dx, yMm: a.yMm + t1 * dy },
    clipped: t0 > 1e-9 || t1 < 1 - 1e-9,
  };
}

function samePoint(a: PaperPoint, b: PaperPoint): boolean {
  return Math.abs(a.xMm - b.xMm) < 1e-6 && Math.abs(a.yMm - b.yMm) < 1e-6;
}

function insideViewport(point: { xMm: number; yMm: number }, viewport: LayoutRect): boolean {
  return (
    point.xMm >= viewport.xMm - 1e-6 &&
    point.xMm <= viewport.xMm + viewport.widthMm + 1e-6 &&
    point.yMm >= viewport.yMm - 1e-6 &&
    point.yMm <= viewport.yMm + viewport.heightMm + 1e-6
  );
}

function scaleLabel(settings: CadLayoutSettings, actualScale: number): string {
  if (settings.scaleDenominator > 0) return `1:${settings.scaleDenominator}`;
  const denominator = actualScale > 0 ? 1 / actualScale : 1;
  return `Fit (1:${formatNumber(denominator, 2)})`;
}

function styleLabel(style: PlotStyle): string {
  if (style === 'color') return 'Color';
  if (style === 'monochrome') return 'Monochrome';
  return 'Lineweight';
}

function layoutStatusLabel(entityCount: number, clipped: boolean): string {
  return `${entityCount} entities${clipped ? ' · clipped' : ''}`;
}

export { layoutStatusLabel };

/**
 * Build the paper-space layout model for a validated sketch document and
 * settings. Geometry is stroked only (no fills), clipped to the viewport.
 */
export function buildCadLayout(document: CadSketchDocument, rawSettings: unknown): CadLayoutModel {
  const validation = validateSketchDocument(document);
  if (!validation.ok) {
    throw layoutError(`Sketch is not a valid CAD document: ${validation.error}`);
  }
  const doc = validation.document;
  const settings = validateLayoutSettings(rawSettings);
  const sheet = SHEET_PRESETS[settings.sheet];
  const frame: LayoutRect = {
    xMm: MARGIN_MM,
    yMm: MARGIN_MM,
    widthMm: sheet.widthMm - MARGIN_MM * 2,
    heightMm: sheet.heightMm - MARGIN_MM * 2,
  };
  const viewport: LayoutRect = {
    xMm: VIEWPORT_PADDING_MM,
    yMm: VIEWPORT_PADDING_MM,
    widthMm: Math.max(1, sheet.widthMm - VIEWPORT_PADDING_MM * 2),
    heightMm: Math.max(1, sheet.heightMm - VIEWPORT_PADDING_MM - BOTTOM_BAND_MM),
  };
  const titleBlockRect: LayoutRect = {
    xMm: sheet.widthMm - MARGIN_MM - TITLE_BLOCK_WIDTH_MM,
    yMm: sheet.heightMm - MARGIN_MM - TITLE_BLOCK_HEIGHT_MM,
    widthMm: TITLE_BLOCK_WIDTH_MM,
    heightMm: TITLE_BLOCK_HEIGHT_MM,
  };

  const bounds = documentBounds(doc);
  const modelWidth = bounds ? Math.max(bounds.maxX - bounds.minX, 1e-9) : 1;
  const modelHeight = bounds ? Math.max(bounds.maxY - bounds.minY, 1e-9) : 1;
  const fitScale = bounds
    ? Math.min(viewport.widthMm / modelWidth, viewport.heightMm / modelHeight) * 0.92
    : 1;
  const actualScale = settings.scaleDenominator > 0 ? 1 / settings.scaleDenominator : fitScale;
  const centerX = bounds ? (bounds.minX + bounds.maxX) / 2 : 0;
  const centerY = bounds ? (bounds.minY + bounds.maxY) / 2 : 0;
  const paperCenterX = viewport.xMm + viewport.widthMm / 2;
  const paperCenterY = viewport.yMm + viewport.heightMm / 2;

  const toPaper = (point: Point): { xMm: number; yMm: number } => ({
    xMm: paperCenterX + (point.x - centerX) * actualScale,
    yMm: paperCenterY - (point.y - centerY) * actualScale,
  });

  const layers = new Map<string, SketchLayer>(doc.layers.map((layer) => [layer.id, layer]));
  const paths: LayoutPath[] = [];
  const texts: LayoutText[] = [];
  let lineSegments = 0;
  let clipped = false;

  const colorFor = (entity: SketchEntity, layer: SketchLayer | undefined): string => {
    if (settings.style === 'monochrome') return '#000000';
    if (settings.style === 'lineweight') return '#111111';
    return entity.color ?? layer?.color ?? '#000000';
  };

  const addPolyline = (modelPoints: Point[], isClosed: boolean, color: string, strokeWidthMm: number): void => {
    if (modelPoints.length < 2) return;
    const paperPoints = modelPoints.map(toPaper);
    if (isClosed) {
      const first = paperPoints[0];
      const last = paperPoints[paperPoints.length - 1];
      if (Math.abs(first.xMm - last.xMm) > 1e-6 || Math.abs(first.yMm - last.yMm) > 1e-6) {
        paperPoints.push({ ...first });
      }
    }
    let current: Array<{ xMm: number; yMm: number }> = [paperPoints[0]];
    for (let index = 1; index < paperPoints.length; index += 1) {
      const from = paperPoints[index - 1];
      const to = paperPoints[index];
      const result = clipSegment(from, to, viewport);
      if (!result) {
        clipped = true;
        if (current.length >= 2) paths.push({ points: current, closed: false, color, strokeWidthMm });
        current = [];
        continue;
      }
      if (result.clipped) clipped = true;
      const start = { xMm: result.a.xMm, yMm: result.a.yMm };
      const end = { xMm: result.b.xMm, yMm: result.b.yMm };
      if (current.length === 0) current = [start, end];
      else if (samePoint(current[current.length - 1], start)) current.push(end);
      else {
        if (current.length >= 2) paths.push({ points: current, closed: false, color, strokeWidthMm });
        current = [start, end];
      }
      lineSegments += 1;
    }
    if (current.length >= 2) paths.push({ points: current, closed: false, color, strokeWidthMm });
  };

  const addText = (modelPoint: Point, text: string, sizeMm: number, color: string, rotationDeg = 0): void => {
    if (!text) return;
    const mapped = toPaper(modelPoint);
    if (!insideViewport(mapped, viewport)) {
      clipped = true;
      return;
    }
    texts.push({
      xMm: mapped.xMm,
      yMm: mapped.yMm,
      text,
      sizeMm,
      color,
      rotationDeg,
    });
  };

  for (const entity of doc.entities) {
    const layer = layers.get(entity.layer);
    if (!layer || !layer.visible) continue;
    const color = colorFor(entity, layer);
    const width = strokeWidthFor(entity, settings.style);
    switch (entity.type) {
      case 'line':
        addPolyline([entity.p1, entity.p2], false, color, width);
        break;
      case 'polyline':
        addPolyline(entity.points, entity.closed, color, width);
        break;
      case 'rectangle':
        addPolyline(rectangleCorners(entity), true, color, width);
        break;
      case 'circle':
        addPolyline(sampleCircle(entity.center, entity.radius), true, color, width);
        break;
      case 'arc': {
        const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
        if (sweep > 0) {
          const segments = Math.max(4, Math.min(96, Math.ceil(sweep / 6)));
          const points: Point[] = [];
          for (let index = 0; index <= segments; index += 1) {
            points.push(arcPoint(entity.center, entity.radius, entity.startAngleDeg + (sweep * index) / segments));
          }
          addPolyline(points, false, color, width);
        }
        break;
      }
      case 'ellipse': {
        const points = ellipsePolyline(entity, 64);
        if (points.length > 1) points.pop();
        addPolyline(points, true, color, width);
        break;
      }
      case 'spline': {
        const isClosed = entity.closed ?? false;
        const points = splinePoints(entity);
        if (isClosed && points.length > 1) points.pop();
        addPolyline(points, isClosed, color, width);
        break;
      }
      case 'text': {
        const rotation = entity.rotationDeg ?? 0;
        addText(
          entity.position,
          entity.value,
          Math.max(MIN_TEXT_MM, entity.height * actualScale),
          color,
          rotation,
        );
        break;
      }
      case 'dimension': {
        const dx = entity.end.x - entity.start.x;
        const dy = entity.end.y - entity.start.y;
        const length = Math.hypot(dx, dy);
        const nx = length > 0 ? -dy / length : 0;
        const ny = length > 0 ? dx / length : 1;
        const offsetStart = { x: entity.start.x + nx * entity.offset, y: entity.start.y + ny * entity.offset };
        const offsetEnd = { x: entity.end.x + nx * entity.offset, y: entity.end.y + ny * entity.offset };
        const labelPoint = {
          x: (entity.start.x + entity.end.x) / 2 + nx * entity.offset,
          y: (entity.start.y + entity.end.y) / 2 + ny * entity.offset,
        };
        const label = entity.label ?? `${formatNumber(length, 2)} mm`;
        const dimWidth = settings.style === 'lineweight' ? 0.18 : 0.18;
        addPolyline([offsetStart, offsetEnd], false, color, dimWidth);
        addPolyline([entity.start, offsetStart], false, color, dimWidth);
        addPolyline([entity.end, offsetEnd], false, color, dimWidth);
        addText(labelPoint, label, MIN_TEXT_MM, color, 0);
        break;
      }
      default:
        // Unknown future entity types are ignored by the plotter instead of
        // failing the whole sheet; the browser sketch validator rejects them
        // before this point for known schemas.
        clipped = true;
    }
  }

  const fields: LayoutTitleBlock = {
    title: settings.title || doc.name,
    drawingNumber: settings.drawingNumber,
    author: settings.author,
    dateText: settings.dateText,
    sheetName: sheet.name,
    scaleLabel: scaleLabel(settings, actualScale),
    styleLabel: styleLabel(settings.style),
  };

  return {
    schema: LAYOUT_SCHEMA,
    documentName: doc.name,
    sheet,
    frame,
    viewport,
    titleBlock: { rect: titleBlockRect, fields },
    scaleDenominator: settings.scaleDenominator,
    actualScale,
    style: settings.style,
    paths,
    texts,
    stats: {
      entityCount: doc.entities.length,
      lineSegments,
      clipped,
    },
  };
}

interface TitleBlockRow {
  label: string;
  value: string;
  xMm: number;
  yMm: number;
  sizeMm: number;
  maxChars: number;
}

function titleBlockRows(model: CadLayoutModel): TitleBlockRow[] {
  const { rect, fields } = model.titleBlock;
  const x = rect.xMm;
  const y = rect.yMm;
  return [
    { label: 'TITLE', value: fields.title, xMm: x + 2, yMm: y + 8.2, sizeMm: 3, maxChars: 34 },
    { label: 'DRAWING NO', value: fields.drawingNumber || '—', xMm: x + 2, yMm: y + 14.2, sizeMm: 2.5, maxChars: 22 },
    { label: 'AUTHOR', value: fields.author || '—', xMm: x + 47, yMm: y + 14.2, sizeMm: 2.5, maxChars: 20 },
    { label: 'SHEET', value: fields.sheetName, xMm: x + 2, yMm: y + 20.2, sizeMm: 2.2, maxChars: 22 },
    { label: 'SCALE', value: fields.scaleLabel, xMm: x + 47, yMm: y + 20.2, sizeMm: 2.2, maxChars: 20 },
    { label: 'STYLE', value: fields.styleLabel, xMm: x + 2, yMm: y + 26.2, sizeMm: 2.2, maxChars: 22 },
    { label: 'DATE', value: fields.dateText || '—', xMm: x + 47, yMm: y + 26.2, sizeMm: 2.2, maxChars: 20 },
  ];
}

function clipText(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text;
  return `${text.slice(0, Math.max(1, maxChars - 1))}…`;
}

function labelRows(model: CadLayoutModel): Array<{ text: string; xMm: number; yMm: number; sizeMm: number; color: string }> {
  const { rect } = model.titleBlock;
  const x = rect.xMm;
  const y = rect.yMm;
  return [
    { text: 'AEROFORGE PLOT · NOT CERTIFIED', xMm: x + 2, yMm: y + 3.4, sizeMm: 1.9, color: '#4b5563' },
    { text: 'TITLE', xMm: x + 2, yMm: y + 5.8, sizeMm: 1.6, color: '#6b7280' },
    { text: 'DRAWING NO', xMm: x + 2, yMm: y + 12.2, sizeMm: 1.6, color: '#6b7280' },
    { text: 'AUTHOR', xMm: x + 47, yMm: y + 12.2, sizeMm: 1.6, color: '#6b7280' },
    { text: 'SHEET', xMm: x + 2, yMm: y + 18.2, sizeMm: 1.6, color: '#6b7280' },
    { text: 'SCALE', xMm: x + 47, yMm: y + 18.2, sizeMm: 1.6, color: '#6b7280' },
    { text: 'STYLE', xMm: x + 2, yMm: y + 24.2, sizeMm: 1.6, color: '#6b7280' },
    { text: 'DATE', xMm: x + 47, yMm: y + 24.2, sizeMm: 1.6, color: '#6b7280' },
  ];
}

function frameSvg(model: CadLayoutModel): string[] {
  const { sheet, frame, titleBlock } = model;
  const rect = titleBlock.rect;
  const lines: string[] = [];
  lines.push(
    `<rect x="${formatMm(frame.xMm)}" y="${formatMm(frame.yMm)}" width="${formatMm(frame.widthMm)}" height="${formatMm(frame.heightMm)}" fill="none" stroke="#1f2937" stroke-width="0.5" />`,
  );
  lines.push(
    `<rect x="${formatMm(rect.xMm)}" y="${formatMm(rect.yMm)}" width="${formatMm(rect.widthMm)}" height="${formatMm(rect.heightMm)}" fill="none" stroke="#1f2937" stroke-width="0.35" />`,
  );
  const x = rect.xMm;
  const y = rect.yMm;
  const dividerX = x + 45;
  lines.push(`<line x1="${formatMm(x)}" y1="${formatMm(y + 10)}" x2="${formatMm(x + rect.widthMm)}" y2="${formatMm(y + 10)}" stroke="#1f2937" stroke-width="0.25" />`);
  lines.push(`<line x1="${formatMm(x)}" y1="${formatMm(y + 16)}" x2="${formatMm(x + rect.widthMm)}" y2="${formatMm(y + 16)}" stroke="#1f2937" stroke-width="0.25" />`);
  lines.push(`<line x1="${formatMm(x)}" y1="${formatMm(y + 22)}" x2="${formatMm(x + rect.widthMm)}" y2="${formatMm(y + 22)}" stroke="#1f2937" stroke-width="0.25" />`);
  lines.push(`<line x1="${formatMm(dividerX)}" y1="${formatMm(y + 10)}" x2="${formatMm(dividerX)}" y2="${formatMm(y + rect.heightMm)}" stroke="#1f2937" stroke-width="0.25" />`);
  for (const item of labelRows(model)) {
    lines.push(
      `<text x="${formatMm(item.xMm)}" y="${formatMm(item.yMm)}" font-family="Helvetica, Arial, sans-serif" font-size="${formatMm(item.sizeMm)}" fill="${item.color}">${escapeXml(item.text)}</text>`,
    );
  }
  for (const row of titleBlockRows(model)) {
    lines.push(
      `<text x="${formatMm(row.xMm)}" y="${formatMm(row.yMm)}" font-family="Helvetica, Arial, sans-serif" font-size="${formatMm(row.sizeMm)}" fill="#111827">${escapeXml(clipText(row.value, row.maxChars))}</text>`,
    );
  }
  // Keep the sheet variable referenced for clarity in tests via viewBox.
  void sheet;
  return lines;
}

/** Render the layout model as an SVG string in millimetres. */
export function layoutToSvg(model: CadLayoutModel): string {
  const lines: string[] = [];
  lines.push('<?xml version="1.0" encoding="UTF-8"?>');
  lines.push(
    `<svg xmlns="http://www.w3.org/2000/svg" width="${formatMm(model.sheet.widthMm)}mm" height="${formatMm(model.sheet.heightMm)}mm" viewBox="0 0 ${formatMm(model.sheet.widthMm)} ${formatMm(model.sheet.heightMm)}">`,
  );
  lines.push(`  <title>${escapeXml(model.documentName)} — ${escapeXml(model.sheet.name)} plot</title>`);
  lines.push('  <desc>AeroForge browser paper-space plot. Vector review output, not certified plotting.</desc>');
  lines.push(`  <rect x="0" y="0" width="${formatMm(model.sheet.widthMm)}" height="${formatMm(model.sheet.heightMm)}" fill="#ffffff" />`);
  lines.push('  <g id="frame">');
  for (const line of frameSvg(model)) lines.push(`    ${line}`);
  lines.push('  </g>');
  lines.push('  <g id="geometry" fill="none" stroke-linecap="round" stroke-linejoin="round">');
  for (const path of model.paths) {
    const points = path.points.map((point) => `${formatMm(point.xMm)},${formatMm(point.yMm)}`).join(' ');
    lines.push(
      `    <polyline points="${points}" fill="none" stroke="${path.color}" stroke-width="${formatMm(path.strokeWidthMm)}" />`,
    );
  }
  lines.push('  </g>');
  lines.push('  <g id="annotations">');
  for (const text of model.texts) {
    const rotation = text.rotationDeg === 0
      ? ''
      : ` transform="rotate(${formatNumber(-text.rotationDeg, 3)} ${formatMm(text.xMm)} ${formatMm(text.yMm)})"`;
    lines.push(
      `    <text x="${formatMm(text.xMm)}" y="${formatMm(text.yMm)}" font-family="Helvetica, Arial, sans-serif" font-size="${formatMm(text.sizeMm)}" fill="${text.color}"${rotation}>${escapeXml(text.text)}</text>`,
    );
  }
  lines.push('  </g>');
  lines.push('</svg>');
  return `${lines.join('\n')}\n`;
}

function pdfAscii(value: string): string {
  let output = '';
  for (const char of value) {
    const code = char.codePointAt(0) ?? 63;
    output += code >= 32 && code <= 126 ? char : '?';
  }
  return output.replace(/\\/g, '\\\\').replace(/\(/g, '\\(').replace(/\)/g, '\\)');
}

function pdfColor(hex: string, stroke: boolean): string {
  const [r, g, b] = hexToRgb(hex);
  const op = stroke ? 'RG' : 'rg';
  return `${formatNumber(r / 255, 4)} ${formatNumber(g / 255, 4)} ${formatNumber(b / 255, 4)} ${op}`;
}

function pdfText(
  text: string,
  xMm: number,
  yMm: number,
  sizeMm: number,
  color: string,
  rotationDeg: number,
  sheetHeightMm: number,
): string {
  const x = formatNumber(xMm * MM_TO_PT, 3);
  const y = formatNumber((sheetHeightMm - yMm) * MM_TO_PT, 3);
  const size = formatNumber(sizeMm * MM_TO_PT, 3);
  const rotation = (rotationDeg * Math.PI) / 180;
  const cos = formatNumber(Math.cos(rotation), 5);
  const sin = formatNumber(Math.sin(rotation), 5);
  const negSin = formatNumber(-Math.sin(rotation), 5);
  return `BT /F1 ${size} Tf ${pdfColor(color, false)} 1 0 0 1 ${cos} ${sin} ${negSin} ${cos} ${x} ${y} Tm (${pdfAscii(text)}) Tj ET`;
}

function pdfContent(model: CadLayoutModel): string {
  const { sheet, frame, titleBlock } = model;
  const widthPt = sheet.widthMm * MM_TO_PT;
  const heightPt = sheet.heightMm * MM_TO_PT;
  const H = sheet.heightMm;
  const cmds: string[] = [];
  cmds.push('q');
  cmds.push(`1 1 1 rg 0 0 ${formatNumber(widthPt, 3)} ${formatNumber(heightPt, 3)} re f`);
  const rectCmd = (x: number, y: number, w: number, h: number) =>
    `${formatNumber(x * MM_TO_PT, 3)} ${formatNumber((H - y - h) * MM_TO_PT, 3)} ${formatNumber(w * MM_TO_PT, 3)} ${formatNumber(h * MM_TO_PT, 3)} re`;
  const lineCmd = (x1: number, y1: number, x2: number, y2: number) =>
    `${formatNumber(x1 * MM_TO_PT, 3)} ${formatNumber((H - y1) * MM_TO_PT, 3)} m ${formatNumber(x2 * MM_TO_PT, 3)} ${formatNumber((H - y2) * MM_TO_PT, 3)} l`;

  // Frame and title block.
  cmds.push(`${pdfColor('#1f2937', true)} 1 J 1 j`);
  cmds.push(`${formatNumber(0.5 * MM_TO_PT, 3)} w ${rectCmd(frame.xMm, frame.yMm, frame.widthMm, frame.heightMm)} S`);
  const rect = titleBlock.rect;
  cmds.push(`${formatNumber(0.35 * MM_TO_PT, 3)} w ${rectCmd(rect.xMm, rect.yMm, rect.widthMm, rect.heightMm)} S`);
  const x = rect.xMm;
  const y = rect.yMm;
  const dividerX = x + 45;
  cmds.push(`${formatNumber(0.25 * MM_TO_PT, 3)} w`);
  for (const rowY of [y + 10, y + 16, y + 22]) {
    cmds.push(`${lineCmd(x, rowY, x + rect.widthMm, rowY)} S`);
  }
  cmds.push(`${lineCmd(dividerX, y + 10, dividerX, y + rect.heightMm)} S`);
  for (const item of labelRows(model)) {
    cmds.push(pdfText(item.text, item.xMm, item.yMm, item.sizeMm, item.color, 0, H));
  }
  for (const row of titleBlockRows(model)) {
    cmds.push(pdfText(clipText(row.value, row.maxChars), row.xMm, row.yMm, row.sizeMm, '#111827', 0, H));
  }

  // Geometry strokes.
  cmds.push('1 J 1 j');
  for (const path of model.paths) {
    if (path.points.length < 2) continue;
    cmds.push(`${pdfColor(path.color, true)} ${formatNumber(path.strokeWidthMm * MM_TO_PT, 3)} w`);
    const first = path.points[0];
    cmds.push(`${formatNumber(first.xMm * MM_TO_PT, 3)} ${formatNumber((H - first.yMm) * MM_TO_PT, 3)} m`);
    for (let index = 1; index < path.points.length; index += 1) {
      const point = path.points[index];
      cmds.push(`${formatNumber(point.xMm * MM_TO_PT, 3)} ${formatNumber((H - point.yMm) * MM_TO_PT, 3)} l`);
    }
    if (path.closed) cmds.push('h');
    cmds.push('S');
  }

  // Annotation texts.
  for (const text of model.texts) {
    cmds.push(pdfText(text.text, text.xMm, text.yMm, text.sizeMm, text.color, text.rotationDeg, H));
  }
  cmds.push('Q');
  return `${cmds.join('\n')}\n`;
}

/** Render the layout model as a minimal single-page vector PDF (PDF 1.4). */
export function layoutToPdf(model: CadLayoutModel): Uint8Array {
  const widthPt = formatNumber(model.sheet.widthMm * MM_TO_PT, 3);
  const heightPt = formatNumber(model.sheet.heightMm * MM_TO_PT, 3);
  const content = pdfContent(model);
  const encoder = new TextEncoder();
  const contentBytes = encoder.encode(content).length;
  const parts: string[] = [];
  const offsets: number[] = [0];
  let byteLength = 0;
  const push = (text: string) => {
    parts.push(text);
    byteLength += encoder.encode(text).length;
  };
  push('%PDF-1.4\n');
  push('% AeroForge browser plot\n');
  const objectBodies = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${widthPt} ${heightPt}] /Resources << /ProcSet [/PDF /Text] /Font << /F1 5 0 R >> >> /Contents 4 0 R >>`,
    `<< /Length ${contentBytes} >>\nstream\n${content}endstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
  ];
  for (let index = 0; index < objectBodies.length; index += 1) {
    const id = index + 1;
    offsets[id] = byteLength;
    push(`${id} 0 obj\n${objectBodies[index]}\nendobj\n`);
  }
  const xrefOffset = byteLength;
  const xrefLines = [`xref`, `0 ${objectBodies.length + 1}`, '0000000000 65535 f '];
  for (let id = 1; id <= objectBodies.length; id += 1) {
    xrefLines.push(`${String(offsets[id]).padStart(10, '0')} 00000 n `);
  }
  push(`${xrefLines.join('\n')}\n`);
  push(`trailer\n<< /Size ${objectBodies.length + 1} /Root 1 0 R >>\nstartxref\n${xrefOffset}\n%%EOF\n`);
  return encoder.encode(parts.join(''));
}

export interface CadLayoutPlot {
  model: CadLayoutModel;
  svg: string;
  pdf: Uint8Array;
}

/** Build the layout model plus SVG and PDF outputs together. */
export function generateLayoutPlot(document: CadSketchDocument, rawSettings: unknown): CadLayoutPlot {
  const model = buildCadLayout(document, rawSettings);
  return {
    model,
    svg: layoutToSvg(model),
    pdf: layoutToPdf(model),
  };
}
