// Real CAD job panel for the constrained deterministic CadQuery/Gmsh engine.
//
// It submits only a typed cad-parametric request through the existing
// same-origin SSE job transport. The server owns execution and artifact
// publication; this panel shows QA summaries and verifies downloaded hashes.
// It never claims general CAD, physics validation, or certification.

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, AlertTriangle, CheckCircle, Download, Play, Server, XCircle } from 'lucide-react';
import { ProvenanceChip } from '@aeroforge-provenance';
import { useJobSolve } from '../../hooks/useJobSolve';
import {
  createJobServiceTransport,
  jobServiceAuthHeaders,
  resolveJobService,
} from '../../lib/jobService';
import {
  parseArtifactDescriptor,
  type ArtifactDescriptorV1,
  type RegisteredEngineJobV1,
} from '../../lib/jobContract';
import {
  clearLatestCadJob,
  publishLatestCadJob,
  readLatestCadJob,
  type LatestCadJobRequest,
} from '../../lib/cadWorkspaceStore';
import {
  BRACKET_DEFAULT_MM,
  CAD_CAM_DEFAULT_INPUT,
  FLANGE_DEFAULT_MM,
  WEDGE_DEFAULT_THETA_DEG,
  buildBracketCadJob,
  buildFlangeCadJob,
  buildWedgeCadJob,
  validateBracketInput,
  validateWedgeTheta,
  type BracketInputMm,
  type CadCamSettingsInput,
  type CadTemplate,
  type FlangeInputMm,
} from '../../lib/cadJobRequest';
import { CADPartPreview } from './CADPartPreview';
import { designFromWireRequest } from '../../lib/cadPartDesign';
import { parseStl, type Triangle3 } from '../../lib/cadArtifacts';
import FeatureTreeEditor, { type StructuredCadTemplate } from './FeatureTreeEditor';
import {
  ADVANCED_CAD_TEMPLATES,
  ADVANCED_CAM_PROCESSES,
  ADVANCED_MACHINE_SAMPLE_JSON,
  ADVANCED_PROCESS_SAMPLE_JSON,
  ADVANCED_TEMPLATE_SAMPLE_JSON,
  MAX_STEP_BYTES,
  buildAdvancedCadJob,
  bytesToBase64,
  isAdvancedCadTemplate,
  parseJsonObject,
  validateStepBytes,
  type AdvancedCadTemplate,
  type AdvancedCamProcess,
  type DrawingConfigInput,
  type DrawingSheetSize,
} from '../../lib/advancedCadCam';

interface GateState {
  state: 'waiting' | 'loading' | 'passed' | 'failed' | 'missing' | 'error';
  detail: string;
}

const WAITING: GateState = { state: 'waiting', detail: '' };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function gateText(label: string, gate: GateState): string {
  switch (gate.state) {
    case 'waiting':
      return `${label} waiting for job artifacts`;
    case 'loading':
      return `${label} checking…`;
    case 'passed':
      return `${label} passed`;
    case 'failed':
      return `${label} FAILED`;
    case 'missing':
      return `${label} report not included`;
    case 'error':
      return `${label} could not be checked`;
  }
}

function gateColor(state: GateState['state']): string {
  if (state === 'passed') return '#00ff88';
  if (state === 'failed' || state === 'error') return '#ff8fa3';
  return '#8ba8cc';
}

type GateReportName = 'geometry-qa.json' | 'mesh-gate.json' | 'cam-plan.json';

function summarizeGate(name: GateReportName, parsed: unknown): GateState {
  if (!isRecord(parsed) || typeof parsed.passed !== 'boolean') {
    return { state: 'error', detail: 'Report does not contain a boolean passed field.' };
  }
  if (name === 'geometry-qa.json') {
    const checks = isRecord(parsed.checks) ? parsed.checks : null;
    const entries = checks ? Object.values(checks).filter((value) => typeof value === 'boolean') : [];
    const passedChecks = entries.filter((value) => value === true).length;
    const detail = entries.length > 0
      ? `${passedChecks} of ${entries.length} QA checks passed.`
      : 'No per-check detail was included.';
    return { state: parsed.passed ? 'passed' : 'failed', detail };
  }
  if (name === 'cam-plan.json') {
    const operations = Array.isArray(parsed.operations) ? parsed.operations : [];
    const tools = Array.isArray(parsed.tools) ? parsed.tools : [];
    const pieces = [`${operations.length} operations`, `${tools.length} tools`];
    if (typeof parsed.estimated_cut_length_mm === 'number' && Number.isFinite(parsed.estimated_cut_length_mm)) {
      pieces.push(`${parsed.estimated_cut_length_mm.toFixed(1)} mm cut length`);
    }
    return {
      state: parsed.passed ? 'passed' : 'failed',
      detail: `${pieces.join(' · ')}.`,
    };
  }
  const quality = isRecord(parsed.quality) ? parsed.quality : null;
  const pieces: string[] = [];
  if (quality) {
    if (typeof quality.elements === 'number' && Number.isFinite(quality.elements)) {
      pieces.push(`${quality.elements} elements`);
    }
    if (typeof quality.nodes === 'number' && Number.isFinite(quality.nodes)) {
      pieces.push(`${quality.nodes} nodes`);
    }
    if (typeof quality.min_quality === 'number' && Number.isFinite(quality.min_quality)) {
      pieces.push(`minimum quality ${quality.min_quality.toFixed(3)}`);
    }
    if (typeof quality.min_angle_deg === 'number' && Number.isFinite(quality.min_angle_deg)) {
      pieces.push(`minimum angle ${quality.min_angle_deg.toFixed(1)}°`);
    }
  }
  return {
    state: parsed.passed ? 'passed' : 'failed',
    detail: pieces.length > 0 ? `${pieces.join(' · ')}.` : 'No quality summary was included.',
  };
}

const BRACKET_FIELDS: Array<{
  key: keyof BracketInputMm;
  label: string;
  min: number;
  max: number;
  step: number;
  testId: string;
}> = [
  { key: 'lengthMm', label: 'Length (mm)', min: 20, max: 2000, step: 1, testId: 'cad-bracket-length' },
  { key: 'widthMm', label: 'Width (mm)', min: 20, max: 2000, step: 1, testId: 'cad-bracket-width' },
  { key: 'thicknessMm', label: 'Thickness (mm)', min: 2, max: 200, step: 0.5, testId: 'cad-bracket-thickness' },
  { key: 'holeDiameterMm', label: 'Hole diameter (mm)', min: 1, max: 500, step: 0.5, testId: 'cad-bracket-hole-diameter' },
  { key: 'holeInsetMm', label: 'Hole inset (mm)', min: 0, max: 1000, step: 0.5, testId: 'cad-bracket-hole-inset' },
  { key: 'cornerRadiusMm', label: 'Corner radius (mm)', min: 0, max: 500, step: 0.5, testId: 'cad-bracket-corner-radius' },
];

