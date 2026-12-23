// Optional embedded OpenCADStudio web workspace with real drawing handoff.
//
// The real OpenCADStudio v2026.52 web build (GPL-3.0-or-later) is fetched
// separately by `npm run fetch:opencadstudio-web` into vendor/opencadstudio-web
// and served same-origin at /app/ (upstream's native path) and /opencadstudio/.
// It is not part of the single-file AeroForge bundle. The 233 MB WASM app loads
// only when the user presses the load button or starts a handoff.
//
// Handoff uses the documented OpenCADStudio web control API:
//   {protocol:1, op:"open", request_id, name, data_base64}
// The saved AeroForge sketch is exported as DXF. Manifest-verified CAD job
// artifacts are fetched with their SHA-256 check first, then handed off only
// when OpenCADStudio's web parser accepts the drawing format (.dxf/.dwg).

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Boxes, ExternalLink, FileText, Play, TriangleAlert } from 'lucide-react';
import { ProvenanceChip } from '@aeroforge-provenance';
import { validateSketchDocument } from '../../lib/cadSketch';
import {
  downloadVerifiedArtifact,
  formatBytes,
  readLatestCadJob,
  readLatestSketchRaw,
  subscribeLatestCadJob,
  subscribeLatestSketch,
  type LatestCadJob,
} from '../../lib/cadWorkspaceStore';
import { jobServiceAuthHeaders } from '../../lib/jobService';
import {
  OCS_LICENSE_URL,
  OCS_OPEN_URL,
  OCS_SOURCE_URL,
  OCS_VERSION_URL,
  OCS_WORKSPACE_URL,
  newOcsRequestId,
  ocsDrawingFormat,
  openHandoffInWorkspace,
  sketchHandoffFile,
  type OcsHandoffFile,
} from '../../lib/ocsHandoff';

type Availability =
  | { state: 'checking' }
  | { state: 'available'; tag: string }
  | { state: 'missing' }
  | { state: 'error'; detail: string };

type HandoffState =
  | { state: 'idle' }
  | { state: 'loading' | 'busy' | 'done' | 'error'; message: string };

interface SketchSummary {
  available: boolean;
  name?: string;
  error?: string;
}

