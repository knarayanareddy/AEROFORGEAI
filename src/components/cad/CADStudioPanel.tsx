// Original browser CAD Studio 2D workspace.
//
// The sketch model and agent dispatcher live in src/lib/cadSketch.ts and
// src/lib/cadStudioAgent.ts. This component adds the interactive canvas, layer
// manager, command console, file import/export, and a small window automation
// API for agent/LLM and browser tests. It runs fully offline in the browser and
// is not a certified CAD kernel.

import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, CheckCircle, Circle, Download, Ellipse, Eye, EyeOff, FileText, Hand, Layers,
  Lock, Maximize2, Minus, MousePointer2, Play, Plus, Redo2, RotateCcw, Ruler, Spline,
  Square, Terminal, Trash2, Type, Undo2, Unlock, Upload, ZoomIn, ZoomOut,
} from 'lucide-react';
import {
  CAD_SKETCH_STORAGE_KEY,
  arcSweepDeg,
  createSketchDocument,
  documentBounds,
  ellipsePolyline,
  entityBounds,
  formatNumber,
  insertWorldEntities,
  measureEntity,
  rectangleCorners,
  sampleEllipse,
  sampleSpline,
  splinePoints,
  validateSketchDocument,
  type Bounds,
  type CadSketchDocument,
  type Point,
  type SketchEntity,
} from '../../lib/cadSketch';
import { DEFAULT_SNAP_MODES, findSnap, type SnapResult } from '../../lib/cadSnap';
import {
  createCadStudioSession,
  dispatchCadStudioRequest,
  type CadStudioExportFormat,
  type CadStudioReply,
  type CadStudioSession,
} from '../../lib/cadStudioAgent';
import { CadCamStudioPanel } from './CadCamStudioPanel';
import { OpenScadPanel } from './OpenScadPanel';

export interface CadStudioHostApi {
  ready: Promise<CadStudioHostApi>;
  request(payload: unknown): CadStudioReply;
  state(): CadSketchDocument;
  'export'(format: CadStudioExportFormat): CadStudioReply;
  load(jsonString: string): CadStudioReply;
}

declare global {
  interface Window {
    aeroforgeCadStudio?: CadStudioHostApi;
  }
}

type Tool = 'select' | 'pan' | 'line' | 'polyline' | 'rectangle' | 'circle' | 'arc' | 'ellipse' | 'spline' | 'text' | 'dimension';

interface ViewState {
  cx: number;
  cy: number;
  scale: number;
}

interface DraftState {
  points: Point[];
}

interface CommandLogEntry {
  id: number;
  ok: boolean;
  title: string;
  detail: string;
}

const LATEST_SKETCH_KEY = 'aeroforge.cad.latestSketch.v1';

// Publish a sketch update only after hydration has completed and the sketch
// content actually changes. This keeps a freshly mounted panel from
// broadcasting its initial/default sketch and overwriting a saved CAM project
// sketch.
// Exported for focused unit tests.
// eslint-disable-next-line react-refresh/only-export-components
export function shouldPublishSketchChange(previousJson: string | null, nextJson: string): boolean {
  return previousJson !== null && previousJson !== nextJson;
}

const TOOL_BUTTONS: Array<{ id: Tool; label: string; title: string; testId: string; icon: React.ReactNode }> = [
  { id: 'select', label: 'Select', title: 'Select and drag entities', testId: 'cad-studio-tool-select', icon: <MousePointer2 size={13} /> },
  { id: 'pan', label: 'Pan', title: 'Pan the view (or hold Space and drag)', testId: 'cad-studio-tool-pan', icon: <Hand size={13} /> },
  { id: 'line', label: 'Line', title: 'Draw a line with two clicks', testId: 'cad-studio-tool-line', icon: <Minus size={13} /> },
  { id: 'polyline', label: 'Polyline', title: 'Draw a polyline; double-click or press Enter to finish', testId: 'cad-studio-tool-polyline', icon: <Spline size={13} /> },
  { id: 'rectangle', label: 'Rectangle', title: 'Draw an axis-aligned rectangle with two clicks', testId: 'cad-studio-tool-rectangle', icon: <Square size={13} /> },
  { id: 'circle', label: 'Circle', title: 'Click the center, then a point on the circle', testId: 'cad-studio-tool-circle', icon: <Circle size={13} /> },
  { id: 'arc', label: 'Arc', title: 'Click center, start point, then end point', testId: 'cad-studio-tool-arc', icon: <RotateCcw size={13} /> },
  { id: 'ellipse', label: 'Ellipse', title: 'Click center, major axis end, then minor radius point', testId: 'cad-studio-tool-ellipse', icon: <Ellipse size={13} /> },
  { id: 'spline', label: 'Spline', title: 'Click interpolation points; double-click or press Enter to finish', testId: 'cad-studio-tool-spline', icon: <Spline size={13} /> },
  { id: 'text', label: 'Text', title: 'Click to place text', testId: 'cad-studio-tool-text', icon: <Type size={13} /> },
  { id: 'dimension', label: 'Dimension', title: 'Click start and end points to add a dimension', testId: 'cad-studio-tool-dimension', icon: <Ruler size={13} /> },
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function samePoint(a: Point, b: Point): boolean {
  return Math.abs(a.x - b.x) < 1e-6 && Math.abs(a.y - b.y) < 1e-6;
}

function distancePointToSegment(point: Point, a: Point, b: Point): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const lengthSq = dx * dx + dy * dy;
  if (lengthSq === 0) return Math.hypot(point.x - a.x, point.y - a.y);
  const t = Math.max(0, Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / lengthSq));
  return Math.hypot(point.x - (a.x + t * dx), point.y - (a.y + t * dy));
}

function hitTestEntity(entity: SketchEntity, point: Point, tolerance: number, doc?: CadSketchDocument): boolean {
  const box = entityBounds(entity, doc);
  if (point.x < box.minX - tolerance || point.x > box.maxX + tolerance || point.y < box.minY - tolerance || point.y > box.maxY + tolerance) {
    return false;
  }
  switch (entity.type) {
    case 'line':
      return distancePointToSegment(point, entity.p1, entity.p2) <= tolerance;
    case 'polyline': {
      for (let index = 1; index < entity.points.length; index += 1) {
        if (distancePointToSegment(point, entity.points[index - 1], entity.points[index]) <= tolerance) return true;
      }
      if (entity.closed) return distancePointToSegment(point, entity.points[entity.points.length - 1], entity.points[0]) <= tolerance;
      return false;
    }
    case 'rectangle': {
      const corners = rectangleCorners(entity);
      let inside = true;
      // Select the rectangle by its edges or its interior.
      let sign = 0;
      for (let index = 0; index < corners.length; index += 1) {
        const a = corners[index];
        const b = corners[(index + 1) % corners.length];
        if (distancePointToSegment(point, a, b) <= tolerance) return true;
        const cross = (b.x - a.x) * (point.y - a.y) - (b.y - a.y) * (point.x - a.x);
        const current = Math.sign(cross);
        if (current !== 0) {
          if (sign === 0) sign = current;
          else if (sign !== current) inside = false;
        }
      }
      return inside;
    }
    case 'circle':
      return Math.abs(Math.hypot(point.x - entity.center.x, point.y - entity.center.y) - entity.radius) <= tolerance;
    case 'arc': {
      const distance = Math.abs(Math.hypot(point.x - entity.center.x, point.y - entity.center.y) - entity.radius);
      return distance <= tolerance;
    }
    case 'ellipse': {
      const samples = ellipsePolyline(entity, 72);
      for (let index = 1; index < samples.length; index += 1) {
        if (distancePointToSegment(point, samples[index - 1], samples[index]) <= tolerance) return true;
      }
      return false;
    }
    case 'spline': {
      const samples = splinePoints(entity);
      for (let index = 1; index < samples.length; index += 1) {
        if (distancePointToSegment(point, samples[index - 1], samples[index]) <= tolerance) return true;
      }
      return false;
    }
    case 'insert': {
      if (!doc) return true;
      const children = insertWorldEntities(doc, entity, { colorOverride: entity.color });
      return children.some((child) => hitTestEntity(child, point, tolerance, doc));
    }
    case 'text':
    case 'dimension':
      return true;
  }
}

function findEntityAt(doc: CadSketchDocument, point: Point, tolerance: number): SketchEntity | null {
  const layers = new Map(doc.layers.map((layer) => [layer.id, layer]));
  for (let index = doc.entities.length - 1; index >= 0; index -= 1) {
    const entity = doc.entities[index];
    const layer = layers.get(entity.layer);
    if (layer && !layer.visible) continue;
    if (hitTestEntity(entity, point, tolerance, doc)) return entity;
  }
  return null;
}

function toScreenFactory(view: ViewState, size: { width: number; height: number }): (point: Point) => Point {
  return (point: Point) => ({
    x: size.width / 2 + (point.x - view.cx) * view.scale,
    y: size.height / 2 - (point.y - view.cy) * view.scale,
  });
}

