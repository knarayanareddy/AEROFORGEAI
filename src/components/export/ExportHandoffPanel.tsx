// Real export center: browser sketch exports (DXF/SVG/JSON) and
// manifest-declared CAD job artifacts with browser-side SHA-256 checks.

import React, { useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle, Download, FileText, Package } from 'lucide-react';
import { ProvenanceChip } from '@aeroforge-provenance';
import { jobServiceAuthHeaders } from '../../lib/jobService';
import {
  exportSketchDxf,
  exportSketchJson,
  exportSketchSvg,
  validateSketchDocument,
  type CadSketchDocument,
} from '../../lib/cadSketch';
import {
  downloadVerifiedArtifact,
  formatBytes,
  readLatestCadJob,
  readLatestSketchRaw,
  saveBlob,
  sha256BlobHex,
  subscribeLatestCadJob,
  subscribeLatestSketch,
  type LatestCadJob,
} from '../../lib/cadWorkspaceStore';

type SketchExportFormat = 'dxf' | 'svg' | 'json';

const SKETCH_EXPORTS: Array<{ id: SketchExportFormat; label: string; ext: string; mediaType: string; description: string }> = [
  { id: 'dxf', label: 'DXF sketch', ext: 'dxf', mediaType: 'application/dxf', description: 'ASCII DXF (AC1015, mm) with LINE, LWPOLYLINE, CIRCLE, ARC, TEXT and native DIMENSION entities (with dimension block geometry).' },
  { id: 'svg', label: 'SVG sketch', ext: 'svg', mediaType: 'image/svg+xml', description: 'Vector drawing of the visible sketch layers with mm units.' },
  { id: 'json', label: 'Sketch JSON', ext: 'json', mediaType: 'application/json', description: 'Versioned aeroforge.cad-sketch.v1 document for round-trip import.' },
];

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function safeBaseName(doc: CadSketchDocument): string {
  const cleaned = doc.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
  return cleaned || 'sketch';
}

function buildSketchExport(doc: CadSketchDocument, format: SketchExportFormat): { content: string; mediaType: string; ext: string } {
  if (format === 'dxf') return { content: exportSketchDxf(doc), mediaType: 'application/dxf', ext: 'dxf' };
  if (format === 'svg') return { content: exportSketchSvg(doc), mediaType: 'image/svg+xml', ext: 'svg' };
  return { content: exportSketchJson(doc), mediaType: 'application/json', ext: 'json' };
}

