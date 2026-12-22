import type { AppSection } from '../types/aeroforge';

/**
 * The production release contains the deterministic browser wedge/Euler
 * benchmark plus the browser-local CAD Studio, geometry, and export panels.
 * CAD Studio sketching and DXF/SVG/JSON exports run entirely in the browser.
 * External CAD job execution is not part of this static release; the job panel
 * works only when a same-origin job service is connected and configured.
 *
 * `AEROFORGE_PROFILE=production` is a build-time boundary, not a security
 * boundary. The API and worker must still be deployed separately with their own
 * authentication and sandbox controls.
 */
export const PRODUCTION_SCOPE_ID = 'cad-studio-v2' as const;

export const PRODUCTION_SECTIONS = [
  'dashboard',
  'phase1-wedge',
  'cad-agent',
  'geometry-engine',
  'export',
] as const satisfies readonly AppSection[];

export const DEMO_SECTIONS = [
  'cad-agent',
  'cfd-agent',
  'geometry-engine',
  'knowledge-graph',
  'validation',
  'optimization',
  'export',
] as const satisfies readonly AppSection[];

export type AppProfile = 'demo' | 'production';

const rawProfile = String(import.meta.env.AEROFORGE_PROFILE ?? 'demo').toLowerCase();

if (rawProfile !== 'demo' && rawProfile !== 'production') {
  throw new Error(`Unsupported AEROFORGE_PROFILE=${rawProfile}; expected demo or production`);
}

export const APP_PROFILE: AppProfile = rawProfile as AppProfile;
export const isProductionProfile = APP_PROFILE === 'production';

export function isAllowedInProfile(section: AppSection): boolean {
  return !isProductionProfile || (PRODUCTION_SECTIONS as readonly string[]).includes(section);
}

export function profileLabel(): string {
  return isProductionProfile ? 'PRODUCTION · CAD STUDIO / WEDGE RELEASE' : 'DEMO · EXTENDED COCKPIT';
}
