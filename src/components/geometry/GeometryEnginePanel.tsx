// Real geometry panel: shows the browser sketch and manifest-verified CAD job
// artifacts instead of static preview sketches. It never invents geometry.

import React, { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Box, CheckCircle, ChevronRight, Layers, RefreshCw } from 'lucide-react';
import { ProvenanceChip } from '@aeroforge-provenance';
import { jobServiceAuthHeaders } from '../../lib/jobService';
import { CADArtifactViewer } from '../cad/CADArtifactViewer';
import { CADPartPreview } from '../cad/CADPartPreview';
import { designFromWireRequest } from '../../lib/cadPartDesign';
import {
  arcPoint,
  arcSweepDeg,
  documentBounds,
  ellipsePolyline,
  formatNumber,
  insertWorldEntities,
  rectangleCorners,
  splinePoints,
  validateSketchDocument,
  type CadSketchDocument,
  type SketchEntity,
} from '../../lib/cadSketch';
import { parseStl, type ParsedStl } from '../../lib/cadArtifacts';
import {
  downloadVerifiedArtifact,
  formatBytes,
  readLatestCadJob,
  readLatestSketchRaw,
  subscribeLatestCadJob,
  subscribeLatestSketch,
  type LatestCadJob,
} from '../../lib/cadWorkspaceStore';

interface GeometryEnginePanelProps {
  onOpenStudio?: () => void;
}

interface QaSummary {
  passed: boolean;
  checksPassed: number;
  checksTotal: number;
  tool?: string;
  areaM2?: number | null;
  volumeM3?: number | null;
}

interface MeshSummary {
  passed: boolean;
  dimension?: number;
  nodes?: number;
  elements?: number;
  minQuality?: number;
  minAngleDeg?: number;
}

interface FacesSummary {
  template?: string;
  dimension?: number;
  areaM2?: number | null;
  volumeM3?: number | null;
  tagNames: string[];
}

