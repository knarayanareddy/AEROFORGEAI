import React from 'react';

export const ProfileBanner: React.FC = () => {
  const [expanded, setExpanded] = React.useState(false);
  return (
    <div
      style={{
        background: 'linear-gradient(90deg, rgba(0,255,136,0.10), rgba(0,212,255,0.08))',
        borderBottom: '1px solid rgba(0,255,136,0.25)',
        color: '#b8f7d7', fontSize: 11.5, lineHeight: 1.5, padding: '5px 14px',
        display: 'flex', gap: 10, alignItems: 'flex-start', justifyContent: 'center', cursor: 'pointer',
      }}
      onClick={() => setExpanded((value) => !value)}
      role="note"
      aria-label="Production scope notice"
    >
      <span style={{ fontWeight: 800, letterSpacing: '0.06em', whiteSpace: 'nowrap' }}>PRODUCTION SCOPE</span>
      <span style={{ color: '#c8e9d8' }}>
        <b style={{ color: '#b8f7d7' }}>CAD Studio / wedge release</b>. This release includes the deterministic browser wedge solve, a browser-local CAD sketch workspace with typed agent control, real geometry views, and local sketch exports. It does not claim external CFD or FEA execution, a certified CAD kernel, or multi-tenant service capability. CAD job downloads need a connected same-origin job service.
        {expanded && <> Scope identifier: <code>cad-studio-v2</code>. External engine execution is disabled in this static release; extended demo panels are excluded.</>}
        {!expanded && <span style={{ opacity: 0.75 }}> · click for detail</span>}
      </span>
    </div>
  );
};
