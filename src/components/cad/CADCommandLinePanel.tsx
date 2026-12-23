// CAD command-line and script panel for the browser CAD Studio sketch.
//
// It sends only parsed, whitelisted sketch operations through the documented
// `window.aeroforgeCadStudio` host API. It runs no shell, no generated code,
// and no LLM. This is a typed subset of AutoCAD/OpenCADStudio-style commands.

import React, { useState } from 'react';
import { AlertTriangle, Download, Play, Terminal, Trash2 } from 'lucide-react';
import {
  CAD_COMMAND_SCRIPT_MAX_CHARS,
  runCadCommandScript,
  type CadCommandExport,
  type CadCommandIssue,
  type CadCommandLogEntry,
  type CadStudioCommandApi,
  type CadStudioReplyLike,
} from '../../lib/cadCommandLine';

interface CadStudioHostLike {
  ready?: Promise<CadStudioHostLike>;
  request(payload: unknown): CadStudioReplyLike | Promise<CadStudioReplyLike>;
  state?(): unknown;
}

function resolveHost(): CadStudioHostLike | undefined {
  if (typeof window === 'undefined') return undefined;
  const host = (window as unknown as { aeroforgeCadStudio?: CadStudioHostLike }).aeroforgeCadStudio;
  if (!host || typeof host.request !== 'function') return undefined;
  return host;
}

function saveTextFile(filename: string, content: string, mediaType: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return;
  try {
    const blob = new Blob([content], { type: `${mediaType};charset=utf-8` });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  } catch {
    // A headless test environment may not implement object URLs.
  }
}

const SAMPLE_PLACEHOLDER = 'RECTANGLE 0,0 120,80\nCIRCLE 60,40 10\nLINE 0,0 240,160';

