// Canvas 2D mesh preview for a real STL artifact fetched from a CAD job manifest.
//
// This is a lightweight shaded/wireframe viewport (orbit, zoom, perspective and
// orthographic cameras). It is not a B-rep viewer, CAD kernel, or certified
// geometry viewer, and it does not replace the manifest QA report.

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Box, Eye, RotateCcw } from 'lucide-react';
import { meshBounds3, type Triangle3 } from '../../lib/cadArtifacts';
import {
  computeMeshGeometry,
  drawMeshGeometry,
  resetView,
  viewForBounds,
  type MeshViewState,
} from '../../lib/meshViewer';

interface CADArtifactViewerProps {
  triangles: readonly Triangle3[];
  label?: string;
}

const WIDTH = 420;
const HEIGHT = 300;

const CONTROL_BUTTON_STYLE: React.CSSProperties = {
  background: 'rgba(0,212,255,0.08)',
  border: '1px solid rgba(0,212,255,0.2)',
  color: '#00d4ff',
  fontSize: 10,
};

export const CADArtifactViewer: React.FC<CADArtifactViewerProps> = ({ triangles, label = 'STL mesh' }) => {
  const bounds = useMemo(() => meshBounds3(triangles), [triangles]);
  const [view, setView] = useState<MeshViewState>(() => viewForBounds(bounds));
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragRef = useRef<{ x: number; y: number; view: MeshViewState } | null>(null);

  const geometry = useMemo(
    () => (bounds ? computeMeshGeometry(triangles, view, WIDTH, HEIGHT) : null),
    [bounds, triangles, view],
  );

  // Draw on every geometry/view change. SSR has no canvas context, so guard.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const dpr = Math.min(3, Math.max(1, (typeof window !== 'undefined' && window.devicePixelRatio) || 1));
    const pixelWidth = Math.round(WIDTH * dpr);
    const pixelHeight = Math.round(HEIGHT * dpr);
    if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
    if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawMeshGeometry(ctx, geometry, view, WIDTH, HEIGHT);
  }, [geometry, view]);

  // Non-passive wheel listener so zooming does not scroll the page.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const factor = event.deltaY > 0 ? 0.9 : 1.1;
      setView((previous) => ({
        ...previous,
        zoom: Math.max(0.2, Math.min(6, previous.zoom * factor)),
      }));
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, []);

  const onPointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = { x: event.clientX, y: event.clientY, view };
  };

  const onPointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    setView((previous) => ({
      ...previous,
      yawDeg: drag.view.yawDeg + dx * 0.5,
      pitchDeg: Math.max(-89, Math.min(89, drag.view.pitchDeg + dy * 0.5)),
    }));
  };

  const endDrag = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (dragRef.current) {
      dragRef.current = null;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    }
  };

  if (!bounds || !geometry) {
    return (
      <div
        className="af-cad-viewport flex items-center justify-center text-xs"
        style={{ height: 200, color: '#7688a6' }}
        data-testid="cad-artifact-viewer-empty"
      >
        No STL triangles to preview.
      </div>
    );
  }

  const omitted = geometry.truncated + geometry.skippedDegenerate;

  return (
    <div
      data-testid="cad-artifact-viewer"
      className="rounded-lg overflow-hidden"
      style={{ background: 'rgba(0,0,0,0.28)', border: '1px solid rgba(0,212,255,0.10)' }}
    >
      <div
        className="flex flex-wrap items-center gap-1.5 px-2 py-1.5"
        style={{ borderBottom: '1px solid rgba(0,212,255,0.08)' }}
      >
        <span className="text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
          {label} · {triangles.length} triangles · bounds {bounds.size.map((value) => value.toFixed(3)).join(' × ')}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <button
            type="button"
            data-testid="cad-viewer-toggle-mode"
            aria-label={`Render mode: ${view.mode}. Switch to ${view.mode === 'shaded' ? 'wireframe' : 'shaded'}`}
            onClick={() => setView((previous) => ({
              ...previous,
              mode: previous.mode === 'shaded' ? 'wireframe' : 'shaded',
            }))}
            className="flex items-center gap-1 px-2 py-0.5 rounded text-xs"
            style={CONTROL_BUTTON_STYLE}
          >
            {view.mode === 'shaded' ? <Box size={10} /> : <Eye size={10} />}
            {view.mode === 'shaded' ? 'Shaded' : 'Wireframe'}
          </button>
          <button
            type="button"
            data-testid="cad-viewer-toggle-projection"
            aria-label={`Camera projection: ${view.projection}. Switch to ${view.projection === 'perspective' ? 'orthographic' : 'perspective'}`}
            onClick={() => setView((previous) => ({
              ...previous,
              projection: previous.projection === 'perspective' ? 'orthographic' : 'perspective',
            }))}
            className="px-2 py-0.5 rounded text-xs"
            style={CONTROL_BUTTON_STYLE}
          >
            {view.projection === 'perspective' ? 'Perspective' : 'Orthographic'}
          </button>
          <button
            type="button"
            data-testid="cad-viewer-reset"
            onClick={() => setView(resetView())}
            className="flex items-center gap-1 px-2 py-0.5 rounded text-xs"
            style={CONTROL_BUTTON_STYLE}
          >
            <RotateCcw size={10} /> Reset view
          </button>
        </div>
      </div>
      <canvas
        ref={canvasRef}
        width={WIDTH}
        height={HEIGHT}
        className="w-full h-auto block"
        style={{ touchAction: 'none', cursor: 'grab', maxHeight: 320, background: '#07101d' }}
        role="img"
        aria-label={`${label} of ${triangles.length} triangles, ${view.mode} ${view.projection} mesh preview`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
      />
      <div className="px-2 py-1 text-xs" style={{ color: '#5b6580', fontSize: 10 }}>
        Drag to rotate · wheel to zoom · {view.mode} · {view.projection} · Canvas mesh preview, not a certified geometry viewer
        {omitted > 0 ? ` · preview omits ${omitted} triangles` : ''}
      </div>
    </div>
  );
};

export default CADArtifactViewer;