const BRACKET_WIRE_FIELDS: Array<{ key: keyof BracketInputMm; wireKey: string; mmPerMetre: number }> = [
  { key: 'lengthMm', wireKey: 'length_m', mmPerMetre: 1000 },
  { key: 'widthMm', wireKey: 'width_m', mmPerMetre: 1000 },
  { key: 'thicknessMm', wireKey: 'thickness_m', mmPerMetre: 1000 },
  { key: 'holeDiameterMm', wireKey: 'hole_diameter_m', mmPerMetre: 1000 },
  { key: 'holeInsetMm', wireKey: 'hole_inset_m', mmPerMetre: 1000 },
  { key: 'cornerRadiusMm', wireKey: 'corner_radius_m', mmPerMetre: 1000 },
];

export interface RestoredCadInputs {
  template: CadTemplate;
  thetaDeg: number;
  bracket: BracketInputMm;
}

function roundMm(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

/** Extract the finite wire parameters from a built CAD job request. */
export function cadWireParameters(request: RegisteredEngineJobV1): Record<string, number> | null {
  const parameters = request.parameters;
  if (!isRecord(parameters)) return null;
  const nested = parameters.parameters;
  if (!isRecord(nested)) return null;
  const result: Record<string, number> = {};
  for (const [key, value] of Object.entries(nested)) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return null;
    result[key] = value;
  }
  return Object.keys(result).length > 0 ? result : null;
}

/**
 * Rebuild editable form inputs from a saved latest-job request. Returns null
 * for unknown templates, incomplete parameters, or values that fail the same
 * validation used before submission.
 */
export function restoreCadInputs(request: LatestCadJobRequest | undefined): RestoredCadInputs | null {
  if (!request || !request.parameters) return null;
  if (request.template === 'wedge-2d') {
    const theta = request.parameters.theta_deg;
    if (typeof theta !== 'number' || !Number.isFinite(theta)) return null;
    if (validateWedgeTheta(theta) !== null) return null;
    return { template: 'wedge-2d', thetaDeg: theta, bracket: { ...BRACKET_DEFAULT_MM } };
  }
  if (request.template === 'mounting-bracket-3d') {
    const bracket: BracketInputMm = { ...BRACKET_DEFAULT_MM };
    for (const { key, wireKey, mmPerMetre } of BRACKET_WIRE_FIELDS) {
      const value = request.parameters[wireKey];
      if (typeof value !== 'number' || !Number.isFinite(value)) return null;
      bracket[key] = roundMm(value * mmPerMetre);
    }
    if (validateBracketInput(bracket) !== null) return null;
    return { template: 'mounting-bracket-3d', thetaDeg: WEDGE_DEFAULT_THETA_DEG, bracket };
  }
  return null;
}

/** One-line readout of the parameters currently entered in the form. */
export function describeCadPartParameters(
  template: CadTemplate,
  thetaDeg: number,
  bracket: BracketInputMm,
): string {
  const number = (value: number): string => (Number.isFinite(value) ? String(roundMm(value)) : '—');
  if (template === 'wedge-2d') {
    return `wedge-2d · θ ${number(thetaDeg)} deg`;
  }
  return `mounting-bracket-3d · ${number(bracket.lengthMm)} × ${number(bracket.widthMm)} × ${number(bracket.thicknessMm)} mm`
    + ` · holes Ø ${number(bracket.holeDiameterMm)} mm`
    + ` · inset ${number(bracket.holeInsetMm)} mm`
    + ` · corner radius ${number(bracket.cornerRadiusMm)} mm`;
}

const FLANGE_FIELDS: Array<{
  key: keyof FlangeInputMm;
  label: string;
  min: number;
  max: number;
  step: number;
  testId: string;
}> = [
  { key: 'outerDiameterMm', label: 'Outer diameter (mm)', min: 20, max: 1000, step: 1, testId: 'cad-flange-outer-diameter' },
  { key: 'thicknessMm', label: 'Thickness (mm)', min: 2, max: 200, step: 0.5, testId: 'cad-flange-thickness' },
  { key: 'boreDiameterMm', label: 'Center bore diameter (mm)', min: 2, max: 500, step: 1, testId: 'cad-flange-bore-diameter' },
  { key: 'boltCircleDiameterMm', label: 'Bolt circle diameter (mm)', min: 5, max: 950, step: 1, testId: 'cad-flange-bolt-circle' },
  { key: 'boltHoleDiameterMm', label: 'Bolt hole diameter (mm)', min: 1, max: 100, step: 0.5, testId: 'cad-flange-bolt-hole-diameter' },
  { key: 'boltHoleCount', label: 'Bolt hole count', min: 3, max: 12, step: 1, testId: 'cad-flange-bolt-hole-count' },
];

const ADVANCED_TEMPLATE_LABELS: Record<AdvancedCadTemplate, string> = {
  'general-3d': 'General 3D feature tree · general-3d',
  'step-import-3d': 'STEP import (3D) · step-import-3d',
  'assembly-3d': 'Assembly (3D) · assembly-3d',
};

const ADVANCED_PROCESS_LABELS: Record<AdvancedCamProcess, string> = {
  turning: 'Turning (2-axis lathe)',
  surface_3d: '3D surface heightfield finish',
  indexed_4_axis: 'Indexed 4-axis drilling',
  indexed_5_axis: 'Indexed 5-axis drilling (A + C)',
  contour_5_axis: 'Contour 5-axis (A + C)',
};

interface DrawingFormState {
  title: string;
  drawing_number: string;
  revision: string;
  material: string;
  project: string;
  approved_by: string;
  notes: string;
  sheet_size: '' | DrawingSheetSize;
}

const EMPTY_DRAWING_FORM: DrawingFormState = {
  title: '',
  drawing_number: '',
  revision: '',
  material: '',
  project: '',
  approved_by: '',
  notes: '',
  sheet_size: '',
};

export type StepUploadResult =
  | { ok: true; base64: string; bytes: number }
  | { ok: false; error: string };

export interface StepUploadGate {
  begin(): number;
  cancel(): void;
  isCurrent(token: number): boolean;
}

// Exported for focused unit tests. Each selection, template change, or unmount
// advances the gate so a late file read cannot overwrite newer state.
// eslint-disable-next-line react-refresh/only-export-components
export function createStepUploadGate(): StepUploadGate {
  let latest = 0;
  return {
    begin: () => {
      latest += 1;
      return latest;
    },
    cancel: () => {
      latest += 1;
    },
    isCurrent: (token: number) => token === latest,
  };
}

// Exported for focused unit tests.
// eslint-disable-next-line react-refresh/only-export-components
export async function readStepFileForUpload(
  file: Pick<File, 'size' | 'arrayBuffer'>,
): Promise<StepUploadResult> {
  if (file.size === 0) return { ok: false, error: 'Selected STEP file is empty.' };
  if (file.size > MAX_STEP_BYTES) {
    return { ok: false, error: `Selected STEP file must be at most ${MAX_STEP_BYTES} bytes.` };
  }
  try {
    const bytes = new Uint8Array(await file.arrayBuffer());
    const problem = validateStepBytes(bytes);
    if (problem) return { ok: false, error: problem };
    return { ok: true, base64: bytesToBase64(bytes), bytes: bytes.length };
  } catch (error) {
    return {
      ok: false,
      error: `Could not read STEP file: ${error instanceof Error ? error.message : String(error)}`,
    };
  }
}

