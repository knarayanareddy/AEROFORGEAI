// Browser preview for a created CAD part.
//
// When a manifest-verified STL exists for the 3-D mounting bracket, the STL
// wireframe viewer is authoritative. Otherwise a parametric 2-D preview is
// drawn from the saved design parameters only; it is clearly labelled as not
// the manifest artifact and makes no QA, mesh, or physics claim.

import React from 'react';
import { CADArtifactViewer } from './CADArtifactViewer';
import type { Triangle3 } from '../../lib/cadArtifacts';
import {
  bracketPlanMm,
  parseCadPartDesign,
  wedgeOutlineM,
  type CadPartDesign,
} from '../../lib/cadPartDesign';

interface CADPartPreviewProps {
  design: CadPartDesign | null;
  stlTriangles?: readonly Triangle3[] | null;
  stlLabel?: string;
}

const SVG_WIDTH = 360;
const SVG_HEIGHT = 220;
const PADDING = 34;

function fitScale(
  widthWorld: number,
  heightWorld: number,
): number {
  const usableWidth = SVG_WIDTH - PADDING * 2;
  const usableHeight = SVG_HEIGHT - PADDING * 2 - 18;
  const safeWidth = Math.max(widthWorld, 1e-9);
  const safeHeight = Math.max(heightWorld, 1e-9);
  return Math.min(usableWidth / safeWidth, usableHeight / safeHeight);
}

function formatMm(value: number, digits = 1): string {
  return Number(value.toFixed(digits)).toString();
}

const NOTE_STYLE: React.CSSProperties = { color: '#7688a6', fontSize: 10, lineHeight: 1.5 };

function WedgePreview({ thetaDeg }: { thetaDeg: number }) {
  const points = wedgeOutlineM(thetaDeg);
  const minX = -1;
  const maxX = 3;
  const minY = 0;
  const maxY = 1;
  const scale = fitScale(maxX - minX, maxY - minY);
  const offsetX = (SVG_WIDTH - (maxX - minX) * scale) / 2;
  const offsetY = (SVG_HEIGHT - (maxY - minY) * scale) / 2 + 6;
  const tx = (x: number) => offsetX + (x - minX) * scale;
  const ty = (y: number) => offsetY + (maxY - y) * scale;
  const polygon = points.map((point) => `${tx(point.x).toFixed(2)},${ty(point.y).toFixed(2)}`).join(' ');
  const rampY = Math.tan((thetaDeg * Math.PI) / 180);
  const rampMid = { x: 0.5, y: rampY / 2 };

  return (
    <div data-testid="cad-part-preview" className="rounded-lg overflow-hidden" style={{ background: 'rgba(0,0,0,0.28)', border: '1px solid rgba(0,212,255,0.10)' }}>
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5" style={{ borderBottom: '1px solid rgba(0,212,255,0.08)' }}>
        <span className="text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
          wedge-2d · parametric 2-D preview
        </span>
      </div>
      <svg
        data-testid="cad-part-preview-wedge"
        viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
        className="w-full h-auto block"
        style={{ maxHeight: 240 }}
        role="img"
        aria-label={`Parametric 2-D wedge preview at ${formatMm(thetaDeg, 2)} degrees`}
      >
        <rect width={SVG_WIDTH} height={SVG_HEIGHT} fill="#07101d" />
        <polygon points={polygon} fill="rgba(0,212,255,0.10)" stroke="#00d4ff" strokeWidth="1.4" />
        <text x={tx(rampMid.x) + 8} y={ty(rampMid.y) - 4} fill="#ffd27a" fontSize="10" fontFamily="monospace">
          θ {formatMm(thetaDeg, 2)}°
        </text>
        <text x={offsetX} y={SVG_HEIGHT - 22} fill="#8ba8cc" fontSize="9.5" fontFamily="monospace">
          ramp height {rampY.toFixed(4)} m ({formatMm(rampY * 1000, 1)} mm)
        </text>
        <text x={offsetX} y={SVG_HEIGHT - 8} fill="#5b6580" fontSize="9.5" fontFamily="monospace">
          bounds X −1…3 m · Y 0…1 m
        </text>
      </svg>
      <div className="px-2 py-1" data-testid="cad-part-preview-note" style={NOTE_STYLE}>
        Preview is drawn from saved parameters and is not the manifest artifact or hash-verified
        geometry. The job manifest has STEP and DXF exports; no STL is produced for wedge-2d.
      </div>
    </div>
  );
}

