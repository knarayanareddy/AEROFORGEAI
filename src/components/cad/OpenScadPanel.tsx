// Browser-local 3-D modelling panel.
//
// Deterministic OpenSCAD source is compiled to STL by the vendored CADAM
// OpenSCAD WASM runtime in a short-lived Web Worker. The source stays editable
// and local; no server, LLM, or remote code execution is involved.

import React, { useEffect, useRef, useState } from 'react';
import { AlertTriangle, Box, CheckCircle, Download, FileText, Play } from 'lucide-react';
import { CADArtifactViewer } from './CADArtifactViewer';
import {
  OPEN_SCAD_EXAMPLES,
  OPEN_SCAD_SOURCE_LIMIT_BYTES,
  compileOpenScad,
  type OpenScadCompileResult,
} from '../../lib/openScadEngine';

const OPEN_SCAD_STORAGE_KEY = 'aeroforge.cad.openScadSource.v1';

export interface OpenScadPanelState {
  source: string;
  result: OpenScadCompileResult | null;
  error: string | null;
  running: boolean;
}

export interface OpenScadHostApi {
  ready: Promise<OpenScadHostApi>;
  source(): string;
  setSource(source: string): void;
  compile(source?: string): Promise<OpenScadCompileResult>;
  state(): OpenScadPanelState;
  downloadStl(): boolean;
}

declare global {
  interface Window {
    aeroforgeOpenScad?: OpenScadHostApi;
  }
}

