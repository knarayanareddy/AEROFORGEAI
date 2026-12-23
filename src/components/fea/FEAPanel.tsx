// Browser 2-D plane-stress FEA check panel.
//
// Uses the deterministic cantilever strip solver in src/lib/feaPlate.ts. The
// panel is an engineering check only: it is not certified FEA, and it does not
// model holes, fillets, fixtures, 3-D bending, contact, or plasticity.

import React, { useEffect, useState } from 'react';
import { Activity, AlertTriangle, CheckCircle, Download, Play } from 'lucide-react';
import {
  FEA_BEAM_THEORY_TOLERANCE_PERCENT,
  FEA_DEFAULT_MESH,
  feaStripFromDesign,
  solveCantileverPlate,
  type FeaPlateInput,
  type FeaPlateResult,
  type FeaStripDimensions,
} from '../../lib/feaPlate';
import { designFromWireRequest } from '../../lib/cadPartDesign';
import { readLatestCadJob, subscribeLatestCadJob } from '../../lib/cadWorkspaceStore';

const DEFAULT_DIMENSIONS: FeaStripDimensions = feaStripFromDesign(null);

const DEFAULT_MODULUS_MPA = 210_000;
const DEFAULT_POISSON = 0.3;
const DEFAULT_LOAD_N = 100;

function parseNumberInput(value: string): number {
  return value === '' ? Number.NaN : Number(value);
}

function formatFixed(value: number, digits: number): string {
  return Number.isFinite(value) ? value.toFixed(digits) : '—';
}

function saveJsonReport(result: FeaPlateResult): void {
  if (typeof document === 'undefined' || typeof Blob === 'undefined' || typeof URL === 'undefined') return;
  try {
    const blob = new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'aeroforge-fea-strip-report.json';
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  } catch {
    // Download is best effort; the result stays visible in the panel.
  }
}

const inputLabelStyle: React.CSSProperties = { color: '#8ba8cc', fontSize: 10 };