function BracketPlanPreview({ design }: { design: Extract<CadPartDesign, { template: 'mounting-bracket-3d' }> }) {
  const plan = bracketPlanMm(design.bracket);
  const minX = -plan.lengthMm / 2;
  const maxX = plan.lengthMm / 2;
  const minY = -plan.widthMm / 2;
  const maxY = plan.widthMm / 2;
  const scale = fitScale(maxX - minX, maxY - minY);
  const offsetX = (SVG_WIDTH - (maxX - minX) * scale) / 2;
  const offsetY = (SVG_HEIGHT - (maxY - minY) * scale) / 2 + 4;
  const tx = (x: number) => offsetX + (x - minX) * scale;
  const ty = (y: number) => offsetY + (maxY - y) * scale;
  const rectX = tx(minX);
  const rectY = ty(maxY);
  const rectWidth = (maxX - minX) * scale;
  const rectHeight = (maxY - minY) * scale;
  const corner = plan.cornerRadiusMm * scale;

  return (
    <div data-testid="cad-part-preview" className="rounded-lg overflow-hidden" style={{ background: 'rgba(0,0,0,0.28)', border: '1px solid rgba(0,212,255,0.10)' }}>
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5" style={{ borderBottom: '1px solid rgba(0,212,255,0.08)' }}>
        <span className="text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
          mounting-bracket-3d · parametric top-plan preview
        </span>
      </div>
      <svg
        data-testid="cad-part-preview-bracket"
        viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
        className="w-full h-auto block"
        style={{ maxHeight: 240 }}
        role="img"
        aria-label={`Parametric top-plan preview of a ${formatMm(plan.lengthMm)} by ${formatMm(plan.widthMm)} millimetre mounting bracket`}
      >
        <rect width={SVG_WIDTH} height={SVG_HEIGHT} fill="#07101d" />
        <rect
          x={rectX.toFixed(2)}
          y={rectY.toFixed(2)}
          width={rectWidth.toFixed(2)}
          height={rectHeight.toFixed(2)}
          rx={corner.toFixed(2)}
          ry={corner.toFixed(2)}
          fill="rgba(0,212,255,0.10)"
          stroke="#00d4ff"
          strokeWidth="1.4"
        />
        {plan.holes.map((hole, index) => (
          <circle
            key={index}
            cx={tx(hole.xMm).toFixed(2)}
            cy={ty(hole.yMm).toFixed(2)}
            r={Math.max(1, hole.radiusMm * scale).toFixed(2)}
            fill="#07101d"
            stroke="#00ff88"
            strokeWidth="1.1"
          />
        ))}
        <text x={offsetX} y={SVG_HEIGHT - 8} fill="#8ba8cc" fontSize="9.5" fontFamily="monospace">
          {formatMm(plan.lengthMm)} × {formatMm(plan.widthMm)} × {formatMm(plan.thicknessMm)} mm · 4 holes
        </text>
      </svg>
      <div className="px-2 py-1" data-testid="cad-part-preview-note" style={NOTE_STYLE}>
        Preview is drawn from saved parameters and is not the manifest artifact or hash-verified
        geometry. A manifest STL preview replaces this plan when the STL artifact is available.
      </div>
    </div>
  );
}

export const CADPartPreview: React.FC<CADPartPreviewProps> = ({
  design,
  stlTriangles = null,
  stlLabel = 'part.stl',
}) => {
  const parsed = parseCadPartDesign(design);
  if (!parsed) {
    return (
      <div
        data-testid="cad-part-preview-empty"
        className="rounded-lg px-3 py-4 text-xs"
        style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc' }}
      >
        No valid part parameters are saved for a preview.
      </div>
    );
  }

  if (
    parsed.template === 'mounting-bracket-3d' &&
    stlTriangles &&
    stlTriangles.length > 0
  ) {
    return (
      <div data-testid="cad-part-preview" className="space-y-1">
        <div data-testid="cad-part-preview-stl">
          <CADArtifactViewer triangles={stlTriangles} label={stlLabel} />
        </div>
        <div data-testid="cad-part-preview-note" className="px-1" style={NOTE_STYLE}>
          STL preview uses the manifest-verified artifact bytes; parametric parameters remain
          editable in the CAD Job panel.
        </div>
      </div>
    );
  }

  if (parsed.template === 'wedge-2d') {
    return <WedgePreview thetaDeg={parsed.thetaDeg} />;
  }
  return <BracketPlanPreview design={parsed} />;
};

export default CADPartPreview;
