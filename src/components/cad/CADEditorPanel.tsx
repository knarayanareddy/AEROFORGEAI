// Optional OpenCADStudio editor sidecar panel.
//
// The sidecar is a separately deployed desktop process exposed through the
// same-origin `/v1/cad/editor` bridge. No OpenCADStudio code or binary is
// bundled. When the host adapter or the bridge is unavailable, the panel fails
// closed and sends no request or edit action.

import React, { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Download, ExternalLink, RefreshCw, Redo2, Server, Undo2 } from 'lucide-react';
import { ProvenanceChip } from '@aeroforge-provenance';
import { resolveJobService } from '../../lib/jobService';
import { readLatestCadJob, subscribeLatestCadJob, type LatestCadJob } from '../../lib/cadWorkspaceStore';
import {
  applyCadEditorEdit,
  closeCadEditorSession,
  exportCadEditorSession,
  getCadEditorReady,
  getCadEditorSession,
  openCadEditorSession,
  pickCadEditorArtifact,
  type CadEditorExportFormat,
  type CadEditorExportResult,
  type CadEditorReady,
  type CadEditorSession,
  type CadEditorSessionState,
} from '../../lib/cadEditorService';

type ReadyState =
  | { state: 'checking' }
  | { state: 'ready'; value: CadEditorReady }
  | { state: 'error'; message: string };

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function serviceText(service: ReturnType<typeof resolveJobService>): string {
  if (service.mode === 'oidc-host') {
    return `Job service: signed-in same-origin service · project ${service.projectId?.slice(0, 8)}…`;
  }
  if (service.mode === 'local-proxy') return 'Job service: local dev proxy (same-origin).';
  return `Job service unavailable: ${service.reason}`;
}

function readyText(ready: ReadyState): string {
  if (ready.state === 'checking') return 'OpenCADStudio editor: checking readiness…';
  if (ready.state === 'error') return `OpenCADStudio editor unavailable: ${ready.message}`;
  const { value } = ready;
  if (value.enabled && value.available) {
    return `OpenCADStudio editor available${value.editorVersion ? ` (${value.editorVersion})` : ''}`;
  }
  const reason = value.reason ?? (value.enabled ? 'sidecar is not reachable' : 'not enabled on the server');
  return `OpenCADStudio editor unavailable: ${reason}`;
}

const buttonStyle: React.CSSProperties = {
  background: 'rgba(0,212,255,0.10)',
  border: '1px solid rgba(0,212,255,0.30)',
  color: '#00d4ff',
};

const disabledStyle: React.CSSProperties = {
  background: 'rgba(255,255,255,0.03)',
  border: '1px solid rgba(0,212,255,0.10)',
  color: '#5b6580',
  cursor: 'not-allowed',
};