function drawingInputFromForm(form: DrawingFormState): DrawingConfigInput | undefined {
  const input: DrawingConfigInput = {};
  if (form.title !== '') input.title = form.title;
  if (form.drawing_number !== '') input.drawing_number = form.drawing_number;
  if (form.revision !== '') input.revision = form.revision;
  if (form.material !== '') input.material = form.material;
  if (form.project !== '') input.project = form.project;
  if (form.approved_by !== '') input.approved_by = form.approved_by;
  if (form.notes !== '') input.notes = form.notes;
  if (form.sheet_size !== '') input.sheet_size = form.sheet_size;
  return Object.keys(input).length > 0 ? input : undefined;
}

const CAM_FIELDS: Array<{
  key: keyof CadCamSettingsInput;
  label: string;
  min: number;
  max: number;
  step: number;
  testId: string;
  placeholder: string;
}> = [
  { key: 'stockThicknessMm', label: 'CAM stock thickness (mm)', min: 1, max: 250, step: 0.5, testId: 'cad-cam-stock-thickness', placeholder: 'default 6' },
  { key: 'toolDiameterMm', label: 'CAM tool diameter (mm)', min: 0.5, max: 20, step: 0.5, testId: 'cad-cam-tool-diameter', placeholder: 'default 3' },
  { key: 'feedMmMin', label: 'CAM cutting feed (mm/min)', min: 10, max: 5000, step: 10, testId: 'cad-cam-feed', placeholder: 'default 300' },
  { key: 'plungeMmMin', label: 'CAM plunge feed (mm/min)', min: 5, max: 2000, step: 5, testId: 'cad-cam-plunge', placeholder: 'default 100' },
  { key: 'spindleRpm', label: 'CAM spindle speed (rpm)', min: 1000, max: 30000, step: 100, testId: 'cad-cam-spindle', placeholder: 'default 12000' },
];

function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

interface CADJobPanelProps {
  initialTemplate?: CadTemplate;
}

