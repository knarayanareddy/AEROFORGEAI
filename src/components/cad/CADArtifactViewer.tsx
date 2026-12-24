// Interactive shaded preview for a real STL artifact fetched from a CAD job
// manifest. The renderer is deterministic Canvas 2D: bounded triangle
// sampling, per-face normals, two-sided Lambert + Blinn-Phong shading, and
// subtle procedural edge lines. Theme metadata comes from small Solidcraft
// render catalog excerpts (MIT OR Apache-2.0); see
// src/assets/solidcraft/render-catalog/NOTICE.md. This is a lightweight preview,
// not a path tracer, measured material viewer, or geometry QA replacement.

import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { AlertTriangle, RotateCcw } from 'lucide-react';
import type { Triangle3 } from '../../lib/cadArtifacts';
import {
  DEFAULT_STL_VIEW,
  SOLIDCRAFT_RENDER_CATALOG,
  STL_VIEWER_THEMES,
  clampStlView,
  colorToCss,
  getStlViewerTheme,
  prepareStlMesh,
  projectStlTriangles,
  shadeNormal,
  type StlViewAngles,
} from '../../lib/stlViewer';

interface CADArtifactViewerProps {
  triangles: readonly Triangle3[];
  label?: string;
}

const LOGICAL_WIDTH = 640;
const LOGICAL_HEIGHT = 420;
const MIN_VIEWPORT_WIDTH = 240;
const MAX_VIEWPORT_WIDTH = 1280;

function resetView(): StlViewAngles {
  return { ...DEFAULT_STL_VIEW };
}