type Loadable<T> =
  | { state: 'idle' }
  | { state: 'loaded'; value: T }
  | { state: 'missing' }
  | { state: 'error'; error: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function parseQa(raw: unknown): QaSummary | null {
  if (!isRecord(raw) || typeof raw.passed !== 'boolean') return null;
  const checks = isRecord(raw.checks) ? raw.checks : {};
  const entries = Object.values(checks).filter((value): value is boolean => typeof value === 'boolean');
  const expected = isRecord(raw.expected) ? raw.expected : null;
  const tool = isRecord(raw.tool) && typeof raw.tool.name === 'string'
    ? `${raw.tool.name}${typeof raw.tool.version === 'string' ? ` ${raw.tool.version}` : ''}`
    : undefined;
  return {
    passed: raw.passed,
    checksPassed: entries.filter(Boolean).length,
    checksTotal: entries.length,
    tool,
    areaM2: expected && typeof expected.area_m2 === 'number' ? expected.area_m2 : null,
    volumeM3: expected && typeof expected.volume_m3 === 'number' ? expected.volume_m3 : null,
  };
}

function parseMeshGate(raw: unknown): MeshSummary | null {
  if (!isRecord(raw) || typeof raw.passed !== 'boolean') return null;
  const quality = isRecord(raw.quality) ? raw.quality : null;
  return {
    passed: raw.passed,
    dimension: typeof raw.dimension === 'number' ? raw.dimension : undefined,
    nodes: quality && typeof quality.nodes === 'number' ? quality.nodes : undefined,
    elements: quality && typeof quality.elements === 'number' ? quality.elements : undefined,
    minQuality: quality && typeof quality.min_quality === 'number' ? quality.min_quality : undefined,
    minAngleDeg: quality && typeof quality.min_angle_deg === 'number' ? quality.min_angle_deg : undefined,
  };
}

function parseFaces(raw: unknown): FacesSummary | null {
  if (!isRecord(raw) || raw.schema !== 'aeroforge.geometry.v2') return null;
  const tags = isRecord(raw.tags) ? Object.keys(raw.tags) : [];
  return {
    template: typeof raw.template === 'string' ? raw.template : undefined,
    dimension: typeof raw.dimension === 'number' ? raw.dimension : undefined,
    areaM2: typeof raw.expected_area_m2 === 'number' ? raw.expected_area_m2 : null,
    volumeM3: typeof raw.expected_volume_m3 === 'number' ? raw.expected_volume_m3 : null,
    tagNames: tags,
  };
}

const STL_NAME_BY_TEMPLATE: Record<string, string> = {
  'mounting-bracket-3d': 'part.stl',
  'flange-3d': 'flange.stl',
  'general-3d': 'model.stl',
  'step-import-3d': 'imported.stl',
  'assembly-3d': 'assembly.stl',
};
const STL_PRIORITY = ['part.stl', 'flange.stl', 'model.stl', 'imported.stl', 'assembly.stl'];

/** Select the manifest-declared STL artifact by actual name, never a fixed stem. */
// eslint-disable-next-line react-refresh/only-export-components
export function selectStlArtifact<T extends { name: string }>(artifacts: readonly T[], template?: string): T | null {
  const candidates = artifacts.filter((item) => {
    const lower = item.name.toLowerCase();
    return lower.endsWith('.stl') && !lower.startsWith('manifest');
  });
  if (candidates.length === 0) return null;
  const preferredName = template ? STL_NAME_BY_TEMPLATE[template] : undefined;
  if (preferredName) {
    const preferred = candidates.find((item) => item.name.toLowerCase() === preferredName);
    if (preferred) return preferred;
  }
  for (const name of STL_PRIORITY) {
    const match = candidates.find((item) => item.name.toLowerCase() === name);
    if (match) return match;
  }
  return [...candidates].sort((a, b) => a.name.localeCompare(b.name))[0];
}

// ── Sketch preview (actual entities from CAD Studio, not a mockup) ───────────

function SketchPreview({ doc }: { doc: CadSketchDocument }) {
  const bounds = documentBounds(doc);
  if (!bounds) {
    return (
      <div className="flex items-center justify-center text-xs" style={{ height: 260, color: '#7688a6' }} data-testid="geometry-sketch-empty">
        The saved sketch has no entities yet.
      </div>
    );
  }
  const width = Math.max(bounds.maxX - bounds.minX, 1e-6);
  const height = Math.max(bounds.maxY - bounds.minY, 1e-6);
  const padding = Math.max(width, height) * 0.09;
  const minX = bounds.minX - padding;
  const minY = bounds.minY - padding;
  const viewW = width + padding * 2;
  const viewH = height + padding * 2;
  const tx = (x: number) => x - minX;
  const ty = (y: number) => viewH - (y - minY);
  const layers = new Map(doc.layers.map((layer) => [layer.id, layer]));

  const renderEntity = (entity: SketchEntity, inheritedColor?: string, skipLayerCheck = false): React.ReactNode => {
    const layer = layers.get(entity.layer);
    if (!skipLayerCheck && (!layer || !layer.visible)) return null;
    const color = entity.color ?? inheritedColor ?? layer?.color ?? '#00d4ff';
    const common = { fill: 'none', stroke: color, strokeWidth: Math.max(viewW, viewH) * 0.003 };
    switch (entity.type) {
      case 'line':
        return <line x1={formatNumber(tx(entity.p1.x), 3)} y1={formatNumber(ty(entity.p1.y), 3)} x2={formatNumber(tx(entity.p2.x), 3)} y2={formatNumber(ty(entity.p2.y), 3)} {...common} />;
      case 'polyline':
        return entity.closed
          ? <polygon points={entity.points.map((point) => `${formatNumber(tx(point.x), 3)},${formatNumber(ty(point.y), 3)}`).join(' ')} {...common} />
          : <polyline points={entity.points.map((point) => `${formatNumber(tx(point.x), 3)},${formatNumber(ty(point.y), 3)}`).join(' ')} {...common} />;
      case 'rectangle':
        return <polygon points={rectangleCorners(entity).map((point) => `${formatNumber(tx(point.x), 3)},${formatNumber(ty(point.y), 3)}`).join(' ')} {...common} />;
      case 'circle':
        return <circle cx={formatNumber(tx(entity.center.x), 3)} cy={formatNumber(ty(entity.center.y), 3)} r={formatNumber(entity.radius, 3)} {...common} />;
      case 'arc': {
        const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
        const segments = Math.max(8, Math.min(96, Math.ceil(sweep / 6)));
        const points: string[] = [];
        for (let index = 0; index <= segments; index += 1) {
          const point = arcPoint(entity.center, entity.radius, entity.startAngleDeg + (sweep * index) / segments);
          points.push(`${formatNumber(tx(point.x), 3)},${formatNumber(ty(point.y), 3)}`);
        }
        return <polyline points={points.join(' ')} {...common} />;
      }
      case 'ellipse': {
        const points = ellipsePolyline(entity, 72).map((point) => `${formatNumber(tx(point.x), 3)},${formatNumber(ty(point.y), 3)}`).join(' ');
        return <polygon points={points} {...common} />;
      }
      case 'spline': {
        const points = splinePoints(entity).map((point) => `${formatNumber(tx(point.x), 3)},${formatNumber(ty(point.y), 3)}`).join(' ');
        return entity.closed
          ? <polygon points={points} {...common} />
          : <polyline points={points} {...common} />;
      }
      case 'text':
        return (
          <text
            x={formatNumber(tx(entity.position.x), 3)}
            y={formatNumber(ty(entity.position.y), 3)}
            fill={color}
            fontFamily="monospace"
            fontSize={formatNumber(Math.max(entity.height, viewH * 0.025), 3)}
          >
            {entity.value}
          </text>
        );
      case 'insert': {
        const children = insertWorldEntities(doc, entity, { colorOverride: entity.color });
        return (
          <g data-insert-id={entity.id} data-block-id={entity.blockId}>
            {children.map((child) => (
              <React.Fragment key={`${entity.id}-${child.id}`}>{renderEntity(child, color, true)}</React.Fragment>
            ))}
          </g>
        );
      }
      case 'dimension': {
        const dx = entity.end.x - entity.start.x;
        const dy = entity.end.y - entity.start.y;
        const length = Math.hypot(dx, dy);
        const nx = length > 0 ? -dy / length : 0;
        const ny = length > 0 ? dx / length : 1;
        const a = { x: entity.start.x + nx * entity.offset, y: entity.start.y + ny * entity.offset };
        const b = { x: entity.end.x + nx * entity.offset, y: entity.end.y + ny * entity.offset };
        const label = entity.label ?? `${formatNumber(length, 2)} mm`;
        return (
          <g>
            <line x1={formatNumber(tx(a.x), 3)} y1={formatNumber(ty(a.y), 3)} x2={formatNumber(tx(b.x), 3)} y2={formatNumber(ty(b.y), 3)} {...common} />
            <line x1={formatNumber(tx(entity.start.x), 3)} y1={formatNumber(ty(entity.start.y), 3)} x2={formatNumber(tx(a.x), 3)} y2={formatNumber(ty(a.y), 3)} {...common} />
            <line x1={formatNumber(tx(entity.end.x), 3)} y1={formatNumber(ty(entity.end.y), 3)} x2={formatNumber(tx(b.x), 3)} y2={formatNumber(ty(b.y), 3)} {...common} />
            <text x={formatNumber(tx((a.x + b.x) / 2), 3)} y={formatNumber(ty((a.y + b.y) / 2), 3)} fill={color} fontFamily="monospace" fontSize={formatNumber(Math.max(viewH * 0.04, 1), 3)}>
              {label}
            </text>
          </g>
        );
      }
    }
  };

  return (
    <div data-testid="geometry-sketch-preview" className="rounded-lg overflow-hidden" style={{ background: '#07101d', border: '1px solid rgba(0,212,255,0.10)' }}>
      <svg viewBox={`0 0 ${formatNumber(viewW, 3)} ${formatNumber(viewH, 3)}`} className="w-full h-auto block" style={{ maxHeight: 300 }} role="img" aria-label={`CAD Studio sketch ${doc.name}`}>
        <rect x="0" y="0" width={formatNumber(viewW, 3)} height={formatNumber(viewH, 3)} fill="#07101d" />
        {doc.entities.map((entity) => <React.Fragment key={entity.id}>{renderEntity(entity)}</React.Fragment>)}
      </svg>
    </div>
  );
}

// ── Main panel ────────────────────────────────────────────────────────────────

const GeometryEnginePanel: React.FC<GeometryEnginePanelProps> = ({ onOpenStudio }) => {
  const [sketch, setSketch] = useState<CadSketchDocument | null>(null);
  const [sketchError, setSketchError] = useState<string | null>(null);
  const [latestJob, setLatestJob] = useState<LatestCadJob | null>(null);
  const [jobLoading, setJobLoading] = useState(false);
  const [jobError, setJobError] = useState<string | null>(null);
  const [qa, setQa] = useState<Loadable<QaSummary>>({ state: 'idle' });
  const [mesh, setMesh] = useState<Loadable<MeshSummary>>({ state: 'idle' });
  const [faces, setFaces] = useState<Loadable<FacesSummary>>({ state: 'idle' });
  const [stl, setStl] = useState<ParsedStl | null>(null);
  const [stlName, setStlName] = useState<string | null>(null);
  const [stlError, setStlError] = useState<string | null>(null);

  const loadSketch = () => {
    const raw = readLatestSketchRaw();
    if (!raw) {
      setSketch(null);
      setSketchError(null);
      return;
    }
    try {
      const validation = validateSketchDocument(JSON.parse(raw) as unknown);
      if (!validation.ok) {
        setSketch(null);
        setSketchError(validation.error);
        return;
      }
      setSketch(validation.document);
      setSketchError(null);
    } catch (error) {
      setSketch(null);
      setSketchError(`Saved sketch is not valid JSON: ${errorMessage(error)}`);
    }
  };

  useEffect(() => {
    loadSketch();
    setLatestJob(readLatestCadJob());
    const unsubscribeSketch = subscribeLatestSketch(loadSketch);
    const unsubscribeJob = subscribeLatestCadJob(() => setLatestJob(readLatestCadJob()));
    return () => {
      unsubscribeSketch();
      unsubscribeJob();
    };
  }, []);

  const jobSignature = latestJob
    ? `${latestJob.jobId}:${latestJob.descriptor.artifacts.map((item) => `${item.name}:${item.sha256}`).join('|')}`
    : '';

  useEffect(() => {
    if (!latestJob) {
      setJobLoading(false);
      setJobError(null);
      setQa({ state: 'idle' });
      setMesh({ state: 'idle' });
      setFaces({ state: 'idle' });
      setStl(null);
      setStlName(null);
      setStlError(null);
      return;
    }
    let cancelled = false;
    setJobLoading(true);
    setJobError(null);
    setStl(null);
    setStlName(null);
    setStlError(null);
    setQa({ state: 'idle' });
    setMesh({ state: 'idle' });
    setFaces({ state: 'idle' });

    const entryFor = (name: string) => latestJob.descriptor.artifacts.find((item) => item.name === name);
    const loadJson = async <T,>(name: string, parse: (raw: unknown) => T | null): Promise<[Loadable<T>, string | null]> => {
      const entry = entryFor(name);
      if (!entry) return [{ state: 'missing' }, null];
      try {
        const artifact = await downloadVerifiedArtifact(latestJob.jobId, entry.name, entry.sha256, fetch, jobServiceAuthHeaders);
        const parsed = parse(JSON.parse(await artifact.blob.text()) as unknown);
        if (!parsed) return [{ state: 'error', error: `${name} has an unexpected format.` }, null];
        return [{ state: 'loaded', value: parsed }, null];
      } catch (error) {
        return [{ state: 'error', error: errorMessage(error) }, errorMessage(error)];
      }
    };

    void (async () => {
      const [qaResult, meshResult, facesResult] = await Promise.all([
        loadJson('geometry-qa.json', parseQa),
        loadJson('mesh-gate.json', parseMeshGate),
        loadJson('faces.json', parseFaces),
      ]);
      if (cancelled) return;
      setQa(qaResult[0]);
      setMesh(meshResult[0]);
      setFaces(facesResult[0]);
      const errors = [qaResult[1], meshResult[1], facesResult[1]].filter((value): value is string => Boolean(value));
      if (errors.length > 0) {
        setJobError(`Job artifact service: ${errors[0]}`);
      }
      const stlEntry = selectStlArtifact(latestJob.descriptor.artifacts, latestJob.request?.template);
      if (stlEntry) {
        if (!cancelled) setStlName(stlEntry.name);
        try {
          const artifact = await downloadVerifiedArtifact(latestJob.jobId, stlEntry.name, stlEntry.sha256, fetch, jobServiceAuthHeaders);
          const parsed = parseStl(await artifact.blob.arrayBuffer());
          if (!cancelled) setStl(parsed);
        } catch (error) {
          if (!cancelled) setStlError(errorMessage(error));
        }
      }
      if (!cancelled) setJobLoading(false);
    })();

    return () => { cancelled = true; };
  }, [jobSignature, latestJob]);

  const sketchStats = useMemo(() => {
    if (!sketch) return null;
    const box = documentBounds(sketch);
    const visibleLayers = sketch.layers.filter((layer) => layer.visible).length;
    const typeCounts = new Map<string, number>();
    for (const entity of sketch.entities) typeCounts.set(entity.type, (typeCounts.get(entity.type) ?? 0) + 1);
    const entitySummary = Array.from(typeCounts, ([type, count]) => `${count} ${type}`).join(' · ');
    return { entityCount: sketch.entities.length, layerCount: sketch.layers.length, visibleLayers, bounds: box, entitySummary };
  }, [sketch]);

  const rawJobRequest = latestJob?.request as { template?: unknown; parameters?: unknown } | undefined;
  const partDesign = rawJobRequest
    ? designFromWireRequest(rawJobRequest.template, rawJobRequest.parameters)
    : null;

  const renderGate = (label: string, loadable: Loadable<{ passed: boolean }>, testId: string, children?: React.ReactNode) => {
    if (loadable.state === 'idle') return null;
    if (loadable.state === 'missing') {
      return (
        <div data-testid={testId} className="rounded-md px-3 py-2 text-xs" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}>
          {label} report not in this job manifest.
        </div>
      );
    }
    if (loadable.state === 'error') {
      return (
        <div data-testid={testId} className="rounded-md px-3 py-2 text-xs" style={{ background: 'rgba(255,170,0,0.06)', border: '1px solid rgba(255,170,0,0.25)', color: '#ffd27a' }}>
          <AlertTriangle size={12} className="inline mr-1.5" /> {label} could not be loaded: {loadable.error}
        </div>
      );
    }
    const passed = loadable.value.passed;
    return (
      <div
        data-testid={testId}
        className="rounded-md px-3 py-2 text-xs"
        style={{
          background: 'rgba(0,0,0,0.22)',
          border: `1px solid ${passed ? 'rgba(0,255,136,0.25)' : 'rgba(255,59,92,0.30)'}`,
          color: passed ? '#00ff88' : '#ff8fa3',
        }}
      >
        <div className="flex items-center gap-1.5 font-semibold">
          {passed ? <CheckCircle size={12} /> : <AlertTriangle size={12} />} {label} {passed ? 'PASSED' : 'FAILED'}
        </div>
        {children && <div style={{ color: '#8ba8cc', marginTop: 3 }}>{children}</div>}
      </div>
    );
  };

  return (
    <div className="space-y-4" data-testid="geometry-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-bold af-gradient-text">Aerospace Geometry</h2>
          <p className="text-xs" style={{ color: '#7688a6' }}>
            Real browser sketch and manifest-verified CAD job artifacts
          </p>
        </div>
        <div className="flex items-center gap-2">
          <ProvenanceChip
            source="mixed"
            detail="Sketch geometry is authored locally in the browser; CAD job artifacts come from manifest-verified server jobs."
          />
          {onOpenStudio && (
            <button type="button" onClick={onOpenStudio} data-testid="geometry-open-studio" className="af-btn-secondary text-xs py-1.5 px-3">
              Open CAD Studio
            </button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        {/* Sketch preview */}
        <div className="af-glass-card p-4" data-testid="geometry-sketch-section">
          <div className="flex items-center gap-2 mb-3">
            <Layers size={14} style={{ color: '#00d4ff' }} />
            <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>CAD Studio Sketch</span>
            <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
              {sketchStats ? `${sketchStats.entityCount} entities · ${sketchStats.layerCount} layers` : 'no sketch'}
            </span>
          </div>
          {sketch ? (
            <>
              <SketchPreview doc={sketch} />
              <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
                <span style={{ color: '#e8f4ff' }}>{sketch.name}</span>
                {sketchStats?.entitySummary && <span data-testid="geometry-sketch-types">{sketchStats.entitySummary}</span>}
                <span>{sketch.layers.length} layers ({sketchStats?.visibleLayers ?? 0} visible)</span>
                {sketchStats?.bounds && (
                  <span>
                    X {formatNumber(sketchStats.bounds.minX, 1)}…{formatNumber(sketchStats.bounds.maxX, 1)} · Y {formatNumber(sketchStats.bounds.minY, 1)}…{formatNumber(sketchStats.bounds.maxY, 1)} mm
                  </span>
                )}
              </div>
            </>
          ) : (
            <div className="rounded-lg px-3 py-8 text-center text-xs" data-testid="geometry-sketch-empty" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc' }}>
              {sketchError ?? 'No CAD Studio sketch yet. Open CAD Studio and draw, or run a prompt, to create real geometry.'}
            </div>
          )}
        </div>

        {/* CAD job geometry + QA */}
        <div className="af-glass-card p-4" data-testid="geometry-job-section">
          <div className="flex items-center gap-2 mb-3">
            <Box size={14} style={{ color: '#00d4ff' }} />
            <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>CAD Job Geometry</span>
            {jobLoading && <RefreshCw size={12} className="af-animate-rotate ml-auto" style={{ color: '#00d4ff' }} />}
          </div>
          {!latestJob ? (
            <div className="rounded-lg px-3 py-8 text-center text-xs" data-testid="geometry-job-empty" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc' }}>
              No CAD job yet. Run a CAD job from CAD Studio. Its manifest artifacts will appear here.
            </div>
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
                <span style={{ color: '#e8f4ff' }}>job {latestJob.jobId.slice(0, 12)}…</span>
                <span>{latestJob.request?.template ?? 'cad-parametric'}</span>
                <span>{latestJob.completedAt > 0 ? new Date(latestJob.completedAt).toISOString().replace('T', ' ').slice(0, 19) + ' UTC' : ''}</span>
              </div>

              {jobError && (
                <div className="rounded-md px-3 py-2 text-xs flex items-start gap-1.5" role="alert" data-testid="geometry-job-error" style={{ color: '#ffd27a', border: '1px solid rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}>
                  <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 2 }} />
                  <span>{jobError}. Check that the same-origin job service is available and the job still exists.</span>
                </div>
              )}

              {partDesign ? (
                <div className="space-y-1" data-testid="geometry-part-preview">
                  <CADPartPreview
                    design={partDesign}
                    stlTriangles={partDesign.template === 'mounting-bracket-3d' ? stl?.triangles ?? null : null}
                    stlLabel={stl ? `part.stl ${stl.format}` : 'part.stl'}
                  />
                </div>
              ) : stl ? (
                <div className="space-y-1">
                  <CADArtifactViewer triangles={stl.triangles} label={`${stlName ?? 'model.stl'} ${stl.format}`} />
                </div>
              ) : null}
              {stlError && (
                <div className="text-xs" style={{ color: '#ffd27a' }} data-testid="geometry-stl-error">
                  STL preview unavailable: {stlError}
                </div>
              )}
              {!partDesign && !stl && !stlError && faces.state === 'loaded' && faces.value.dimension === 2 && (
                <div className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
                  2-D template: the manifest has no STL; use the sketch/mesh artifacts in Export.
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {renderGate('STEP QA', qa, 'geometry-job-qa', qa.state === 'loaded' ? (
                  <>
                    {qa.value.checksPassed}/{qa.value.checksTotal} checks passed
                    {qa.value.tool ? ` · ${qa.value.tool}` : ''}
                    {qa.value.areaM2 !== null && qa.value.areaM2 !== undefined ? ` · area ${formatNumber(qa.value.areaM2, 4)} m²` : ''}
                    {qa.value.volumeM3 !== null && qa.value.volumeM3 !== undefined ? ` · volume ${formatNumber(qa.value.volumeM3, 4)} m³` : ''}
                  </>
                ) : undefined)}
                {renderGate('Mesh gate', mesh, 'geometry-job-mesh', mesh.state === 'loaded' ? (
                  <>
                    {mesh.value.dimension ? `${mesh.value.dimension}-D` : ''}
                    {mesh.value.nodes !== undefined ? ` · ${mesh.value.nodes} nodes` : ''}
                    {mesh.value.elements !== undefined ? ` · ${mesh.value.elements} elements` : ''}
                    {mesh.value.minQuality !== undefined ? ` · min quality ${mesh.value.minQuality.toFixed(3)}` : ''}
                    {mesh.value.minAngleDeg !== undefined ? ` · min angle ${mesh.value.minAngleDeg.toFixed(1)}°` : ''}
                  </>
                ) : undefined)}
              </div>

              {faces.state === 'loaded' && (
                <div className="rounded-md px-3 py-2 text-xs" data-testid="geometry-job-faces" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}>
                  <div className="flex items-center gap-1.5" style={{ color: '#e8f4ff' }}>
                    <ChevronRight size={12} style={{ color: '#00d4ff' }} /> CadQuery faces.json
                  </div>
                  <div style={{ marginTop: 2 }}>
                    {faces.value.template ?? 'unknown template'}
                    {faces.value.dimension ? ` · ${faces.value.dimension}-D` : ''}
                    {faces.value.tagNames.length > 0 ? ` · tags: ${faces.value.tagNames.join(', ')}` : ''}
                    {faces.value.areaM2 !== null && faces.value.areaM2 !== undefined ? ` · area ${formatNumber(faces.value.areaM2, 4)} m²` : ''}
                    {faces.value.volumeM3 !== null && faces.value.volumeM3 !== undefined ? ` · volume ${formatNumber(faces.value.volumeM3, 4)} m³` : ''}
                  </div>
                </div>
              )}

              <div className="text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
                Manifest artifacts: {latestJob.descriptor.artifacts.map((item) => `${item.name} (${formatBytes(item.bytes)})`).join(' · ')}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default GeometryEnginePanel;