function drawDimension(ctx: CanvasRenderingContext2D, entity: Extract<SketchEntity, { type: 'dimension' }>, toScreen: (p: Point) => Point) {
  const dx = entity.end.x - entity.start.x;
  const dy = entity.end.y - entity.start.y;
  const length = Math.hypot(dx, dy);
  const nx = length > 0 ? -dy / length : 0;
  const ny = length > 0 ? dx / length : 1;
  const offsetStart = { x: entity.start.x + nx * entity.offset, y: entity.start.y + ny * entity.offset };
  const offsetEnd = { x: entity.end.x + nx * entity.offset, y: entity.end.y + ny * entity.offset };
  const labelPoint = { x: (entity.start.x + entity.end.x) / 2 + nx * entity.offset, y: (entity.start.y + entity.end.y) / 2 + ny * entity.offset };
  const s1 = toScreen(offsetStart);
  const s2 = toScreen(offsetEnd);
  const start = toScreen(entity.start);
  const end = toScreen(entity.end);
  ctx.beginPath();
  ctx.moveTo(s1.x, s1.y);
  ctx.lineTo(s2.x, s2.y);
  ctx.moveTo(start.x, start.y);
  ctx.lineTo(s1.x, s1.y);
  ctx.moveTo(end.x, end.y);
  ctx.lineTo(s2.x, s2.y);
  ctx.stroke();
  const angle = Math.atan2(s2.y - s1.y, s2.x - s1.x);
  const arrow = 7;
  for (const tip of [s1, s2]) {
    const direction = tip === s1 ? angle + Math.PI : angle;
    ctx.beginPath();
    ctx.moveTo(tip.x, tip.y);
    ctx.lineTo(tip.x + arrow * Math.cos(direction - 0.4), tip.y + arrow * Math.sin(direction - 0.4));
    ctx.moveTo(tip.x, tip.y);
    ctx.lineTo(tip.x + arrow * Math.cos(direction + 0.4), tip.y + arrow * Math.sin(direction + 0.4));
    ctx.stroke();
  }
  const label = entity.label ?? `${formatNumber(length, 2)} mm`;
  const sp = toScreen(labelPoint);
  ctx.font = '10px ui-monospace, SFMono-Regular, Menlo, monospace';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  const textWidth = ctx.measureText(label).width;
  ctx.fillStyle = 'rgba(5, 8, 16, 0.78)';
  ctx.fillRect(sp.x - textWidth / 2 - 3, sp.y - 8, textWidth + 6, 16);
  ctx.fillStyle = ctx.strokeStyle;
  ctx.fillText(label, sp.x, sp.y);
  ctx.textAlign = 'start';
  ctx.textBaseline = 'alphabetic';
}

function drawEntity(ctx: CanvasRenderingContext2D, entity: SketchEntity, color: string, width: number, toScreen: (p: Point) => Point, scale: number) {
  ctx.save();
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = width;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  switch (entity.type) {
    case 'line': {
      const a = toScreen(entity.p1);
      const b = toScreen(entity.p2);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      break;
    }
    case 'polyline': {
      if (entity.points.length === 0) break;
      ctx.beginPath();
      const first = toScreen(entity.points[0]);
      ctx.moveTo(first.x, first.y);
      for (let index = 1; index < entity.points.length; index += 1) {
        const p = toScreen(entity.points[index]);
        ctx.lineTo(p.x, p.y);
      }
      if (entity.closed) ctx.closePath();
      ctx.stroke();
      break;
    }
    case 'rectangle': {
      const corners = rectangleCorners(entity).map(toScreen);
      ctx.beginPath();
      ctx.moveTo(corners[0].x, corners[0].y);
      for (let index = 1; index < corners.length; index += 1) ctx.lineTo(corners[index].x, corners[index].y);
      ctx.closePath();
      ctx.stroke();
      break;
    }
    case 'circle': {
      const center = toScreen(entity.center);
      ctx.beginPath();
      ctx.arc(center.x, center.y, Math.max(0.5, entity.radius * scale), 0, Math.PI * 2);
      ctx.stroke();
      break;
    }
    case 'arc': {
      const center = toScreen(entity.center);
      const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
      const start = (-entity.startAngleDeg * Math.PI) / 180;
      const end = (-(entity.startAngleDeg + sweep) * Math.PI) / 180;
      ctx.beginPath();
      if (sweep >= 359.999) ctx.arc(center.x, center.y, Math.max(0.5, entity.radius * scale), 0, Math.PI * 2);
      else ctx.arc(center.x, center.y, Math.max(0.5, entity.radius * scale), start, end, true);
      ctx.stroke();
      break;
    }
    case 'ellipse': {
      const samples = ellipsePolyline(entity, 72).map(toScreen);
      if (samples.length === 0) break;
      ctx.beginPath();
      ctx.moveTo(samples[0].x, samples[0].y);
      for (let index = 1; index < samples.length; index += 1) ctx.lineTo(samples[index].x, samples[index].y);
      ctx.stroke();
      break;
    }
    case 'spline': {
      const samples = splinePoints(entity).map(toScreen);
      if (samples.length === 0) break;
      ctx.beginPath();
      ctx.moveTo(samples[0].x, samples[0].y);
      for (let index = 1; index < samples.length; index += 1) ctx.lineTo(samples[index].x, samples[index].y);
      if (entity.closed) ctx.closePath();
      ctx.stroke();
      break;
    }
    case 'text': {
      const position = toScreen(entity.position);
      ctx.translate(position.x, position.y);
      ctx.rotate(-((entity.rotationDeg ?? 0) * Math.PI) / 180);
      ctx.font = `${Math.max(8, Math.min(240, entity.height * scale))}px ui-monospace, SFMono-Regular, Menlo, monospace`;
      ctx.textBaseline = 'alphabetic';
      ctx.fillText(entity.value, 0, 0);
      break;
    }
    case 'dimension':
      ctx.lineWidth = Math.max(1, width * 0.75);
      drawDimension(ctx, entity, toScreen);
      break;
    case 'insert':
      break;
  }
  ctx.restore();
}

