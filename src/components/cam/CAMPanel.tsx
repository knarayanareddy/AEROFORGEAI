// Browser 2.5D CAM planner panel.
//
// It reads the saved CAD part parameters from the latest CAD job (or a default
// mounting bracket), lets the user edit basic tool settings, and generates
// deterministic profile/hole toolpaths and generic G-code locally. It is not a
// post-processor and makes no machining validation claim.

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Download, Play, Wrench } from 'lucide-react';
import { ProvenanceChip } from '@aeroforge-provenance';
import { BRACKET_DEFAULT_MM } from '../../lib/cadJobRequest';
import { designFromWireRequest, type CadPartDesign } from '../../lib/cadPartDesign';
import {
  CAM_DEFAULT_TOOL,
  generateCamPlan,
  type CamPlan,
  type CamToolInput,
} from '../../lib/cam';
import {
  readLatestCadJob,
  saveBlob,
  subscribeLatestCadJob,
} from '../../lib/cadWorkspaceStore';

const PREVIEW_WIDTH = 380;
const PREVIEW_HEIGHT = 250;
const PREVIEW_PADDING = 26;

const TOOL_FIELDS: Array<{
  key: keyof CamToolInput;
  label: string;
  testId: string;
  step: number;
  min: number;
  max: number;
}> = [
  { key: 'toolDiameterMm', label: 'Tool diameter (mm)', testId: 'cam-tool-diameter', step: 0.5, min: 0.5, max: 50 },
  { key: 'cutDepthPerPassMm', label: 'Cut depth per pass (mm)', testId: 'cam-cut-depth', step: 0.5, min: 0.1, max: 50 },
  { key: 'feedRateMmPerMin', label: 'Feed rate (mm/min)', testId: 'cam-feed-rate', step: 50, min: 1, max: 20000 },
  { key: 'plungeRateMmPerMin', label: 'Plunge rate (mm/min)', testId: 'cam-plunge-rate', step: 10, min: 1, max: 10000 },
  { key: 'spindleRpm', label: 'Spindle speed (RPM)', testId: 'cam-spindle-rpm', step: 500, min: 100, max: 60000 },
  { key: 'safeZmm', label: 'Safe Z (mm)', testId: 'cam-safe-z', step: 1, min: 1, max: 100 },
];

const DEFAULT_DESIGN: CadPartDesign = {
  template: 'mounting-bracket-3d',
  bracket: { ...BRACKET_DEFAULT_MM },
};

function loadSavedDesign(): { design: CadPartDesign; fromSaved: boolean } {
  const latest = readLatestCadJob();
  const request = latest?.request as { template?: unknown; parameters?: unknown } | undefined;
  const parsed = request ? designFromWireRequest(request.template, request.parameters) : null;
  if (parsed) return { design: parsed, fromSaved: true };
  return { design: { template: 'mounting-bracket-3d', bracket: { ...BRACKET_DEFAULT_MM } }, fromSaved: false };
}

function CamPreview({ plan }: { plan: CamPlan }) {
  const geometry = useMemo(() => {
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const toolpath of plan.toolpaths) {
      for (const point of toolpath.points) {
        minX = Math.min(minX, point.xMm);
        maxX = Math.max(maxX, point.xMm);
        minY = Math.min(minY, point.yMm);
        maxY = Math.max(maxY, point.yMm);
      }
    }
    if (!Number.isFinite(minX) || !Number.isFinite(minY)) return null;
    const width = Math.max(maxX - minX, 1e-6);
    const height = Math.max(maxY - minY, 1e-6);
    const usableW = PREVIEW_WIDTH - PREVIEW_PADDING * 2;
    const usableH = PREVIEW_HEIGHT - PREVIEW_PADDING * 2;
    const scale = Math.min(usableW / width, usableH / height);
    const offsetX = (PREVIEW_WIDTH - width * scale) / 2;
    const offsetY = (PREVIEW_HEIGHT - height * scale) / 2;
    const tx = (x: number) => offsetX + (x - minX) * scale;
    const ty = (y: number) => PREVIEW_HEIGHT - (offsetY + (y - minY) * scale);
    const segments: Array<{ x1: number; y1: number; x2: number; y2: number; rapid: boolean }> = [];
    for (const toolpath of plan.toolpaths) {
      for (let index = 1; index < toolpath.points.length; index += 1) {
        const from = toolpath.points[index - 1];
        const to = toolpath.points[index];
        segments.push({
          x1: tx(from.xMm),
          y1: ty(from.yMm),
          x2: tx(to.xMm),
          y2: ty(to.yMm),
          rapid: to.mode === 'rapid',
        });
      }
    }
    return { segments };
  }, [plan]);

  if (!geometry) {
    return (
      <div
        data-testid="cam-preview"
        className="af-cad-viewport flex items-center justify-center text-xs"
        style={{ height: 200, color: '#7688a6' }}
      >
        No toolpath preview.
      </div>
    );
  }

  return (
    <div
      data-testid="cam-preview"
      className="rounded-lg overflow-hidden"
      style={{ background: 'rgba(0,0,0,0.28)', border: '1px solid rgba(0,212,255,0.10)' }}
    >
      <svg
        viewBox={`0 0 ${PREVIEW_WIDTH} ${PREVIEW_HEIGHT}`}
        className="w-full h-auto block"
        style={{ maxHeight: 260 }}
        role="img"
        aria-label={`CAM top view toolpath preview for ${plan.template}`}
      >
        <rect width={PREVIEW_WIDTH} height={PREVIEW_HEIGHT} fill="#07101d" />
        {geometry.segments.map((segment, index) => (
          <line
            key={index}
            x1={segment.x1.toFixed(2)}
            y1={segment.y1.toFixed(2)}
            x2={segment.x2.toFixed(2)}
            y2={segment.y2.toFixed(2)}
            stroke={segment.rapid ? '#5b6580' : '#00d4ff'}
            strokeWidth={segment.rapid ? 0.6 : 0.95}
            strokeDasharray={segment.rapid ? '3 3' : undefined}
          />
        ))}
      </svg>
      <div className="px-2 py-1 text-xs" style={{ color: '#5b6580', fontSize: 10 }}>
        Top view (XY) · solid cyan = feed cut · dashed gray = rapid move
      </div>
    </div>
  );
}

