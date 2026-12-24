// Browser CAD-CAM studio panel.
//
// Deterministic, local 2.5-D CAM planning on top of the CAD Studio sketch.
// It uses the original camStudio planner and never executes generated G-code,
// calls a server, or calls an LLM. It is a starting plan, not machine-validated.

import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle,
  Circle,
  Copy,
  Download,
  FileText,
  Info,
  Layers,
  Play,
  Plus,
  RotateCcw,
  Settings,
  Square,
  Target,
  Trash2,
  Upload,
} from 'lucide-react';
import {
  validateSketchDocument,
  type CadSketchDocument,
  type Point,
} from '../../lib/cadSketch';
import {
  readLatestSketchRaw,
  subscribeLatestSketch,
} from '../../lib/cadWorkspaceStore';
import {
  CAM_STUDIO_STORAGE_KEY,
  MATERIALS,
  POSTS,
  addCamOperation,
  createDefaultCamProject,
  duplicateCamOperation,
  exportCamToolpathDxf,
  exportCamToolpathSvg,
  moveCamOperation,
  parseCamStudioProject,
  planCamOperations,
  removeCamOperation,
  renderCamGcode,
  renderSetupSheet,
  serializeCamStudioProject,
  simulateStockRemoval,
  updateCamOperation,
  validateCamStudioProject,
  type CamMachineProfile,
  type CamMaterialId,
  type CamOperation,
  type CamOperationType,
  type CamStudioPlan,
  type CamStudioProject,
  type PostId,
  type StockSimulation,
  type ToolDefinition,
  type ToolType,
} from '../../lib/camStudio';

const OP_META: Record<CamOperationType, { label: string; color: string; buttonTestId: string }> = {
  facing: { label: 'Facing', color: '#00d4ff', buttonTestId: 'cadcam-add-facing' },
  profile: { label: 'Profile', color: '#00ff88', buttonTestId: 'cadcam-add-profile' },
  pocket: { label: 'Pocket', color: '#ffaa00', buttonTestId: 'cadcam-add-pocket' },
  drill: { label: 'Drill', color: '#ff6b9a', buttonTestId: 'cadcam-add-drill' },
};

const OPERATION_TYPES: CamOperationType[] = ['facing', 'profile', 'pocket', 'drill'];
const WORK_OFFSETS = ['G54', 'G55', 'G56', 'G57', 'G58', 'G59'] as const;
const TOOL_TYPE_LABELS: Record<ToolType, string> = {
  end_mill: 'END MILL',
  ball_end_mill: 'BALL END MILL',
  bull_end_mill: 'BULL END MILL',
  drill: 'DRILL',
};
const MAX_GCODE_PREVIEW_LINES = 200;
const MAX_SIMULATION_HEATMAP_CELLS = 2000;
const ARC_SEGMENTS_VIEW = 48;

interface TargetOption {
  id: string;
  label: string;
}

interface CamStudioHostApi {
  state: () => CamStudioProject;
  plan: () => CamStudioPlan;
  gcode: () => string;
  export: (format: 'gcode' | 'setup' | 'project' | 'svg' | 'dxf') => string;
  load: (json: string) => CamStudioProject;
}

function inputNumber(value: number): number | string {
  return Number.isFinite(value) ? value : '';
}

function parseNumberInput(raw: string): number {
  return raw === '' ? Number.NaN : Number(raw);
}

function finiteOr(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function formatMm(value: number, digits = 1): string {
  return Number.isFinite(value) ? value.toFixed(digits) : '—';
}

function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '—';
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds - minutes * 60;
  return `${minutes} min ${rest.toFixed(0)} s`;
}

function latestSketchFromStorage(): { sketch: CadSketchDocument | null; error: string | null } {
  const raw = readLatestSketchRaw();
  if (!raw) return { sketch: null, error: 'No saved CAD Studio sketch found.' };
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { sketch: null, error: 'Saved CAD Studio sketch is not valid JSON.' };
  }
  const validation = validateSketchDocument(parsed);
  if (!validation.ok) {
    return { sketch: null, error: `Saved CAD Studio sketch is invalid: ${validation.error}` };
  }
  return { sketch: validation.document, error: null };
}

function collectTargetOptions(sketch: CadSketchDocument, operationType?: CamOperationType): TargetOption[] {
  const options: TargetOption[] = [];
  for (const entity of sketch.entities) {
    if (entity.type === 'rectangle') {
      if (operationType === undefined || operationType === 'profile' || operationType === 'pocket') {
        options.push({ id: entity.id, label: `${entity.id} rectangle ${formatMm(entity.width)}×${formatMm(entity.height)} mm` });
      }
    } else if (entity.type === 'circle') {
      if (operationType === undefined || operationType === 'profile' || operationType === 'pocket' || operationType === 'drill') {
        options.push({ id: entity.id, label: `${entity.id} circle Ø${formatMm(entity.radius * 2)} mm` });
      }
    } else if (entity.type === 'polyline' && entity.closed && entity.points.length >= 3) {
      if (operationType === undefined || operationType === 'profile' || operationType === 'pocket') {
        options.push({ id: entity.id, label: `${entity.id} closed polyline ${entity.points.length} pts` });
      }
    }
  }
  return options;
}

function autoTargetLabel(operationType: CamOperationType): string {
  if (operationType === 'profile') return 'Auto · largest outer closed shape';
  if (operationType === 'pocket') return 'Auto · first inner closed shape';
  if (operationType === 'drill') return 'Auto · all circles';
  return 'Auto · stock (target not used)';
}