export const CADJobPanel: React.FC<CADJobPanelProps> = ({ initialTemplate = 'wedge-2d' }) => {
  const [template, setTemplate] = useState<CadTemplate>(initialTemplate);
  const [thetaDeg, setThetaDeg] = useState<number>(WEDGE_DEFAULT_THETA_DEG);
  const [bracket, setBracket] = useState<BracketInputMm>({ ...BRACKET_DEFAULT_MM });
  const [flange, setFlange] = useState<FlangeInputMm>({ ...FLANGE_DEFAULT_MM });
  const [camSettings, setCamSettings] = useState<CadCamSettingsInput>({ ...CAD_CAM_DEFAULT_INPUT });
  const initialAdvanced = isAdvancedCadTemplate(initialTemplate) ? initialTemplate : null;
  const [advancedParameters, setAdvancedParameters] = useState<string>(
    initialAdvanced ? ADVANCED_TEMPLATE_SAMPLE_JSON[initialAdvanced] : ADVANCED_TEMPLATE_SAMPLE_JSON['general-3d'],
  );
  const [stepBase64, setStepBase64] = useState('');
  const [stepName, setStepName] = useState('');
  const [stepFileName, setStepFileName] = useState<string | null>(null);
  const [stepBytes, setStepBytes] = useState<number | null>(null);
  const [advancedProcess, setAdvancedProcess] = useState<AdvancedCamProcess>('surface_3d');
  const [advancedProcessParameters, setAdvancedProcessParameters] = useState(
    ADVANCED_PROCESS_SAMPLE_JSON.surface_3d,
  );
  const [advancedMachine, setAdvancedMachine] = useState(ADVANCED_MACHINE_SAMPLE_JSON.surface_3d);
  const [drawingForm, setDrawingForm] = useState<DrawingFormState>({ ...EMPTY_DRAWING_FORM });
  const [validationError, setValidationError] = useState<string | null>(null);
  const [actionNote, setActionNote] = useState<string | null>(null);
  const [geometryGate, setGeometryGate] = useState<GateState>(WAITING);
  const [meshGate, setMeshGate] = useState<GateState>(WAITING);
  const [camGate, setCamGate] = useState<GateState>(WAITING);
  const [prompt, setPrompt] = useState('');
  const [parsing, setParsing] = useState(false);
  const [intentNote, setIntentNote] = useState<string | null>(null);
  const [restoreNote, setRestoreNote] = useState<string | null>(null);
  const [previewStl, setPreviewStl] = useState<readonly Triangle3[] | null>(null);

  const isAdvanced = isAdvancedCadTemplate(template);
  const structuredTemplate: StructuredCadTemplate | null = template === 'general-3d' || template === 'assembly-3d'
    ? template
    : null;
  const handleAdvancedParametersChange = (next: string) => {
    setAdvancedParameters(next);
    setValidationError(null);
    setActionNote(null);
  };
  const stepUploadGateRef = useRef<StepUploadGate | null>(null);
  if (!stepUploadGateRef.current) stepUploadGateRef.current = createStepUploadGate();

  const service = useMemo(() => resolveJobService(), []);
  const transport = useMemo(() => createJobServiceTransport(service), [service]);
  const job = useJobSolve(transport, 'api');
  const serviceUnavailable = service.mode === 'unavailable';
  const busy = job.status === 'queued' || job.status === 'running' || job.status === 'cancelling';

  const descriptor = useMemo<ArtifactDescriptorV1 | null>(() => {
    for (let i = job.events.length - 1; i >= 0; i -= 1) {
      const record = job.events[i];
      if (record.event === 'artifacts') {
        const parsed = parseArtifactDescriptor(record.data);
        if (parsed) return parsed;
      }
    }
    return null;
  }, [job.events]);
  const descriptorRef = useRef<ArtifactDescriptorV1 | null>(null);
  descriptorRef.current = descriptor;
  const artifactSignature = descriptor
    ? descriptor.artifacts.map((item) => `${item.name}:${item.sha256}`).join('|')
    : '';
  const loadedJobRef = useRef('');
  const submittedTemplateRef = useRef<CadTemplate>('wedge-2d');
  const submittedRequestRef = useRef<{ template: CadTemplate; parameters: Record<string, number> } | null>(null);
  const restoredRef = useRef(false);
  const jobId = job.jobId;
  const jobStatus = job.status;
  const downloadArtifact = job.downloadArtifact;

  // Reports are read from the manifest-declared artifacts only after the job
  // succeeds, because the server keeps downloads closed until then.
  useEffect(() => {
    if (!descriptorRef.current || !jobId || jobStatus !== 'succeeded' || !artifactSignature) return;
    const key = `${jobId}:${artifactSignature}`;
    if (loadedJobRef.current === key) return;
    loadedJobRef.current = key;
    let cancelled = false;
    setGeometryGate({ state: 'loading', detail: '' });
    setMeshGate({ state: 'loading', detail: '' });
    setCamGate({ state: 'loading', detail: '' });

    const loadGate = async (name: GateReportName) => {
      const setGate = name === 'geometry-qa.json'
        ? setGeometryGate
        : name === 'mesh-gate.json' ? setMeshGate : setCamGate;
      const entry = descriptorRef.current?.artifacts.find((item) => item.name === name);
      if (!entry) {
        if (!cancelled) setGate({ state: 'missing', detail: 'Not included in this job manifest.' });
        return;
      }
      try {
        const artifact = await downloadArtifact(entry.name, entry.sha256);
        if (cancelled) return;
        if (!artifact.verified) {
          setGate({ state: 'error', detail: 'Report hash did not verify.' });
          return;
        }
        let parsed: unknown;
        try {
          parsed = JSON.parse(await artifact.blob.text());
        } catch {
          if (!cancelled) setGate({ state: 'error', detail: 'Report is not valid JSON.' });
          return;
        }
        if (!cancelled) setGate(summarizeGate(name, parsed));
      } catch (error) {
        if (!cancelled) {
          setGate({
            state: 'error',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      }
    };

    void loadGate('geometry-qa.json');
    void loadGate('mesh-gate.json');
    void loadGate('cam-plan.json');
    return () => { cancelled = true; };
  }, [jobId, jobStatus, artifactSignature, downloadArtifact]);

  // Restore the last created part's parameters so it can be edited and
  // resubmitted. Invalid or incomplete records are ignored.
  useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    const restored = restoreCadInputs(readLatestCadJob()?.request);
    if (!restored) return;
    setTemplate(restored.template);
    setThetaDeg(restored.thetaDeg);
    setBracket(restored.bracket);
    setRestoreNote('Restored saved parameters from the latest created part for editing.');
  }, []);

  // Load the manifest-declared STL for the 3-D bracket preview only after the
  // job succeeds and the hash verifies. A failed load keeps the parametric
  // preview instead of showing untrusted bytes.
  useEffect(() => {
    if (!descriptorRef.current || !jobId || jobStatus !== 'succeeded' || !artifactSignature) return;
    const entry = descriptorRef.current.artifacts.find((item) => item.name === 'part.stl');
    if (!entry) {
      setPreviewStl(null);
      return;
    }
    let cancelled = false;
    const loadPreview = async () => {
      try {
        const artifact = await downloadArtifact(entry.name, entry.sha256);
        if (!artifact.verified) return;
        const parsed = parseStl(await artifact.blob.arrayBuffer());
        if (!cancelled) setPreviewStl(parsed.triangles);
      } catch {
        if (!cancelled) setPreviewStl(null);
      }
    };
    void loadPreview();
    return () => { cancelled = true; };
  }, [jobId, jobStatus, artifactSignature, downloadArtifact]);

  const partDesign = jobStatus === 'succeeded' && submittedRequestRef.current
    ? designFromWireRequest(submittedRequestRef.current.template, submittedRequestRef.current.parameters)
    : null;

  // Share only descriptor metadata, the job id, and the submitted parameters
  // with the Geometry and Export panels. Artifact bytes are always fetched and
  // hash-checked again.
  useEffect(() => {
    if (jobStatus !== 'succeeded' || !jobId || !descriptorRef.current) return;
    const submitted = submittedRequestRef.current;
    publishLatestCadJob({
      jobId,
      descriptor: descriptorRef.current,
      completedAt: Date.now(),
      request: submitted
        ? { template: submitted.template, parameters: submitted.parameters }
        : { template: submittedTemplateRef.current },
    });
  }, [jobId, jobStatus, artifactSignature]);

  const submit = () => {
    setValidationError(null);
    setActionNote(null);
    setRestoreNote(null);
    let request;
    try {
      const drawing = drawingInputFromForm(drawingForm);
      if (template === 'wedge-2d') {
        request = buildWedgeCadJob(thetaDeg, camSettings, drawing);
      } else if (template === 'mounting-bracket-3d') {
        request = buildBracketCadJob(bracket, camSettings, drawing);
      } else if (template === 'flange-3d') {
        request = buildFlangeCadJob(flange, camSettings, drawing);
      } else {
        const parameters = template === 'step-import-3d'
          ? {
              step_base64: stepBase64,
              ...(stepName.trim() ? { name: stepName.trim() } : {}),
            }
          : parseJsonObject(advancedParameters, `${template} JSON parameters`);
        const processParameters = parseJsonObject(
          advancedProcessParameters,
          'Advanced CAM process parameters',
        );
        const machine = parseJsonObject(advancedMachine, 'Machine profile');
        request = buildAdvancedCadJob(template, parameters, {
          process: advancedProcess,
          processParameters,
          machine,
        }, drawing);
      }
    } catch (error) {
      setValidationError(error instanceof Error ? error.message : String(error));
      return;
    }
    const wireParameters = cadWireParameters(request);
    if (!wireParameters) {
      setValidationError('CAD request parameters are unavailable.');
      return;
    }
    setGeometryGate(WAITING);
    setMeshGate(WAITING);
    setCamGate(WAITING);
    loadedJobRef.current = '';
    setPreviewStl(null);
    submittedTemplateRef.current = template;
    submittedRequestRef.current = { template, parameters: wireParameters };
    clearLatestCadJob();
    void job.run(request);
  };

  const parsePrompt = async () => {
    setValidationError(null);
    setActionNote(null);
    setIntentNote(null);
    if (serviceUnavailable) {
      setValidationError(service.reason ?? 'Job service is not configured.');
      return;
    }
    if (!prompt.trim()) {
      setValidationError('Enter a CAD prompt that names a wedge, a mounting bracket, or a flange.');
      return;
    }
    setParsing(true);
    try {
      const response = await fetch('/v1/cad/intent', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(await jobServiceAuthHeaders(service)),
        },
        body: JSON.stringify({ prompt }),
      });
      let payload: unknown = null;
      try {
        payload = await response.json();
      } catch {
        payload = null;
      }
      if (!response.ok) {
        const detail = isRecord(payload) && typeof payload.detail === 'string'
          ? payload.detail
          : `request failed (${response.status})`;
        setValidationError(`Prompt parser: ${detail}`);
        return;
      }
      if (!isRecord(payload) || payload.schema !== 'aeroforge.cad-intent.v1' || !isRecord(payload.request)) {
        setValidationError('Prompt parser returned an unexpected response.');
        return;
      }
      const request = payload.request;
      const templateValue = request.template;
      const parameters = request.parameters;
      if (
        !isRecord(parameters)
        || (templateValue !== 'wedge-2d' && templateValue !== 'mounting-bracket-3d' && templateValue !== 'flange-3d')
      ) {
        setValidationError('Prompt parser returned an unsupported CAD request.');
        return;
      }
      if (templateValue === 'wedge-2d') {
        if (typeof parameters.theta_deg !== 'number' || !Number.isFinite(parameters.theta_deg)) {
          setValidationError('Prompt parser returned an invalid wedge angle.');
          return;
        }
        setTemplate('wedge-2d');
        setThetaDeg(parameters.theta_deg);
      } else if (templateValue === 'mounting-bracket-3d') {
        const next = { ...bracket };
        for (const { key, wireKey, mmPerMetre } of BRACKET_WIRE_FIELDS) {
          const value = parameters[wireKey];
          if (typeof value !== 'number' || !Number.isFinite(value)) {
            setValidationError(`Prompt parser returned an invalid ${wireKey}.`);
            return;
          }
          next[key] = roundMm(value * mmPerMetre);
        }
        setTemplate('mounting-bracket-3d');
        setBracket(next);
      } else {
        const fieldMap: Array<[keyof Omit<FlangeInputMm, 'boltHoleCount'>, string, number]> = [
          ['outerDiameterMm', 'outer_diameter_m', 1000],
          ['thicknessMm', 'thickness_m', 1000],
          ['boreDiameterMm', 'bore_diameter_m', 1000],
          ['boltCircleDiameterMm', 'bolt_circle_diameter_m', 1000],
          ['boltHoleDiameterMm', 'bolt_hole_diameter_m', 1000],
        ];
        const next = { ...flange };
        for (const [key, wireKey, scale] of fieldMap) {
          const value = parameters[wireKey];
          if (typeof value !== 'number' || !Number.isFinite(value)) {
            setValidationError(`Prompt parser returned an invalid ${wireKey}.`);
            return;
          }
          next[key] = value * scale;
        }
        const count = parameters.bolt_hole_count;
        if (typeof count !== 'number' || !Number.isInteger(count)) {
          setValidationError('Prompt parser returned an invalid bolt_hole_count.');
          return;
        }
        next.boltHoleCount = count;
        setTemplate('flange-3d');
        setFlange(next);
      }
      const evidence = isRecord(payload.evidence) ? Object.values(payload.evidence).filter((item) => typeof item === 'string') : [];
      const defaults = isRecord(payload.defaults) ? Object.keys(payload.defaults) : [];
      const summary = [
        `Parsed ${templateValue}`,
        `${evidence.length} explicit value${evidence.length === 1 ? '' : 's'}`,
        defaults.length > 0 ? `defaults: ${defaults.join(', ')}` : 'no defaults',
      ].join(' · ');
      setIntentNote(`${summary}. Review the fields below before submitting.`);
    } catch (error) {
      setValidationError(`Prompt parser failed: ${error instanceof Error ? error.message : String(error)}`);
    } finally {
      setParsing(false);
    }
  };

  // Invalidate an in-flight STEP read when the template changes or the panel unmounts.
  useEffect(() => {
    return () => {
      stepUploadGateRef.current?.cancel();
    };
  }, [template]);

  const handleStepFile = async (event: React.ChangeEvent<HTMLInputElement>) => {
    setValidationError(null);
    setActionNote(null);
    const file = event.target.files?.[0];
    if (!file) return;
    const uploadGate = stepUploadGateRef.current;
    if (!uploadGate) return;
    const uploadToken = uploadGate.begin();
    // Clear the previous STEP payload first so a rejected upload cannot leave
    // stale base64 data active for submission.
    setStepBase64('');
    setStepFileName(null);
    setStepBytes(null);
    const result = await readStepFileForUpload(file);
    if (!uploadGate.isCurrent(uploadToken)) return;
    if (!result.ok) {
      setValidationError(result.error);
      return;
    }
    setStepBase64(result.base64);
    setStepFileName(file.name);
    setStepBytes(result.bytes);
  };

  const download = async (name: string, sha256: string) => {
    setActionNote(null);
    try {
      const artifact = await downloadArtifact(name, sha256);
      if (!artifact.verified) {
        setActionNote(`HASH MISMATCH for ${name}: do not use this file.`);
        return;
      }
      saveBlob(artifact.blob, artifact.name);
      setActionNote(`${artifact.name} · sha256 ${artifact.sha256.slice(0, 16)}… · hash verified`);
    } catch (error) {
      setActionNote(`Download failed: ${error instanceof Error ? error.message : String(error)}`);
    }
  };

  const shownError = validationError ?? job.error;

  return (
    <div className="af-glass-card p-4" style={{ border: '1px solid rgba(0,212,255,0.22)' }} data-testid="cad-job-panel">
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Server size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>
          CAD job — geometry, QA, CAM toolpaths, Gmsh mesh and G-code
        </span>
        <ProvenanceChip
          source={job.status === 'succeeded' ? 'solved' : 'unavailable'}
          detail={
            job.status === 'succeeded'
              ? 'Artifacts came from a real CadQuery/Gmsh/CAM server job. QA, mesh, and CAM reports and file hashes are shown. The G-code is a deterministic starting plan; advanced CAM checks declared machine limits only, not machine certification, physical validation, or certification.'
              : 'A typed request is sent to the configured same-origin job service. No result exists until the job succeeds and its QA reports pass.'
          }
          className="ml-auto"
        />
      </div>
      <p className="text-xs mb-3" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        Six templates only: <span className="font-mono">wedge-2d</span>,{' '}
        <span className="font-mono">mounting-bracket-3d</span>, <span className="font-mono">flange-3d</span>,{' '}
        <span className="font-mono">general-3d</span>, <span className="font-mono">step-import-3d</span>, and{' '}
        <span className="font-mono">assembly-3d</span>. The job service runs CadQuery, STEP re-import QA,
        DXF/STL export, deterministic CAM toolpath planning, G-code export, and tag-driven Gmsh meshing.
        Every CAD job also publishes drawing sheet artifacts: PDF, DXF with native linear and circular dimensions, SVG, and JSON; DWG is published only when the server has a configured licensed converter.
        Advanced CAM adds turning, 3D surface heightfield finishing, indexed 4-axis drilling, indexed 5-axis drilling, contour 5-axis machining, and declared machine-limit validation with rapid-clearance, tool-reach, and simultaneous rotary-rate checks.
        No LLM is called and no model-written code runs.
        Files are offered only from the validated job manifest.
      </p>

      <div
        className="text-xs mb-3"
        data-testid="cad-job-service-state"
        role="status"
        aria-live="polite"
        style={{ color: serviceUnavailable ? '#ffd27a' : '#8ba8cc', fontSize: 10 }}
      >
        {service.mode === 'oidc-host' && `Job service: signed-in same-origin service · project ${service.projectId?.slice(0, 8)}…`}
        {service.mode === 'local-proxy' && 'Job service: local dev proxy (same-origin).'}
        {service.mode === 'unavailable' && `Job service unavailable: ${service.reason}`}
      </div>

      {restoreNote && (
        <div className="text-xs mb-2" style={{ color: '#00d4ff', fontSize: 10 }} data-testid="cad-restore-note">
          {restoreNote}
        </div>
      )}

      <div className="mb-3">
        <label className="block" htmlFor="cad-prompt-input">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>
            Describe the CAD part (deterministic parser, no LLM)
          </span>
        </label>
        <div className="flex flex-wrap gap-2 mt-1">
          <input
            id="cad-prompt-input"
            data-testid="cad-prompt"
            type="text"
            className="af-input flex-1 min-w-[240px] text-xs"
            placeholder="e.g. flange 120 mm outer diameter, 8 mm thick, 40 mm bore, 6 bolt holes"
            value={prompt}
            disabled={busy || parsing || serviceUnavailable}
            onChange={(event) => setPrompt(event.target.value)}
            maxLength={1000}
          />
          <button
            data-testid="cad-parse-prompt"
            onClick={() => void parsePrompt()}
            disabled={busy || parsing || serviceUnavailable}
            className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs"
            style={{
              background: 'rgba(0,212,255,0.10)',
              border: '1px solid rgba(0,212,255,0.30)',
              color: busy || parsing ? '#5b6580' : '#00d4ff',
            }}
          >
            {parsing ? 'Parsing…' : 'Parse prompt'}
          </button>
        </div>
        {intentNote && (
          <div className="text-xs mt-1.5" style={{ color: '#00d4ff', fontSize: 10 }} data-testid="cad-intent-note">
            {intentNote}
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Template</span>
          <select
            data-testid="cad-template"
            aria-label="CAD template"
            className="af-input w-full text-xs"
            value={template}
            disabled={busy}
            onChange={(event) => {
              const next = event.target.value as CadTemplate;
              setTemplate(next);
              if (isAdvancedCadTemplate(next)) {
                setAdvancedParameters(ADVANCED_TEMPLATE_SAMPLE_JSON[next]);
                if (next === 'step-import-3d') {
                  setStepBase64('');
                  setStepName('');
                  setStepFileName(null);
                  setStepBytes(null);
                }
              }
              setValidationError(null);
              setActionNote(null);
            }}
          >
            <option value="wedge-2d">Wedge (2D) · wedge-2d</option>
            <option value="mounting-bracket-3d">Mounting bracket (3D) · mounting-bracket-3d</option>
            <option value="flange-3d">Flange (3D) · flange-3d</option>
            {ADVANCED_CAD_TEMPLATES.map((option) => (
              <option key={option} value={option}>{ADVANCED_TEMPLATE_LABELS[option]}</option>
            ))}
          </select>
        </label>

        {template === 'wedge-2d' ? (
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Ramp angle θ (deg)</span>
            <input
              data-testid="cad-wedge-theta"
              type="number"
              className="af-input w-full text-xs"
              min={0.1}
              max={24.9}
              step={0.1}
              value={Number.isFinite(thetaDeg) ? thetaDeg : ''}
              disabled={busy}
              onChange={(event) => setThetaDeg(event.target.value === '' ? Number.NaN : Number(event.target.value))}
            />
          </label>
        ) : template === 'mounting-bracket-3d' ? (
          BRACKET_FIELDS.map((field) => (
            <label key={field.key} className="block">
              <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{field.label}</span>
              <input
                data-testid={field.testId}
                type="number"
                className="af-input w-full text-xs"
                min={field.min}
                max={field.max}
                step={field.step}
                value={Number.isFinite(bracket[field.key]) ? bracket[field.key] : ''}
                disabled={busy}
                onChange={(event) => {
                  const value = event.target.value === '' ? Number.NaN : Number(event.target.value);
                  setBracket((previous) => ({ ...previous, [field.key]: value }));
                }}
              />
            </label>
          ))
        ) : template === 'flange-3d' ? (
          FLANGE_FIELDS.map((field) => (
            <label key={field.key} className="block">
              <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{field.label}</span>
              <input
                data-testid={field.testId}
                type="number"
                className="af-input w-full text-xs"
                min={field.min}
                max={field.max}
                step={field.step}
                value={Number.isFinite(flange[field.key]) ? flange[field.key] : ''}
                disabled={busy}
                onChange={(event) => {
                  const value = event.target.value === '' ? Number.NaN : Number(event.target.value);
                  setFlange((previous) => ({ ...previous, [field.key]: value }));
                }}
              />
            </label>
          ))
        ) : null}
      </div>

      <p className="text-xs mt-2" style={{ color: '#7688a6', fontSize: 10 }}>
        {template === 'wedge-2d'
          ? 'Wedge angle must be between 0 and 25 degrees. Units on the wire are degrees and metres.'
          : template === 'mounting-bracket-3d'
            ? 'Bracket dimensions are entered in millimetres and converted to metres. Four through-holes are placed symmetrically.'
            : template === 'flange-3d'
              ? 'Flange dimensions are entered in millimetres and converted to metres. The flange has one center bore and a symmetric bolt-hole circle.'
              : template === 'general-3d'
                ? 'Feature-tree JSON uses metres. Supported features include box, cylinder, sphere, torus, cone, extrude, revolve, sweep, loft, hole, shell, fillet, chamfer, mirror, linear_pattern, circular_pattern, boolean, translate, and rotate (up to 24 features).'
                : template === 'step-import-3d'
                  ? 'Upload an ISO-10303-21 STEP file up to 2,000,000 bytes or paste base64 data. The imported solid is re-checked by STEP QA.'
                  : 'Assembly JSON uses metres with 2 to 12 named components and optional coincident, distance, or angle mates. Each component has a feature list and optional translation or rotation.'}
      </p>

      <div className="text-xs font-mono mt-2" style={{ color: '#8ba8cc', fontSize: 10 }} data-testid="cad-part-parameters">
        Current part parameters: {describeCadPartParameters(template, thetaDeg, bracket)}
      </div>

      <div
        className="mt-3 rounded-md p-3"
        data-testid="cad-drawing-settings"
        style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}
      >
        <div className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
          Drawing sheet metadata (optional)
        </div>
        <p className="text-xs mt-1" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
          Blank fields use the server defaults. The title block and sheet size apply to all drawing sheets, including wedge.
        </p>
        <div className="grid grid-cols-1 md:grid-cols-3 lg:grid-cols-4 gap-3 mt-2">
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Drawing title</span>
            <input
              data-testid="cad-drawing-title"
              type="text"
              className="af-input w-full text-xs"
              maxLength={80}
              placeholder="e.g. Pump housing"
              value={drawingForm.title}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, title: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Drawing number</span>
            <input
              data-testid="cad-drawing-number"
              type="text"
              className="af-input w-full text-xs"
              maxLength={32}
              placeholder="e.g. AF-1001"
              value={drawingForm.drawing_number}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, drawing_number: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Revision</span>
            <input
              data-testid="cad-drawing-revision"
              type="text"
              className="af-input w-full text-xs"
              maxLength={8}
              placeholder="e.g. A"
              value={drawingForm.revision}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, revision: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Material</span>
            <input
              data-testid="cad-drawing-material"
              type="text"
              className="af-input w-full text-xs"
              maxLength={40}
              placeholder="e.g. Aluminium 6061"
              value={drawingForm.material}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, material: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Project</span>
            <input
              data-testid="cad-drawing-project"
              type="text"
              className="af-input w-full text-xs"
              maxLength={40}
              placeholder="e.g. AF-Program"
              value={drawingForm.project}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, project: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Approved by</span>
            <input
              data-testid="cad-drawing-approved-by"
              type="text"
              className="af-input w-full text-xs"
              maxLength={40}
              placeholder="e.g. J. Smith"
              value={drawingForm.approved_by}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, approved_by: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Notes</span>
            <input
              data-testid="cad-drawing-notes"
              type="text"
              className="af-input w-full text-xs"
              maxLength={80}
              placeholder="e.g. Deburr all edges"
              value={drawingForm.notes}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({ ...previous, notes: event.target.value }))}
            />
          </label>
          <label className="block">
            <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Sheet size</span>
            <select
              data-testid="cad-drawing-sheet-size"
              className="af-input w-full text-xs"
              value={drawingForm.sheet_size}
              disabled={busy}
              onChange={(event) => setDrawingForm((previous) => ({
                ...previous,
                sheet_size: event.target.value as '' | DrawingSheetSize,
              }))}
            >
              <option value="">Server default (A3)</option>
              <option value="A0">A0 landscape</option>
              <option value="A1">A1 landscape</option>
              <option value="A2">A2 landscape</option>
              <option value="A3">A3 landscape</option>
              <option value="A4">A4 landscape</option>
            </select>
          </label>
        </div>
      </div>

      {isAdvanced && (
        <div className="mt-3 rounded-md p-3" data-testid="cad-advanced-cad-parameters" style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}>
          <div className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
            {template === 'step-import-3d' ? 'STEP import' : template === 'general-3d' ? 'Feature-tree parameters' : 'Assembly parameters'}
          </div>
          {template === 'step-import-3d' ? (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mt-2">
              <label className="block">
                <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>STEP file (max 2,000,000 bytes)</span>
                <input
                  data-testid="cad-step-file"
                  type="file"
                  accept=".step,.stp"
                  className="af-input w-full text-xs"
                  disabled={busy}
                  onChange={(event) => void handleStepFile(event)}
                />
              </label>
              <label className="block">
                <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Part name (optional)</span>
                <input
                  data-testid="cad-step-name"
                  type="text"
                  className="af-input w-full text-xs"
                  maxLength={32}
                  placeholder="e.g. pump housing"
                  value={stepName}
                  disabled={busy}
                  onChange={(event) => setStepName(event.target.value)}
                />
              </label>
              <div className="text-xs self-end" style={{ color: '#7688a6', fontSize: 10 }} data-testid="cad-step-file-note">
                {stepFileName && stepBytes !== null
                  ? `${stepFileName} · ${stepBytes} bytes loaded`
                  : 'Choose a STEP file, or paste base64 below.'}
              </div>
              <label className="block md:col-span-3">
                <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>STEP base64 (filled by upload or paste)</span>
                <textarea
                  data-testid="cad-step-base64"
                  className="af-input w-full text-xs font-mono"
                  rows={4}
                  value={stepBase64}
                  disabled={busy}
                  onChange={(event) => {
                    setStepBase64(event.target.value);
                    setStepFileName(null);
                    setStepBytes(null);
                  }}
                />
              </label>
            </div>
          ) : (
            <>
              {structuredTemplate && (
                <FeatureTreeEditor
                  template={structuredTemplate}
                  value={advancedParameters}
                  onChange={handleAdvancedParametersChange}
                  disabled={busy}
                />
              )}
              <label className="block mt-2">
                <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>
                  {template === 'general-3d' ? 'Feature tree JSON (source of truth, metres)' : 'Assembly JSON (source of truth, metres)'}
                </span>
                <textarea
                  data-testid="cad-advanced-parameters"
                  className="af-input w-full text-xs font-mono"
                  rows={10}
                  spellCheck={false}
                  value={advancedParameters}
                  disabled={busy}
                  onChange={(event) => handleAdvancedParametersChange(event.target.value)}
                />
              </label>
            </>
          )}
        </div>
      )}

      {isAdvanced ? (
        <div className="mt-3 rounded-md p-3" data-testid="cad-advanced-cam-settings" style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}>
          <div className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
            Advanced CAM (required)
          </div>
          <p className="text-xs mt-1" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
            Requires an explicit process, process parameters, and a machine profile. The server checks toolpath bounds against CAD bounds and validates the rendered G-code against the declared travel, rotary, feed, spindle, axis, and tool-change limits. Optional machine fields add rapid-clearance, tool-reach, and simultaneous rotary-rate checks: min_clearance_mm, max_tool_length_mm, and max_rotary_speed_deg_min. This is a deterministic starting plan, not full collision simulation or machine certification.
            {advancedProcess === 'indexed_4_axis' && ' Indexed 4-axis drilling needs machine axes >= 4 and max_a_deg.'}
            {advancedProcess === 'indexed_5_axis' && ' Indexed 5-axis (A + C) drilling needs machine axes = 5, max_a_deg, and max_c_deg. It is indexed, not simultaneous 5-axis.'}
            {advancedProcess === 'contour_5_axis' && ' Contour 5-axis needs machine axes = 5, max_a_deg, and max_c_deg. The path interpolates X, Y, Z, A, and C; check the declared rotary limits before machining.'}
            {advancedProcess === 'turning' && ' Turning accepts optional finish_allowance_mm and checks feed_mm_per_rev * spindle_rpm against max_feed_mm_min.'}
            {advancedProcess === 'surface_3d' && ' Surface finish accepts optional direction (x or y) and tool_type (end_mill, ball_end_mill, or bull_end_mill).'}
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mt-2">
            <label className="block">
              <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Advanced CAM process</span>
              <select
                data-testid="cad-advanced-process"
                className="af-input w-full text-xs"
                value={advancedProcess}
                disabled={busy}
                onChange={(event) => {
                  const next = event.target.value as AdvancedCamProcess;
                  setAdvancedProcess(next);
                  setAdvancedProcessParameters(ADVANCED_PROCESS_SAMPLE_JSON[next]);
                  setAdvancedMachine(ADVANCED_MACHINE_SAMPLE_JSON[next]);
                }}
              >
                {ADVANCED_CAM_PROCESSES.map((process) => (
                  <option key={process} value={process}>{ADVANCED_PROCESS_LABELS[process]} · {process}</option>
                ))}
              </select>
            </label>
            <label className="block md:col-span-3">
              <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Process parameters (JSON)</span>
              <textarea
                data-testid="cad-advanced-process-parameters"
                className="af-input w-full text-xs font-mono"
                rows={8}
                spellCheck={false}
                value={advancedProcessParameters}
                disabled={busy}
                onChange={(event) => setAdvancedProcessParameters(event.target.value)}
              />
            </label>
            <label className="block md:col-span-3">
              <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Machine profile (JSON)</span>
              <textarea
                data-testid="cad-advanced-machine"
                className="af-input w-full text-xs font-mono"
                rows={8}
                spellCheck={false}
                value={advancedMachine}
                disabled={busy}
                onChange={(event) => setAdvancedMachine(event.target.value)}
              />
            </label>
          </div>
        </div>
      ) : (
        <div className="mt-3 rounded-md p-3" data-testid="cad-cam-settings" style={{ background: 'rgba(0,0,0,0.18)', border: '1px solid rgba(0,212,255,0.08)' }}>
          <div className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
            CAM settings (optional)
          </div>
          <p className="text-xs mt-1" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
            Leave a field blank to use the default. These values apply to the profile and center-bore pocket end mill; drilling keeps the diameter-matched drill defaults.
            {template === 'mounting-bracket-3d' && ' If set, CAM stock thickness must equal the bracket thickness.'}
            {template === 'flange-3d' && ' If set, CAM stock thickness must equal the flange thickness.'}
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 lg:grid-cols-5 gap-3 mt-2">
            {CAM_FIELDS.map((field) => (
              <label key={field.key} className="block">
                <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{field.label}</span>
                <input
                  data-testid={field.testId}
                  type="number"
                  className="af-input w-full text-xs"
                  min={field.min}
                  max={field.max}
                  step={field.step}
                  placeholder={field.key === 'stockThicknessMm' && template === 'mounting-bracket-3d'
                    ? `default ${Number.isFinite(bracket.thicknessMm) ? bracket.thicknessMm : 6}`
                    : field.key === 'stockThicknessMm' && template === 'flange-3d'
                      ? `default ${Number.isFinite(flange.thicknessMm) ? flange.thicknessMm : 8}`
                      : field.placeholder}
                  value={camSettings[field.key] ?? ''}
                  disabled={busy}
                  onChange={(event) => {
                    const value = event.target.value === '' ? null : Number(event.target.value);
                    setCamSettings((previous) => ({ ...previous, [field.key]: value }));
                  }}
                />
              </label>
            ))}
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 mt-3">
        <button
          data-testid="cad-submit"
          onClick={submit}
          disabled={busy || serviceUnavailable}
          className="af-btn-primary flex items-center gap-2 text-xs"
        >
          <Play size={12} /> Submit CAD job
        </button>
        {busy && (
          <button
            data-testid="cad-cancel"
            onClick={() => void job.cancel()}
            className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs"
            style={{ background: 'rgba(255,59,92,0.12)', border: '1px solid rgba(255,59,92,0.35)', color: '#ff8fa3' }}
          >
            <XCircle size={12} /> Cancel
          </button>
        )}
        <span
          data-testid="cad-status"
          className="text-xs font-mono"
          style={{ color: '#7688a6', fontSize: 10 }}
        >
          status: {job.status}{jobId ? ` · ${jobId.slice(0, 12)}…` : ''}
        </span>
        {jobStatus === 'succeeded' && jobId && (
          <span
            data-testid="cad-latest-job"
            className="text-xs font-mono"
            style={{ color: '#00ff88', fontSize: 10 }}
          >
            latest job saved for Geometry and Export
          </span>
        )}
      </div>

      {shownError && (
        <div
          data-testid="cad-error"
          role="alert"
          className="mt-2 rounded-md border px-3 py-2 text-xs"
          style={{ color: '#ffd27a', borderColor: 'rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}
        >
          <AlertTriangle size={12} className="inline mr-2" /> {shownError}
        </div>
      )}

      {job.events.length > 0 && (
        <div
          className="af-terminal rounded-lg p-3 mt-3 space-y-0.5"
          style={{ maxHeight: 120, overflowY: 'auto' }}
          data-testid="cad-events"
        >
          {job.events.map((record) => (
            <div key={record.id} className="text-xs font-mono" style={{ fontSize: 10 }}>
              <span style={{ color: '#5b6580' }}>{record.id}</span>{' '}
              <span style={{ color: record.event === 'failed' ? '#ff3b5c' : '#00d4ff' }}>{record.event}</span>{' '}
              <span style={{ color: '#8ba8cc' }}>
                {typeof record.data.error === 'string'
                  ? record.data.error
                  : typeof record.data.message === 'string' ? record.data.message : ''}
              </span>
            </div>
          ))}
        </div>
      )}

      {partDesign && (
        <div className="mt-3" data-testid="cad-job-part-preview">
          <div className="text-xs font-semibold mb-1" style={{ color: '#e8f4ff' }}>
            Created part preview
          </div>
          <CADPartPreview
            design={partDesign}
            stlTriangles={partDesign.template === 'mounting-bracket-3d' ? previewStl : null}
            stlLabel="part.stl"
          />
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-2 mt-3">
        <div
          data-testid="cad-qa-status"
          className="rounded-md px-3 py-2 text-xs"
          style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: gateColor(geometryGate.state) }}
        >
          <div className="flex items-center gap-2">
            {geometryGate.state === 'passed' ? <CheckCircle size={12} /> : <Activity size={12} />}
            <span data-testid="cad-qa-text">{gateText('STEP QA', geometryGate)}</span>
          </div>
          {geometryGate.detail && (
            <div style={{ color: '#8ba8cc', fontSize: 10, marginTop: 3 }}>{geometryGate.detail}</div>
          )}
        </div>
        <div
          data-testid="cad-mesh-status"
          className="rounded-md px-3 py-2 text-xs"
          style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: gateColor(meshGate.state) }}
        >
          <div className="flex items-center gap-2">
            {meshGate.state === 'passed' ? <CheckCircle size={12} /> : <Activity size={12} />}
            <span data-testid="cad-mesh-text">{gateText('Mesh gate', meshGate)}</span>
          </div>
          {meshGate.detail && (
            <div style={{ color: '#8ba8cc', fontSize: 10, marginTop: 3 }}>{meshGate.detail}</div>
          )}
        </div>
        <div
          data-testid="cad-cam-status"
          className="rounded-md px-3 py-2 text-xs"
          style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: gateColor(camGate.state) }}
        >
          <div className="flex items-center gap-2">
            {camGate.state === 'passed' ? <CheckCircle size={12} /> : <Activity size={12} />}
            <span data-testid="cad-cam-text">{gateText('CAM gate', camGate)}</span>
          </div>
          {camGate.detail && (
            <div style={{ color: '#8ba8cc', fontSize: 10, marginTop: 3 }}>{camGate.detail}</div>
          )}
        </div>
      </div>

      {descriptor && (
        <div className="mt-3" data-testid="cad-artifact-list">
          <div className="text-xs font-semibold mb-1" style={{ color: '#e8f4ff' }}>
            Manifest-declared artifacts
          </div>
          <div className="space-y-1.5">
            {descriptor.artifacts.map((item) => (
              <div
                key={item.name}
                className="flex flex-wrap items-center gap-2 rounded-md px-2 py-1.5"
                style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(0,212,255,0.08)' }}
              >
                <span className="text-xs font-mono" style={{ color: '#e8f4ff', fontSize: 10 }}>{item.name}</span>
                <span className="text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
                  {item.bytes} B · {item.sha256.slice(0, 12)}…
                </span>
                <button
                  data-testid={`cad-download-${item.name}`}
                  onClick={() => void download(item.name, item.sha256)}
                  disabled={job.status !== 'succeeded'}
                  className="ml-auto flex items-center gap-1.5 px-2 py-1 rounded text-xs"
                  style={{
                    background: 'rgba(0,255,136,0.10)',
                    border: '1px solid rgba(0,255,136,0.30)',
                    color: job.status === 'succeeded' ? '#00ff88' : '#5b6580',
                    cursor: job.status === 'succeeded' ? 'pointer' : 'not-allowed',
                  }}
                >
                  <Download size={11} /> Download + verify hash
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {actionNote && (
        <div className="text-xs font-mono mt-2" style={{ color: '#7688a6', fontSize: 10 }} data-testid="cad-action-note">
          {actionNote}
        </div>
      )}

      {job.status === 'succeeded' && (
        <>
          <div className="text-xs mt-2" style={{ color: '#8ba8cc', fontSize: 10 }} data-testid="cad-edit-note">
            The created part&apos;s parameters are saved. Edit the fields above and press Submit CAD job to create a new revision.
          </div>
        <p className="text-xs mt-2" style={{ color: '#ffd27a', fontSize: 10 }}>
          Job completed with validated artifacts. This confirms geometry, mesh, and CAM gates and file hashes only.
          The G-code is a deterministic starting CAM plan; for advanced CAM it is checked against the declared machine profile limits only. It is not machine certification, a physics result, design validation, or certification.
        </p>
        </>
      )}
    </div>
  );
};

export default CADJobPanel;