export const CADArtifactViewer: React.FC<CADArtifactViewerProps> = ({ triangles, label = 'STL preview' }) => {
  const prepared = useMemo(() => prepareStlMesh(triangles), [triangles]);
  const drawable = prepared.triangles.length > 0 && prepared.bounds !== null;
  const [view, setView] = useState<StlViewAngles>(() => resetView());
  const [themeId, setThemeId] = useState<string>(STL_VIEWER_THEMES[0].id);
  const [viewportWidth, setViewportWidth] = useState(LOGICAL_WIDTH);
  const theme = useMemo(() => getStlViewerTheme(themeId), [themeId]);
  const themeSelectId = useId();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{ x: number; y: number; view: StlViewAngles } | null>(null);

  const resizeCanvas = () => {
    const element = containerRef.current;
    if (!element) return;
    const width = element.getBoundingClientRect().width;
    if (!Number.isFinite(width) || width <= 0) return;
    const next = Math.min(MAX_VIEWPORT_WIDTH, Math.max(MIN_VIEWPORT_WIDTH, Math.round(width)));
    setViewportWidth((previous) => (previous === next ? previous : next));
  };

  useEffect(() => {
    if (!drawable) return;
    const element = containerRef.current;
    if (!element) return;
    resizeCanvas();
    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(resizeCanvas);
      observer.observe(element);
      return () => observer.disconnect();
    }
    window.addEventListener('resize', resizeCanvas);
    return () => window.removeEventListener('resize', resizeCanvas);
  }, [drawable]);

  // Native non-passive listener so preventDefault does not trigger a passive-event warning.
  useEffect(() => {
    if (!drawable) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const factor = event.deltaY > 0 ? 0.9 : 1.1;
      setView((previous) => clampStlView({ ...previous, zoom: previous.zoom * factor }));
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, [drawable]);

  useEffect(() => {
    if (!drawable || !prepared.bounds) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const cssWidth = Math.min(MAX_VIEWPORT_WIDTH, Math.max(MIN_VIEWPORT_WIDTH, viewportWidth));
    const dpr = typeof window !== 'undefined' ? Math.min(2, Math.max(1, window.devicePixelRatio || 1)) : 1;
    const pixelWidth = Math.round(cssWidth * dpr);
    const pixelHeight = Math.round(pixelWidth * (LOGICAL_HEIGHT / LOGICAL_WIDTH));
    if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
    if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(pixelWidth / LOGICAL_WIDTH, 0, 0, pixelHeight / LOGICAL_HEIGHT, 0, 0);
    ctx.clearRect(0, 0, LOGICAL_WIDTH, LOGICAL_HEIGHT);
    ctx.fillStyle = theme.background;
    ctx.fillRect(0, 0, LOGICAL_WIDTH, LOGICAL_HEIGHT);

    const projected = projectStlTriangles(
      prepared.triangles,
      prepared.bounds,
      view,
      LOGICAL_WIDTH,
      LOGICAL_HEIGHT,
    );
    const edgeStyle = colorToCss(theme.edgeColor, theme.edgeAlpha);
    ctx.lineJoin = 'round';
    ctx.lineWidth = 0.45;
    for (const triangle of projected) {
      const shaded = shadeNormal(triangle.normal, theme);
      if (!shaded) continue;
      ctx.beginPath();
      ctx.moveTo(triangle.points[0].x, triangle.points[0].y);
      ctx.lineTo(triangle.points[1].x, triangle.points[1].y);
      ctx.lineTo(triangle.points[2].x, triangle.points[2].y);
      ctx.closePath();
      ctx.fillStyle = colorToCss(shaded);
      ctx.fill();
      ctx.strokeStyle = edgeStyle;
      ctx.stroke();
    }
  }, [drawable, prepared.bounds, prepared.triangles, theme, view, viewportWidth]);

  const onPointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    dragRef.current = { x: event.clientX, y: event.clientY, view };
  };

  const onPointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    setView(clampStlView({
      ...drag.view,
      yawDeg: drag.view.yawDeg + dx * 0.5,
      pitchDeg: drag.view.pitchDeg + dy * 0.5,
    }));
  };

  const endDrag = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (!dragRef.current) return;
    dragRef.current = null;
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLCanvasElement>) => {
    const step = event.shiftKey ? 15 : 5;
    let handled = true;
    switch (event.key) {
      case 'ArrowLeft':
        setView((previous) => clampStlView({ ...previous, yawDeg: previous.yawDeg - step }));
        break;
      case 'ArrowRight':
        setView((previous) => clampStlView({ ...previous, yawDeg: previous.yawDeg + step }));
        break;
      case 'ArrowUp':
        setView((previous) => clampStlView({ ...previous, pitchDeg: previous.pitchDeg + step }));
        break;
      case 'ArrowDown':
        setView((previous) => clampStlView({ ...previous, pitchDeg: previous.pitchDeg - step }));
        break;
      case '+':
      case '=':
        setView((previous) => clampStlView({ ...previous, zoom: previous.zoom * 1.1 }));
        break;
      case '-':
      case '_':
        setView((previous) => clampStlView({ ...previous, zoom: previous.zoom / 1.1 }));
        break;
      case 'Home':
        setView(resetView());
        break;
      default:
        handled = false;
    }
    if (handled) event.preventDefault();
  };

  if (!drawable || !prepared.bounds) {
    return (
      <div className="af-cad-viewport flex items-center justify-center text-xs" style={{ height: 200, color: '#7688a6' }} data-testid="cad-artifact-viewer-empty">
        No STL triangles to preview.
        {prepared.skippedInvalid > 0 ? ` ${prepared.skippedInvalid} non-finite or degenerate triangle(s) skipped.` : ''}
      </div>
    );
  }

  const hasTruncation = prepared.omittedByLimit > 0;
  const hasSkipped = prepared.skippedInvalid > 0;
  return (
    <div data-testid="cad-artifact-viewer" className="rounded-lg overflow-hidden" style={{ background: 'rgba(0,0,0,0.28)', border: '1px solid rgba(0,212,255,0.10)' }}>
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5" style={{ borderBottom: '1px solid rgba(0,212,255,0.08)' }}>
        <span className="text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
          {label} · {prepared.totalTriangles} triangles · bounds {prepared.bounds.size.map((value) => value.toFixed(3)).join(' × ')}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          <label htmlFor={themeSelectId} className="sr-only">Preview theme</label>
          <select
            id={themeSelectId}
            data-testid="cad-artifact-viewer-theme"
            aria-label="Preview theme"
            value={themeId}
            onChange={(event) => setThemeId(event.target.value)}
            className="rounded px-1.5 py-0.5 text-xs"
            style={{ background: '#0b1626', border: '1px solid rgba(0,212,255,0.2)', color: '#c7dcf5', fontSize: 10 }}
          >
            {STL_VIEWER_THEMES.map((entry) => (
              <option key={entry.id} value={entry.id}>{entry.name}</option>
            ))}
          </select>
          <button
            type="button"
            data-testid="cad-artifact-viewer-reset"
            onClick={() => setView(resetView())}
            className="flex items-center gap-1 px-2 py-0.5 rounded text-xs"
            style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.2)', color: '#00d4ff', fontSize: 10 }}
          >
            <RotateCcw size={10} /> Reset view
          </button>
        </div>
      </div>
      {(hasTruncation || hasSkipped) && (
        <div
          role="status"
          className="flex items-start gap-1.5 px-2 py-1 text-xs"
          style={{ color: '#ffd27a', background: 'rgba(255,170,0,0.08)', borderBottom: '1px solid rgba(255,170,0,0.18)', fontSize: 10 }}
        >
          <AlertTriangle size={12} className="mt-0.5 shrink-0" />
          <div className="flex flex-col gap-0.5">
            {hasTruncation && (
              <span data-testid="cad-artifact-viewer-truncated">
                Preview omits {prepared.omittedByLimit} of {prepared.validTriangles} drawable triangles (bounded sampling; showing {prepared.triangles.length}).
              </span>
            )}
            {hasSkipped && (
              <span data-testid="cad-artifact-viewer-skipped">
                {prepared.skippedInvalid} non-finite or degenerate triangle(s) skipped.
              </span>
            )}
          </div>
        </div>
      )}
      <div ref={containerRef} className="mx-auto w-full" style={{ maxWidth: LOGICAL_WIDTH }}>
        <canvas
          ref={canvasRef}
          data-testid="cad-artifact-viewer-canvas"
          className="w-full h-auto block"
          style={{ aspectRatio: `${LOGICAL_WIDTH} / ${LOGICAL_HEIGHT}`, touchAction: 'none', cursor: 'grab' }}
          width={LOGICAL_WIDTH}
          height={LOGICAL_HEIGHT}
          role="img"
          aria-label={`${label} of ${prepared.totalTriangles} triangles`}
          tabIndex={0}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={endDrag}
          onPointerCancel={endDrag}
          onKeyDown={onKeyDown}
        />
      </div>
      <div className="px-2 py-1.5 flex flex-col gap-0.5 text-xs" style={{ color: '#5b6580', fontSize: 10 }}>
        <span>
          Drag to orbit · wheel to zoom · arrow keys / + / - · Home resets
          {hasTruncation ? ` · showing ${prepared.triangles.length} of ${prepared.validTriangles} drawable triangles` : ''}
        </span>
        <span
          data-testid="cad-artifact-viewer-catalog"
          title={`${theme.materialName}: ${theme.materialDescription} ${theme.lightingName}: ${theme.lightingDescription}`}
        >
          Catalog: {theme.materialId} {theme.materialName} · {theme.lightingId} {theme.lightingName} · {theme.qualityPresetId} {theme.qualityPresetName}. Simplified Canvas shading; catalog path-tracing capabilities are not run ({SOLIDCRAFT_RENDER_CATALOG.capabilityCount} capability records available in this excerpt).
        </span>
      </div>
    </div>
  );
};

export default CADArtifactViewer;