function downloadText(text: string, filename: string, mime: string): void {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

function sketchOutline(sketch: CadSketchDocument): Array<{ id: string; points: Point[]; closed: boolean; kind: string }> {
  const out: Array<{ id: string; points: Point[]; closed: boolean; kind: string }> = [];
  for (const entity of sketch.entities) {
    if (entity.type === 'rectangle') {
      const angle = ((entity.rotationDeg ?? 0) * Math.PI) / 180;
      const c = Math.cos(angle);
      const s = Math.sin(angle);
      const corners: Point[] = [
        { x: 0, y: 0 },
        { x: entity.width, y: 0 },
        { x: entity.width, y: entity.height },
        { x: 0, y: entity.height },
      ].map((point) => ({
        x: entity.origin.x + point.x * c - point.y * s,
        y: entity.origin.y + point.x * s + point.y * c,
      }));
      out.push({ id: entity.id, points: corners, closed: true, kind: 'rectangle' });
    } else if (entity.type === 'circle') {
      const points: Point[] = [];
      for (let index = 0; index < ARC_SEGMENTS_VIEW; index += 1) {
        const angle = (index * Math.PI * 2) / ARC_SEGMENTS_VIEW;
        points.push({
          x: entity.center.x + entity.radius * Math.cos(angle),
          y: entity.center.y + entity.radius * Math.sin(angle),
        });
      }
      out.push({ id: entity.id, points, closed: true, kind: 'circle' });
    } else if (entity.type === 'polyline' && entity.closed && entity.points.length >= 2) {
      out.push({ id: entity.id, points: entity.points, closed: true, kind: 'polyline' });
    }
  }
  return out;
}

interface PreviewView {
  viewWidth: number;
  viewHeight: number;
  scale: number;
  sx: (x: number) => number;
  sy: (y: number) => number;
  stockRect: { x: number; y: number; width: number; height: number };
}

function buildPreviewView(project: CamStudioProject, plan: CamStudioPlan): PreviewView {
  const viewWidth = 640;
  const viewHeight = 300;
  const padding = 18;
  const stockMinX = finiteOr(project.stock.originXMm, -5);
  const stockMinY = finiteOr(project.stock.originYMm, -5);
  const stockWidth = Math.max(1e-6, finiteOr(project.stock.widthMm, 130));
  const stockHeight = Math.max(1e-6, finiteOr(project.stock.heightMm, 90));
  const stockMaxX = stockMinX + stockWidth;
  const stockMaxY = stockMinY + stockHeight;

  let minX = stockMinX;
  let minY = stockMinY;
  let maxX = stockMaxX;
  let maxY = stockMaxY;
  if (plan.bounds) {
    minX = Math.min(minX, plan.bounds.minX);
    minY = Math.min(minY, plan.bounds.minY);
    maxX = Math.max(maxX, plan.bounds.maxX);
    maxY = Math.max(maxY, plan.bounds.maxY);
  }
  const spanX = Math.max(1e-6, maxX - minX);
  const spanY = Math.max(1e-6, maxY - minY);
  const marginX = Math.max(4, spanX * 0.07);
  const marginY = Math.max(4, spanY * 0.07);
  const worldMinX = minX - marginX;
  const worldMaxX = maxX + marginX;
  const worldMinY = minY - marginY;
  const worldMaxY = maxY + marginY;
  const worldWidth = Math.max(1e-6, worldMaxX - worldMinX);
  const worldHeight = Math.max(1e-6, worldMaxY - worldMinY);
  const scale = Math.min(
    (viewWidth - padding * 2) / worldWidth,
    (viewHeight - padding * 2) / worldHeight,
  );
  const offsetX = (viewWidth - worldWidth * scale) / 2;
  const offsetY = (viewHeight - worldHeight * scale) / 2;
  const sx = (x: number): number => offsetX + (x - worldMinX) * scale;
  const sy = (y: number): number => offsetY + (worldMaxY - y) * scale;
  return {
    viewWidth,
    viewHeight,
    scale,
    sx,
    sy,
    stockRect: {
      x: sx(stockMinX),
      y: sy(stockMinY + stockHeight),
      width: stockWidth * scale,
      height: stockHeight * scale,
    },
  };
}

const Field: React.FC<{ label: string; children: React.ReactNode; className?: string }> = ({ label, children, className }) => (
  <label className={className ? `block ${className}` : 'block'}>
    <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{label}</span>
    {children}
  </label>
);

export const CadCamStudioPanel: React.FC = () => {
  const [project, setProject] = useState<CamStudioProject>(() => createDefaultCamProject());
  const [hydrated, setHydrated] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [simulationMode, setSimulationMode] = useState(false);
  const [simulationProgress, setSimulationProgress] = useState(0);

  const plan = useMemo(() => planCamOperations(project), [project]);
  const projectValid = useMemo(() => validateCamStudioProject(project).ok, [project]);
  const closedTargetOptions = useMemo(() => collectTargetOptions(project.sketch), [project.sketch]);

  const gcodeState = useMemo<{ text: string; error: string | null }>(() => {
    if (!plan.passed || plan.operations.length === 0) return { text: '', error: null };
    try {
      return { text: renderCamGcode(project, plan), error: null };
    } catch (error) {
      return { text: '', error: error instanceof Error ? error.message : String(error) };
    }
  }, [plan, project]);

  const setupSheet = useMemo<string | null>(() => {
    if (!projectValid) return null;
    try {
      return renderSetupSheet(project, plan);
    } catch {
      return null;
    }
  }, [plan, project, projectValid]);

  const simulation = useMemo<StockSimulation | null>(() => {
    if (!simulationMode) return null;
    try {
      return simulateStockRemoval(project, plan, 40);
    } catch {
      return null;
    }
  }, [plan, project, simulationMode]);

  const playbackPoints = useMemo<Point[]>(() => {
    const points: Point[] = [];
    for (const operation of plan.operations) {
      for (const pass of operation.passes) {
        for (const point of pass.points) points.push(point);
        if (pass.closed && pass.points.length > 0) points.push(pass.points[0]);
      }
      for (const hole of operation.holes) points.push({ x: hole.x, y: hole.y });
    }
    return points;
  }, [plan]);

  const view = useMemo(() => buildPreviewView(project, plan), [project, plan]);
  const sketchShapes = useMemo(() => sketchOutline(project.sketch), [project.sketch]);
  const toolsById = useMemo(() => new Map(project.tools.map((tool) => [tool.id, tool])), [project.tools]);

  // Hydrate from saved project or latest CAD Studio sketch, and subscribe to
  // sketch updates. No storage or window access happens during render.
  useEffect(() => {
    let loaded: CamStudioProject | null = null;
    let loadMessage: string | null = null;
    if (typeof window !== 'undefined') {
      try {
        const raw = window.localStorage.getItem(CAM_STUDIO_STORAGE_KEY);
        if (raw) {
          try {
            loaded = parseCamStudioProject(raw);
            loadMessage = 'Loaded saved CAD-CAM project from this browser.';
          } catch {
            loaded = null;
            loadMessage = 'Saved CAD-CAM project could not be read; using the CAD Studio sketch instead.';
          }
        }
      } catch {
        loaded = null;
      }
    }
    if (!loaded) {
      const latest = latestSketchFromStorage();
      if (latest.sketch) {
        loaded = createDefaultCamProject(latest.sketch);
        if (!loadMessage) loadMessage = `Loaded CAD Studio sketch (${latest.sketch.entities.length} entities).`;
      }
    }
    if (loaded) setProject(loaded);
    if (loadMessage) setNote(loadMessage);
    setHydrated(true);

    const unsubscribe = subscribeLatestSketch(() => {
      const latest = latestSketchFromStorage();
      if (!latest.sketch) return;
      const sketch = latest.sketch;
      setProject((previous) => ({ ...previous, sketch }));
      setNote(`Loaded CAD Studio sketch (${sketch.entities.length} entities).`);
    });
    return unsubscribe;
  }, []);

  // Persist only after hydration so the default project cannot overwrite a
  // saved project before it is read.
  useEffect(() => {
    if (!hydrated || typeof window === 'undefined') return;
    try {
      window.localStorage.setItem(CAM_STUDIO_STORAGE_KEY, serializeCamStudioProject(project));
    } catch {
      // Invalid in-progress edits are not persisted; in-memory editing continues.
    }
  }, [hydrated, project]);

  // Local host API for automation and browser tests. No G-code is executed.
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const hostWindow = window as unknown as { aeroforgeCamStudio?: CamStudioHostApi };
    const api: CamStudioHostApi = {
      state: () => project,
      plan: () => plan,
      gcode: () => gcodeState.text,
      export: (format) => {
        if (format === 'gcode') return gcodeState.text;
        if (format === 'setup') return setupSheet ?? '';
        if (format === 'svg') {
          try {
            return exportCamToolpathSvg(project, plan);
          } catch {
            return '';
          }
        }
        if (format === 'dxf') {
          try {
            return exportCamToolpathDxf(project, plan);
          } catch {
            return '';
          }
        }
        return serializeCamStudioProject(project);
      },
      load: (json) => {
        const loaded = parseCamStudioProject(json);
        setProject(loaded);
        setNote('Loaded project through window.aeroforgeCamStudio.');
        return loaded;
      },
    };
    hostWindow.aeroforgeCamStudio = api;
    return () => {
      if (hostWindow.aeroforgeCamStudio === api) delete hostWindow.aeroforgeCamStudio;
    };
  }, [gcodeState.text, plan, project, setupSheet]);

  const updateStock = (key: keyof CamStudioProject['stock'], value: number): void => {
    setProject((previous) => ({ ...previous, stock: { ...previous.stock, [key]: value } }));
  };

  const updateMachine = <K extends keyof CamMachineProfile,>(key: K, value: CamMachineProfile[K]): void => {
    setProject((previous) => ({ ...previous, machine: { ...previous.machine, [key]: value } }));
  };

  const updateTool = (index: number, patch: Partial<ToolDefinition>): void => {
    setProject((previous) => ({
      ...previous,
      tools: previous.tools.map((tool, toolIndex) => {
        if (toolIndex !== index) return tool;
        const next: ToolDefinition = { ...tool, ...patch, id: tool.id };
        if (next.type === 'bull_end_mill') {
          const radius = Number.isFinite(next.diameterMm) && next.diameterMm > 0 ? next.diameterMm / 2 : null;
          const fallback = radius === null ? 1 : Math.max(0.000001, radius / 2);
          const requested = next.cornerRadiusMm !== undefined && Number.isFinite(next.cornerRadiusMm) && next.cornerRadiusMm > 0
            ? next.cornerRadiusMm
            : fallback;
          next.cornerRadiusMm = radius === null ? requested : Math.min(requested, radius);
        } else {
          delete next.cornerRadiusMm;
        }
        return next;
      }),
    }));
  };

  const updateOperation = (operationId: string, patch: Partial<CamOperation>): void => {
    setProject((previous) => updateCamOperation(previous, operationId, patch));
  };

  const handleAddOperation = (type: CamOperationType): void => {
    setProject((previous) => addCamOperation(previous, type));
    setNote(`Added ${OP_META[type].label.toLowerCase()} operation.`);
  };

  const handleRemoveOperation = (operationId: string): void => {
    setProject((previous) => removeCamOperation(previous, operationId));
    setNote(`Removed operation ${operationId}.`);
  };

  const handleMoveOperation = (operationId: string, direction: 'up' | 'down'): void => {
    setProject((previous) => moveCamOperation(previous, operationId, direction));
    setNote(`Moved operation ${operationId} ${direction}.`);
  };

  const handleDuplicateOperation = (operationId: string): void => {
    setProject((previous) => duplicateCamOperation(previous, operationId));
    setNote(`Duplicated operation ${operationId}.`);
  };

  const handleLoadSketch = (): void => {
    const latest = latestSketchFromStorage();
    if (!latest.sketch) {
      setNote(latest.error ?? 'No saved CAD Studio sketch found.');
      return;
    }
    const sketch = latest.sketch;
    setProject((previous) => ({ ...previous, sketch }));
    setNote(`Loaded CAD Studio sketch (${sketch.entities.length} entities).`);
  };

  const handleReset = (): void => {
    const fresh = createDefaultCamProject(project.sketch);
    setProject(fresh);
    setSimulationMode(false);
    setSimulationProgress(0);
    setNote('Reset project settings, tools, and operations. The sketch was kept.');
  };

  const handleImport = async (event: React.ChangeEvent<HTMLInputElement>): Promise<void> => {
    const input = event.currentTarget;
    const file = input.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = parseCamStudioProject(text);
      setProject(parsed);
      setSimulationMode(false);
      setSimulationProgress(0);
      setNote(`Imported project "${parsed.name}" from ${file.name}.`);
    } catch (error) {
      setNote(`Import failed: ${error instanceof Error ? error.message : String(error)}`);
    } finally {
      input.value = '';
    }
  };

  const handleDownload = (kind: 'gcode' | 'setup' | 'project' | 'svg' | 'dxf'): void => {
    try {
      if (kind === 'gcode') {
        if (!gcodeState.text) return;
        downloadText(gcodeState.text, 'aeroforge-cam.nc', 'text/plain;charset=utf-8');
        setNote('Generated aeroforge-cam.nc locally in this browser.');
      } else if (kind === 'setup') {
        if (!setupSheet) return;
        downloadText(setupSheet, 'aeroforge-setup.md', 'text/markdown;charset=utf-8');
        setNote('Generated aeroforge-setup.md locally in this browser.');
      } else if (kind === 'svg') {
        const text = exportCamToolpathSvg(project, plan);
        downloadText(text, 'aeroforge-cam-toolpath.svg', 'image/svg+xml;charset=utf-8');
        setNote('Generated aeroforge-cam-toolpath.svg locally in this browser.');
      } else if (kind === 'dxf') {
        const text = exportCamToolpathDxf(project, plan);
        downloadText(text, 'aeroforge-cam-toolpath.dxf', 'image/vnd.dxf;charset=utf-8');
        setNote('Generated aeroforge-cam-toolpath.dxf locally in this browser.');
      } else {
        const text = serializeCamStudioProject(project);
        downloadText(text, 'aeroforge-project.json', 'application/json;charset=utf-8');
        setNote('Generated aeroforge-project.json locally in this browser.');
      }
    } catch (error) {
      setNote(`Export failed: ${error instanceof Error ? error.message : String(error)}`);
    }
  };

  const toggleSimulation = (): void => {
    setSimulationMode((previous) => !previous);
    setSimulationProgress(0);
  };

  const planStatus = !plan.passed
    ? 'FAILED'
    : plan.operations.length === 0
      ? 'EMPTY · add an operation'
      : 'PASSED';
  const planStatusColor = !plan.passed
    ? '#ff8fa3'
    : plan.operations.length === 0
      ? '#ffd27a'
      : '#00ff88';

  const gcodeLines = gcodeState.text ? gcodeState.text.replace(/\n$/, '').split('\n') : [];
  const gcodeTruncated = gcodeLines.length > MAX_GCODE_PREVIEW_LINES;
  const gcodeDisplay = gcodeLines.length > 0
    ? `${gcodeLines.slice(0, MAX_GCODE_PREVIEW_LINES).join('\n')}${gcodeTruncated ? `\n… ${gcodeLines.length - MAX_GCODE_PREVIEW_LINES} more lines. Download for the full program.` : ''}`
    : null;

  const markerIndex = playbackPoints.length > 0
    ? Math.min(
      playbackPoints.length - 1,
      Math.max(0, Math.round((simulationProgress / 100) * (playbackPoints.length - 1))),
    )
    : -1;
  const markerPoint = simulationMode && markerIndex >= 0 ? playbackPoints[markerIndex] : null;
  const showHeatmap = Boolean(
    simulation
    && simulation.cols * simulation.rows <= MAX_SIMULATION_HEATMAP_CELLS
    && simulation.removedCells.some(Boolean),
  );

  return (
    <div
      data-testid="cadcam-studio-panel"
      className="af-glass-card p-4 space-y-3"
      style={{ border: '1px solid rgba(0,212,255,0.22)' }}
    >
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0">
          <h2 className="text-lg font-bold af-gradient-text">CAD-CAM Studio — 2.5-D planner</h2>
          <p className="text-xs" style={{ color: '#7688a6' }}>
            Sketch to stock, tools, operations, toolpath preview, simulation, setup sheet, and G-code.
          </p>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <span className="af-badge-info">LOCAL · OFFLINE</span>
          <span
            data-testid="cadcam-machine-badge"
            className="text-xs px-2 py-0.5 rounded font-mono"
            style={{
              background: plan.machineValidation.passed ? 'rgba(0,255,136,0.10)' : 'rgba(255,59,92,0.10)',
              border: `1px solid ${plan.machineValidation.passed ? 'rgba(0,255,136,0.28)' : 'rgba(255,59,92,0.35)'}`,
              color: plan.machineValidation.passed ? '#00ff88' : '#ff8fa3',
              fontSize: 10,
            }}
          >
            MACHINE GATE · {plan.machineValidation.passed ? 'PASSED' : 'FAILED'} · NOT CERTIFIED
          </span>
        </div>
      </div>

      <p
        className="text-xs rounded-md px-3 py-2"
        style={{ color: '#8ba8cc', background: 'rgba(0,212,255,0.05)', border: '1px solid rgba(0,212,255,0.12)', lineHeight: 1.55 }}
      >
        Deterministic browser 2.5-D CAD-CAM planner. Runs locally in the browser; no server or LLM is called.
        Outputs are starting plans checked only against the declared machine profile; they are not machine-certified.
        Formats: G-code, setup sheet, project JSON, toolpath SVG, and dimension-free DXF preview.
        Closed sketch rectangles, circles, and closed polylines define the part geometry; pocket clears rectangles, circles, and simple closed polylines. Stock top is Z = 0.
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="cadcam-load-sketch"
          onClick={handleLoadSketch}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
          style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.24)', color: '#00d4ff' }}
        >
          <Layers size={12} /> Load CAD Studio sketch
        </button>
        <button
          type="button"
          onClick={handleReset}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
          style={{ background: 'rgba(255,170,0,0.06)', border: '1px solid rgba(255,170,0,0.20)', color: '#ffd27a' }}
        >
          <RotateCcw size={12} /> Reset settings
        </button>
        <span className="text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }} data-testid="cadcam-sketch-summary">
          sketch: {project.sketch.entities.length} entities · {closedTargetOptions.length} closed target{closedTargetOptions.length === 1 ? '' : 's'}
        </span>
      </div>

      {note && (
        <div
          data-testid="cadcam-note"
          className="text-xs rounded-md px-3 py-2"
          style={{ color: '#8ba8cc', background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', fontSize: 10 }}
        >
          <Info size={11} className="inline mr-1.5" style={{ color: '#00d4ff' }} /> {note}
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-3">
        {/* Stock and machine settings */}
        <div
          className="rounded-md p-3"
          style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}
        >
          <div className="flex items-center gap-2 mb-2">
            <Settings size={12} style={{ color: '#00d4ff' }} />
            <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Stock &amp; machine</span>
            <span className="text-xs ml-auto font-mono" style={{ color: '#7688a6', fontSize: 10 }}>mm · top Z = 0</span>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Stock width (mm)">
              <input
                data-testid="cadcam-stock-width"
                aria-label="CAM stock width in millimetres"
                type="number"
                min={1}
                step={1}
                className="af-input w-full text-xs"
                value={inputNumber(project.stock.widthMm)}
                onChange={(event) => updateStock('widthMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Stock height (mm)">
              <input
                data-testid="cadcam-stock-height"
                aria-label="CAM stock height in millimetres"
                type="number"
                min={1}
                step={1}
                className="af-input w-full text-xs"
                value={inputNumber(project.stock.heightMm)}
                onChange={(event) => updateStock('heightMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Stock thickness (mm)">
              <input
                data-testid="cadcam-stock-thickness"
                aria-label="CAM stock thickness in millimetres"
                type="number"
                min={0.5}
                step={0.5}
                className="af-input w-full text-xs"
                value={inputNumber(project.stock.thicknessMm)}
                onChange={(event) => updateStock('thicknessMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Stock origin X (mm)">
              <input
                data-testid="cadcam-stock-origin-x"
                aria-label="Stock origin X in millimetres"
                type="number"
                step={1}
                className="af-input w-full text-xs"
                value={inputNumber(project.stock.originXMm)}
                onChange={(event) => updateStock('originXMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Stock origin Y (mm)">
              <input
                data-testid="cadcam-stock-origin-y"
                aria-label="Stock origin Y in millimetres"
                type="number"
                step={1}
                className="af-input w-full text-xs"
                value={inputNumber(project.stock.originYMm)}
                onChange={(event) => updateStock('originYMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Safe Z (mm)">
              <input
                data-testid="cadcam-safe-z"
                aria-label="Safe retract Z in millimetres"
                type="number"
                min={0}
                step={1}
                className="af-input w-full text-xs"
                value={inputNumber(project.safeZMm)}
                onChange={(event) => setProject((previous) => ({ ...previous, safeZMm: parseNumberInput(event.target.value) }))}
              />
            </Field>
            <Field label="Post processor">
              <select
                data-testid="cadcam-post"
                aria-label="CAM post processor"
                className="af-input w-full text-xs"
                value={POSTS.some((post) => post.id === project.postId) ? project.postId : 'linuxcnc'}
                onChange={(event) => setProject((previous) => ({ ...previous, postId: event.target.value as PostId }))}
              >
                {POSTS.map((post) => (
                  <option key={post.id} value={post.id}>{post.name}</option>
                ))}
              </select>
            </Field>
            <Field label="Material" className="col-span-2">
              <select
                data-testid="cadcam-material"
                aria-label="CAM material"
                className="af-input w-full text-xs"
                value={project.material ?? ''}
                onChange={(event) => setProject((previous) => ({
                  ...previous,
                  material: event.target.value === '' ? undefined : (event.target.value as CamMaterialId),
                }))}
              >
                <option value="">Not specified (aluminum 6061 assumed)</option>
                {MATERIALS.map((material) => (
                  <option key={material.id} value={material.id}>{material.label}</option>
                ))}
              </select>
            </Field>
            <Field label="Work offset">
              <select
                data-testid="cadcam-work-offset"
                aria-label="Work offset"
                className="af-input w-full text-xs"
                value={WORK_OFFSETS.includes(project.workOffset as (typeof WORK_OFFSETS)[number]) ? project.workOffset : 'G54'}
                onChange={(event) => setProject((previous) => ({ ...previous, workOffset: event.target.value }))}
              >
                {WORK_OFFSETS.map((offset) => (
                  <option key={offset} value={offset}>{offset}</option>
                ))}
              </select>
            </Field>
            <Field label="Machine name">
              <input
                data-testid="cadcam-machine-name"
                aria-label="Declared machine name"
                type="text"
                className="af-input w-full text-xs"
                value={project.machine.name}
                onChange={(event) => updateMachine('name', event.target.value)}
              />
            </Field>
            <Field label="Declared axes">
              <input
                data-testid="cadcam-machine-axes"
                aria-label="Declared machine axes"
                type="number"
                min={3}
                max={5}
                step={1}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.axes)}
                onChange={(event) => updateMachine('axes', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Max |X| travel (mm)">
              <input
                data-testid="cadcam-machine-travel-x"
                aria-label="Declared machine X travel in millimetres"
                type="number"
                min={1}
                step={10}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.travelXMm)}
                onChange={(event) => updateMachine('travelXMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Max |Y| travel (mm)">
              <input
                data-testid="cadcam-machine-travel-y"
                aria-label="Declared machine Y travel in millimetres"
                type="number"
                min={1}
                step={10}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.travelYMm)}
                onChange={(event) => updateMachine('travelYMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Max |Z| travel (mm)">
              <input
                data-testid="cadcam-machine-travel-z"
                aria-label="Declared machine Z travel in millimetres"
                type="number"
                min={1}
                step={5}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.travelZMm)}
                onChange={(event) => updateMachine('travelZMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Max feed (mm/min)">
              <input
                data-testid="cadcam-machine-max-feed"
                aria-label="Declared machine maximum feed in millimetres per minute"
                type="number"
                min={1}
                step={100}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.maxFeedMmMin)}
                onChange={(event) => updateMachine('maxFeedMmMin', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Max spindle (rpm)">
              <input
                data-testid="cadcam-machine-max-spindle"
                aria-label="Declared machine maximum spindle speed in rpm"
                type="number"
                min={1}
                step={100}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.maxSpindleRpm)}
                onChange={(event) => updateMachine('maxSpindleRpm', parseNumberInput(event.target.value))}
              />
            </Field>
            <Field label="Safe-Z clearance (mm)">
              <input
                data-testid="cadcam-machine-clearance"
                aria-label="Declared machine minimum safe-Z clearance in millimetres"
                type="number"
                min={0.1}
                step={0.5}
                className="af-input w-full text-xs"
                value={inputNumber(project.machine.clearanceMm)}
                onChange={(event) => updateMachine('clearanceMm', parseNumberInput(event.target.value))}
              />
            </Field>
            <label className="flex items-center gap-1.5 text-xs cursor-pointer" style={{ color: '#8ba8cc', fontSize: 10 }}>
              <input
                data-testid="cadcam-machine-atc"
                type="checkbox"
                checked={project.machine.supportsToolChange}
                onChange={(event) => updateMachine('supportsToolChange', event.target.checked)}
              />
              Machine supports automatic tool change
            </label>
          </div>
          <p className="text-xs mt-2" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
GRBL is listed for reference only and fails closed for G-code export because it cannot emit G43 H tool length offsets or G49 cancel. Multi-tool plans also need a machine that supports automatic tool change; use LinuxCNC or Fanuc-style with an ATC machine for multi-tool programs. Confirm controller support before machining.
          </p>
          <div
            data-testid="cadcam-machine-gate"
            className="mt-2 rounded-md px-2.5 py-2 text-xs font-mono space-y-1"
            style={{
              color: plan.machineValidation.passed ? '#00ff88' : '#ff8fa3',
              background: plan.machineValidation.passed ? 'rgba(0,255,136,0.05)' : 'rgba(255,59,92,0.06)',
              border: `1px solid ${plan.machineValidation.passed ? 'rgba(0,255,136,0.20)' : 'rgba(255,59,92,0.28)'}`,
              fontSize: 10,
            }}
          >
            <div>
              Machine limit gate: {plan.machineValidation.passed ? 'PASSED' : 'FAILED'} · {plan.machineValidation.usedToolCount} tool{plan.machineValidation.usedToolCount === 1 ? '' : 's'} used
              {plan.machineValidation.maxCuttingFeedMmMin !== null ? ` · max feed ${formatMm(plan.machineValidation.maxCuttingFeedMmMin)} mm/min` : ''}
              {plan.machineValidation.maxSpindleRpm !== null ? ` · max spindle ${Math.round(plan.machineValidation.maxSpindleRpm)} rpm` : ''}
            </div>
            {plan.machineValidation.checks.length > 0 && (
              <ul className="space-y-0.5">
                {plan.machineValidation.checks.map((check) => (
                  <li key={check.id} data-testid={`cadcam-machine-check-${check.id}`} style={{ color: check.passed ? '#8ba8cc' : '#ff8fa3' }}>
                    {check.passed ? 'PASS' : 'FAIL'} · {check.label}: {check.detail}
                  </li>
                ))}
              </ul>
            )}
            {plan.machineValidation.checks.length === 0 && plan.machineValidation.errors.length > 0 && (
              <div>{plan.machineValidation.errors.join(' ')}</div>
            )}
          </div>
        </div>

        {/* Tools */}
        <div
          className="rounded-md p-3"
          style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}
        >
          <div className="flex items-center gap-2 mb-2">
            <Target size={12} style={{ color: '#00d4ff' }} />
            <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Tool library</span>
            <span className="text-xs ml-auto font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
              {project.tools.length} tool{project.tools.length === 1 ? '' : 's'}
            </span>
          </div>
          <div className="space-y-2">
            {project.tools.map((tool, index) => (
              <div
                key={tool.id}
                data-testid={`cadcam-tool-${index}`}
                className="rounded-md p-2"
                style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.08)' }}
              >
                <div className="flex flex-wrap items-center gap-2 mb-1.5">
                  <span className="text-xs font-mono" style={{ color: '#00d4ff', fontSize: 10 }}>
                    T{index + 1} · {tool.id}
                  </span>
                  <span
                    className="text-xs px-1.5 py-0.5 rounded font-mono"
                    style={{ background: 'rgba(0,212,255,0.08)', color: '#8ba8cc', fontSize: 9 }}
                  >
                    {TOOL_TYPE_LABELS[tool.type] ?? tool.type.toUpperCase()} · {tool.flutes} flute{tool.flutes === 1 ? '' : 's'}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Field label="Name">
                    <input
                      data-testid={`cadcam-tool-name-${index}`}
                      aria-label={`Tool ${index + 1} name`}
                      type="text"
                      className="af-input w-full text-xs"
                      value={tool.name}
                      onChange={(event) => updateTool(index, { name: event.target.value })}
                    />
                  </Field>
                  <Field label="Type">
                    <select
                      data-testid={`cadcam-tool-type-${index}`}
                      aria-label={`Tool ${index + 1} type`}
                      className="af-input w-full text-xs"
                      value={tool.type}
                      onChange={(event) => {
                        const type = event.target.value as ToolType;
                        updateTool(index, { type });
                      }}
                    >
                      {(Object.keys(TOOL_TYPE_LABELS) as ToolType[]).map((type) => (
                        <option key={type} value={type}>{TOOL_TYPE_LABELS[type]}</option>
                      ))}
                    </select>
                  </Field>
                  <Field label="Flutes">
                    <input
                      data-testid={`cadcam-tool-flutes-${index}`}
                      aria-label={`Tool ${index + 1} flute count`}
                      type="number"
                      min={1}
                      max={12}
                      step={1}
                      className="af-input w-full text-xs"
                      value={inputNumber(tool.flutes)}
                      onChange={(event) => updateTool(index, { flutes: parseNumberInput(event.target.value) })}
                    />
                  </Field>
                  {tool.type === 'bull_end_mill' && (
                    <Field label="Corner radius (mm)">
                      <input
                        data-testid={`cadcam-tool-corner-${index}`}
                        aria-label={`Tool ${index + 1} corner radius in millimetres`}
                        type="number"
                        min={0.01}
                        step={0.25}
                        className="af-input w-full text-xs"
                        value={tool.cornerRadiusMm === undefined ? '' : inputNumber(tool.cornerRadiusMm)}
                        onChange={(event) => updateTool(index, { cornerRadiusMm: parseNumberInput(event.target.value) })}
                      />
                    </Field>
                  )}
                  <Field label="Diameter (mm)">
                    <input
                      data-testid={`cadcam-tool-diameter-${index}`}
                      aria-label={`Tool ${index + 1} diameter in millimetres`}
                      type="number"
                      min={0.1}
                      step={0.5}
                      className="af-input w-full text-xs"
                      value={inputNumber(tool.diameterMm)}
                      onChange={(event) => updateTool(index, { diameterMm: parseNumberInput(event.target.value) })}
                    />
                  </Field>
                  <Field label="Feed (mm/min)">
                    <input
                      data-testid={`cadcam-tool-feed-${index}`}
                      aria-label={`Tool ${index + 1} cutting feed in millimetres per minute`}
                      type="number"
                      min={1}
                      step={10}
                      className="af-input w-full text-xs"
                      value={inputNumber(tool.feedMmMin)}
                      onChange={(event) => updateTool(index, { feedMmMin: parseNumberInput(event.target.value) })}
                    />
                  </Field>
                  <Field label="Plunge (mm/min)">
                    <input
                      data-testid={`cadcam-tool-plunge-${index}`}
                      aria-label={`Tool ${index + 1} plunge feed in millimetres per minute`}
                      type="number"
                      min={1}
                      step={5}
                      className="af-input w-full text-xs"
                      value={inputNumber(tool.plungeMmMin)}
                      onChange={(event) => updateTool(index, { plungeMmMin: parseNumberInput(event.target.value) })}
                    />
                  </Field>
                  <Field label="Spindle (rpm)">
                    <input
                      data-testid={`cadcam-tool-spindle-${index}`}
                      aria-label={`Tool ${index + 1} spindle speed in rpm`}
                      type="number"
                      min={1}
                      step={100}
                      className="af-input w-full text-xs"
                      value={inputNumber(tool.spindleRpm)}
                      onChange={(event) => updateTool(index, { spindleRpm: parseNumberInput(event.target.value) })}
                    />
                  </Field>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Operations */}
      <div
        className="rounded-md p-3"
        style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}
      >
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <Play size={12} style={{ color: '#00d4ff' }} />
          <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Operations</span>
          <span className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
            Facing uses the stock and accepts flat, ball-end, or bull-end mills with stepover limits; profile uses the selected closed shape or the largest outer shape and requires a flat end mill; pocket clears selected inner rectangles, circles, and simple closed polylines; drilling supports circles.
          </span>
          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            {OPERATION_TYPES.map((type) => (
              <button
                key={type}
                type="button"
                data-testid={OP_META[type].buttonTestId}
                onClick={() => handleAddOperation(type)}
                className="flex items-center gap-1 px-2 py-1 rounded text-xs"
                style={{
                  background: `${OP_META[type].color}14`,
                  border: `1px solid ${OP_META[type].color}40`,
                  color: OP_META[type].color,
                }}
              >
                <Plus size={11} /> {OP_META[type].label}
              </button>
            ))}
          </div>
        </div>

        <div data-testid="cadcam-operation-list" className="space-y-2">
          {project.operations.length === 0 ? (
            <div
              className="rounded-md px-3 py-3 text-xs text-center"
              style={{ color: '#7688a6', border: '1px dashed rgba(0,212,255,0.16)', background: 'rgba(0,0,0,0.16)', fontSize: 10 }}
            >
              No operations yet. Draw a closed sketch in CAD Studio, load it here, then add facing, profile, pocket, or drill.
            </div>
          ) : (
            project.operations.map((operation) => {
              const meta = OP_META[operation.type];
              const targetOptions = collectTargetOptions(project.sketch, operation.type);
              return (
                <div
                  key={operation.id}
                  data-testid={`cadcam-operation-${operation.id}`}
                  className="rounded-md p-2.5"
                  style={{
                    background: 'rgba(0,0,0,0.22)',
                    border: `1px solid ${operation.enabled ? `${meta.color}30` : 'rgba(0,212,255,0.08)'}`,
                    opacity: operation.enabled ? 1 : 0.72,
                  }}
                >
                  <div className="flex flex-wrap items-center gap-2 mb-2">
                    <span
                      className="text-xs px-1.5 py-0.5 rounded font-mono"
                      style={{ background: `${meta.color}18`, color: meta.color, fontSize: 9 }}
                    >
                      {operation.type.toUpperCase()} · {operation.id}
                    </span>
                    <label className="flex items-center gap-1.5 text-xs cursor-pointer" style={{ color: '#8ba8cc', fontSize: 10 }}>
                      <input
                        data-testid={`cadcam-op-enabled-${operation.id}`}
                        type="checkbox"
                        checked={operation.enabled}
                        onChange={(event) => updateOperation(operation.id, { enabled: event.target.checked })}
                      />
                      Enabled
                    </label>
                    <div className="ml-auto flex flex-wrap items-center gap-1">
                      <button
                        type="button"
                        data-testid={`cadcam-op-up-${operation.id}`}
                        aria-label={`Move operation ${operation.id} up`}
                        disabled={project.operations.findIndex((item) => item.id === operation.id) === 0}
                        onClick={() => handleMoveOperation(operation.id, 'up')}
                        className="flex items-center gap-1 px-1.5 py-1 rounded text-xs disabled:opacity-35"
                        style={{ background: 'rgba(0,212,255,0.06)', border: '1px solid rgba(0,212,255,0.18)', color: '#8ba8cc', fontSize: 10 }}
                      >
                        <ArrowUp size={11} />
                      </button>
                      <button
                        type="button"
                        data-testid={`cadcam-op-down-${operation.id}`}
                        aria-label={`Move operation ${operation.id} down`}
                        disabled={project.operations.findIndex((item) => item.id === operation.id) === project.operations.length - 1}
                        onClick={() => handleMoveOperation(operation.id, 'down')}
                        className="flex items-center gap-1 px-1.5 py-1 rounded text-xs disabled:opacity-35"
                        style={{ background: 'rgba(0,212,255,0.06)', border: '1px solid rgba(0,212,255,0.18)', color: '#8ba8cc', fontSize: 10 }}
                      >
                        <ArrowDown size={11} />
                      </button>
                      <button
                        type="button"
                        data-testid={`cadcam-op-duplicate-${operation.id}`}
                        aria-label={`Duplicate operation ${operation.id}`}
                        onClick={() => handleDuplicateOperation(operation.id)}
                        className="flex items-center gap-1 px-1.5 py-1 rounded text-xs"
                        style={{ background: 'rgba(0,212,255,0.06)', border: '1px solid rgba(0,212,255,0.18)', color: '#00d4ff', fontSize: 10 }}
                      >
                        <Copy size={11} />
                      </button>
                      <button
                        type="button"
                        data-testid={`cadcam-op-remove-${operation.id}`}
                        onClick={() => handleRemoveOperation(operation.id)}
                        className="flex items-center gap-1 px-2 py-1 rounded text-xs"
                        style={{ background: 'rgba(255,59,92,0.08)', border: '1px solid rgba(255,59,92,0.22)', color: '#ff8fa3', fontSize: 10 }}
                      >
                        <Trash2 size={11} /> Remove
                      </button>
                    </div>
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
                    <Field label="Name">
                      <input
                        data-testid={`cadcam-op-name-${operation.id}`}
                        aria-label={`Operation ${operation.id} name`}
                        type="text"
                        className="af-input w-full text-xs"
                        value={operation.name}
                        onChange={(event) => updateOperation(operation.id, { name: event.target.value })}
                      />
                    </Field>
                    <Field label="Tool">
                      <select
                        data-testid={`cadcam-op-tool-${operation.id}`}
                        aria-label={`Operation ${operation.id} tool`}
                        className="af-input w-full text-xs"
                        value={operation.toolId}
                        onChange={(event) => updateOperation(operation.id, { toolId: event.target.value })}
                      >
                        {project.tools.map((tool) => (
                          <option key={tool.id} value={tool.id}>T{project.tools.indexOf(tool) + 1} · {tool.name}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="Target entity">
                      <select
                        data-testid={`cadcam-op-target-${operation.id}`}
                        aria-label={`Operation ${operation.id} target entity`}
                        className="af-input w-full text-xs"
                        value={operation.targetEntityId ?? ''}
                        onChange={(event) => updateOperation(operation.id, { targetEntityId: event.target.value === '' ? null : event.target.value })}
                      >
                        <option value="">{autoTargetLabel(operation.type)}</option>
                        {targetOptions.map((option) => (
                          <option key={option.id} value={option.id}>{option.label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="Depth (mm)">
                      <input
                        data-testid={`cadcam-op-depth-${operation.id}`}
                        aria-label={`Operation ${operation.id} depth in millimetres`}
                        type="number"
                        min={0.01}
                        step={0.5}
                        className="af-input w-full text-xs"
                        value={inputNumber(operation.depthMm)}
                        onChange={(event) => updateOperation(operation.id, { depthMm: parseNumberInput(event.target.value) })}
                      />
                    </Field>
                    <Field label="Stepdown (mm)">
                      <input
                        data-testid={`cadcam-op-stepdown-${operation.id}`}
                        aria-label={`Operation ${operation.id} stepdown in millimetres`}
                        type="number"
                        min={0.01}
                        step={0.25}
                        className="af-input w-full text-xs"
                        value={inputNumber(operation.stepdownMm)}
                        onChange={(event) => updateOperation(operation.id, { stepdownMm: parseNumberInput(event.target.value) })}
                      />
                    </Field>
                    <Field label="Stepover (%)">
                      <input
                        data-testid={`cadcam-op-stepover-${operation.id}`}
                        aria-label={`Operation ${operation.id} stepover percent`}
                        type="number"
                        min={1}
                        max={100}
                        step={5}
                        className="af-input w-full text-xs"
                        value={inputNumber(operation.stepoverPercent)}
                        onChange={(event) => updateOperation(operation.id, { stepoverPercent: parseNumberInput(event.target.value) })}
                      />
                    </Field>
                    <Field label="Feed override (mm/min)">
                      <input
                        data-testid={`cadcam-op-feed-${operation.id}`}
                        aria-label={`Operation ${operation.id} feed override`}
                        type="number"
                        min={1}
                        step={10}
                        placeholder="tool default"
                        className="af-input w-full text-xs"
                        value={operation.feedMmMin === null ? '' : inputNumber(operation.feedMmMin)}
                        onChange={(event) => updateOperation(operation.id, { feedMmMin: event.target.value === '' ? null : parseNumberInput(event.target.value) })}
                      />
                    </Field>
                    <Field label="Plunge override (mm/min)">
                      <input
                        data-testid={`cadcam-op-plunge-${operation.id}`}
                        aria-label={`Operation ${operation.id} plunge override`}
                        type="number"
                        min={1}
                        step={5}
                        placeholder="tool default"
                        className="af-input w-full text-xs"
                        value={operation.plungeMmMin === null ? '' : inputNumber(operation.plungeMmMin)}
                        onChange={(event) => updateOperation(operation.id, { plungeMmMin: event.target.value === '' ? null : parseNumberInput(event.target.value) })}
                      />
                    </Field>
                    <Field label="Spindle override (rpm)">
                      <input
                        data-testid={`cadcam-op-spindle-${operation.id}`}
                        aria-label={`Operation ${operation.id} spindle override`}
                        type="number"
                        min={1}
                        step={100}
                        placeholder="tool default"
                        className="af-input w-full text-xs"
                        value={operation.spindleRpm === null ? '' : inputNumber(operation.spindleRpm)}
                        onChange={(event) => updateOperation(operation.id, { spindleRpm: event.target.value === '' ? null : parseNumberInput(event.target.value) })}
                      />
                    </Field>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Plan status, preview, simulation */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <div className="xl:col-span-2 rounded-md p-3" style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}>
          <div className="flex flex-wrap items-center gap-2 mb-2">
            <Activity size={12} style={{ color: '#00d4ff' }} />
            <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Toolpath preview</span>
            <div className="ml-auto flex flex-wrap items-center gap-2 text-xs" style={{ fontSize: 9 }}>
              {OPERATION_TYPES.map((type) => (
                <span key={type} className="flex items-center gap-1" style={{ color: OP_META[type].color }}>
                  <span style={{ width: 8, height: 8, borderRadius: 99, background: OP_META[type].color, display: 'inline-block' }} />
                  {OP_META[type].label}
                </span>
              ))}
            </div>
          </div>
          <div
            data-testid="cadcam-preview"
            className="rounded-md overflow-hidden"
            style={{ background: 'rgba(0,0,0,0.32)', border: '1px solid rgba(0,212,255,0.10)' }}
          >
            <svg
              viewBox={`0 0 ${view.viewWidth} ${view.viewHeight}`}
              width="100%"
              height="280"
              preserveAspectRatio="xMidYMid meet"
              role="img"
              aria-label="Toolpath preview"
            >
              <defs>
                <pattern id="cadcam-grid" width="16" height="16" patternUnits="userSpaceOnUse">
                  <path d="M 16 0 L 0 0 0 16" fill="none" stroke="rgba(0,212,255,0.06)" strokeWidth="0.5" />
                </pattern>
              </defs>
              <rect x="0" y="0" width={view.viewWidth} height={view.viewHeight} fill="url(#cadcam-grid)" />
              {showHeatmap && simulation && (
                <g data-testid="cadcam-heatmap">
                  {simulation.removedCells.map((removed, index) => {
                    if (!removed) return null;
                    const col = index % simulation.cols;
                    const row = Math.floor(index / simulation.cols);
                    const cellW = simulation.gridWidthMm / simulation.cols;
                    const cellH = simulation.gridHeightMm / simulation.rows;
                    const baseX = finiteOr(project.stock.originXMm, -5) + col * cellW;
                    const baseY = finiteOr(project.stock.originYMm, -5) + row * cellH;
                    return (
                      <rect
                        key={`${row}-${col}`}
                        x={view.sx(baseX)}
                        y={view.sy(baseY + cellH)}
                        width={Math.max(1, cellW * view.scale)}
                        height={Math.max(1, cellH * view.scale)}
                        fill="rgba(255,107,154,0.28)"
                      />
                    );
                  })}
                </g>
              )}
              <rect
                x={view.stockRect.x}
                y={view.stockRect.y}
                width={view.stockRect.width}
                height={view.stockRect.height}
                fill="rgba(0,212,255,0.05)"
                stroke="rgba(0,212,255,0.35)"
                strokeWidth={1.2}
                strokeDasharray="5 3"
              />
              {sketchShapes.map((shape) => (
                <polyline
                  key={`sketch-${shape.id}`}
                  points={shape.points.concat(shape.closed ? [shape.points[0]] : []).map((point) => `${view.sx(point.x)},${view.sy(point.y)}`).join(' ')}
                  fill="none"
                  stroke="rgba(232,244,255,0.32)"
                  strokeWidth={1}
                />
              ))}
              {plan.operations.map((operation) => {
                const meta = OP_META[operation.type];
                const tool = toolsById.get(operation.toolId);
                const toolRadius = (finiteOr(tool?.diameterMm, 3) / 2) * view.scale;
                return (
                  <g key={operation.operationId} data-testid={`cadcam-preview-op-${operation.operationId}`}>
                    {operation.passes.map((pass, passIndex) => {
                      const points = pass.closed && pass.points.length > 0
                        ? pass.points.concat([pass.points[0]])
                        : pass.points;
                      return (
                        <polyline
                          key={`${operation.operationId}-pass-${passIndex}`}
                          points={points.map((point) => `${view.sx(point.x)},${view.sy(point.y)}`).join(' ')}
                          fill="none"
                          stroke={meta.color}
                          strokeWidth={1.4}
                          strokeOpacity={0.86}
                          strokeLinejoin="round"
                        />
                      );
                    })}
                    {operation.holes.map((hole, holeIndex) => (
                      <g key={`${operation.operationId}-hole-${holeIndex}`}>
                        <circle
                          cx={view.sx(hole.x)}
                          cy={view.sy(hole.y)}
                          r={Math.max(2.5, toolRadius)}
                          fill="none"
                          stroke={meta.color}
                          strokeWidth={1.3}
                        />
                        <line x1={view.sx(hole.x) - 3} y1={view.sy(hole.y)} x2={view.sx(hole.x) + 3} y2={view.sy(hole.y)} stroke={meta.color} strokeWidth={0.9} />
                        <line x1={view.sx(hole.x)} y1={view.sy(hole.y) - 3} x2={view.sx(hole.x)} y2={view.sy(hole.y) + 3} stroke={meta.color} strokeWidth={0.9} />
                      </g>
                    ))}
                  </g>
                );
              })}
              {markerPoint && (
                <g data-testid="cadcam-tool-marker">
                  <circle
                    cx={view.sx(markerPoint.x)}
                    cy={view.sy(markerPoint.y)}
                    r={5}
                    fill="rgba(255,210,122,0.25)"
                    stroke="#ffd27a"
                    strokeWidth={1.5}
                  />
                  <circle cx={view.sx(markerPoint.x)} cy={view.sy(markerPoint.y)} r={1.6} fill="#ffd27a" />
                </g>
              )}
              {plan.operations.length === 0 && (
                <text
                  x={view.viewWidth / 2}
                  y={view.viewHeight / 2}
                  textAnchor="middle"
                  fill="#5b6580"
                  fontSize="12"
                  fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                >
                  Add an operation to preview toolpaths.
                </text>
              )}
            </svg>
          </div>
          <div className="flex flex-wrap items-center gap-2 mt-2">
            <span
              data-testid="cadcam-plan-status"
              className="text-xs font-mono px-2 py-0.5 rounded"
              style={{
                color: planStatusColor,
                background: `${planStatusColor}12`,
                border: `1px solid ${planStatusColor}3a`,
                fontSize: 10,
              }}
            >
              {planStatus} · {plan.operations.length} op{plan.operations.length === 1 ? '' : 's'} · {formatMm(plan.estimatedCutLengthMm)} mm cut · {formatDuration(plan.estimatedTimeSec)}
            </span>
            <span className="text-xs font-mono ml-auto" style={{ color: '#7688a6', fontSize: 9 }}>
              plan: {plan.schema}
            </span>
          </div>
          <div
            data-testid="cadcam-plan-errors"
            className="mt-2 rounded-md px-2.5 py-2 text-xs"
            style={{
              color: plan.errors.length > 0 || gcodeState.error ? '#ffd27a' : '#7688a6',
              background: plan.errors.length > 0 || gcodeState.error ? 'rgba(255,170,0,0.06)' : 'rgba(0,0,0,0.16)',
              border: `1px solid ${plan.errors.length > 0 || gcodeState.error ? 'rgba(255,170,0,0.25)' : 'rgba(0,212,255,0.06)'}`,
              fontSize: 10,
            }}
          >
            {plan.errors.length === 0 && !gcodeState.error ? (
              <span>No plan errors.</span>
            ) : (
              <ul className="space-y-0.5">
                {plan.errors.map((error) => (
                  <li key={error}><AlertTriangle size={11} className="inline mr-1" /> {error}</li>
                ))}
                {gcodeState.error && (
                  <li><AlertTriangle size={11} className="inline mr-1" /> G-code render error: {gcodeState.error}</li>
                )}
              </ul>
            )}
          </div>
          {(plan.warnings.length > 0 || plan.operations.some((operation) => operation.warnings.length > 0)) && (
            <div
              data-testid="cadcam-plan-warnings"
              className="mt-2 rounded-md px-2.5 py-2 text-xs"
              style={{ color: '#ffd27a', background: 'rgba(255,170,0,0.05)', border: '1px solid rgba(255,170,0,0.18)', fontSize: 10 }}
            >
              <div className="font-semibold mb-1">Warnings</div>
              <ul className="space-y-0.5">
                {plan.warnings.map((warning) => (
                  <li key={`plan-${warning}`}>• {warning}</li>
                ))}
              </ul>
            </div>
          )}
        </div>

        <div className="rounded-md p-3 space-y-2" style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}>
          <div className="flex items-center gap-2">
            <Circle size={12} style={{ color: '#00d4ff' }} />
            <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Stock-removal simulation</span>
          </div>
          <p className="text-xs" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
            Coarse top-view 2-D coverage screen from feed passes and tool radius. It is not a voxel cut model or holder-collision check.
          </p>
          <button
            type="button"
            data-testid="cadcam-simulation-toggle"
            onClick={toggleSimulation}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
            style={{
              background: simulationMode ? 'rgba(255,170,0,0.10)' : 'rgba(0,212,255,0.10)',
              border: `1px solid ${simulationMode ? 'rgba(255,170,0,0.32)' : 'rgba(0,212,255,0.30)'}`,
              color: simulationMode ? '#ffd27a' : '#00d4ff',
            }}
          >
            {simulationMode ? <Square size={11} /> : <Play size={11} />} {simulationMode ? 'Stop simulation' : 'Start simulation'}
          </button>
          <div>
            <label className="text-xs flex items-center justify-between" htmlFor="cadcam-simulation-progress" style={{ color: '#8ba8cc', fontSize: 10 }}>
              <span>Playback progress</span>
              <span className="font-mono" style={{ color: '#00d4ff' }}>{simulationProgress}%</span>
            </label>
            <input
              id="cadcam-simulation-progress"
              data-testid="cadcam-simulation-progress"
              type="range"
              min={0}
              max={100}
              step={1}
              value={simulationProgress}
              disabled={!simulationMode || playbackPoints.length === 0}
              onChange={(event) => setSimulationProgress(Math.min(100, Math.max(0, Number(event.target.value))))}
              className="af-slider w-full"
            />
          </div>
          <div
            data-testid="cadcam-simulation-stats"
            className="rounded-md px-2.5 py-2 text-xs font-mono space-y-1"
            style={{ color: '#8ba8cc', background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.08)', fontSize: 10 }}
          >
            {simulationMode && simulation ? (
              <>
                <div>removed coverage: <span style={{ color: '#00ff88' }}>{(simulation.removedRatio * 100).toFixed(1)}%</span></div>
                <div>grid: {simulation.cols} × {simulation.rows} cells over {formatMm(simulation.gridWidthMm)} × {formatMm(simulation.gridHeightMm)} mm</div>
                <div>out-of-stock/depth samples: <span style={{ color: '#ffd27a' }}>{simulation.gougeCount}</span></div>
                <div>tool types: <span style={{ color: '#00d4ff' }}>{simulation.toolTypes.length > 0 ? simulation.toolTypes.join(', ') : 'none'}</span></div>
                <div>machine limit gate: <span style={{ color: simulation.machineGatePassed ? '#00ff88' : '#ff8fa3' }}>{simulation.machineGatePassed ? 'PASSED' : 'FAILED'}</span></div>
              </>
            ) : (
              <div>{simulationMode ? 'Simulation unavailable for the current plan.' : 'Simulation off — start simulation to compute coverage.'}</div>
            )}
          </div>
          <p className="text-xs" style={{ color: '#7688a6', fontSize: 9, lineHeight: 1.5 }}>
            The plan fails when the cutting tool edge leaves the stock XY bounds or when cutting depth goes below the stock bottom. Simulation remains a separate 2-D screen; “out-of-stock/depth samples” counts feed sample points outside the stock rectangle or below the stock bottom.
          </p>
        </div>
      </div>

      {/* G-code, exports, import */}
      <div className="rounded-md p-3" style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <FileText size={12} style={{ color: '#00d4ff' }} />
          <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>G-code &amp; export</span>
          <span className="text-xs ml-auto" style={{ color: '#7688a6', fontSize: 10 }}>
            {gcodeLines.length > 0 ? `${gcodeLines.length} lines · ${gcodeState.text.length} bytes` : 'no program yet'}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <button
            type="button"
            data-testid="cadcam-download-gcode"
            onClick={() => handleDownload('gcode')}
            disabled={!gcodeState.text}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
            style={{
              background: 'rgba(0,255,136,0.08)',
              border: '1px solid rgba(0,255,136,0.24)',
              color: gcodeState.text ? '#00ff88' : '#5b6580',
              cursor: gcodeState.text ? 'pointer' : 'not-allowed',
            }}
          >
            <Download size={12} /> G-code (.nc)
          </button>
          <button
            type="button"
            data-testid="cadcam-download-setup"
            onClick={() => handleDownload('setup')}
            disabled={!plan.passed || plan.operations.length === 0 || !setupSheet}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
            style={{
              background: 'rgba(0,255,136,0.08)',
              border: '1px solid rgba(0,255,136,0.24)',
              color: plan.passed && plan.operations.length > 0 && setupSheet ? '#00ff88' : '#5b6580',
              cursor: plan.passed && plan.operations.length > 0 && setupSheet ? 'pointer' : 'not-allowed',
            }}
          >
            <Download size={12} /> Setup sheet (.md)
          </button>
          <button
            type="button"
            data-testid="cadcam-download-svg"
            onClick={() => handleDownload('svg')}
            disabled={!plan.passed || plan.operations.length === 0}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
            style={{
              background: 'rgba(0,212,255,0.08)',
              border: '1px solid rgba(0,212,255,0.24)',
              color: plan.passed && plan.operations.length > 0 ? '#00d4ff' : '#5b6580',
              cursor: plan.passed && plan.operations.length > 0 ? 'pointer' : 'not-allowed',
            }}
          >
            <Download size={12} /> Toolpath SVG
          </button>
          <button
            type="button"
            data-testid="cadcam-download-dxf"
            onClick={() => handleDownload('dxf')}
            disabled={!plan.passed || plan.operations.length === 0}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
            style={{
              background: 'rgba(0,212,255,0.08)',
              border: '1px solid rgba(0,212,255,0.24)',
              color: plan.passed && plan.operations.length > 0 ? '#00d4ff' : '#5b6580',
              cursor: plan.passed && plan.operations.length > 0 ? 'pointer' : 'not-allowed',
            }}
          >
            <Download size={12} /> Toolpath DXF
          </button>
          <button
            type="button"
            data-testid="cadcam-download-project"
            onClick={() => handleDownload('project')}
            disabled={!projectValid}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
            style={{
              background: 'rgba(0,212,255,0.08)',
              border: '1px solid rgba(0,212,255,0.24)',
              color: projectValid ? '#00d4ff' : '#5b6580',
              cursor: projectValid ? 'pointer' : 'not-allowed',
            }}
          >
            <Download size={12} /> Project JSON
          </button>
          <label
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs cursor-pointer ml-auto"
            style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.24)', color: '#00d4ff' }}
          >
            <Upload size={12} /> Import project
            <input
              type="file"
              data-testid="cadcam-import-project"
              accept=".json,application/json"
              onChange={(event) => void handleImport(event)}
              className="hidden"
            />
          </label>
        </div>
        <pre
          data-testid="cadcam-gcode"
          className="af-terminal rounded-md p-3 overflow-auto text-xs font-mono"
          style={{ maxHeight: 260, color: '#a8d8ff', fontSize: 10, lineHeight: 1.55, margin: 0 }}
        >
          {gcodeDisplay ?? (gcodeState.error ? `No G-code: ${gcodeState.error}` : 'No G-code: resolve plan errors or add an enabled operation.')}
        </pre>
        <div className="flex items-start gap-1.5 mt-2 text-xs" style={{ color: '#7688a6', fontSize: 9, lineHeight: 1.5 }}>
          <Info size={11} style={{ color: '#ffaa00', flexShrink: 0, marginTop: 2 }} />
          <span>
            The plan gate checks only declared machine limits and is not machine certification. Verify feeds, speeds, tooling, work holding, and controller post requirements before machining. Generated files are never executed.
            {setupSheet ? ' Setup sheet is generated from the same project and plan.' : ' Fix the project or machine-gate errors to enable the setup sheet.'}
          </span>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
        <CheckCircle size={11} style={{ color: plan.passed && plan.operations.length > 0 ? '#00ff88' : '#7688a6' }} />
        <span>
          Project schema: <span className="font-mono">{project.schema}</span> · machine: <span className="font-mono">{project.machine.name}</span> · post: <span className="font-mono">{project.postId}</span> · work offset: <span className="font-mono">{project.workOffset}</span> · localStorage key: <span className="font-mono">{CAM_STUDIO_STORAGE_KEY}</span>
        </span>
      </div>
    </div>
  );
};

export default CadCamStudioPanel;
