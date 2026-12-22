import React from 'react';
import CADAgentPanel from '../cad/CADAgentPanel';
import CFDAgentPanel from '../cfd/CFDAgentPanel';
import GeometryEnginePanel from '../geometry/GeometryEnginePanel';
import KnowledgeGraphPanel from '../knowledge/KnowledgeGraphPanel';
import ValidationEnginePanel from '../validation/ValidationEnginePanel';
import OptimizationPanel from '../optimization/OptimizationPanel';
import ExportHandoffPanel from '../export/ExportHandoffPanel';
import { ExportControlPanel } from '../phase1/ExportControlPanel';
import { ProvenanceChip, type DataSource } from '../common/Provenance';
import type { AppSection } from '../../types/aeroforge';

const DEMO_PROVENANCE: Partial<Record<AppSection, { source: DataSource; detail: string }>> = {
  'cad-agent': {
    source: 'mixed',
    detail: 'CAD Studio sketches, deterministic prompts, DXF/SVG/JSON exports, and the local CAD job panel run on real code. The legacy inlet KPIs below are derived physics; no LLM is called.',
  },
  'cfd-agent': {
    source: 'mixed',
    detail: 'Some inlet KPIs are derived; CFD fields, residuals and convergence displays are simulated. No external CFD solver is connected.',
  },
  'geometry-engine': {
    source: 'mixed',
    detail: 'Shows the real browser sketch and manifest-verified CAD job artifacts; no static preview sketches are used.',
  },
  'knowledge-graph': {
    source: 'simulated',
    detail: 'Knowledge examples are local demo content; no graph or retrieval backend is connected.',
  },
  validation: {
    source: 'evaluated',
    detail: 'Some checks evaluate derived engineering values; standards labels are previews and are not a standards-compliance determination.',
  },
  optimization: {
    source: 'simulated',
    detail: 'Optimization activity is a deterministic demo; it does not run an optimizer against a solver.',
  },
  export: {
    source: 'mixed',
    detail: 'Sketch DXF/SVG/JSON exports and manifest-verified CAD job downloads are real; the adjacent export-control policy remains an illustrative preview, not a legal determination.',
  },
};

export const DemoSectionRenderer: React.FC<{
  section: Exclude<AppSection, 'dashboard' | 'phase1-wedge'>;
}> = ({ section }) => {
  const content: Record<Exclude<AppSection, 'dashboard' | 'phase1-wedge'>, React.ReactNode> = {
    'cad-agent': <CADAgentPanel />,
    'cfd-agent': <CFDAgentPanel />,
    'geometry-engine': <GeometryEnginePanel />,
    'knowledge-graph': <KnowledgeGraphPanel />,
    validation: <ValidationEnginePanel />,
    optimization: <OptimizationPanel />,
    export: (
      <div className="space-y-4">
        <ExportControlPanel />
        <ExportHandoffPanel />
      </div>
    ),
  };
  const provenance = DEMO_PROVENANCE[section];
  return (
    <>
      {provenance && (
        <div className="mb-3 flex justify-end" data-testid="panel-provenance">
          <ProvenanceChip source={provenance.source} detail={provenance.detail} />
        </div>
      )}
      {content[section]}
    </>
  );
};