function paintCanvas(
  canvas: HTMLCanvasElement,
  doc: CadSketchDocument,
  selectedIds: string[],
  view: ViewState,
  size: { width: number; height: number },
  draft: DraftState,
  pointerWorld: Point | null,
  tool: Tool,
  snapCandidate: SnapResult | null,
) {
  const dpr = Math.min(3, Math.max(1, window.devicePixelRatio || 1));
  const pixelWidth = Math.max(1, Math.round(size.width * dpr));
  const pixelHeight = Math.max(1, Math.round(size.height * dpr));
  if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
  if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, size.width, size.height);
  ctx.fillStyle = '#07101d';
  ctx.fillRect(0, 0, size.width, size.height);

  const toScreen = toScreenFactory(view, size);
  const left = view.cx - size.width / 2 / view.scale;
  const right = view.cx + size.width / 2 / view.scale;
  const bottom = view.cy - size.height / 2 / view.scale;
  const top = view.cy + size.height / 2 / view.scale;

  const targetWorld = 70 / view.scale;
  const magnitude = 10 ** Math.floor(Math.log10(Math.max(targetWorld, 1e-9)));
  const majorSpacing = [1, 2, 5, 10].map((value) => value * magnitude).find((value) => value >= targetWorld) ?? 10 * magnitude;
  const minorSpacing = majorSpacing / 5;

  const drawGridLines = (spacing: number, color: string, lineWidth: number) => {
    const xStart = Math.floor(left / spacing);
    const xEnd = Math.ceil(right / spacing);
    const yStart = Math.floor(bottom / spacing);
    const yEnd = Math.ceil(top / spacing);
    if (xEnd - xStart > 2000 || yEnd - yStart > 2000) return;
    ctx.strokeStyle = color;
    ctx.lineWidth = lineWidth;
    ctx.beginPath();
    for (let index = xStart; index <= xEnd; index += 1) {
      const x = size.width / 2 + (index * spacing - view.cx) * view.scale;
      ctx.moveTo(x, 0);
      ctx.lineTo(x, size.height);
    }
    for (let index = yStart; index <= yEnd; index += 1) {
      const y = size.height / 2 - (index * spacing - view.cy) * view.scale;
      ctx.moveTo(0, y);
      ctx.lineTo(size.width, y);
    }
    ctx.stroke();
  };

  if (minorSpacing * view.scale >= 7) drawGridLines(minorSpacing, 'rgba(0, 212, 255, 0.055)', 1);
  drawGridLines(majorSpacing, 'rgba(0, 212, 255, 0.11)', 1);

  // Axes through the world origin.
  const origin = toScreen({ x: 0, y: 0 });
  ctx.strokeStyle = 'rgba(0, 212, 255, 0.32)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, origin.y);
  ctx.lineTo(size.width, origin.y);
  ctx.moveTo(origin.x, 0);
  ctx.lineTo(origin.x, size.height);
  ctx.stroke();

  const selected = new Set(selectedIds);
  for (const layer of doc.layers) {
    if (!layer.visible) continue;
    for (const entity of doc.entities) {
      if (entity.layer !== layer.id) continue;
      const isSelected = selected.has(entity.id);
      const color = isSelected ? '#00ff88' : (entity.color ?? layer.color);
      const width = isSelected ? 2.8 : 1.6;
      if (layer.locked) ctx.setLineDash([5, 4]);
      if (entity.type === 'insert') {
        const children = insertWorldEntities(doc, entity, { colorOverride: entity.color });
        for (const child of children) {
          drawEntity(ctx, child, isSelected ? '#00ff88' : (child.color ?? entity.color ?? layer.color), width, toScreen, view.scale);
        }
        if (isSelected) {
          const marker = toScreen(entity.position);
          ctx.save();
          ctx.setLineDash([]);
          ctx.strokeStyle = '#00ff88';
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.arc(marker.x, marker.y, 5, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        }
      } else {
        drawEntity(ctx, entity, color, width, toScreen, view.scale);
      }
      ctx.setLineDash([]);
    }
  }

  // Draft preview and pointer crosshair.
  if (pointerWorld) {
    ctx.strokeStyle = '#ffd27a';
    ctx.fillStyle = '#ffd27a';
    ctx.lineWidth = 1.4;
    ctx.setLineDash([6, 4]);
    const points = draft.points;
    if (points.length > 0) {
      const first = toScreen(points[0]);
      const pointer = toScreen(pointerWorld);
      if (tool === 'line' || tool === 'dimension') {
        ctx.beginPath();
        ctx.moveTo(first.x, first.y);
        ctx.lineTo(pointer.x, pointer.y);
        ctx.stroke();
      } else if (tool === 'rectangle') {
        const a = toScreen({ x: Math.min(points[0].x, pointerWorld.x), y: Math.min(points[0].y, pointerWorld.y) });
        const b = toScreen({ x: Math.max(points[0].x, pointerWorld.x), y: Math.max(points[0].y, pointerWorld.y) });
        ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
      } else if (tool === 'circle') {
        const radius = Math.hypot(pointerWorld.x - points[0].x, pointerWorld.y - points[0].y) * view.scale;
        ctx.beginPath();
        ctx.arc(first.x, first.y, Math.max(0.5, radius), 0, Math.PI * 2);
        ctx.stroke();
      } else if (tool === 'arc' && points.length === 1) {
        const radius = Math.hypot(pointerWorld.x - points[0].x, pointerWorld.y - points[0].y) * view.scale;
        ctx.beginPath();
        ctx.arc(first.x, first.y, Math.max(0.5, radius), 0, Math.PI * 2);
        ctx.stroke();
      } else if (tool === 'arc' && points.length >= 2) {
        const [center, startPoint] = points;
        const radius = Math.hypot(startPoint.x - center.x, startPoint.y - center.y);
        const startAngle = Math.atan2(startPoint.y - center.y, startPoint.x - center.x);
        const endAngle = Math.atan2(pointerWorld.y - center.y, pointerWorld.x - center.x);
        const screenCenter = toScreen(center);
        ctx.beginPath();
        ctx.arc(screenCenter.x, screenCenter.y, Math.max(0.5, radius * view.scale), -startAngle, -endAngle, true);
        ctx.stroke();
      } else if (tool === 'ellipse' && points.length === 1) {
        const radius = Math.hypot(pointerWorld.x - points[0].x, pointerWorld.y - points[0].y) * view.scale;
        ctx.beginPath();
        ctx.arc(first.x, first.y, Math.max(0.5, radius), 0, Math.PI * 2);
        ctx.stroke();
      } else if (tool === 'ellipse' && points.length >= 2) {
        const [center, majorPoint] = points;
        const radiusX = Math.hypot(majorPoint.x - center.x, majorPoint.y - center.y);
        if (radiusX > 0) {
          const ux = (majorPoint.x - center.x) / radiusX;
          const uy = (majorPoint.y - center.y) / radiusX;
          const radiusY = Math.abs((pointerWorld.x - center.x) * -uy + (pointerWorld.y - center.y) * ux);
          const rotationDeg = (Math.atan2(majorPoint.y - center.y, majorPoint.x - center.x) * 180) / Math.PI;
          const sample = sampleEllipse(center, radiusX, Math.max(radiusY, 1e-6), rotationDeg, 48).map(toScreen);
          ctx.beginPath();
          ctx.moveTo(sample[0].x, sample[0].y);
          for (let index = 1; index < sample.length; index += 1) ctx.lineTo(sample[index].x, sample[index].y);
          ctx.stroke();
        }
      } else if (tool === 'polyline') {
        ctx.beginPath();
        ctx.moveTo(first.x, first.y);
        for (let index = 1; index < points.length; index += 1) {
          const p = toScreen(points[index]);
          ctx.lineTo(p.x, p.y);
        }
        ctx.lineTo(pointer.x, pointer.y);
        ctx.stroke();
      } else if (tool === 'spline') {
        const sample = sampleSpline([...points, pointerWorld], false, 8).map(toScreen);
        if (sample.length > 0) {
          ctx.beginPath();
          ctx.moveTo(sample[0].x, sample[0].y);
          for (let index = 1; index < sample.length; index += 1) ctx.lineTo(sample[index].x, sample[index].y);
          ctx.stroke();
        }
      }
    }
    for (const point of points) {
      const p = toScreen(point);
      ctx.beginPath();
      ctx.arc(p.x, p.y, 3, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.setLineDash([]);
  }

  // Object snap marker.
  if (snapCandidate) {
    const s = toScreen(snapCandidate.point);
    ctx.save();
    ctx.setLineDash([]);
    ctx.strokeStyle = '#ffd27a';
    ctx.fillStyle = 'rgba(255,210,122,0.16)';
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    if (snapCandidate.kind === 'center') {
      ctx.arc(s.x, s.y, 7, 0, Math.PI * 2);
    } else if (snapCandidate.kind === 'intersection') {
      ctx.moveTo(s.x - 7, s.y);
      ctx.lineTo(s.x, s.y - 7);
      ctx.lineTo(s.x + 7, s.y);
      ctx.lineTo(s.x, s.y + 7);
      ctx.closePath();
    } else if (snapCandidate.kind === 'midpoint') {
      ctx.moveTo(s.x, s.y - 7);
      ctx.lineTo(s.x + 7, s.y + 6);
      ctx.lineTo(s.x - 7, s.y + 6);
      ctx.closePath();
    } else {
      ctx.rect(s.x - 6, s.y - 6, 12, 12);
    }
    ctx.fill();
    ctx.stroke();
    ctx.font = '10px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.fillStyle = '#ffd27a';
    ctx.fillText(snapCandidate.kind, s.x + 10, s.y - 10);
    ctx.restore();
  }

  if (doc.entities.length === 0 && draft.points.length === 0) {
    ctx.fillStyle = '#5b6580';
    ctx.font = '13px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'center';
    ctx.fillText('Select a drawing tool or run a prompt to begin.', size.width / 2, size.height / 2);
    ctx.textAlign = 'start';
  }
}

function formatBounds(bounds: Bounds | null): string {
  if (!bounds) return 'no entities';
  return `X ${formatNumber(bounds.minX, 1)}…${formatNumber(bounds.maxX, 1)} · Y ${formatNumber(bounds.minY, 1)}…${formatNumber(bounds.maxY, 1)} mm`;
}

function toolStatus(tool: Tool, draft: DraftState): string {
  switch (tool) {
    case 'select':
      return 'Click an entity to select it. Drag a selected entity to move it. Pan with Space and drag or the middle mouse button.';
    case 'pan':
      return 'Drag the canvas to pan. Use the mouse wheel to zoom.';
    case 'line':
      return draft.points.length === 0 ? 'Line: click the start point.' : 'Line: click the end point. Esc cancels.';
    case 'polyline':
      return draft.points.length === 0
        ? 'Polyline: click points. Double-click or press Enter to finish. Esc cancels.'
        : `Polyline: ${draft.points.length} point(s). Double-click or press Enter to finish.`;
    case 'rectangle':
      return draft.points.length === 0 ? 'Rectangle: click the first corner.' : 'Rectangle: click the opposite corner. Esc cancels.';
    case 'circle':
      return draft.points.length === 0 ? 'Circle: click the center.' : 'Circle: click a point on the circle. Esc cancels.';
    case 'arc':
      return draft.points.length === 0
        ? 'Arc: click the center.'
        : draft.points.length === 1
          ? 'Arc: click the start point.'
          : 'Arc: click the end point. Esc cancels.';
    case 'ellipse':
      return draft.points.length === 0
        ? 'Ellipse: click the center.'
        : draft.points.length === 1
          ? 'Ellipse: click the end of the major axis.'
          : 'Ellipse: click a point off the major axis to set the minor radius. Esc cancels.';
    case 'spline':
      return draft.points.length === 0
        ? 'Spline: click interpolation points. Double-click or press Enter to finish. Esc cancels.'
        : `Spline: ${draft.points.length} point(s). Double-click or press Enter to finish.`;
    case 'text':
      return 'Text: click the placement point. Set the value and height in the side panel.';
    case 'dimension':
      return draft.points.length === 0 ? 'Dimension: click the start point.' : 'Dimension: click the end point. Esc cancels.';
  }
}

function summarizeReply(reply: CadStudioReply): string {
  if (!reply.ok) return reply.error ?? reply.code ?? 'Rejected';
  const result = reply.result ?? {};
  if (typeof result.hint === 'string') return result.hint;
  if (typeof result.filename === 'string') return `${result.filename} (${String(result.bytes ?? 0)} chars)`;
  if (typeof result.applied === 'number') {
    const evidence = isRecord(result.evidence)
      ? Object.entries(result.evidence).map(([key, value]) => `${key}=${String(value)}`).join(', ')
      : '';
    return `applied ${result.applied} operation(s)${evidence ? ` · ${evidence}` : ''}`;
  }
  if (typeof result.entityId === 'string') return `created ${result.entityId}`;
  if (typeof result.layerId === 'string') return `layer ${result.layerId}`;
  if (typeof result.changed === 'number') return `changed ${result.changed} entity(ies)`;
  if (typeof result.deletedCount === 'number') return `deleted ${result.deletedCount} entity(ies)`;
  if (result.imported) return `imported ${String(result.entityCount ?? 0)} entities`;
  if (result.undone) return 'undone';
  if (result.redone) return 'redone';
  return `revision ${reply.state?.revision ?? '?'}`;
}

export const CADStudioPanel: React.FC = () => {
  const sessionRef = useRef<CadStudioSession | null>(null);
  if (!sessionRef.current) sessionRef.current = createCadStudioSession();
  const [sketchDoc, setSketchDoc] = useState<CadSketchDocument>(sessionRef.current.state.document);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [tool, setTool] = useState<Tool>('select');
  const [activeLayerId, setActiveLayerId] = useState<string>(sessionRef.current.state.document.layers[0].id);
  const [draft, setDraft] = useState<DraftState>({ points: [] });
  const [snap, setSnap] = useState(true);
  const [objectSnap, setObjectSnap] = useState(true);
  const [snapCandidate, setSnapCandidate] = useState<SnapResult | null>(null);
  const [gridSize, setGridSize] = useState(10);
  const [view, setView] = useState<ViewState>({ cx: 100, cy: 50, scale: 2 });
  const [size, setSize] = useState({ width: 800, height: 480 });
  const [pointerWorld, setPointerWorld] = useState<Point | null>(null);
  const [newLayerName, setNewLayerName] = useState('');
  const [newLayerColor, setNewLayerColor] = useState('#ffaa00');
  const [newBlockName, setNewBlockName] = useState('');
  const [selectedBlockId, setSelectedBlockId] = useState('');
  const [textValue, setTextValue] = useState('NOTE');
  const [textHeight, setTextHeight] = useState(5);
  const [dimensionOffset, setDimensionOffset] = useState(10);
  const [commandText, setCommandText] = useState('{"op":"state"}');
  const [promptText, setPromptText] = useState('');
  const [commandLog, setCommandLog] = useState<CommandLogEntry[]>([]);
  const [status, setStatus] = useState('Ready. Select a tool, draw on the canvas, or run a prompt.');
  const [hydrated, setHydrated] = useState(false);
  const publishedSketchRef = useRef<string | null>(null);

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const docRef = useRef(sketchDoc);
  const selectedIdsRef = useRef<string[]>(selectedIds);
  const toolRef = useRef<Tool>(tool);
  const draftRef = useRef<DraftState>(draft);
  const viewRef = useRef<ViewState>(view);
  const sizeRef = useRef(size);
  const activeLayerRef = useRef<string>(activeLayerId);
  const snapRef = useRef(snap);
  const gridSizeRef = useRef(gridSize);
  const spaceRef = useRef(false);
  const panRef = useRef<{ startX: number; startY: number; view: ViewState } | null>(null);
  const dragRef = useRef<{ id: string; startWorld: Point } | null>(null);
  const requestCounterRef = useRef(0);
  const hostCounterRef = useRef(0);
  const logCounterRef = useRef(0);
  const fitDocumentRef = useRef<(doc: CadSketchDocument) => void>(() => {});
  const runRequestRef = useRef<(request: unknown) => CadStudioReply>(() => ({
    ok: false, status: 'rejected', error: 'CAD Studio is not ready.', state: sketchDoc,
  }));
  const runOperationRef = useRef<(fields: Record<string, unknown>, title?: string) => CadStudioReply>(() => ({
    ok: false, status: 'rejected', error: 'CAD Studio is not ready.', state: sketchDoc,
  }));

  docRef.current = sketchDoc;
  selectedIdsRef.current = selectedIds;
  toolRef.current = tool;
  draftRef.current = draft;
  viewRef.current = view;
  sizeRef.current = size;
  activeLayerRef.current = activeLayerId;
  snapRef.current = snap;
  gridSizeRef.current = gridSize;

  const layers = sketchDoc.layers;
  const blocks = sketchDoc.blocks ?? [];
  const chosenBlockId = blocks.some((block) => block.id === selectedBlockId) ? selectedBlockId : (blocks[0]?.id ?? '');
  const selectedLayerId = layers.some((layer) => layer.id === activeLayerId) ? activeLayerId : layers[0].id;
  activeLayerRef.current = selectedLayerId;

  const selectedEntity = useMemo(
    () => (selectedIds.length === 1 ? sketchDoc.entities.find((entity) => entity.id === selectedIds[0]) : undefined),
    [selectedIds, sketchDoc],
  );
  const selectedMeasure = useMemo(() => (selectedEntity ? measureEntity(selectedEntity, sketchDoc) : null), [selectedEntity, sketchDoc]);
  const documentMeasure = useMemo(() => documentBounds(sketchDoc), [sketchDoc]);
  const selectedLayer = selectedEntity
    ? sketchDoc.layers.find((layer) => layer.id === selectedEntity.layer)
    : undefined;

  const nextRequestId = (prefix = 'studio') => {
    requestCounterRef.current += 1;
    return `${prefix}-${requestCounterRef.current}`;
  };

  const updateView = (next: ViewState) => {
    viewRef.current = next;
    setView(next);
  };

  const pushLog = (ok: boolean, title: string, detail: string) => {
    logCounterRef.current += 1;
    const entry: CommandLogEntry = { id: logCounterRef.current, ok, title, detail };
    setCommandLog((previous) => [entry, ...previous].slice(0, 40));
  };

  const applyRequest = (request: unknown): CadStudioReply => {
    const session = sessionRef.current;
    if (!session) {
      return { ok: false, status: 'failed', error: 'CAD Studio session is unavailable.' };
    }
    const reply = dispatchCadStudioRequest(session, request);
    const nextDoc = reply.state ?? session.state.document;
    docRef.current = nextDoc;
    setSketchDoc(nextDoc);
    if (reply.ok) {
      const result = reply.result;
      let nextSelected = selectedIdsRef.current.filter((id) => nextDoc.entities.some((entity) => entity.id === id));
      if (result && typeof result.entityId === 'string') {
        nextSelected = [result.entityId];
      } else if (result && Array.isArray(result.entityIds)) {
        const valid = result.entityIds.filter(
          (id): id is string => typeof id === 'string' && nextDoc.entities.some((entity) => entity.id === id),
        );
        if (valid.length > 0) nextSelected = valid;
      }
      selectedIdsRef.current = nextSelected;
      setSelectedIds(nextSelected);
    }
    return reply;
  };
  runRequestRef.current = applyRequest;

  const runOperation = (fields: Record<string, unknown>, title?: string): CadStudioReply => {
    const request = { ...fields, request_id: nextRequestId() };
    const name = typeof fields.op === 'string' ? fields.op : 'operation';
    const reply = applyRequest(request);
    const detail = summarizeReply(reply);
    pushLog(reply.ok, title ?? name, detail);
    setStatus(reply.ok ? `${title ?? name}: ${detail}` : `Rejected: ${detail}`);
    return reply;
  };
  runOperationRef.current = runOperation;

  const fitDocument = (doc: CadSketchDocument) => {
    const box = documentBounds(doc);
    const currentSize = sizeRef.current;
    if (!box) {
      updateView({ cx: 0, cy: 0, scale: 2 });
      return;
    }
    const width = Math.max(1, box.maxX - box.minX);
    const height = Math.max(1, box.maxY - box.minY);
    const scale = Math.min(200, Math.max(0.02, Math.min((currentSize.width - 70) / width, (currentSize.height - 70) / height)));
    updateView({
      cx: (box.minX + box.maxX) / 2,
      cy: (box.minY + box.maxY) / 2,
      scale,
    });
  };
  fitDocumentRef.current = fitDocument;

  const snapPoint = (point: Point): Point => {
    if (!snapRef.current) return point;
    const step = gridSizeRef.current;
    return { x: Math.round(point.x / step) * step, y: Math.round(point.y / step) * step };
  };

  const resolveSnap = (raw: Point): { point: Point; candidate: SnapResult | null } => {
    if (objectSnap) {
      const candidate = findSnap(docRef.current, raw, {
        tolerance: 10 / viewRef.current.scale,
        modes: DEFAULT_SNAP_MODES,
      });
      if (candidate) return { point: candidate.point, candidate };
    }
    return { point: snapPoint(raw), candidate: null };
  };

  const eventToWorld = (event: React.PointerEvent<HTMLCanvasElement>): Point => {
    const rect = event.currentTarget.getBoundingClientRect();
    const sx = event.clientX - rect.left;
    const sy = event.clientY - rect.top;
    const current = viewRef.current;
    return {
      x: current.cx + (sx - rect.width / 2) / current.scale,
      y: current.cy - (sy - rect.height / 2) / current.scale,
    };
  };

  const finishPolyline = () => {
    const points = draftRef.current.points;
    if (points.length < 2) {
      setStatus('Polyline needs at least two points.');
      return;
    }
    const reply = runOperationRef.current({ op: 'add_polyline', layer: activeLayerRef.current, points, closed: false }, 'polyline');
    if (reply.ok) setDraft({ points: [] });
  };

  const finishSpline = () => {
    const points = draftRef.current.points;
    if (points.length < 2) {
      setStatus('Spline needs at least two points.');
      return;
    }
    const reply = runOperationRef.current({ op: 'add_spline', layer: activeLayerRef.current, points, closed: false }, 'spline');
    if (reply.ok) setDraft({ points: [] });
  };

  const deleteSelection = () => {
    const ids = selectedIdsRef.current;
    if (ids.length === 0) {
      setStatus('Select an entity first.');
      return;
    }
    runOperationRef.current({ op: 'delete', ids }, 'delete');
  };

  // Resize observer keeps the canvas crisp and fitted to its container.
  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;
    const update = () => {
      const rect = element.getBoundingClientRect();
      const width = Math.max(220, Math.round(rect.width));
      const height = Math.max(280, Math.round(rect.height));
      setSize((previous) => (previous.width === width && previous.height === height ? previous : { width, height }));
    };
    update();
    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(update);
      observer.observe(element);
      return () => observer.disconnect();
    }
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);

  // Load a saved local sketch once on mount. Corrupt saved data is ignored.
  // Autosave waits for this attempt so the empty initial document cannot
  // overwrite a saved sketch, including under React StrictMode double effects.
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(CAD_SKETCH_STORAGE_KEY);
      if (saved) {
        const validation = validateSketchDocument(JSON.parse(saved));
        if (validation.ok) {
          const session = createCadStudioSession(validation.document);
          sessionRef.current = session;
          docRef.current = validation.document;
          setSketchDoc(validation.document);
          setActiveLayerId(validation.document.layers[0].id);
          setSelectedIds([]);
          selectedIdsRef.current = [];
          setStatus(`Loaded saved sketch (${validation.document.entities.length} entities).`);
          window.requestAnimationFrame(() => fitDocumentRef.current(validation.document));
        }
      }
    } catch {
      // Ignore unavailable storage or corrupt saved data.
    } finally {
      setHydrated(true);
    }
  }, []);

  // Autosave and publish the latest sketch JSON for other panels.
  useEffect(() => {
    if (!hydrated) return;
    try {
      const json = JSON.stringify(sketchDoc);
      window.localStorage.setItem(CAD_SKETCH_STORAGE_KEY, json);
      window.localStorage.setItem(LATEST_SKETCH_KEY, json);
      const shouldPublish = shouldPublishSketchChange(publishedSketchRef.current, json);
      publishedSketchRef.current = json;
      if (shouldPublish) {
        window.dispatchEvent(new CustomEvent('aeroforge-cad-sketch-change', { detail: json }));
      }
    } catch {
      // Storage can be full or blocked; drafting still works in memory.
    }
  }, [sketchDoc, hydrated]);

  // Host-page automation API for agents, LLMs, and browser tests.
  useEffect(() => {
    if (typeof window === 'undefined') return;
    let resolveReady: (api: CadStudioHostApi) => void = () => {};
    const ready = new Promise<CadStudioHostApi>((resolve) => { resolveReady = resolve; });
    const externalId = () => {
      hostCounterRef.current += 1;
      return `studio-host-${hostCounterRef.current}`;
    };
    const request = (payload: unknown): CadStudioReply => {
      if (isRecord(payload)) {
        const hasId = typeof payload.request_id === 'string' && payload.request_id.trim().length > 0;
        return runRequestRef.current(hasId ? payload : { ...payload, request_id: externalId() });
      }
      return runRequestRef.current(payload);
    };
    const api: CadStudioHostApi = {
      ready,
      request,
      state: () => sessionRef.current?.state.document ?? createSketchDocument(),
      'export': (format) => request({ op: 'export', format }),
      load: (jsonString) => request({ op: 'load', json: jsonString }),
    };
    window.aeroforgeCadStudio = api;
    resolveReady(api);
    window.dispatchEvent(new Event('aeroforge-cad-studio-ready'));
    return () => {
      if (window.aeroforgeCadStudio === api) delete window.aeroforgeCadStudio;
    };
  }, []);

  // Keyboard shortcuts and pan-with-space.
  useEffect(() => {
    const isTyping = (target: EventTarget | null): boolean => {
      if (!(target instanceof HTMLElement)) return false;
      return target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable;
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code === 'Space' && !isTyping(event.target)) spaceRef.current = true;
      if (isTyping(event.target)) return;
      if (event.key === 'Escape') {
        setDraft({ points: [] });
        setPointerWorld(null);
        setSelectedIds([]);
        selectedIdsRef.current = [];
        setStatus('Cancelled the current tool.');
        return;
      }
      if ((event.key === 'Delete' || event.key === 'Backspace') && selectedIdsRef.current.length > 0) {
        event.preventDefault();
        deleteSelection();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        runOperationRef.current({ op: event.shiftKey ? 'redo' : 'undo' }, event.shiftKey ? 'redo' : 'undo');
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y') {
        event.preventDefault();
        runOperationRef.current({ op: 'redo' }, 'redo');
        return;
      }
      if (event.key === 'Enter' && (toolRef.current === 'polyline' || toolRef.current === 'spline')) {
        event.preventDefault();
        if (toolRef.current === 'spline') finishSpline();
        else finishPolyline();
      }
    };
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code === 'Space') spaceRef.current = false;
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
    };
  }, []);

  // Mouse wheel zoom anchored at the pointer.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const sx = event.clientX - rect.left;
      const sy = event.clientY - rect.top;
      const current = viewRef.current;
      const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12;
      const nextScale = Math.min(400, Math.max(0.01, current.scale * factor));
      const worldX = current.cx + (sx - rect.width / 2) / current.scale;
      const worldY = current.cy - (sy - rect.height / 2) / current.scale;
      updateView({
        cx: worldX - (sx - rect.width / 2) / nextScale,
        cy: worldY + (sy - rect.height / 2) / nextScale,
        scale: nextScale,
      });
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, []);

  // Canvas painting.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    paintCanvas(canvas, sketchDoc, selectedIds, view, size, draft, pointerWorld, tool, snapCandidate);
  }, [sketchDoc, selectedIds, view, size, draft, pointerWorld, tool, snapCandidate]);

  const handlePointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = event.currentTarget;
    if (event.button === 1 || tool === 'pan' || spaceRef.current) {
      event.preventDefault();
      panRef.current = { startX: event.clientX, startY: event.clientY, view: viewRef.current };
      canvas.setPointerCapture(event.pointerId);
      return;
    }
    if (event.button !== 0) return;
    const raw = eventToWorld(event);
    const resolved = resolveSnap(raw);
    const point = resolved.point;
    setSnapCandidate(resolved.candidate);

    if (tool === 'select') {
      const hit = findEntityAt(docRef.current, raw, 10 / viewRef.current.scale);
      if (hit) {
        selectedIdsRef.current = [hit.id];
        setSelectedIds([hit.id]);
        dragRef.current = { id: hit.id, startWorld: raw };
        canvas.setPointerCapture(event.pointerId);
      } else {
        selectedIdsRef.current = [];
        setSelectedIds([]);
        dragRef.current = null;
      }
      return;
    }

    const current = draftRef.current.points;
    if (tool === 'line') {
      if (current.length === 0) {
        setDraft({ points: [point] });
      } else {
        if (samePoint(current[0], point)) {
          setStatus('Line needs two different points.');
          return;
        }
        runOperation({ op: 'add_line', layer: selectedLayerId, p1: current[0], p2: point }, 'line');
        setDraft({ points: [] });
      }
      return;
    }
    if (tool === 'rectangle') {
      if (current.length === 0) {
        setDraft({ points: [point] });
      } else {
        const origin = { x: Math.min(current[0].x, point.x), y: Math.min(current[0].y, point.y) };
        const width = Math.abs(point.x - current[0].x);
        const height = Math.abs(point.y - current[0].y);
        if (width <= 0 || height <= 0) {
          setStatus('Rectangle needs two different corners.');
          return;
        }
        runOperation({ op: 'add_rectangle', layer: selectedLayerId, origin, width, height }, 'rectangle');
        setDraft({ points: [] });
      }
      return;
    }
    if (tool === 'circle') {
      if (current.length === 0) {
        setDraft({ points: [point] });
      } else {
        const radius = Math.hypot(point.x - current[0].x, point.y - current[0].y);
        if (!(radius > 0)) {
          setStatus('Circle radius must be greater than zero.');
          return;
        }
        runOperation({ op: 'add_circle', layer: selectedLayerId, center: current[0], radius }, 'circle');
        setDraft({ points: [] });
      }
      return;
    }
    if (tool === 'polyline') {
      if (current.length > 0 && samePoint(current[current.length - 1], point)) return;
      setDraft({ points: [...current, point] });
      return;
    }
    if (tool === 'arc') {
      if (current.length === 0) {
        setDraft({ points: [point] });
      } else if (current.length === 1) {
        if (samePoint(current[0], point)) {
          setStatus('Arc start point must differ from the center.');
          return;
        }
        setDraft({ points: [current[0], point] });
      } else {
        const [center, startPoint] = current;
        const radius = Math.hypot(startPoint.x - center.x, startPoint.y - center.y);
        const startAngleDeg = (Math.atan2(startPoint.y - center.y, startPoint.x - center.x) * 180) / Math.PI;
        const endAngleDeg = (Math.atan2(point.y - center.y, point.x - center.x) * 180) / Math.PI;
        if (!(radius > 0)) {
          setStatus('Arc radius must be greater than zero.');
          return;
        }
        runOperation({ op: 'add_arc', layer: selectedLayerId, center, radius, startAngleDeg, endAngleDeg }, 'arc');
        setDraft({ points: [] });
      }
      return;
    }
    if (tool === 'ellipse') {
      if (current.length === 0) {
        setDraft({ points: [point] });
      } else if (current.length === 1) {
        if (samePoint(current[0], point)) {
          setStatus('Ellipse major radius must be greater than zero.');
          return;
        }
        setDraft({ points: [current[0], point] });
      } else {
        const [center, majorPoint] = current;
        const radiusX = Math.hypot(majorPoint.x - center.x, majorPoint.y - center.y);
        if (!(radiusX > 0)) {
          setStatus('Ellipse major radius must be greater than zero.');
          return;
        }
        const ux = (majorPoint.x - center.x) / radiusX;
        const uy = (majorPoint.y - center.y) / radiusX;
        const radiusY = Math.abs((point.x - center.x) * -uy + (point.y - center.y) * ux);
        if (!(radiusY > 0)) {
          setStatus('Ellipse minor radius must be greater than zero; click off the major axis.');
          return;
        }
        const rotationDeg = (Math.atan2(majorPoint.y - center.y, majorPoint.x - center.x) * 180) / Math.PI;
        runOperation({ op: 'add_ellipse', layer: selectedLayerId, center, radiusX, radiusY, rotationDeg }, 'ellipse');
        setDraft({ points: [] });
      }
      return;
    }
    if (tool === 'spline') {
      if (current.length > 0 && samePoint(current[current.length - 1], point)) return;
      setDraft({ points: [...current, point] });
      return;
    }
    if (tool === 'text') {
      const value = textValue.trim();
      if (!value) {
        setStatus('Enter text in the side panel before placing it.');
        return;
      }
      if (!(textHeight > 0)) {
        setStatus('Text height must be greater than zero.');
        return;
      }
      runOperation({ op: 'add_text', layer: selectedLayerId, position: point, value, height: textHeight }, 'text');
      return;
    }
    if (tool === 'dimension') {
      if (current.length === 0) {
        setDraft({ points: [point] });
      } else {
        if (samePoint(current[0], point)) {
          setStatus('Dimension endpoints must differ.');
          return;
        }
        runOperation({ op: 'add_dimension', layer: selectedLayerId, start: current[0], end: point, offset: dimensionOffset }, 'dimension');
        setDraft({ points: [] });
      }
    }
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (panRef.current) {
      const pan = panRef.current;
      updateView({
        ...pan.view,
        cx: pan.view.cx - (event.clientX - pan.startX) / pan.view.scale,
        cy: pan.view.cy + (event.clientY - pan.startY) / pan.view.scale,
      });
      return;
    }
    const raw = eventToWorld(event);
    const resolved = resolveSnap(raw);
    setSnapCandidate(resolved.candidate);
    setPointerWorld(resolved.point);
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = event.currentTarget;
    try {
      canvas.releasePointerCapture(event.pointerId);
    } catch {
      // Ignore when the pointer was not captured.
    }
    if (panRef.current) {
      panRef.current = null;
      return;
    }
    if (dragRef.current) {
      const drag = dragRef.current;
      dragRef.current = null;
      const raw = eventToWorld(event);
      let dx = raw.x - drag.startWorld.x;
      let dy = raw.y - drag.startWorld.y;
      if (snapRef.current) {
        const step = gridSizeRef.current;
        dx = Math.round(dx / step) * step;
        dy = Math.round(dy / step) * step;
      }
      if (Math.abs(dx) > 1e-6 || Math.abs(dy) > 1e-6) {
        runOperation({ op: 'move', ids: [drag.id], dx, dy }, 'move');
      }
    }
  };

  const handleDoubleClick = (event: React.MouseEvent<HTMLCanvasElement>) => {
    if (tool !== 'polyline' && tool !== 'spline') return;
    event.preventDefault();
    if (tool === 'spline') finishSpline();
    else finishPolyline();
  };

  const handleRunCommand = () => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(commandText);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      pushLog(false, 'command', `Invalid JSON: ${message}`);
      setStatus(`Rejected: Invalid JSON: ${message}`);
      return;
    }
    if (!isRecord(parsed)) {
      pushLog(false, 'command', 'Command must be a JSON object with an op field.');
      setStatus('Rejected: Command must be a JSON object.');
      return;
    }
    const request = typeof parsed.request_id === 'string' && parsed.request_id.trim()
      ? parsed
      : { ...parsed, request_id: nextRequestId() };
    const op = typeof parsed.op === 'string' ? parsed.op : 'command';
    const reply = applyRequest(request);
    const detail = summarizeReply(reply);
    pushLog(reply.ok, op, detail);
    setStatus(reply.ok ? `${op}: ${detail}` : `Rejected: ${detail}`);
  };

  const handleRunPrompt = () => {
    if (!promptText.trim()) {
      setStatus('Enter a prompt such as "rectangle 120 x 80 at 0, 0".');
      return;
    }
    const reply = runOperation(
      { op: 'prompt', prompt: promptText, selected_ids: selectedIdsRef.current },
      'prompt',
    );
    if (reply.ok && reply.result && typeof reply.result.applied === 'number' && reply.result.applied > 0) {
      setDraft({ points: [] });
    }
  };

  const handleExport = (format: CadStudioExportFormat) => {
    const reply = applyRequest({ request_id: nextRequestId(), op: 'export', format });
    if (!reply.ok) {
      const detail = summarizeReply(reply);
      pushLog(false, `export ${format}`, detail);
      setStatus(`Rejected: ${detail}`);
      return;
    }
    const result = reply.result;
    const content = isRecord(result) && typeof result.content === 'string' ? result.content : '';
    const filename = isRecord(result) && typeof result.filename === 'string' ? result.filename : `sketch.${format}`;
    const mediaType = isRecord(result) && typeof result.media_type === 'string' ? result.media_type : 'text/plain';
    try {
      const blob = new Blob([content], { type: `${mediaType};charset=utf-8` });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = filename;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch {
      // A headless test environment may not implement object URLs; the reply is still returned.
    }
    pushLog(true, `export ${format}`, `${filename} · ${String(content.length)} chars`);
    setStatus(`Exported ${filename} (${content.length} characters).`);
  };

  const handleImportFile = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    try {
      const text = await file.text();
      const isDxf = file.name.toLowerCase().endsWith('.dxf');
      const reply = applyRequest({
        request_id: nextRequestId(),
        op: isDxf ? 'import_dxf' : 'import_json',
        ...(isDxf ? { dxf: text } : { document: text }),
      });
      const detail = summarizeReply(reply);
      pushLog(reply.ok, isDxf ? 'import DXF' : 'import JSON', detail);
      if (reply.ok) {
        setDraft({ points: [] });
        setSelectedIds([]);
        selectedIdsRef.current = [];
        setStatus(`Imported ${file.name} · ${detail}`);
        if (reply.state) {
          window.requestAnimationFrame(() => fitDocumentRef.current(reply.state as CadSketchDocument));
        }
      } else {
        setStatus(`Rejected import: ${detail}`);
      }
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      pushLog(false, 'import', detail);
      setStatus(`Import failed: ${detail}`);
    }
  };

  const handleAddLayer = () => {
    const name = newLayerName.trim();
    if (!name) {
      setStatus('Enter a layer name first.');
      return;
    }
    const reply = runOperation({ op: 'add_layer', name, color: newLayerColor }, 'add layer');
    if (reply.ok && reply.result && typeof reply.result.layerId === 'string') {
      setActiveLayerId(reply.result.layerId);
      setNewLayerName('');
    }
  };

  const handleCreateBlock = () => {
    const name = newBlockName.trim();
    if (!name) {
      setStatus('Enter a block name first.');
      return;
    }
    if (selectedIdsRef.current.length === 0) {
      setStatus('Select one or more entities before creating a block.');
      return;
    }
    const reply = runOperation(
      { op: 'define_block', name, ids: selectedIdsRef.current, layer: activeLayerRef.current },
      'define block',
    );
    if (reply.ok) setNewBlockName('');
  };

  const handleInsertBlock = () => {
    if (!chosenBlockId) {
      setStatus('No block definition exists yet. Select entities and create a block first.');
      return;
    }
    const position = {
      x: Math.round(viewRef.current.cx * 1000) / 1000,
      y: Math.round(viewRef.current.cy * 1000) / 1000,
    };
    runOperation(
      {
        op: 'insert_block',
        blockId: chosenBlockId,
        position,
        rotationDeg: 0,
        scaleX: 1,
        scaleY: 1,
        layer: selectedLayerId,
      },
      'insert block',
    );
  };

  const handleExplodeBlock = () => {
    if (!selectedEntity || selectedEntity.type !== 'insert') {
      setStatus('Select a block insert before exploding.');
      return;
    }
    runOperation({ op: 'explode_block', id: selectedEntity.id }, 'explode block');
  };

  const handleDeleteSelected = () => deleteSelection();

  const handleToolSelect = (next: Tool) => {
    setTool(next);
    setDraft({ points: [] });
    setPointerWorld(null);
    setStatus(toolStatus(next, { points: [] }));
  };

  const canUndo = sessionRef.current.state.past.length > 0;
  const canRedo = sessionRef.current.state.future.length > 0;
  const hint = toolStatus(tool, draft);
  const cursor = tool === 'pan' ? 'grab' : tool === 'select' ? 'default' : 'crosshair';

  return (
    <div
      data-testid="cad-studio-panel"
      className="af-glass-card p-4 space-y-3"
      style={{ border: '1px solid rgba(0,212,255,0.22)' }}
    >
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0">
          <h2 className="text-lg font-bold af-gradient-text">CAD Studio — 2D drafting</h2>
          <p className="text-xs" style={{ color: '#7688a6' }}>
            Millimetre sketch editor with object snaps, ellipse and spline tools, an agent command bus, and DXF, SVG, and JSON files.
          </p>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <span className="af-badge-info" data-testid="cad-studio-entity-count">
            {sketchDoc.entities.length} entities · {sketchDoc.layers.length} layers
          </span>
          <span className="af-badge-pass">LOCAL · OFFLINE</span>
        </div>
      </div>

      <p className="text-xs rounded-md px-3 py-2" style={{ color: '#8ba8cc', background: 'rgba(0,212,255,0.05)', border: '1px solid rgba(0,212,255,0.12)' }}>
        Runs locally in the browser. No server or LLM is called. Files are generated client-side.
        This is a 2D drafting workspace, not a certified CAD kernel. Formats: DXF, SVG, JSON. No DWG or STEP editing.
      </p>

      <div className="flex flex-wrap items-center gap-1.5">
        {TOOL_BUTTONS.map((item) => {
          const active = tool === item.id;
          return (
            <button
              key={item.id}
              type="button"
              data-testid={item.testId}
              title={item.title}
              aria-pressed={active}
              onClick={() => handleToolSelect(item.id)}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs"
              style={{
                background: active ? 'rgba(0,212,255,0.16)' : 'rgba(0,0,0,0.22)',
                border: `1px solid ${active ? 'rgba(0,212,255,0.45)' : 'rgba(0,212,255,0.10)'}`,
                color: active ? '#00d4ff' : '#8ba8cc',
              }}
            >
              {item.icon}
              <span className="hidden sm:inline">{item.label}</span>
            </button>
          );
        })}
        <span className="w-px h-5 mx-1" style={{ background: 'rgba(0,212,255,0.15)' }} />
        <button
          type="button"
          data-testid="cad-studio-undo"
          onClick={() => runOperation({ op: 'undo' }, 'undo')}
          disabled={!canUndo}
          title="Undo (Ctrl+Z)"
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs"
          style={{ color: canUndo ? '#8ba8cc' : '#4a566d', border: '1px solid rgba(0,212,255,0.10)' }}
        >
          <Undo2 size={13} /> Undo
        </button>
        <button
          type="button"
          data-testid="cad-studio-redo"
          onClick={() => runOperation({ op: 'redo' }, 'redo')}
          disabled={!canRedo}
          title="Redo (Ctrl+Shift+Z)"
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs"
          style={{ color: canRedo ? '#8ba8cc' : '#4a566d', border: '1px solid rgba(0,212,255,0.10)' }}
        >
          <Redo2 size={13} /> Redo
        </button>
        <button
          type="button"
          onClick={handleDeleteSelected}
          disabled={selectedIds.length === 0}
          title="Delete selected (Delete)"
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs"
          style={{ color: selectedIds.length ? '#ff8fa3' : '#4a566d', border: '1px solid rgba(255,59,92,0.16)' }}
        >
          <Trash2 size={13} /> Delete
        </button>
        <button
          type="button"
          onClick={() => fitDocument(sketchDoc)}
          title="Fit all entities in view"
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs"
          style={{ color: '#8ba8cc', border: '1px solid rgba(0,212,255,0.10)' }}
        >
          <Maximize2 size={13} /> Fit
        </button>
        <button
          type="button"
          onClick={() => updateView({ ...viewRef.current, scale: Math.min(400, viewRef.current.scale * 1.2) })}
          title="Zoom in"
          className="p-1.5 rounded-lg"
          style={{ color: '#8ba8cc', border: '1px solid rgba(0,212,255,0.10)' }}
        >
          <ZoomIn size={13} />
        </button>
        <button
          type="button"
          onClick={() => updateView({ ...viewRef.current, scale: Math.max(0.01, viewRef.current.scale / 1.2) })}
          title="Zoom out"
          className="p-1.5 rounded-lg"
          style={{ color: '#8ba8cc', border: '1px solid rgba(0,212,255,0.10)' }}
        >
          <ZoomOut size={13} />
        </button>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <div className="xl:col-span-2 space-y-2">
          <div
            ref={containerRef}
            className="relative rounded-lg overflow-hidden"
            style={{ height: 480, border: '1px solid rgba(0,212,255,0.18)', background: '#07101d' }}
          >
            <canvas
              ref={canvasRef}
              data-testid="cad-studio-canvas"
              aria-label="CAD Studio 2D sketch canvas"
              className="block w-full h-full"
              style={{ cursor }}
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              onPointerLeave={() => { setPointerWorld(null); setSnapCandidate(null); }}
              onPointerCancel={handlePointerUp}
              onDoubleClick={handleDoubleClick}
              onContextMenu={(event) => event.preventDefault()}
            />
            <div className="absolute left-2 bottom-2 text-xs font-mono px-2 py-1 rounded" style={{ color: '#8ba8cc', background: 'rgba(5,8,16,0.86)', border: '1px solid rgba(0,212,255,0.12)', fontSize: 10 }}>
              {pointerWorld ? `X ${formatNumber(pointerWorld.x, 2)} · Y ${formatNumber(pointerWorld.y, 2)} mm` : 'X — · Y — mm'}
            </div>
            {(tool === 'polyline' || tool === 'spline' || tool === 'arc') && draft.points.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  if (tool === 'arc') setDraft({ points: [] });
                  else if (tool === 'spline') finishSpline();
                  else finishPolyline();
                }}
                className="absolute right-2 top-2 px-2 py-1 rounded text-xs"
                style={{ background: 'rgba(5,8,16,0.88)', border: '1px solid rgba(255,170,0,0.35)', color: '#ffd27a' }}
              >
                {tool === 'polyline' ? 'Finish polyline' : tool === 'spline' ? 'Finish spline' : 'Cancel arc'}
              </button>
            )}
          </div>
          <div className="text-xs" style={{ color: '#8ba8cc' }}>{hint}</div>
          <div className="text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }} data-testid="cad-studio-status" role="status">
            status: {status}
          </div>
        </div>

        <div className="space-y-3">
          <div className="rounded-lg p-3" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)' }}>
            <div className="flex items-center gap-2 mb-2">
              <Layers size={13} style={{ color: '#00d4ff' }} />
              <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Layers</span>
              <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
                {sketchDoc.layers.filter((layer) => layer.visible).length}/{sketchDoc.layers.length} visible
              </span>
            </div>
            <div className="flex items-center gap-2 mb-2">
              <span className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>Active</span>
              <select
                aria-label="Active layer"
                value={selectedLayerId}
                onChange={(event) => setActiveLayerId(event.target.value)}
                className="af-input flex-1 text-xs"
                style={{ padding: '4px 6px' }}
              >
                {layers.map((layer) => (
                  <option key={layer.id} value={layer.id}>{layer.name}{layer.locked ? ' (locked)' : ''}</option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5">
              {layers.map((layer) => {
                const active = layer.id === selectedLayerId;
                return (
                  <div
                    key={layer.id}
                    className="flex items-center gap-1.5 rounded px-2 py-1.5 text-xs"
                    style={{
                      background: active ? 'rgba(0,212,255,0.08)' : 'rgba(0,0,0,0.16)',
                      border: `1px solid ${active ? 'rgba(0,212,255,0.22)' : 'rgba(0,212,255,0.05)'}`,
                    }}
                  >
                    <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: layer.color }} />
                    <button
                      type="button"
                      onClick={() => setActiveLayerId(layer.id)}
                      className="flex-1 text-left truncate"
                      style={{ color: active ? '#00d4ff' : '#e8f4ff' }}
                      title={`Use layer ${layer.name}`}
                    >
                      {layer.name}
                    </button>
                    <span className="font-mono" style={{ color: '#5b6580', fontSize: 9 }}>{layer.id}</span>
                    <button
                      type="button"
                      aria-label={`${layer.visible ? 'Hide' : 'Show'} layer ${layer.name}`}
                      onClick={() => runOperation({ op: 'update_layer', id: layer.id, visible: !layer.visible }, 'update layer')}
                      style={{ color: layer.visible ? '#8ba8cc' : '#ffaa00' }}
                    >
                      {layer.visible ? <Eye size={12} /> : <EyeOff size={12} />}
                    </button>
                    <button
                      type="button"
                      aria-label={`${layer.locked ? 'Unlock' : 'Lock'} layer ${layer.name}`}
                      onClick={() => runOperation({ op: 'update_layer', id: layer.id, locked: !layer.locked }, 'update layer')}
                      style={{ color: layer.locked ? '#ffaa00' : '#8ba8cc' }}
                    >
                      {layer.locked ? <Lock size={12} /> : <Unlock size={12} />}
                    </button>
                  </div>
                );
              })}
            </div>
            <div className="flex items-center gap-1.5 mt-2">
              <input
                type="text"
                value={newLayerName}
                onChange={(event) => setNewLayerName(event.target.value)}
                placeholder="New layer name"
                aria-label="New layer name"
                className="af-input flex-1 text-xs"
                style={{ padding: '4px 6px', minWidth: 0 }}
              />
              <input
                type="color"
                aria-label="New layer color"
                value={newLayerColor}
                onChange={(event) => setNewLayerColor(event.target.value)}
                style={{ width: 28, height: 26, padding: 0, background: 'transparent', border: 'none' }}
              />
              <button
                type="button"
                onClick={handleAddLayer}
                className="flex items-center gap-1 px-2 py-1 rounded text-xs"
                style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.25)', color: '#00d4ff' }}
              >
                <Plus size={12} /> Add
              </button>
            </div>
          </div>

          <div className="rounded-lg p-3" data-testid="cad-studio-blocks" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)' }}>
            <div className="flex items-center gap-2 mb-2">
              <Layers size={13} style={{ color: '#00d4ff' }} />
              <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Blocks</span>
              <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }} data-testid="cad-studio-block-count">
                {blocks.length} defined
              </span>
            </div>
            <div className="flex items-center gap-1.5 mb-2">
              <input
                type="text"
                data-testid="cad-studio-block-name"
                value={newBlockName}
                onChange={(event) => setNewBlockName(event.target.value)}
                placeholder="Block name"
                aria-label="New block name"
                className="af-input flex-1 text-xs"
                style={{ padding: '4px 6px', minWidth: 0 }}
              />
              <button
                type="button"
                data-testid="cad-studio-block-create"
                onClick={handleCreateBlock}
                disabled={selectedIds.length === 0}
                title="Create a block definition from the selected entities"
                className="flex items-center gap-1 px-2 py-1 rounded text-xs"
                style={{
                  background: 'rgba(0,212,255,0.10)',
                  border: '1px solid rgba(0,212,255,0.25)',
                  color: selectedIds.length === 0 ? '#4a566d' : '#00d4ff',
                }}
              >
                <Plus size={12} /> Create
              </button>
            </div>
            {blocks.length > 0 ? (
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5">
                  <select
                    aria-label="Block definition"
                    data-testid="cad-studio-block-select"
                    value={chosenBlockId}
                    onChange={(event) => setSelectedBlockId(event.target.value)}
                    className="af-input flex-1 text-xs"
                    style={{ padding: '4px 6px', minWidth: 0 }}
                  >
                    {blocks.map((block) => (
                      <option key={block.id} value={block.id}>{block.name} ({block.entities.length})</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    data-testid="cad-studio-block-insert"
                    onClick={handleInsertBlock}
                    title="Insert the selected block at the center of the view"
                    className="flex items-center gap-1 px-2 py-1 rounded text-xs"
                    style={{ background: 'rgba(0,255,136,0.10)', border: '1px solid rgba(0,255,136,0.25)', color: '#00ff88' }}
                  >
                    Insert
                  </button>
                </div>
                <button
                  type="button"
                  data-testid="cad-studio-block-explode"
                  onClick={handleExplodeBlock}
                  disabled={!selectedEntity || selectedEntity.type !== 'insert'}
                  title="Explode the selected block insert into separate entities"
                  className="w-full flex items-center justify-center gap-1 px-2 py-1 rounded text-xs"
                  style={{
                    background: 'rgba(255,170,0,0.08)',
                    border: '1px solid rgba(255,170,0,0.22)',
                    color: selectedEntity?.type === 'insert' ? '#ffd27a' : '#4a566d',
                  }}
                >
                  Explode selected insert
                </button>
              </div>
            ) : (
              <div className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
                Select entities, name a block, and create a reusable definition.
              </div>
            )}
            <div className="text-xs mt-2" style={{ color: '#5b6580', fontSize: 9 }}>
              Blocks are single-level; nested inserts are rejected. DXF export flattens inserts.
            </div>
          </div>

          <div className="rounded-lg p-3" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)' }}>
            <div className="flex items-center gap-2 mb-2">
              <MousePointer2 size={13} style={{ color: '#00d4ff' }} />
              <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Selection and measurements</span>
            </div>
            {selectedEntity && selectedMeasure ? (
              <div className="space-y-1.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-mono" style={{ color: '#00ff88' }}>{selectedEntity.id}</span>
                  <span style={{ color: '#8ba8cc' }}>{selectedEntity.type} · {selectedLayer?.name ?? selectedEntity.layer}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span style={{ color: '#7688a6', fontSize: 10 }}>Layer</span>
                  <select
                    aria-label="Selected entity layer"
                    value={selectedEntity.layer}
                    onChange={(event) => runOperation({ op: 'set_layer', ids: selectedIds, layer: event.target.value }, 'set layer')}
                    className="af-input flex-1 text-xs"
                    style={{ padding: '4px 6px' }}
                  >
                    {layers.map((layer) => (
                      <option key={layer.id} value={layer.id}>{layer.name}</option>
                    ))}
                  </select>
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <div className="rounded p-2" style={{ background: 'rgba(0,0,0,0.2)' }}>
                    <div style={{ color: '#7688a6', fontSize: 9 }}>LENGTH</div>
                    <div className="font-mono" style={{ color: '#00d4ff' }}>{formatNumber(selectedMeasure.length, 2)} mm</div>
                  </div>
                  <div className="rounded p-2" style={{ background: 'rgba(0,0,0,0.2)' }}>
                    <div style={{ color: '#7688a6', fontSize: 9 }}>AREA</div>
                    <div className="font-mono" style={{ color: '#00d4ff' }}>{formatNumber(selectedMeasure.area, 2)} mm²</div>
                  </div>
                </div>
                <div style={{ color: '#7688a6', fontSize: 10 }}>Bounds: {formatBounds(selectedMeasure.bounds)}</div>
                <div style={{ color: '#7688a6', fontSize: 10 }}>Drag on the canvas or use a move prompt to translate.</div>
              </div>
            ) : selectedIds.length > 1 ? (
              <div className="text-xs" style={{ color: '#8ba8cc' }}>{selectedIds.length} entities selected. Use the prompt box to move or delete them.</div>
            ) : (
              <div className="text-xs" style={{ color: '#7688a6' }}>
                Nothing selected. Sketch bounds: {formatBounds(documentMeasure)}.
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2 mt-2">
              <label className="flex items-center gap-1.5 text-xs" style={{ color: '#8ba8cc' }}>
                <input type="checkbox" checked={snap} onChange={(event) => setSnap(event.target.checked)} />
                Snap to grid
              </label>
              <label
                className="flex items-center gap-1.5 text-xs"
                style={{ color: '#8ba8cc' }}
                title="Object snap modes: endpoint, intersection, midpoint, center, quadrant, nearest"
              >
                <input
                  type="checkbox"
                  data-testid="cad-studio-object-snap"
                  checked={objectSnap}
                  onChange={(event) => {
                    setObjectSnap(event.target.checked);
                    if (!event.target.checked) setSnapCandidate(null);
                  }}
                />
                Object snap
              </label>
              <input
                type="number"
                aria-label="Snap grid size in millimetres"
                min={0.1}
                step={1}
                value={Number.isFinite(gridSize) ? gridSize : 10}
                onChange={(event) => setGridSize(Math.max(0.1, Number(event.target.value) || 10))}
                className="af-input w-16 text-xs"
                style={{ padding: '3px 5px' }}
              />
              <span style={{ color: '#7688a6', fontSize: 10 }}>mm</span>
            </div>
            <div className="grid grid-cols-2 gap-1.5 mt-2 text-xs">
              <label className="flex items-center gap-1" style={{ color: '#8ba8cc' }}>
                <Type size={11} />
                <input
                  type="text"
                  value={textValue}
                  onChange={(event) => setTextValue(event.target.value)}
                  aria-label="Text value"
                  className="af-input flex-1 text-xs"
                  style={{ padding: '3px 5px', minWidth: 0 }}
                />
              </label>
              <label className="flex items-center gap-1" style={{ color: '#8ba8cc' }}>
                H
                <input
                  type="number"
                  min={0.1}
                  step={1}
                  value={textHeight}
                  onChange={(event) => setTextHeight(Number(event.target.value) || 5)}
                  aria-label="Text height"
                  className="af-input flex-1 text-xs"
                  style={{ padding: '3px 5px', minWidth: 0 }}
                />
              </label>
              <label className="flex items-center gap-1 col-span-2" style={{ color: '#8ba8cc' }}>
                <Ruler size={11} />
                Dimension offset
                <input
                  type="number"
                  step={1}
                  value={dimensionOffset}
                  onChange={(event) => setDimensionOffset(Number(event.target.value) || 0)}
                  aria-label="Dimension offset"
                  className="af-input flex-1 text-xs"
                  style={{ padding: '3px 5px', minWidth: 0 }}
                />
              </label>
            </div>
          </div>

          <div className="rounded-lg p-3 space-y-2" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)' }}>
            <div className="flex items-center gap-2">
              <FileText size={13} style={{ color: '#00d4ff' }} />
              <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Agent control and files</span>
            </div>
            <div className="flex items-center gap-1.5">
              <input
                type="text"
                data-testid="cad-studio-prompt"
                value={promptText}
                onChange={(event) => setPromptText(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    handleRunPrompt();
                  }
                }}
                placeholder="e.g. rectangle 120 x 80 at 0, 0"
                aria-label="Drafting prompt"
                className="af-input flex-1 text-xs"
              />
              <button
                type="button"
                data-testid="cad-studio-run-prompt"
                onClick={handleRunPrompt}
                className="af-btn-primary flex items-center gap-1.5 text-xs"
                style={{ padding: '6px 9px' }}
              >
                <Play size={11} /> Run
              </button>
            </div>
            <div className="flex items-center gap-2">
              <Terminal size={12} style={{ color: '#00d4ff' }} />
              <span className="text-xs" style={{ color: '#8ba8cc' }}>JSON command console</span>
            </div>
            <textarea
              data-testid="cad-studio-command"
              value={commandText}
              onChange={(event) => setCommandText(event.target.value)}
              rows={2}
              spellCheck={false}
              aria-label="JSON agent command"
              className="af-input w-full text-xs font-mono"
              style={{ resize: 'vertical' }}
            />
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                data-testid="cad-studio-run-command"
                onClick={handleRunCommand}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded text-xs"
                style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.28)', color: '#00d4ff' }}
              >
                <Play size={11} /> Run command
              </button>
              <button
                type="button"
                onClick={() => setCommandText('{"op":"state"}')}
                className="px-2 py-1 rounded text-xs"
                style={{ color: '#8ba8cc', border: '1px solid rgba(0,212,255,0.10)' }}
              >
                State
              </button>
              <button
                type="button"
                onClick={() => setCommandText('{"op":"undo"}')}
                className="px-2 py-1 rounded text-xs"
                style={{ color: '#8ba8cc', border: '1px solid rgba(0,212,255,0.10)' }}
              >
                Undo
              </button>
              <button
                type="button"
                onClick={() => setCommandText('{"op":"export","format":"dxf"}')}
                className="px-2 py-1 rounded text-xs"
                style={{ color: '#8ba8cc', border: '1px solid rgba(0,212,255,0.10)' }}
              >
                Export op
              </button>
            </div>
            <div
              data-testid="cad-studio-command-log"
              className="af-terminal rounded p-2 space-y-0.5 overflow-y-auto font-mono"
              style={{ maxHeight: 96, fontSize: 10 }}
            >
              {commandLog.length === 0 ? (
                <div style={{ color: '#5b6580' }}>Command history is empty.</div>
              ) : (
                commandLog.map((entry) => (
                  <div key={entry.id} style={{ color: entry.ok ? '#8ba8cc' : '#ff8fa3' }}>
                    <span style={{ color: entry.ok ? '#00ff88' : '#ff8fa3' }}>{entry.ok ? 'OK' : 'ERR'}</span>{' '}
                    <span style={{ color: '#00d4ff' }}>{entry.title}</span> — {entry.detail}
                  </div>
                ))
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                data-testid="cad-studio-export-dxf"
                onClick={() => handleExport('dxf')}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
                style={{ background: 'rgba(0,255,136,0.08)', border: '1px solid rgba(0,255,136,0.24)', color: '#00ff88' }}
              >
                <Download size={12} /> DXF
              </button>
              <button
                type="button"
                data-testid="cad-studio-export-svg"
                onClick={() => handleExport('svg')}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
                style={{ background: 'rgba(0,255,136,0.08)', border: '1px solid rgba(0,255,136,0.24)', color: '#00ff88' }}
              >
                <Download size={12} /> SVG
              </button>
              <button
                type="button"
                data-testid="cad-studio-export-json"
                onClick={() => handleExport('json')}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
                style={{ background: 'rgba(0,255,136,0.08)', border: '1px solid rgba(0,255,136,0.24)', color: '#00ff88' }}
              >
                <Download size={12} /> JSON
              </button>
              <label
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs cursor-pointer"
                style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.24)', color: '#00d4ff' }}
              >
                <Upload size={12} /> Import
                <input
                  type="file"
                  data-testid="cad-studio-import"
                  accept=".json,.dxf,application/json,application/dxf"
                  onChange={(event) => void handleImportFile(event)}
                  className="hidden"
                />
              </label>
              <button
                type="button"
                onClick={() => runOperation({ op: 'clear' }, 'clear')}
                className="flex items-center gap-1.5 px-2 py-1.5 rounded text-xs"
                style={{ color: '#ff8fa3', border: '1px solid rgba(255,59,92,0.2)' }}
                title="Clear all entities (undoable)"
              >
                <Trash2 size={11} /> Clear
              </button>
            </div>
            <div className="flex items-start gap-1.5 text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
              <AlertTriangle size={11} style={{ color: '#ffaa00', flexShrink: 0, marginTop: 2 }} />
              <span>
                Automation: <code>window.aeroforgeCadStudio</code> exposes request, state, export, and load
                with the same typed operations. No generated code is executed.
              </span>
            </div>
            {status.startsWith('Exported') && (
              <div className="flex items-center gap-1.5" style={{ color: '#00ff88', fontSize: 10 }}>
                <CheckCircle size={11} /> File generation runs locally in this browser.
              </div>
            )}
          </div>
        </div>
      </div>
      <CadCamStudioPanel />
      <OpenScadPanel />
    </div>
  );
};

export default CADStudioPanel;