export const FEAPanel: React.FC = () => {
  const [lengthMm, setLengthMm] = useState(DEFAULT_DIMENSIONS.lengthMm);
  const [heightMm, setHeightMm] = useState(DEFAULT_DIMENSIONS.heightMm);
  const [thicknessMm, setThicknessMm] = useState(DEFAULT_DIMENSIONS.thicknessMm);
  const [stripNote, setStripNote] = useState(DEFAULT_DIMENSIONS.note);
  const [stripSource, setStripSource] = useState<FeaStripDimensions['source']>(DEFAULT_DIMENSIONS.source);
  const [elasticModulusMpa, setElasticModulusMpa] = useState(DEFAULT_MODULUS_MPA);
  const [poissonRatio, setPoissonRatio] = useState(DEFAULT_POISSON);
  const [loadN, setLoadN] = useState(DEFAULT_LOAD_N);
  const [elementsX, setElementsX] = useState<number>(FEA_DEFAULT_MESH.elementsX);
  const [elementsY, setElementsY] = useState<number>(FEA_DEFAULT_MESH.elementsY);
  const [result, setResult] = useState<FeaPlateResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const applyLatestPart = () => {
      const job = readLatestCadJob();
      const design = designFromWireRequest(job?.request?.template, job?.request?.parameters);
      const strip = feaStripFromDesign(design);
      setLengthMm(strip.lengthMm);
      setHeightMm(strip.heightMm);
      setThicknessMm(strip.thicknessMm);
      setStripNote(strip.note);
      setStripSource(strip.source);
      setResult(null);
      setError(null);
    };
    applyLatestPart();
    return subscribeLatestCadJob(applyLatestPart);
  }, []);

  const runAnalysis = () => {
    setError(null);
    const input: FeaPlateInput = {
      lengthMm,
      heightMm,
      thicknessMm,
      elasticModulusMpa,
      poissonRatio,
      loadN,
      elementsX,
      elementsY,
    };
    try {
      setResult(solveCantileverPlate(input));
    } catch (caught) {
      setResult(null);
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  };

  const aspectRatio = heightMm > 0 ? lengthMm / heightMm : Number.NaN;
  const isDeepStrip = Number.isFinite(aspectRatio) && aspectRatio < 4;

  return (
    <div className="af-glass-card p-4" data-testid="fea-panel" style={{ border: '1px solid rgba(0,212,255,0.22)' }}>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Activity size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>
          FEA — 2-D plane-stress strip check
        </span>
        <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
          linear elastic · CST solver
        </span>
      </div>
      <p className="text-xs mb-2" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        Solves a cantilever strip with constant-strain triangles and compares the tip deflection with
        Euler-Bernoulli beam theory. This is a simplified engineering check, not certified FEA. It ignores
        holes, fillets, fixtures, 3-D bending, contact, and plasticity.
      </p>
      <div className="text-xs mb-3" data-testid="fea-part-source" style={{ color: stripSource === 'saved-cad-part' ? '#00d4ff' : '#8ba8cc', fontSize: 10 }}>
        {stripNote}
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <label className="block">
          <span className="block" style={inputLabelStyle}>Length (mm)</span>
          <input
            data-testid="fea-length"
            type="number"
            className="af-input w-full text-xs"
            min={10}
            max={4000}
            step={1}
            value={Number.isFinite(lengthMm) ? lengthMm : ''}
            onChange={(event) => setLengthMm(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>Height (mm)</span>
          <input
            data-testid="fea-height"
            type="number"
            className="af-input w-full text-xs"
            min={2}
            max={2000}
            step={1}
            value={Number.isFinite(heightMm) ? heightMm : ''}
            onChange={(event) => setHeightMm(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>Thickness (mm)</span>
          <input
            data-testid="fea-thickness"
            type="number"
            className="af-input w-full text-xs"
            min={0.5}
            max={500}
            step={0.5}
            value={Number.isFinite(thicknessMm) ? thicknessMm : ''}
            onChange={(event) => setThicknessMm(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>Elastic modulus (MPa)</span>
          <input
            data-testid="fea-modulus"
            type="number"
            className="af-input w-full text-xs"
            min={100}
            max={1000000}
            step={1000}
            value={Number.isFinite(elasticModulusMpa) ? elasticModulusMpa : ''}
            onChange={(event) => setElasticModulusMpa(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>Poisson ratio</span>
          <input
            data-testid="fea-poisson"
            type="number"
            className="af-input w-full text-xs"
            min={0}
            max={0.49}
            step={0.01}
            value={Number.isFinite(poissonRatio) ? poissonRatio : ''}
            onChange={(event) => setPoissonRatio(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>End load (N)</span>
          <input
            data-testid="fea-load"
            type="number"
            className="af-input w-full text-xs"
            min={0.001}
            max={10000000}
            step={10}
            value={Number.isFinite(loadN) ? loadN : ''}
            onChange={(event) => setLoadN(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>Mesh columns</span>
          <input
            data-testid="fea-mesh-x"
            type="number"
            className="af-input w-full text-xs"
            min={2}
            max={48}
            step={1}
            value={Number.isFinite(elementsX) ? elementsX : ''}
            onChange={(event) => setElementsX(parseNumberInput(event.target.value))}
          />
        </label>
        <label className="block">
          <span className="block" style={inputLabelStyle}>Mesh rows</span>
          <input
            data-testid="fea-mesh-y"
            type="number"
            className="af-input w-full text-xs"
            min={2}
            max={12}
            step={1}
            value={Number.isFinite(elementsY) ? elementsY : ''}
            onChange={(event) => setElementsY(parseNumberInput(event.target.value))}
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2 mt-3">
        <button type="button" data-testid="fea-run" onClick={runAnalysis} className="af-btn-primary flex items-center gap-2 text-xs">
          <Play size={12} /> Run FEA check
        </button>
        {result && (
          <button
            type="button"
            data-testid="fea-download-report"
            onClick={() => saveJsonReport(result)}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
            style={{ background: 'rgba(0,255,136,0.10)', border: '1px solid rgba(0,255,136,0.30)', color: '#00ff88' }}
          >
            <Download size={12} /> Download JSON report
          </button>
        )}
      </div>

      {error && (
        <div
          data-testid="fea-error"
          role="alert"
          className="mt-2 rounded-md border px-3 py-2 text-xs"
          style={{ color: '#ffd27a', borderColor: 'rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}
        >
          <AlertTriangle size={12} className="inline mr-2" /> {error}
        </div>
      )}

      {result && (
        <div className="mt-3 space-y-2" data-testid="fea-result">
          <div
            data-testid="fea-status"
            className="flex items-center gap-1.5 text-xs font-semibold"
            style={{ color: result.agreesWithinTolerance ? '#00ff88' : '#ffd27a' }}
          >
            {result.agreesWithinTolerance ? <CheckCircle size={12} /> : <AlertTriangle size={12} />}
            {result.agreesWithinTolerance
              ? `Matches beam theory within ${FEA_BEAM_THEORY_TOLERANCE_PERCENT}%.`
              : 'Does not match beam theory (review model).'}
          </div>
          {isDeepStrip && (
            <div className="text-xs" data-testid="fea-slender-note" style={{ color: '#7688a6', fontSize: 10 }}>
              Deep or short strip (length/height = {formatFixed(aspectRatio, 2)}): Euler-Bernoulli beam theory
              assumes a slender beam (length at least 4 × height), so the reference is indicative only.
            </div>
          )}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <div className="rounded-md px-3 py-2 text-xs" data-testid="fea-deflection" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#e8f4ff' }}>
              Tip deflection: {formatFixed(result.tipDeflectionMm, 4)} mm
            </div>
            <div className="rounded-md px-3 py-2 text-xs" data-testid="fea-beam-theory" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}>
              Beam theory reference: {formatFixed(result.beamTheoryDeflectionMm, 4)} mm
            </div>
            <div className="rounded-md px-3 py-2 text-xs" data-testid="fea-error-percent" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}>
              Relative difference: {formatFixed(result.relativeErrorPercent, 2)}%
            </div>
            <div className="rounded-md px-3 py-2 text-xs" data-testid="fea-max-stress" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}>
              Max von Mises stress: {formatFixed(result.maxVonMisesMpa, 2)} MPa
            </div>
            <div className="rounded-md px-3 py-2 text-xs sm:col-span-2" data-testid="fea-mesh" style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}>
              Mesh: {result.mesh.nodes} nodes · {result.mesh.elements} triangles · {result.mesh.dof} free DOF ·
              max displacement {formatFixed(result.maxDisplacementMm, 4)} mm
            </div>
          </div>
          <ul className="text-xs space-y-0.5" data-testid="fea-assumptions" style={{ color: '#7688a6', fontSize: 10, paddingLeft: 16, listStyle: 'disc' }}>
            {result.assumptions.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};

export default FEAPanel;