const ExportHandoffPanel: React.FC = () => {
  const [sketch, setSketch] = useState<CadSketchDocument | null>(null);
  const [sketchError, setSketchError] = useState<string | null>(null);
  const [latestJob, setLatestJob] = useState<LatestCadJob | null>(null);
  const [actionNote, setActionNote] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [jobServiceError, setJobServiceError] = useState<string | null>(null);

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

  // A new job invalidates an old service error note.
  const jobSignature = latestJob
    ? `${latestJob.jobId}:${latestJob.descriptor.artifacts.map((item) => `${item.name}:${item.sha256}`).join('|')}`
    : '';
  useEffect(() => {
    setJobServiceError(null);
  }, [jobSignature]);

  const exportSketch = async (format: SketchExportFormat) => {
    if (!sketch) return;
    setActionNote(null);
    setBusyKey(`sketch-${format}`);
    try {
      const { content, ext } = buildSketchExport(sketch, format);
      const blob = new Blob([content], { type: `${format === 'svg' ? 'image/svg+xml' : format === 'json' ? 'application/json' : 'application/dxf'};charset=utf-8` });
      const hash = await sha256BlobHex(blob);
      const name = `${safeBaseName(sketch)}.${ext}`;
      saveBlob(blob, name);
      setActionNote(`${name} · ${formatBytes(blob.size)} · sha256 ${hash.slice(0, 16)}… · client-side sketch export`);
    } catch (error) {
      setActionNote(`Sketch export failed: ${errorMessage(error)}`);
    } finally {
      setBusyKey(null);
    }
  };

  const downloadJobArtifact = async (name: string, sha256: string) => {
    if (!latestJob) return;
    setActionNote(null);
    setJobServiceError(null);
    setBusyKey(`job-${name}`);
    try {
      const artifact = await downloadVerifiedArtifact(latestJob.jobId, name, sha256, fetch, jobServiceAuthHeaders);
      saveBlob(artifact.blob, artifact.name);
      setActionNote(`${artifact.name} · ${formatBytes(artifact.blob.size)} · sha256 ${artifact.sha256.slice(0, 16)}… · manifest hash verified`);
    } catch (error) {
      const message = errorMessage(error);
      setJobServiceError(message);
      setActionNote(`Download failed: ${message}`);
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="space-y-4" data-testid="export-handoff-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-bold af-gradient-text">Export &amp; Handoff</h2>
          <p className="text-xs" style={{ color: '#7688a6' }}>
            Browser sketch exports and manifest-verified CAD job artifacts
          </p>
        </div>
        <ProvenanceChip
          source="mixed"
          detail="Sketch formats are generated locally in the browser; CAD job artifacts are fetched from the same-origin job API and checked against the manifest SHA-256."
        />
      </div>

      {actionNote && (
        <div
          role="status"
          data-testid="export-action-note"
          className="rounded-md px-3 py-2 text-xs font-mono"
          style={{
            color: actionNote.startsWith('Download failed') || actionNote.includes('failed') ? '#ffd27a' : '#00ff88',
            border: '1px solid rgba(0,212,255,0.16)',
            background: 'rgba(0,0,0,0.25)',
            fontSize: 10,
          }}
        >
          {actionNote}
        </div>
      )}

      {/* Browser sketch exports */}
      <div className="af-glass-card p-4" data-testid="export-sketch-section">
        <div className="flex items-center gap-2 mb-1">
          <FileText size={14} style={{ color: '#00d4ff' }} />
          <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>CAD Studio sketch exports</span>
          <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
            {sketch ? `${sketch.entities.length} entities · ${sketch.layers.length} layers · mm` : 'no sketch'}
          </span>
        </div>
        <p className="text-xs mb-3" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
          Generated locally from the current browser sketch. These are sketch exchange files, not certified B-rep geometry.
        </p>
        {!sketch ? (
          <div className="rounded-lg px-3 py-6 text-center text-xs mb-3" data-testid="export-sketch-empty" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc' }}>
            {sketchError ?? 'No sketch yet. Draw or run a prompt in CAD Studio, then return here to export.'}
          </div>
        ) : (
          <div className="rounded-lg px-3 py-2 mb-3 text-xs font-mono" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc', fontSize: 10 }}>
            {sketch.name} · revision {sketch.revision}
          </div>
        )}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
          {SKETCH_EXPORTS.map((item) => (
            <div key={item.id} className="rounded-lg p-3" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.10)' }}>
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold font-mono" style={{ color: '#00d4ff' }}>{item.label} <span style={{ color: '#7688a6' }}>.{item.ext}</span></span>
                <button
                  type="button"
                  data-testid={`export-sketch-${item.id}`}
                  onClick={() => void exportSketch(item.id)}
                  disabled={!sketch || busyKey !== null}
                  className="flex items-center gap-1 px-2 py-1 rounded text-xs"
                  style={{
                    background: 'rgba(0,255,136,0.10)',
                    border: '1px solid rgba(0,255,136,0.30)',
                    color: sketch && busyKey === null ? '#00ff88' : '#5b6580',
                    cursor: sketch && busyKey === null ? 'pointer' : 'not-allowed',
                    fontSize: 10,
                  }}
                >
                  <Download size={11} /> {busyKey === `sketch-${item.id}` ? 'Exporting…' : 'Download + hash'}
                </button>
              </div>
              <p className="text-xs mt-1.5" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.45 }}>{item.description}</p>
            </div>
          ))}
        </div>
      </div>

      {/* CAD job manifest artifacts */}
      <div className="af-glass-card p-4" data-testid="export-job-section">
        <div className="flex items-center gap-2 mb-3">
          <Package size={14} style={{ color: '#00d4ff' }} />
          <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>CAD job artifacts</span>
          {latestJob && (
            <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
              job {latestJob.jobId.slice(0, 12)}… · manifest.json
            </span>
          )}
        </div>
        {!latestJob ? (
          <div className="rounded-lg px-3 py-6 text-center text-xs" data-testid="export-job-empty" style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc' }}>
            No CAD job yet. Run a CAD job in CAD Studio. Manifest-declared files will appear here.
          </div>
        ) : (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs font-mono" style={{ color: '#8ba8cc', fontSize: 10 }}>
              <span style={{ color: '#e8f4ff' }}>{latestJob.request?.template ?? 'cad-parametric'}</span>
              <span>{latestJob.descriptor.artifacts.length} manifest-declared artifacts</span>
              <span>{latestJob.completedAt > 0 ? new Date(latestJob.completedAt).toISOString().replace('T', ' ').slice(0, 19) + ' UTC' : ''}</span>
            </div>
            {jobServiceError && (
              <div className="rounded-md px-3 py-2 text-xs flex items-start gap-1.5" role="alert" data-testid="export-job-error" style={{ color: '#ffd27a', border: '1px solid rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}>
                <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 2 }} />
                <span>
                  {jobServiceError}. Downloads need the same-origin job service; no bytes were saved.
                </span>
              </div>
            )}
            <div className="space-y-1.5">
              {latestJob.descriptor.artifacts.map((item) => (
                <div
                  key={item.name}
                  className="flex flex-wrap items-center gap-2 rounded-md px-2 py-1.5"
                  style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(0,212,255,0.08)' }}
                >
                  <span className="text-xs font-mono" style={{ color: '#e8f4ff', fontSize: 10 }}>{item.name}</span>
                  <span className="text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
                    {formatBytes(item.bytes)} · {item.media_type} · sha256 {item.sha256.slice(0, 12)}…
                  </span>
                  <button
                    type="button"
                    data-testid={`export-job-download-${item.name}`}
                    onClick={() => void downloadJobArtifact(item.name, item.sha256)}
                    disabled={busyKey !== null}
                    className="ml-auto flex items-center gap-1.5 px-2 py-1 rounded text-xs"
                    style={{
                      background: 'rgba(0,255,136,0.10)',
                      border: '1px solid rgba(0,255,136,0.30)',
                      color: busyKey === null ? '#00ff88' : '#5b6580',
                      cursor: busyKey === null ? 'pointer' : 'not-allowed',
                      fontSize: 10,
                    }}
                  >
                    {busyKey === `job-${item.name}` ? <CheckCircle size={11} /> : <Download size={11} />}
                    {busyKey === `job-${item.name}` ? 'Checking…' : 'Download + verify hash'}
                  </button>
                </div>
              ))}
            </div>
            <p className="text-xs" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
              Each download is fetched from the same-origin job API and accepted only when its SHA-256 matches the
              job manifest. A successful hash check confirms file integrity, not design validation or certification.
            </p>
          </div>
        )}
      </div>
    </div>
  );
};

export default ExportHandoffPanel;