export const CAMPanel: React.FC = () => {
  const [design, setDesign] = useState<CadPartDesign>(DEFAULT_DESIGN);
  const [fromSaved, setFromSaved] = useState(false);
  const [tool, setTool] = useState<CamToolInput>({ ...CAM_DEFAULT_TOOL });
  const [plan, setPlan] = useState<CamPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const planRef = useRef<CamPlan | null>(null);
  planRef.current = plan;

  useEffect(() => {
    const apply = () => {
      const loaded = loadSavedDesign();
      setDesign(loaded.design);
      setFromSaved(loaded.fromSaved);
      setPlan(null);
      setError(null);
    };
    apply();
    return subscribeLatestCadJob(apply);
  }, []);

  const handleGenerate = () => {
    try {
      const next = generateCamPlan(design, tool);
      setPlan(next);
      setError(null);
    } catch (caught) {
      setPlan(null);
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  };

  const handleDownload = () => {
    const current = planRef.current;
    if (!current) return;
    try {
      saveBlob(new Blob([current.gcode], { type: 'text/plain;charset=utf-8' }), 'aeroforge-cam-plan.nc');
    } catch {
      // Object URLs can be unavailable in a headless test environment.
    }
  };

  return (
    <div className="af-glass-card p-4" style={{ border: '1px solid rgba(0,212,255,0.22)' }} data-testid="cam-panel">
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Wrench size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>
          CAM — 2.5D toolpath and G-code planning
        </span>
        <ProvenanceChip
          source="derived"
          detail="Toolpaths and G-code are generated locally from saved CAD part parameters. This is a generic planning aid, not a machine post-processor or a machining validation."
          className="ml-auto"
        />
      </div>
      <p className="text-xs mb-2" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        Profile and hole passes for the two constrained CAD templates, with multi-pass depth control.
        Generic G-code only; verify tool, speeds, feeds, work offsets and clearances before cutting.
      </p>

      <div className="text-xs mb-3" style={{ color: fromSaved ? '#8ba8cc' : '#ffd27a', fontSize: 10 }} data-testid="cam-part-source">
        {fromSaved
          ? 'Using saved CAD part parameters from the latest job.'
          : 'Using default mounting bracket (no saved CAD part yet).'}
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
        {TOOL_FIELDS.map((field) => (
          <label key={field.key} className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{field.label}</span>
            <input
              data-testid={field.testId}
              type="number"
              className="af-input w-full text-xs"
              min={field.min}
              max={field.max}
              step={field.step}
              value={Number.isFinite(tool[field.key]) ? tool[field.key] : ''}
              onChange={(event) => {
                const value = event.target.value === '' ? Number.NaN : Number(event.target.value);
                setTool((previous) => ({ ...previous, [field.key]: value }));
              }}
            />
          </label>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2 mt-3">
        <button
          data-testid="cam-generate"
          onClick={handleGenerate}
          className="af-btn-primary flex items-center gap-2 text-xs"
        >
          <Play size={12} /> Generate CAM plan
        </button>
        {plan && (
          <button
            data-testid="cam-download-gcode"
            onClick={handleDownload}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
            style={{
              background: 'rgba(0,255,136,0.10)',
              border: '1px solid rgba(0,255,136,0.30)',
              color: '#00ff88',
            }}
          >
            <Download size={12} /> Download G-code (.nc)
          </button>
        )}
      </div>

      {error && (
        <div
          data-testid="cam-error"
          role="alert"
          className="mt-2 rounded-md border px-3 py-2 text-xs"
          style={{ color: '#ffd27a', borderColor: 'rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}
        >
          <AlertTriangle size={12} className="inline mr-2" /> {error}
        </div>
      )}

      {plan && (
        <div className="mt-3 space-y-3">
          <CamPreview plan={plan} />
          <div
            data-testid="cam-stats"
            className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs font-mono"
            style={{ color: '#8ba8cc', fontSize: 10 }}
          >
            <div className="rounded-md px-2 py-1.5" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)' }}>
              template: {plan.template}
            </div>
            <div className="rounded-md px-2 py-1.5" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)' }}>
              passes: {plan.stats.passCount} · holes: {plan.stats.holeCount}
            </div>
            <div className="rounded-md px-2 py-1.5" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)' }}>
              cut: {plan.stats.cutLengthMm.toFixed(1)} mm
            </div>
            <div className="rounded-md px-2 py-1.5" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)' }}>
              est. time: {plan.stats.estimatedMinutes.toFixed(2)} min
            </div>
          </div>

          <ul data-testid="cam-warnings" className="text-xs space-y-1" style={{ color: '#ffd27a', fontSize: 10 }}>
            {plan.warnings.map((warning) => (
              <li key={warning}>• {warning}</li>
            ))}
          </ul>

          <pre
            data-testid="cam-gcode"
            className="af-terminal rounded-lg p-3 text-xs font-mono overflow-auto"
            style={{ maxHeight: 220, color: '#8ba8cc', fontSize: 10 }}
          >
            {plan.gcode}
          </pre>
        </div>
      )}
    </div>
  );
};

export default CAMPanel;