function initialSource(): string {
  try {
    if (typeof window !== 'undefined') {
      const saved = window.localStorage.getItem(OPEN_SCAD_STORAGE_KEY);
      if (saved && saved.trim() && saved.length <= OPEN_SCAD_SOURCE_LIMIT_BYTES) return saved;
    }
  } catch {
    // Storage can be unavailable; the built-in example is still valid.
  }
  return OPEN_SCAD_EXAMPLES[0].source;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function triggerDownload(blob: Blob, filename: string) {
  try {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.rel = 'noopener';
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  } catch {
    // A headless test environment may not implement object URLs.
  }
}

export const OpenScadPanel: React.FC = () => {
  const [source, setSource] = useState<string>(initialSource);
  const [result, setResult] = useState<OpenScadCompileResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  const sourceRef = useRef(source);
  const resultRef = useRef<OpenScadCompileResult | null>(result);
  const errorRef = useRef<string | null>(error);
  const runningRef = useRef(running);
  const compileTokenRef = useRef(0);
  const runCompileRef = useRef<(sourceText?: string) => Promise<OpenScadCompileResult>>(
    () => Promise.reject(new Error('OpenSCAD panel is not ready.')),
  );
  const downloadStlRef = useRef<() => boolean>(() => false);

  sourceRef.current = source;
  resultRef.current = result;
  errorRef.current = error;
  runningRef.current = running;

  useEffect(() => {
    try {
      window.localStorage.setItem(OPEN_SCAD_STORAGE_KEY, source);
    } catch {
      // Ignore unavailable or full storage; the source remains in memory.
    }
  }, [source]);

  useEffect(() => () => {
    // Ignore any late worker reply after unmount.
    compileTokenRef.current += 1;
  }, []);

  const runCompile = async (sourceOverride?: string): Promise<OpenScadCompileResult> => {
    const text = sourceOverride ?? sourceRef.current;
    compileTokenRef.current += 1;
    const token = compileTokenRef.current;
    setRunning(true);
    setError(null);
    try {
      const compiled = await compileOpenScad(text);
      if (token !== compileTokenRef.current) return compiled;
      setResult(compiled);
      setError(null);
      return compiled;
    } catch (caught) {
      const message = errorMessage(caught);
      if (token === compileTokenRef.current) {
        setResult(null);
        setError(message);
      }
      throw new Error(message);
    } finally {
      if (token === compileTokenRef.current) setRunning(false);
    }
  };
  runCompileRef.current = runCompile;

  const handleCompile = () => {
    void runCompile().catch(() => {
      // The error is shown in the panel.
    });
  };

  const downloadStl = (): boolean => {
    const current = resultRef.current;
    if (!current) return false;
    const copy = new Uint8Array(current.stl.byteLength);
    copy.set(current.stl);
    triggerDownload(new Blob([copy.buffer], { type: 'model/stl' }), 'aeroforge-model.stl');
    return true;
  };
  downloadStlRef.current = downloadStl;

  const handleDownloadScad = () => {
    triggerDownload(
      new Blob([sourceRef.current], { type: 'application/x-openscad;charset=utf-8' }),
      'aeroforge-model.scad',
    );
  };

  const handleExample = (value: string) => {
    sourceRef.current = value;
    setSource(value);
    setResult(null);
    setError(null);
  };

  // Host-page automation API for browser tests and local agents.
  useEffect(() => {
    if (typeof window === 'undefined') return;
    let resolveReady: (api: OpenScadHostApi) => void = () => {};
    const ready = new Promise<OpenScadHostApi>((resolve) => {
      resolveReady = resolve;
    });
    const api: OpenScadHostApi = {
      ready,
      source: () => sourceRef.current,
      setSource: (next) => {
        sourceRef.current = next;
        setSource(next);
      },
      compile: (sourceText) => runCompileRef.current(sourceText),
      state: () => ({
        source: sourceRef.current,
        result: resultRef.current,
        error: errorRef.current,
        running: runningRef.current,
      }),
      downloadStl: () => downloadStlRef.current(),
    };
    window.aeroforgeOpenScad = api;
    resolveReady(api);
    return () => {
      if (window.aeroforgeOpenScad === api) delete window.aeroforgeOpenScad;
    };
  }, []);

  const status = running
    ? 'Compiling OpenSCAD source in the local browser runtime...'
    : result
      ? `Built ${result.triangleCount} triangles in ${result.elapsedMs} ms.`
      : 'Ready. Pick an example or edit the source, then press Build 3-D model.';

  return (
    <section
      data-testid="open-scad-panel"
      className="af-glass-card p-4 space-y-3"
      style={{ border: '1px solid rgba(0,212,255,0.22)' }}
    >
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0">
          <h2 className="text-lg font-bold af-gradient-text flex items-center gap-1.5">
            <Box size={16} /> CAD Studio — 3-D modelling
          </h2>
          <p className="text-xs" style={{ color: '#7688a6' }}>
            Explicit OpenSCAD source compiled to STL in this browser by the local WebAssembly runtime.
          </p>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <span className="af-badge-pass" data-testid="open-scad-runtime-badge">LOCAL · WASM</span>
        </div>
      </div>

      <p
        className="text-xs rounded-md px-3 py-2"
        style={{ color: '#8ba8cc', background: 'rgba(0,212,255,0.05)', border: '1px solid rgba(0,212,255,0.12)' }}
      >
        The source stays in this browser. Compilation runs in a short-lived Web Worker with source, output,
        triangle, and time limits. No server or model service is called.
      </p>

      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="OpenSCAD examples">
        <span className="text-xs" style={{ color: '#5b6580', fontSize: 10 }}>Examples:</span>
        {OPEN_SCAD_EXAMPLES.map((example) => (
          <button
            key={example.id}
            type="button"
            data-testid={`open-scad-example-${example.id}`}
            title={`${example.description}. Replaces the editor source.`}
            onClick={() => handleExample(example.source)}
            className="px-2.5 py-1 rounded text-xs"
            style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.22)', color: '#00d4ff' }}
          >
            {example.label}
          </button>
        ))}
        <span className="text-xs ml-auto" style={{ color: '#5b6580', fontSize: 10 }}>
          {source.length} / {OPEN_SCAD_SOURCE_LIMIT_BYTES} characters
        </span>
      </div>

      <label className="block text-xs" style={{ color: '#8ba8cc' }} htmlFor="open-scad-source">
        OpenSCAD source
        <textarea
          id="open-scad-source"
          data-testid="open-scad-source"
          value={source}
          onChange={(event) => {
            sourceRef.current = event.target.value;
            setSource(event.target.value);
            setError(null);
          }}
          rows={10}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          className="af-terminal mt-1 w-full rounded p-2 font-mono"
          style={{ fontSize: 11, lineHeight: 1.5, resize: 'vertical' }}
        />
      </label>

      <div className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          data-testid="open-scad-run"
          onClick={handleCompile}
          disabled={running || !source.trim()}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
          style={{
            background: 'rgba(0,255,136,0.08)',
            border: '1px solid rgba(0,255,136,0.24)',
            color: running || !source.trim() ? '#4a566d' : '#00ff88',
          }}
        >
          <Play size={12} /> {running ? 'Compiling...' : 'Build 3-D model'}
        </button>
        <button
          type="button"
          data-testid="open-scad-download-scad"
          onClick={handleDownloadScad}
          disabled={!source.trim()}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
          style={{ background: 'rgba(0,212,255,0.08)', border: '1px solid rgba(0,212,255,0.24)', color: '#00d4ff' }}
        >
          <FileText size={12} /> SCAD
        </button>
        <button
          type="button"
          data-testid="open-scad-download-stl"
          onClick={() => {
            downloadStl();
          }}
          disabled={!result}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs"
          style={{
            background: 'rgba(0,255,136,0.08)',
            border: '1px solid rgba(0,255,136,0.24)',
            color: result ? '#00ff88' : '#4a566d',
          }}
        >
          <Download size={12} /> STL
        </button>
        <span
          data-testid="open-scad-status"
          aria-live="polite"
          className="text-xs"
          style={{ color: error ? '#ff8fa3' : running ? '#ffd27a' : '#8ba8cc', fontSize: 10 }}
        >
          {status}
        </span>
      </div>

      {error && (
        <div
          data-testid="open-scad-error"
          role="alert"
          className="flex items-start gap-1.5 text-xs rounded-md px-3 py-2"
          style={{ color: '#ff8fa3', background: 'rgba(255,59,92,0.06)', border: '1px solid rgba(255,59,92,0.25)' }}
        >
          <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{error}</span>
        </div>
      )}

      {result && (
        <div className="space-y-2">
          <div
            data-testid="open-scad-stats"
            className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs"
            style={{ color: '#8ba8cc', fontSize: 10 }}
          >
            <span className="flex items-center gap-1" style={{ color: '#00ff88' }}>
              <CheckCircle size={11} /> {result.triangleCount} triangles
            </span>
            <span>{result.format.toUpperCase()} STL · {(result.byteLength / 1024).toFixed(1)} kB · {result.elapsedMs} ms</span>
            <span>
              bounds {result.bounds.size.map((value) => value.toFixed(2)).join(' × ')} mm
            </span>
          </div>
          <div data-testid="open-scad-preview">
            <CADArtifactViewer triangles={result.triangles} label="OpenSCAD STL" />
          </div>
        </div>
      )}
      {!result && !error && (
        <div
          data-testid="open-scad-preview-empty"
          className="flex items-center justify-center text-xs rounded-lg"
          style={{ height: 120, color: '#5b6580', background: 'rgba(0,0,0,0.18)', border: '1px dashed rgba(0,212,255,0.12)' }}
        >
          Build the model to preview its STL triangles.
        </div>
      )}

      <div className="flex flex-wrap items-center gap-1.5 text-xs" style={{ color: '#5b6580', fontSize: 10 }}>
        <span>Runtime: CADAM OpenSCAD WASM (GPL-3.0; OpenSCAD GPL-2.0-or-later). Source and notices: <code>public/vendor/cadam/</code>.</span>
      </div>
    </section>
  );
};

export default OpenScadPanel;