export const CADCommandLinePanel: React.FC = () => {
  const [script, setScript] = useState('');
  const [running, setRunning] = useState(false);
  const [entries, setEntries] = useState<CadCommandLogEntry[]>([]);
  const [issues, setIssues] = useState<CadCommandIssue[]>([]);
  const [lastExport, setLastExport] = useState<CadCommandExport | null>(null);
  const [status, setStatus] = useState('Ready. Enter commands and press Run script.');
  const [error, setError] = useState<string | null>(null);

  const handleRun = async () => {
    if (running) return;
    setRunning(true);
    setError(null);
    setEntries([]);
    setIssues([]);
    setLastExport(null);
    try {
      const host = resolveHost();
      if (!host) {
        setStatus('CAD Studio is not mounted. Open CAD Studio in the workspace and try again.');
        return;
      }
      let apiHost: CadStudioHostLike = host;
      if (host.ready) {
        try {
          apiHost = await host.ready;
        } catch (readyError) {
          setError(readyError instanceof Error ? readyError.message : String(readyError));
          setStatus('CAD Studio is not ready.');
          return;
        }
      }
      if (!apiHost || typeof apiHost.request !== 'function') {
        setError('CAD Studio host API is not available.');
        setStatus('CAD Studio is not ready.');
        return;
      }
      const api: CadStudioCommandApi = {
        request: (payload) => apiHost.request(payload),
      };
      if (typeof apiHost.state === 'function') {
        api.state = () => apiHost.state?.();
      }
      const result = await runCadCommandScript(api, script);
      setEntries(result.entries);
      setIssues(result.issues);
      setLastExport(result.lastExport);
      const okCount = result.entries.filter((entry) => entry.ok).length;
      const failCount = result.entries.filter((entry) => !entry.ok).length;
      if (result.entries.length === 0 && result.issues.length === 0) {
        setStatus('No commands to run.');
      } else if (failCount > 0) {
        setStatus(`Ran ${okCount} command(s); ${failCount} failed; ${result.issues.length} line issue(s).`);
      } else {
        setStatus(
          `Ran ${okCount} command(s)${result.issues.length > 0 ? `; ${result.issues.length} line issue(s) skipped` : ''}.`,
        );
      }
    } catch (runError) {
      setError(runError instanceof Error ? runError.message : String(runError));
      setStatus('Script failed.');
    } finally {
      setRunning(false);
    }
  };

  const handleClear = () => {
    setScript('');
    setEntries([]);
    setIssues([]);
    setLastExport(null);
    setError(null);
    setStatus('Cleared.');
  };

  return (
    <div className="af-glass-card p-4" style={{ border: '1px solid rgba(0,212,255,0.22)' }} data-testid="cad-cli-panel">
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Terminal size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>CAD command line</span>
        <span className="af-badge-info ml-auto">typed subset · no shell</span>
      </div>
      <p className="text-xs mb-2" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        AutoCAD/OpenCADStudio-style typed commands run only against the open CAD Studio sketch through
        the documented host API. No JavaScript, shell, or generated code is executed. Commands: LINE, PLINE,
        RECTANGLE, CIRCLE, ARC, TEXT, DIMENSION, ELLIPSE, SPLINE, MOVE, ERASE, LAYER NEW, UNDO, REDO,
        STATE, PROMPT, EXPORT. Start a comment line with ; or #.
      </p>

      <label className="block" htmlFor="cad-cli-input">
        <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>
          Command script (one command per line)
        </span>
      </label>
      <textarea
        id="cad-cli-input"
        data-testid="cad-cli-input"
        className="af-input w-full text-xs font-mono mt-1"
        rows={5}
        value={script}
        placeholder={SAMPLE_PLACEHOLDER}
        maxLength={CAD_COMMAND_SCRIPT_MAX_CHARS + 1}
        disabled={running}
        spellCheck={false}
        onChange={(event) => setScript(event.target.value)}
        style={{ resize: 'vertical' }}
      />

      <div className="flex flex-wrap items-center gap-2 mt-2">
        <button
          type="button"
          data-testid="cad-cli-run"
          onClick={() => void handleRun()}
          disabled={running}
          className="af-btn-primary flex items-center gap-1.5 text-xs"
        >
          <Play size={12} /> {running ? 'Running…' : 'Run script'}
        </button>
        <button
          type="button"
          data-testid="cad-cli-clear"
          onClick={handleClear}
          disabled={running}
          className="af-btn-secondary flex items-center gap-1.5 text-xs py-1.5 px-3"
        >
          <Trash2 size={12} /> Clear
        </button>
        <span
          data-testid="cad-cli-status"
          className="text-xs font-mono"
          style={{ color: '#7688a6', fontSize: 10 }}
        >
          {status}
        </span>
      </div>

      {error && (
        <div
          data-testid="cad-cli-error"
          role="alert"
          className="mt-2 rounded-md border px-3 py-2 text-xs"
          style={{ color: '#ffd27a', borderColor: 'rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}
        >
          <AlertTriangle size={12} className="inline mr-2" /> {error}
        </div>
      )}

      <div
        data-testid="cad-cli-log"
        className="af-terminal rounded-lg p-2 mt-3 space-y-1"
        style={{ maxHeight: 160, overflowY: 'auto' }}
      >
        {entries.length === 0 ? (
          <div className="text-xs font-mono" style={{ color: '#5b6580', fontSize: 10 }}>
            No commands run yet.
          </div>
        ) : (
          entries.map((entry, index) => (
            <div key={`${entry.line}-${index}`} className="text-xs font-mono" style={{ fontSize: 10 }}>
              <span style={{ color: '#5b6580' }}>L{entry.line}</span>{' '}
              <span style={{ color: entry.ok ? '#00d4ff' : '#ff8fa3' }}>{entry.command}</span>{' '}
              <span style={{ color: entry.ok ? '#8ba8cc' : '#ffd27a' }}>{entry.summary}</span>
            </div>
          ))
        )}
      </div>

      <div data-testid="cad-cli-issues" className="mt-2 space-y-1">
        {issues.length > 0 && (
          <>
            <div className="text-xs font-semibold" style={{ color: '#ffd27a' }}>Line issues</div>
            {issues.map((issue, index) => (
              <div key={`${issue.line}-${index}`} className="text-xs font-mono" style={{ color: '#ffd27a', fontSize: 10 }}>
                L{issue.line}: {issue.error}
              </div>
            ))}
          </>
        )}
      </div>

      {lastExport && (
        <div
          className="mt-2 rounded-md px-3 py-2 text-xs flex flex-wrap items-center gap-2"
          style={{ background: 'rgba(0,0,0,0.22)', border: '1px solid rgba(0,212,255,0.10)', color: '#8ba8cc' }}
          data-testid="cad-cli-export"
        >
          <span className="font-mono" style={{ fontSize: 10 }}>
            {lastExport.filename} · {lastExport.content.length} chars
          </span>
          <button
            type="button"
            data-testid="cad-cli-download-export"
            onClick={() => saveTextFile(lastExport.filename, lastExport.content, lastExport.mediaType)}
            className="ml-auto flex items-center gap-1.5 px-2 py-1 rounded text-xs"
            style={{
              background: 'rgba(0,255,136,0.10)',
              border: '1px solid rgba(0,255,136,0.30)',
              color: '#00ff88',
            }}
          >
            <Download size={11} /> Download export
          </button>
        </div>
      )}
    </div>
  );
};

export default CADCommandLinePanel;
