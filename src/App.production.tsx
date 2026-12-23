import React, { useState } from 'react';
import AeroForgeNavbar from '@aeroforge-navbar';
import AeroForgeSidebar from '@aeroforge-sidebar';
import MissionControlDashboard from '@aeroforge-dashboard';
import { ProfileBanner } from '@aeroforge-profile-banner';
import { ProvenanceChip, type DataSource } from '@aeroforge-provenance';
import { WedgeVerificationPanel } from '@aeroforge-wedge';
import { CADStudioPanel } from './components/cad/CADStudioPanel';
import CADJobPanel from './components/cad/CADJobPanel';
import CADCommandLinePanel from './components/cad/CADCommandLinePanel';
import CADLayoutPanel from './components/cad/CADLayoutPanel';
import OpenCADStudioWorkspace from './components/cad/OpenCADStudioWorkspace';
import { CAMPanel } from './components/cam/CAMPanel';
import { FEAPanel } from './components/fea/FEAPanel';
import GeometryEnginePanel from './components/geometry/GeometryEnginePanel';
import ExportHandoffPanel from './components/export/ExportHandoffPanel';
import type { AppSection } from './types/aeroforge';

const CORE_SECTIONS = ['dashboard', 'phase1-wedge', 'cad-agent', 'geometry-engine', 'export'] as const;
type CoreSection = (typeof CORE_SECTIONS)[number];

const PROVENANCE: Record<CoreSection, { source: DataSource; detail: string }> = {
  dashboard: {
    source: 'unavailable',
    detail: 'No runtime telemetry or durable session backend is connected to this static release.',
  },
  'phase1-wedge': {
    source: 'solved',
    detail: 'The deterministic browser benchmark solver runs on demand and is compared with exact oblique-shock theory. It is not a measured or externally hosted result.',
  },
  'cad-agent': {
    source: 'mixed',
    detail: 'CAD Studio sketching, deterministic prompt parsing, and DXF/SVG/JSON exports run locally in the browser. The adjacent CAD job panel is real only when a configured same-origin job service is connected; no LLM is called and no external engine runs in this static release.',
  },
  'geometry-engine': {
    source: 'mixed',
    detail: 'Sketch geometry is authored locally in the browser. CAD job geometry and QA data are shown only when a connected job service returns manifest-verified files.',
  },
  export: {
    source: 'mixed',
    detail: 'Sketch exports are generated locally and hashed in the browser. CAD job artifact downloads require a connected same-origin job service and are accepted only when their SHA-256 matches the manifest.',
  },
};

const App: React.FC = () => {
  const [activeSection, setActiveSection] = useState<CoreSection>('dashboard');
  const navigate = (section: AppSection) => {
    if ((CORE_SECTIONS as readonly string[]).includes(section)) setActiveSection(section as CoreSection);
  };

  return (
    <div className="min-h-screen af-grid-bg" style={{ background: '#050810' }}>
      <AeroForgeNavbar activeSection={activeSection} />
      <AeroForgeSidebar activeSection={activeSection} onSectionChange={navigate} />
      <main className="pt-14 pl-56" style={{ minHeight: '100vh' }}>
        <ProfileBanner />
        <div className="p-5">
          <div className="mb-3 flex justify-end" data-testid="panel-provenance">
            <ProvenanceChip source={PROVENANCE[activeSection].source} detail={PROVENANCE[activeSection].detail} />
          </div>
          {activeSection === 'dashboard' && <MissionControlDashboard onNavigate={navigate} />}
          {activeSection === 'phase1-wedge' && <WedgeVerificationPanel />}
          {activeSection === 'cad-agent' && (
            <div className="space-y-4" data-testid="cad-production-workspace">
              <CADStudioPanel />
              <OpenCADStudioWorkspace />
              <CADCommandLinePanel />
              <CADLayoutPanel />
              <CADJobPanel />
              <div className="grid grid-cols-1 xl:grid-cols-2 gap-4" data-testid="cad-cam-fea-panels">
                <CAMPanel />
                <FEAPanel />
              </div>
            </div>
          )}
          {activeSection === 'geometry-engine' && <GeometryEnginePanel onOpenStudio={() => navigate('cad-agent')} />}
          {activeSection === 'export' && <ExportHandoffPanel />}
        </div>
      </main>
      <div className="fixed inset-0 pointer-events-none" style={{ zIndex: -1 }}>
        <div className="absolute w-96 h-96 rounded-full opacity-5" style={{ background: 'radial-gradient(circle, #00d4ff, transparent)', top: '-100px', left: '100px' }} />
        <div className="absolute w-80 h-80 rounded-full opacity-5" style={{ background: 'radial-gradient(circle, #00ff88, transparent)', bottom: '0', right: '0' }} />
      </div>
    </div>
  );
};

export default App;
