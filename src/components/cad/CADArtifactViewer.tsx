// Wireframe preview for a real STL artifact fetched from a CAD job manifest.
// It is a lightweight SVG projection, not a certified geometry viewer.

import React, { useMemo, useRef, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { meshBounds3, type Triangle3 } from '../../lib/cadArtifacts';

interface CADArtifactViewerProps {
  triangles: readonly Triangle3[];
  label?: string;
}

interface ViewAngles {
  yawDeg: number;
  pitchDeg: number;
  zoom: number;
}

const WIDTH = 420;
const HEIGHT = 300;
const MAX_DRAW_TRIANGLES = 8000;

function rotatePoint(point: readonly [number, number, number], center: readonly [number, number, number], yaw: number, pitch: number) {
  const x = point[0] - center[0];
  const y = point[1] - center[1];
  const z = point[2] - center[2];
  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  const x1 = x * cy + z * sy;
  const z1 = -x * sy + z * cy;
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);
  const y2 = y * cp - z1 * sp;
  const z2 = y * sp + z1 * cp;
  return { x: x1, y: y2, z: z2 };
}

export const CADArtifactViewer: React.FC<CADArtifactViewerProps> = ({ triangles, label = 'STL wireframe' }) => {
  const bounds = useMemo(() => meshBounds3(triangles), [triangles]);
  const [view, setView] = useState<ViewAngles>({ yawDeg: -35, pitchDeg: 24, zoom: 1 });
  const dragRef = useRef<{ x: number; y: number; view: ViewAngles } | null>(null);

  const geometry = useMemo(() => {
    if (!bounds) return null;
    const maxSize = Math.max(bounds.size[0], bounds.size[1], bounds.size[2], 1e-9);
    const baseScale = (Math.min(WIDTH, HEIGHT) * 0.72) / maxSize;
    const yaw = (view.yawDeg * Math.PI) / 180;
    const pitch = (view.pitchDeg * Math.PI) / 180;
    const scale = baseScale * view.zoom;
    const project = (point: readonly [number, number, number]) => {
      const rotated = rotatePoint(point, bounds.center, yaw, pitch);
      return {
        x: WIDTH / 2 + rotated.x * scale,
        y: HEIGHT / 2 - rotated.y * scale,
        depth: rotated.z,
      };
    };
    const drawn = triangles.slice(0, MAX_DRAW_TRIANGLES);
    const projected = drawn.map((triangle) => ({
      points: [project(triangle.a), project(triangle.b), project(triangle.c)],
      depth: (project(triangle.a).depth + project(triangle.b).depth + project(triangle.c).depth) / 3,
    }));
    projected.sort((left, right) => left.depth - right.depth);
    return { projected, truncated: triangles.length - drawn.length };
  }, [bounds, triangles, view]);

  const onPointerDown = (event: React.PointerEvent<SVGSVGElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = { x: event.clientX, y: event.clientY, view };
  };

  const onPointerMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    setView({
      yawDeg: drag.view.yawDeg + dx * 0.5,
      pitchDeg: Math.max(-89, Math.min(89, drag.view.pitchDeg + dy * 0.5)),
      zoom: drag.view.zoom,
    });
  };

  const endDrag = (event: React.PointerEvent<SVGSVGElement>) => {
    if (dragRef.current) {
      dragRef.current = null;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    }
  };

  if (!bounds || !geometry) {
    return (
      <div className="af-cad-viewport flex items-center justify-center text-xs" style={{ height: 200, color: '#7688a6' }} data-testid="cad-artifact-viewer-empty">
        No STL triangles to preview.
      </div>
    );
  }

  return (
    <div data-testid="cad-artifact-viewer" className="rounded-lg overflow-hidden" style={{ background: 'rgba(0,0,0,0.28)', border: '1px solid rgba(0,212,255,0.10)' }}>
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5" style={{ borderBottom: '1px solid rgba(0,212,255,0.08)' }}>
        <span className="text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
          {label} · {triangles.length} triangles · bounds {bounds.size.map((value) => value.toFixed(3)).join(' × ')}
        </span>
        <button
          type="button"
          onClick={() => setView({ yawDeg: -35, pitchDeg: 24, zoom: 1 })}
          className="ml-auto flex items-center gap-1 px-2 py-0.5 rounded text-xs"
          style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.2)', color: '#00d4ff', fontSize: 10 }}
        >
          <RotateCcw size={10} /> Reset view
        </button>
      </div>
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        className="w-full h-auto block"
        style={{ touchAction: 'none', cursor: 'grab', maxHeight: 300 }}
        role="img"
        aria-label={`${label} of ${triangles.length} triangles`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onWheel={(event) => {
          event.preventDefault();
          const factor = event.deltaY > 0 ? 0.9 : 1.1;
          setView((previous) => ({ ...previous, zoom: Math.max(0.2, Math.min(6, previous.zoom * factor)) }));
        }}
      >
        <rect width={WIDTH} height={HEIGHT} fill="#07101d" />
        {geometry.projected.map((triangle, index) => (
          <polygon
            key={index}
            points={triangle.points.map((point) => `${point.x.toFixed(2)},${point.y.toFixed(2)}`).join(' ')}
            fill="rgba(0,212,255,0.05)"
            stroke={index % 2 === 0 ? '#00d4ff' : '#0066ff'}
            strokeWidth="0.55"
          />
        ))}
      </svg>
      <div className="px-2 py-1 text-xs" style={{ color: '#5b6580', fontSize: 10 }}>
        Drag to rotate · wheel to zoom{geometry.truncated > 0 ? ` · preview omits ${geometry.truncated} triangles` : ''}
      </div>
    </div>
  );
};

export default CADArtifactViewer;
