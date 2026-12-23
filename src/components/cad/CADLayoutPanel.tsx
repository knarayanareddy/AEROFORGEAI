// Browser paper-space layout and plot panel for CAD Studio sketches.
//
// Reads the latest saved sketch, applies a sheet/scale/plot-style/title block
// layout, previews the vector plot, and exports SVG or a minimal PDF. It is a
// review plot, not DWG paper space or certified plotting.

import React, { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Download, Layers } from 'lucide-react';
import { validateSketchDocument, type CadSketchDocument } from '../../lib/cadSketch';
import {
  DEFAULT_LAYOUT_SETTINGS,
  PLOT_SCALE_OPTIONS,
  PLOT_STYLE_OPTIONS,
  SHEET_PRESETS,
  buildCadLayout,
  createLayoutSettings,
  layoutToPdf,
  layoutToSvg,
  type CadLayoutPlot,
  type PlotStyle,
  type SheetPreset,
} from '../../lib/cadLayout';
import { readLatestSketchRaw, saveBlob, subscribeLatestSketch } from '../../lib/cadWorkspaceStore';

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export const CADLayoutPanel: React.FC = () => {
  const [doc, setDoc] = useState<CadSketchDocument | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [sheet, setSheet] = useState<SheetPreset>(DEFAULT_LAYOUT_SETTINGS.sheet);
  const [scaleDenominator, setScaleDenominator] = useState<number>(DEFAULT_LAYOUT_SETTINGS.scaleDenominator);
  const [style, setStyle] = useState<PlotStyle>(DEFAULT_LAYOUT_SETTINGS.style);
  const [title, setTitle] = useState(DEFAULT_LAYOUT_SETTINGS.title);
  const [drawingNumber, setDrawingNumber] = useState(DEFAULT_LAYOUT_SETTINGS.drawingNumber);
  const [author, setAuthor] = useState(DEFAULT_LAYOUT_SETTINGS.author);
  const [dateText, setDateText] = useState(DEFAULT_LAYOUT_SETTINGS.dateText);
  const [status, setStatus] = useState<string | null>(null);

  useEffect(() => {
    const load = () => {
      const raw = readLatestSketchRaw();
      if (!raw) {
        setDoc(null);
        setLoadError(null);
        return;
      }
      try {
        const validation = validateSketchDocument(JSON.parse(raw) as unknown);
        if (!validation.ok) {
          setDoc(null);
          setLoadError(validation.error);
          return;
        }
        setDoc(validation.document);
        setLoadError(null);
      } catch (error) {
        setDoc(null);
        setLoadError(`Saved sketch is not valid JSON: ${errorMessage(error)}`);
      }
    };
    load();
    return subscribeLatestSketch(load);
  }, []);

  const result = useMemo<{ plot: CadLayoutPlot | null; error: string | null }>(() => {
    if (!doc) return { plot: null, error: null };
    try {
      const settings = createLayoutSettings({
        sheet,
        scaleDenominator,
        style,
        title,
        drawingNumber,
        author,
        dateText,
      });
      const model = buildCadLayout(doc, settings);
      return {
        plot: { model, svg: layoutToSvg(model), pdf: layoutToPdf(model) },
        error: null,
      };
    } catch (error) {
      return { plot: null, error: errorMessage(error) };
    }
  }, [doc, sheet, scaleDenominator, style, title, drawingNumber, author, dateText]);

  const svgUrl = useMemo(() => {
    if (!result.plot) return null;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(result.plot.svg)}`;
  }, [result.plot]);

  const exportPlot = (format: 'svg' | 'pdf') => {
    const plot = result.plot;
    if (!plot) {
      setStatus('No valid sketch is available to plot.');
      return;
    }
    try {
      if (format === 'svg') {
        saveBlob(new Blob([plot.svg], { type: 'image/svg+xml;charset=utf-8' }), 'aeroforge-layout.svg');
        setStatus(`Exported aeroforge-layout.svg (${plot.svg.length} chars).`);
      } else {
        const buffer = new ArrayBuffer(plot.pdf.byteLength);
        new Uint8Array(buffer).set(plot.pdf);
        saveBlob(new Blob([buffer], { type: 'application/pdf' }), 'aeroforge-layout.pdf');
        setStatus(`Exported aeroforge-layout.pdf (${plot.pdf.byteLength} bytes).`);
      }
    } catch (error) {
      setStatus(`Export failed: ${errorMessage(error)}`);
    }
  };

  const shownError = loadError ?? result.error;

  return (
    <div className="af-glass-card p-4" data-testid="cad-layout-panel" style={{ border: '1px solid rgba(0,212,255,0.22)' }}>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <Layers size={14} style={{ color: '#00d4ff' }} />
        <span className="text-sm font-semibold" style={{ color: '#e8f4ff' }}>
          Paper-space layout and plot
        </span>
        <span className="ml-auto text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
          {doc ? `${doc.name} · ${doc.entities.length} entities` : 'no saved sketch'}
        </span>
      </div>
      <p className="text-xs mb-3" style={{ color: '#7688a6', fontSize: 10, lineHeight: 1.5 }}>
        Browser paper-space preview and vector plot from the latest saved CAD Studio sketch. Not DWG
        paper space, CTB/STB plot style tables, or raster shading. Not certified plotting.
      </p>

      <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Sheet</span>
          <select
            data-testid="cad-layout-sheet"
            aria-label="Layout sheet"
            className="af-input w-full text-xs"
            value={sheet}
            disabled={!doc}
            onChange={(event) => setSheet(event.target.value as SheetPreset)}
          >
            {Object.values(SHEET_PRESETS).map((preset) => (
              <option key={preset.preset} value={preset.preset}>{preset.name} ({preset.widthMm} × {preset.heightMm} mm)</option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Scale</span>
          <select
            data-testid="cad-layout-scale"
            aria-label="Layout scale"
            className="af-input w-full text-xs"
            value={String(scaleDenominator)}
            disabled={!doc}
            onChange={(event) => setScaleDenominator(Number(event.target.value))}
          >
            {PLOT_SCALE_OPTIONS.map((option) => (
              <option key={option.value} value={String(option.value)}>{option.label}</option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Plot style</span>
          <select
            data-testid="cad-layout-style"
            aria-label="Plot style"
            className="af-input w-full text-xs"
            value={style}
            disabled={!doc}
            onChange={(event) => setStyle(event.target.value as PlotStyle)}
          >
            {PLOT_STYLE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Title</span>
          <input
            data-testid="cad-layout-title"
            type="text"
            className="af-input w-full text-xs"
            value={title}
            maxLength={120}
            placeholder={doc?.name ?? 'Drawing title'}
            disabled={!doc}
            onChange={(event) => setTitle(event.target.value)}
          />
        </label>
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Drawing number</span>
          <input
            data-testid="cad-layout-number"
            type="text"
            className="af-input w-full text-xs"
            value={drawingNumber}
            maxLength={120}
            placeholder="e.g. AF-001"
            disabled={!doc}
            onChange={(event) => setDrawingNumber(event.target.value)}
          />
        </label>
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Author</span>
          <input
            data-testid="cad-layout-author"
            type="text"
            className="af-input w-full text-xs"
            value={author}
            maxLength={120}
            placeholder="Name"
            disabled={!doc}
            onChange={(event) => setAuthor(event.target.value)}
          />
        </label>
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Date</span>
          <input
            data-testid="cad-layout-date"
            type="text"
            className="af-input w-full text-xs"
            value={dateText}
            maxLength={120}
            placeholder="YYYY-MM-DD"
            disabled={!doc}
            onChange={(event) => setDateText(event.target.value)}
          />
        </label>
      </div>

      {shownError && (
        <div
          data-testid="cad-layout-error"
          role="alert"
          className="mt-2 rounded-md border px-3 py-2 text-xs"
          style={{ color: '#ffd27a', borderColor: 'rgba(255,170,0,0.3)', background: 'rgba(255,170,0,0.06)' }}
        >
          <AlertTriangle size={12} className="inline mr-2" /> {shownError}
        </div>
      )}

      <div className="mt-3" data-testid="cad-layout-preview">
        {doc && result.plot && svgUrl ? (
          <img
            src={svgUrl}
            alt={`${doc.name} paper-space plot preview`}
            className="w-full h-auto block rounded-lg"
            style={{ maxHeight: 420, background: '#ffffff', border: '1px solid rgba(0,212,255,0.10)' }}
          />
        ) : (
          <div
            data-testid="cad-layout-empty"
            className="rounded-lg px-3 py-8 text-center text-xs"
            style={{ background: 'rgba(0,0,0,0.2)', border: '1px solid rgba(0,212,255,0.08)', color: '#8ba8cc' }}
          >
            No saved CAD Studio sketch yet. Draw or run a prompt in CAD Studio, then the layout plot appears here.
          </div>
        )}
      </div>

      {doc && result.plot && (
        <div className="text-xs font-mono mt-2" style={{ color: '#8ba8cc', fontSize: 10 }} data-testid="cad-layout-stats">
          {result.plot.model.sheet.name} · {result.plot.model.stats.entityCount} entities ·{' '}
          {result.plot.model.stats.lineSegments} segments · scaled 1:{' '}
          {result.plot.model.actualScale > 0 ? (1 / result.plot.model.actualScale).toFixed(2) : '—'}
          {result.plot.model.stats.clipped ? ' · geometry clipped to viewport' : ''}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 mt-3">
        <button
          data-testid="cad-layout-export-svg"
          type="button"
          onClick={() => exportPlot('svg')}
          disabled={!result.plot}
          className="af-btn-primary flex items-center gap-2 text-xs"
        >
          <Download size={12} /> Export SVG plot
        </button>
        <button
          data-testid="cad-layout-export-pdf"
          type="button"
          onClick={() => exportPlot('pdf')}
          disabled={!result.plot}
          className="af-btn-secondary flex items-center gap-2 text-xs"
        >
          <Download size={12} /> Export PDF plot
        </button>
        <span data-testid="cad-layout-status" className="text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
          {status ?? (doc ? 'Layout ready.' : 'Waiting for a saved sketch.')}
        </span>
      </div>
    </div>
  );
};

export default CADLayoutPanel;