export const CADEditorPanel: React.FC = () => {
  const service = useMemo(() => resolveJobService(), []);
  const serviceUnavailable = service.mode === 'unavailable';
  const [ready, setReady] = useState<ReadyState>(() => (
    service.mode === 'unavailable'
      ? { state: 'error', message: service.reason ?? 'Job service is not configured.' }
      : { state: 'checking' }
  ));
  const [latestJob, setLatestJob] = useState<LatestCadJob | null>(null);
  const [session, setSession] = useState<CadEditorSession | null>(null);
  const [sessionState, setSessionState] = useState<CadEditorSessionState | null>(null);
  const [moveHandle, setMoveHandle] = useState('');
  const [moveDx, setMoveDx] = useState('0');
  const [moveDy, setMoveDy] = useState('0');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [exportResult, setExportResult] = useState<CadEditorExportResult | null>(null);

  const editorAvailable = ready.state === 'ready' && ready.value.enabled && ready.value.available;
  const artifact = pickCadEditorArtifact(latestJob?.descriptor);
  const canOpen = editorAvailable && Boolean(latestJob) && Boolean(artifact) && !busy;

  useEffect(() => {
    if (service.mode === 'unavailable') return;
    let cancelled = false;
    setReady({ state: 'checking' });
    getCadEditorReady(service)
      .then((value) => {
        if (!cancelled) setReady({ state: 'ready', value });
      })
      .catch((reason: unknown) => {
        if (!cancelled) setReady({ state: 'error', message: errorMessage(reason) });
      });
    return () => { cancelled = true; };
  }, [service]);

  useEffect(() => {
    setLatestJob(readLatestCadJob());
    return subscribeLatestCadJob(() => setLatestJob(readLatestCadJob()));
  }, []);

  const refreshSession = async (sessionId: string) => {
    const next = await getCadEditorSession(sessionId, service);
    setSessionState(next);
  };

  const openSession = async () => {
    setError(null);
    setExportResult(null);
    if (!latestJob || !artifact || !editorAvailable) return;
    setBusy(true);
    try {
      const opened = await openCadEditorSession(latestJob.jobId, artifact.name, service);
      setSession(opened);
      setSessionState(null);
      await refreshSession(opened.sessionId);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  const refresh = async () => {
    if (!session) return;
    setError(null);
    setBusy(true);
    try {
      await refreshSession(session.sessionId);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  const runEdit = async (edit: Parameters<typeof applyCadEditorEdit>[1]) => {
    if (!session) return;
    setError(null);
    setBusy(true);
    try {
      const result = await applyCadEditorEdit(session.sessionId, edit, service);
      if (!result.ok) {
        setError('The OpenCADStudio sidecar rejected the edit.');
        return;
      }
      await refreshSession(session.sessionId);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  const applyMove = async () => {
    if (!session || busy) return;
    const handles = moveHandle.split(',').map((value) => value.trim()).filter(Boolean);
    if (handles.length === 0) {
      setError('Enter at least one entity handle to move.');
      return;
    }
    const dx = Number(moveDx);
    const dy = Number(moveDy);
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) {
      setError('Move distance must be finite numbers.');
      return;
    }
    await runEdit({ op: 'transform', handles, action: 'move', vector: [dx, dy] });
  };

  const exportArtifact = async (format: CadEditorExportFormat) => {
    if (!session) return;
    setError(null);
    setBusy(true);
    try {
      const result = await exportCadEditorSession(session.sessionId, format, service);
      setExportResult(result);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  const closeSession = async () => {
    if (!session) return;
    setError(null);
    setBusy(true);
    try {
      await closeCadEditorSession(session.sessionId, service);
      setSession(null);
      setSessionState(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  const stateJson = sessionState ? JSON.stringify(sessionState.state, null, 2) : '';
  const shownState = stateJson.length > 4000 ? `${stateJson.slice(0, 4000)}\n… truncated` : stateJson;

  return (
    <div className="af-glass-card p-4" style={{ border: '1px solid rgba(0,212,255,0.22)' }} data-testid="cad-editor-panel">
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Server size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>
          OpenCADStudio editor (optional sidecar)
        </span>
        <ProvenanceChip
          source="unavailable"
          detail="Optional external editor. It needs a separately deployed OpenCADStudio sidecar behind the same-origin bridge. No OpenCADStudio code, binary, or plugin is bundled with AeroForge."
          className="ml-auto"
        />
      </div>
      <p className="text-xs mb-2" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        Opens a manifest-verified CAD job artifact in a separately deployed OpenCADStudio sidecar,
        then sends typed edits and exports a new hashed file. The sidecar never overwrites the
        original job artifact. Edits are not treated as validated geometry, and this panel does
        not bundle a CAD kernel.
      </p>

      <div
        className="text-xs mb-1"
        data-testid="cad-editor-service-state"
        style={{ color: serviceUnavailable ? '#ffd27a' : '#8ba8cc', fontSize: 10 }}
      >
        {serviceText(service)}
      </div>
      <div
        className="text-xs mb-3"
        data-testid="cad-editor-ready-state"
        style={{ color: editorAvailable ? '#00ff88' : '#ffd27a', fontSize: 10 }}
      >
        {readyText(ready)}
      </div>

      {latestJob ? (
        <div className="text-xs mb-2 font-mono" style={{ color: '#8ba8cc', fontSize: 10 }} data-testid="cad-editor-latest-job">
          Latest CAD job: {latestJob.jobId.slice(0, 12)}… · {latestJob.request?.template ?? 'cad-parametric'}
          {artifact ? ` · editable artifact ${artifact.name}` : ' · no editable STEP/DXF artifact in manifest'}
        </div>
      ) : (
        <div className="text-xs mb-2" style={{ color: '#7688a6', fontSize: 10 }} data-testid="cad-editor-latest-job">
          No succeeded CAD job yet. Run a CAD job first; its STEP or DXF artifact can then be opened here.
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="cad-editor-open"
          onClick={() => void openSession()}
          disabled={!canOpen}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
          style={canOpen ? buttonStyle : disabledStyle}
        >
          <ExternalLink size={12} /> Open in OpenCADStudio
        </button>
        {session && (
          <>
            <button
              type="button"
              data-testid="cad-editor-refresh"
              onClick={() => void refresh()}
              disabled={busy}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
              style={busy ? disabledStyle : buttonStyle}
            >
              <RefreshCw size={12} /> Refresh state
            </button>
            <button
              type="button"
              data-testid="cad-editor-close"
              onClick={() => void closeSession()}
              disabled={busy}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
              style={{
                background: 'rgba(255,170,0,0.08)',
                border: '1px solid rgba(255,170,0,0.30)',
                color: busy ? '#5b6580' : '#ffd27a',
              }}
            >
              Close session
            </button>
          </>
        )}
      </div>

      {session && (
        <div className="mt-3 space-y-2">
          <div className="text-xs font-mono" style={{ color: '#e8f4ff', fontSize: 10 }} data-testid="cad-editor-session">
            session {session.sessionId} · job {session.jobId.slice(0, 12)}… · {session.artifactName}
            {session.editorVersion ? ` · editor ${session.editorVersion}` : ''}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <label className="block">
              <span style={{ color: '#8ba8cc', fontSize: 10 }}>Entity handle(s)</span>
              <input
                data-testid="cad-editor-move-handle"
                type="text"
                className="af-input w-full text-xs"
                placeholder="e.g. 63 or 63,64"
                value={moveHandle}
                disabled={busy}
                onChange={(event) => setMoveHandle(event.target.value)}
              />
            </label>
            <label className="block">
              <span style={{ color: '#8ba8cc', fontSize: 10 }}>Move dx</span>
              <input
                data-testid="cad-editor-move-dx"
                type="number"
                className="af-input w-full text-xs"
                value={moveDx}
                disabled={busy}
                onChange={(event) => setMoveDx(event.target.value)}
              />
            </label>
            <label className="block">
              <span style={{ color: '#8ba8cc', fontSize: 10 }}>Move dy</span>
              <input
                data-testid="cad-editor-move-dy"
                type="number"
                className="af-input w-full text-xs"
                value={moveDy}
                disabled={busy}
                onChange={(event) => setMoveDy(event.target.value)}
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="cad-editor-apply-move"
              onClick={() => void applyMove()}
              disabled={busy}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
              style={busy ? disabledStyle : buttonStyle}
            >
              Apply move
            </button>
            <button
              type="button"
              data-testid="cad-editor-undo"
              onClick={() => void runEdit({ op: 'undo' })}
              disabled={busy}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
              style={busy ? disabledStyle : buttonStyle}
            >
              <Undo2 size={12} /> Undo
            </button>
            <button
              type="button"
              data-testid="cad-editor-redo"
              onClick={() => void runEdit({ op: 'redo' })}
              disabled={busy}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
              style={busy ? disabledStyle : buttonStyle}
            >
              <Redo2 size={12} /> Redo
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {(['step', 'dxf', 'dwg'] as const).map((format) => (
              <button
                key={format}
                type="button"
                data-testid={`cad-editor-export-${format}`}
                onClick={() => void exportArtifact(format)}
                disabled={busy}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
                style={{
                  background: 'rgba(0,255,136,0.08)',
                  border: '1px solid rgba(0,255,136,0.28)',
                  color: busy ? '#5b6580' : '#00ff88',
                }}
              >
                <Download size={12} /> Export {format.toUpperCase()}
              </button>
            ))}
          </div>

          {sessionState && (
            <div
              className="af-terminal rounded-lg p-2 text-xs font-mono"
              style={{ color: '#8ba8cc', fontSize: 10, maxHeight: 180, overflowY: 'auto' }}
              data-testid="cad-editor-state"
            >
              {shownState}
            </div>
          )}

          {exportResult && (
            <div
              className="rounded-md px-3 py-2 text-xs font-mono"
              style={{ color: '#e8f4ff', background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', fontSize: 10 }}
              data-testid="cad-editor-export-result"
            >
              {exportResult.name} · {exportResult.bytes} B · sha256 {exportResult.sha256} ·{' '}
              {exportResult.changed ? 'changed from source artifact' : 'identical to source artifact'}
            </div>
          )}
        </div>
      )}

      {error && (
        <div
          data-testid="cad-editor-error"
          role="alert"
          className="mt-2 rounded-md border px-3 py-2 text-xs"
          style={{ color: '#ffd27a', borderColor: 'rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}
        >
          <AlertTriangle size={12} className="inline mr-2" /> {error}
        </div>
      )}
    </div>
  );
};

export default CADEditorPanel;