interface PendingHandoff {
  id: string;
  file: OcsHandoffFile;
  requestId: string;
  startMessage: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function readSketchSummary(): SketchSummary {
  const raw = readLatestSketchRaw();
  if (!raw) return { available: false };
  try {
    const validation = validateSketchDocument(JSON.parse(raw) as unknown);
    if (!validation.ok) return { available: false, error: validation.error };
    return { available: true, name: validation.document.name };
  } catch (error) {
    return { available: false, error: `Saved sketch is not valid JSON: ${errorMessage(error)}` };
  }
}

export const OpenCADStudioWorkspace: React.FC = () => {
  const [loaded, setLoaded] = useState(false);
  const [workspaceGeneration, setWorkspaceGeneration] = useState(0);
  const [availability, setAvailability] = useState<Availability>({ state: 'checking' });
  const [sketch, setSketch] = useState<SketchSummary>({ available: false });
  const [latestJob, setLatestJob] = useState<LatestCadJob | null>(null);
  const [handoff, setHandoff] = useState<HandoffState>({ state: 'idle' });
  const [pendingHandoff, setPendingHandoff] = useState<PendingHandoff | null>(null);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const dispatchedRef = useRef<string | null>(null);

  // Probe the small VERSION.json file instead of downloading the WASM app.
  useEffect(() => {
    let cancelled = false;
    const probe = async () => {
      try {
        const response = await fetch(OCS_VERSION_URL, { cache: 'no-store' });
        if (cancelled) return;
        if (response.status === 404) {
          setAvailability({ state: 'missing' });
          return;
        }
        if (!response.ok) {
          setAvailability({ state: 'error', detail: `HTTP ${response.status}` });
          return;
        }
        let payload: unknown = null;
        try {
          payload = await response.json();
        } catch {
          payload = null;
        }
        const tag = isRecord(payload) && typeof payload.tag === 'string' ? payload.tag : 'unknown';
        if (!cancelled) setAvailability({ state: 'available', tag });
      } catch (error) {
        if (!cancelled) {
          setAvailability({
            state: 'error',
            detail: errorMessage(error),
          });
        }
      }
    };
    void probe();
    return () => { cancelled = true; };
  }, []);

  // Follow the latest saved sketch so the handoff button reflects real state.
  useEffect(() => {
    const refresh = () => setSketch(readSketchSummary());
    refresh();
    return subscribeLatestSketch(refresh);
  }, []);

  // Follow the latest CAD job so manifest-verified drawing artifacts can be sent.
  useEffect(() => {
    const refresh = () => setLatestJob(readLatestCadJob());
    refresh();
    return subscribeLatestCadJob(refresh);
  }, []);

  const runHandoff = useCallback(async (file: OcsHandoffFile, requestId: string, startMessage: string) => {
    const iframe = iframeRef.current;
    if (!iframe) {
      setHandoff({ state: 'error', message: 'Load the OpenCADStudio workspace first.' });
      return;
    }
    setHandoff({ state: 'busy', message: startMessage });
    try {
      const result = await openHandoffInWorkspace(iframe, file, requestId, { timeoutMs: 180_000 });
      setHandoff({
        state: 'done',
        message: `Opened ${result.name} (${formatBytes(result.bytes)}) in OpenCADStudio as an editable drawing`
          + `${result.documentId !== null ? ` (document ${result.documentId})` : ''}.`,
      });
    } catch (error) {
      setHandoff({ state: 'error', message: errorMessage(error) });
    }
  }, []);

  // A handoff requested before the iframe existed runs after it mounts.
  useEffect(() => {
    if (!loaded || !pendingHandoff) return;
    if (dispatchedRef.current === pendingHandoff.id) return;
    dispatchedRef.current = pendingHandoff.id;
    const pending = pendingHandoff;
    setPendingHandoff(null);
    void runHandoff(pending.file, pending.requestId, pending.startMessage);
  }, [loaded, pendingHandoff, runHandoff]);

  const handoffBusy = handoff.state === 'busy' || handoff.state === 'loading' || pendingHandoff !== null;
  const canHandoff = availability.state === 'available' && !handoffBusy;

  const queueOrRun = (file: OcsHandoffFile, requestId: string, startMessage: string) => {
    if (loaded) {
      void runHandoff(file, requestId, startMessage);
      return;
    }
    setHandoff({ state: 'loading', message: `Loading OpenCADStudio workspace, then opening ${file.name}…` });
    setPendingHandoff({ id: `${requestId}-${Date.now()}`, file, requestId, startMessage });
    setLoaded(true);
  };

  const handleLoadWorkspace = () => {
    if (loaded) {
      setWorkspaceGeneration((value) => value + 1);
      setHandoff({ state: 'idle' });
      return;
    }
    setLoaded(true);
  };

  const handleSketchHandoff = () => {
    if (!canHandoff) return;
    const raw = readLatestSketchRaw();
    if (!raw) {
      setHandoff({ state: 'error', message: 'No saved sketch yet. Create or draw a sketch in CAD Studio first.' });
      return;
    }
    try {
      const validation = validateSketchDocument(JSON.parse(raw) as unknown);
      if (!validation.ok) {
        setHandoff({ state: 'error', message: `Saved sketch is not valid: ${validation.error}` });
        return;
      }
      const file = sketchHandoffFile(validation.document);
      queueOrRun(file, newOcsRequestId('sketch'), `Opening ${file.name} in OpenCADStudio…`);
    } catch (error) {
      setHandoff({ state: 'error', message: `Could not read the saved sketch: ${errorMessage(error)}` });
    }
  };

  const handleArtifactHandoff = async (name: string, sha256: string) => {
    if (!canHandoff || !latestJob) return;
    if (!ocsDrawingFormat(name)) {
      setHandoff({
        state: 'error',
        message: `OpenCADStudio web opens .dxf and .dwg drawings only. ${name} cannot be handed off there; use its download in Export.`,
      });
      return;
    }
    setHandoff({ state: 'busy', message: `Fetching and verifying ${name}…` });
    try {
      const artifact = await downloadVerifiedArtifact(
        latestJob.jobId,
        name,
        sha256,
        fetch,
        jobServiceAuthHeaders,
      );
      const bytes = new Uint8Array(await artifact.blob.arrayBuffer());
      queueOrRun(
        { name: artifact.name, bytes },
        newOcsRequestId('artifact'),
        `Opening verified ${artifact.name} in OpenCADStudio…`,
      );
    } catch (error) {
      setHandoff({ state: 'error', message: `Artifact handoff failed: ${errorMessage(error)}` });
    }
  };

  const statusText =
    availability.state === 'available'
      ? `OpenCADStudio ${availability.tag} available (same-origin /app/).`
      : availability.state === 'missing'
        ? 'OpenCADStudio web build is not installed yet. Run npm run fetch:opencadstudio-web to download the pinned v2026.52 archive.'
        : availability.state === 'error'
          ? `OpenCADStudio web build check failed: ${availability.detail}. Run npm run fetch:opencadstudio-web if it is not installed.`
          : 'Checking for the installed OpenCADStudio web build…';

  const canLoad = availability.state !== 'checking';
  const artifacts = latestJob?.descriptor.artifacts ?? [];

  return (
    <div className="af-glass-card p-4" data-testid="ocs-web-panel" style={{ border: '1px solid rgba(0,212,255,0.22)' }}>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Boxes size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>
          OpenCADStudio workspace (full CAD)
        </span>
        <ProvenanceChip
          source={availability.state === 'available' ? 'mixed' : 'unavailable'}
          detail={
            availability.state === 'available'
              ? 'Loads the pinned OpenCADStudio v2026.52 web build as a separate same-origin app in an iframe. AeroForge sketches and verified DXF/DWG artifacts are handed to it through its control API; handoff was tested in a browser by drawing and editing a line in the embedded workspace.'
              : 'Optional separate OpenCADStudio web build. Install it with npm run fetch:opencadstudio-web; nothing loads until you press a button.'
          }
          className="ml-auto"
        />
      </div>
      <p className="text-xs mb-2" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        Full OpenCADStudio web feature set: DWG/DXF drawings, 3D solids, STEP, hatches,
        blocks and xrefs, layouts and plotting, command line and automation. Send the saved
        AeroForge sketch as DXF, or a manifest-verified DXF/DWG job artifact, with the handoff
        buttons below. OpenCADStudio's web parser does not open STEP or STL artifacts.
        Desktop-only native plugins are not available.
      </p>

      <div
        data-testid="ocs-license-notice"
        className="text-xs mb-2 rounded-md px-2.5 py-2"
        style={{ color: '#b8c7dd', fontSize: 10, lineHeight: 1.55, background: 'rgba(0,212,255,0.05)', border: '1px solid rgba(0,212,255,0.14)' }}
      >
        <FileText size={11} className="inline mr-1" style={{ color: '#00d4ff' }} />
        <strong>Third-party license:</strong> OpenCADStudio v2026.52 is licensed under
        GPL-3.0-or-later (GNU General Public License v3.0 or later). Copyright OpenCADStudio
        contributors. Source code:{' '}
        <a
          href={OCS_SOURCE_URL}
          target="_blank"
          rel="noopener noreferrer"
          style={{ color: '#00d4ff', textDecoration: 'underline' }}
        >
          github.com/HakanSeven12/OpenCADStudio
        </a>{' '}
        (release v2026.52, commit a9f1cba740f1cf0665d356f4d4ab710a8258600b). License text:{' '}
        <a
          href={OCS_LICENSE_URL}
          target="_blank"
          rel="noopener noreferrer"
          style={{ color: '#00d4ff', textDecoration: 'underline' }}
        >
          /app/LICENSE
        </a>{' '}
        and <code>third_party/opencadstudio/LICENSE</code>. See <code>THIRD-PARTY-NOTICES.md</code>.
        The fetched web build is a separate program and is not part of AeroForge's single-file bundle.
      </div>

      <div className="text-xs mb-3" data-testid="ocs-web-status" style={{ color: availability.state === 'available' ? '#00ff88' : '#ffd27a', fontSize: 10 }}>
        {availability.state === 'error' || availability.state === 'missing' ? (
          <TriangleAlert size={11} className="inline mr-1" />
        ) : null}
        {statusText}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="ocs-web-load"
          onClick={handleLoadWorkspace}
          disabled={!canLoad}
          className="af-btn-primary flex items-center gap-2 text-xs"
          style={!canLoad ? { opacity: 0.5, cursor: 'not-allowed' } : undefined}
        >
          <Play size={12} /> {loaded ? 'Reload OpenCADStudio workspace' : 'Load OpenCADStudio workspace'}
        </button>
        <a
          data-testid="ocs-web-open-tab"
          href={OCS_OPEN_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
          style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.30)', color: '#00d4ff' }}
        >
          <ExternalLink size={12} /> Open in new tab
        </a>
      </div>

      {/* Real handoff controls: saved sketch DXF and manifest-verified drawing artifacts */}
      <div className="mt-3 rounded-lg p-3" data-testid="ocs-handoff-controls" style={{ background: 'rgba(0,212,255,0.04)', border: '1px solid rgba(0,212,255,0.12)' }}>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <span className="text-xs font-semibold" style={{ color: '#cfe8ff' }}>Drawing handoff</span>
          <button
            type="button"
            data-testid="ocs-handoff-sketch"
            onClick={handleSketchHandoff}
            disabled={!canHandoff || !sketch.available}
            className="af-btn-primary flex items-center gap-1.5 text-xs"
            style={!canHandoff || !sketch.available ? { opacity: 0.5, cursor: 'not-allowed' } : undefined}
          >
            Send sketch to OpenCADStudio
          </button>
          <span className="text-xs" data-testid="ocs-handoff-sketch-state" style={{ color: '#8ba8cc', fontSize: 10 }}>
            {sketch.available
              ? `Saved sketch: ${sketch.name ?? 'Untitled Sketch'}`
              : sketch.error
                ? `Saved sketch is invalid: ${sketch.error}`
                : 'No saved sketch yet. Draw or run a prompt in CAD Studio.'}
          </span>
        </div>

        {artifacts.length > 0 && latestJob && (
          <div className="mt-2 pt-2" data-testid="ocs-artifact-handoff-list" style={{ borderTop: '1px solid rgba(0,212,255,0.10)' }}>
            <div className="text-xs mb-1.5" style={{ color: '#8ba8cc', fontSize: 10 }}>
              Latest CAD job artifacts · {latestJob.jobId.slice(0, 8)}… · verified against the manifest SHA-256 before handoff
            </div>
            <div className="flex flex-wrap gap-2">
              {artifacts.map((item) => {
                const supported = ocsDrawingFormat(item.name) !== null;
                return supported ? (
                  <button
                    key={item.name}
                    type="button"
                    data-testid={`ocs-handoff-artifact-${item.name}`}
                    onClick={() => void handleArtifactHandoff(item.name, item.sha256)}
                    disabled={!canHandoff}
                    className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs"
                    style={{
                      background: 'rgba(0,212,255,0.10)',
                      border: '1px solid rgba(0,212,255,0.30)',
                      color: '#00d4ff',
                      opacity: !canHandoff ? 0.5 : 1,
                      cursor: !canHandoff ? 'not-allowed' : 'pointer',
                    }}
                  >
                    <FileText size={11} /> Send {item.name} to OpenCADStudio
                  </button>
                ) : (
                  <span
                    key={item.name}
                    data-testid={`ocs-handoff-artifact-unsupported-${item.name}`}
                    className="px-2.5 py-1.5 rounded-lg text-xs"
                    style={{ color: '#7688a6', border: '1px solid rgba(0,212,255,0.12)', fontSize: 10 }}
                  >
                    {item.name}: drawing-only workspace, use Download in Export
                  </span>
                );
              })}
            </div>
          </div>
        )}

        {handoff.state !== 'idle' && (
          <div
            data-testid="ocs-handoff-status"
            role="status"
            className="text-xs mt-2"
            style={{
              color: handoff.state === 'error' ? '#ff8fa3' : handoff.state === 'done' ? '#00ff88' : '#8ba8cc',
              fontSize: 10,
              lineHeight: 1.5,
            }}
          >
            {handoff.message}
          </div>
        )}
      </div>

      {loaded && (
        <div className="mt-3">
          <iframe
            key={`${OCS_WORKSPACE_URL}#${workspaceGeneration}`}
            ref={iframeRef}
            data-testid="ocs-web-iframe"
            title="OpenCADStudio workspace"
            src={OCS_WORKSPACE_URL}
            width="100%"
            height={720}
            allow="clipboard-read; clipboard-write"
            style={{ border: '1px solid rgba(0,212,255,0.18)', borderRadius: 8, background: '#1e1e1e', display: 'block' }}
          />
          <p className="text-xs mt-1" style={{ color: '#5b6580', fontSize: 10 }}>
            The pinned OpenCADStudio web build loads from the same origin. If the frame shows an
            install hint, run npm run fetch:opencadstudio-web on the server.
          </p>
        </div>
      )}
    </div>
  );
};

export default OpenCADStudioWorkspace;
