import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { CadCamStudioPanel } from './CadCamStudioPanel';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('CAD-CAM Studio panel', () => {
  const html = renderToStaticMarkup(<CadCamStudioPanel />);
  const text = strip(html);

  it('renders the required studio controls and test ids', () => {
    for (const testId of [
      'cadcam-studio-panel',
      'cadcam-load-sketch',
      'cadcam-sketch-summary',
      'cadcam-stock-width',
      'cadcam-stock-height',
      'cadcam-stock-thickness',
      'cadcam-stock-origin-x',
      'cadcam-stock-origin-y',
      'cadcam-post',
      'cadcam-material',
      'cadcam-safe-z',
      'cadcam-work-offset',
      'cadcam-machine-name',
      'cadcam-machine-axes',
      'cadcam-machine-travel-x',
      'cadcam-machine-travel-y',
      'cadcam-machine-travel-z',
      'cadcam-machine-max-feed',
      'cadcam-machine-max-spindle',
      'cadcam-machine-clearance',
      'cadcam-machine-atc',
      'cadcam-machine-badge',
      'cadcam-machine-gate',
      'cadcam-machine-check-axes',
      'cadcam-machine-check-travel',
      'cadcam-machine-check-feed',
      'cadcam-machine-check-spindle',
      'cadcam-machine-check-tool_change',
      'cadcam-machine-check-clearance',
      'cadcam-tool-0',
      'cadcam-tool-1',
      'cadcam-tool-2',
      'cadcam-tool-name-0',
      'cadcam-tool-type-0',
      'cadcam-tool-flutes-0',
      'cadcam-tool-diameter-0',
      'cadcam-tool-feed-0',
      'cadcam-tool-plunge-0',
      'cadcam-tool-spindle-0',
      'cadcam-add-facing',
      'cadcam-add-profile',
      'cadcam-add-pocket',
      'cadcam-add-drill',
      'cadcam-operation-list',
      'cadcam-plan-status',
      'cadcam-plan-errors',
      'cadcam-preview',
      'cadcam-simulation-toggle',
      'cadcam-simulation-stats',
      'cadcam-simulation-progress',
      'cadcam-gcode',
      'cadcam-download-gcode',
      'cadcam-download-setup',
      'cadcam-download-svg',
      'cadcam-download-dxf',
      'cadcam-download-project',
      'cadcam-import-project',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
  });

  it('states the local scope and declared machine-limit gate honestly', () => {
    expect(text).toContain('CAD-CAM Studio');
    expect(text).toContain('Deterministic browser 2.5-D CAD-CAM planner');
    expect(text).toContain('Runs locally in the browser; no server or LLM is called');
    expect(text).toContain('Outputs are starting plans checked only against the declared machine profile; they are not machine-certified');
    expect(text).toContain('Formats: G-code, setup sheet, project JSON, toolpath SVG, and dimension-free DXF preview');
    expect(text).toContain('MACHINE GATE · PASSED · NOT CERTIFIED');
    expect(text).toContain('Machine limit gate: PASSED');
    expect(text).toContain('Safe Z 10.000 mm meets declared clearance 1.000 mm');
    expect(text).toContain('Machine supports automatic tool change');
    expect(text).toContain('not a voxel cut model or holder-collision check');
    expect(text).toContain('pocket clears rectangles, circles, and simple closed polylines');
    expect(text).toContain('GRBL is listed for reference only and fails closed for G-code export');
    expect(text).toContain('The plan fails when the cutting tool edge leaves the stock XY bounds');
    expect(text).toContain('The plan gate checks only declared machine limits and is not machine certification');
  });

  it('starts empty with honest placeholders and default stock values', () => {
    expect(text).toContain('EMPTY · add an operation');
    expect(text).toContain('0 ops');
    expect(text).toContain('No plan errors.');
    expect(text).toContain('No G-code: resolve plan errors or add an enabled operation.');
    expect(text).toContain('No operations yet.');
    expect(text).toContain('Add an operation to preview toolpaths.');
    expect(text).toContain('Simulation off — start simulation to compute coverage.');
    expect(html).toContain('data-testid="cadcam-stock-width"');
    expect(html).toContain('value="130"');
    expect(html).toContain('value="90"');
    expect(html).toContain('value="6"');
    expect(html).toContain('value="Generic 3-axis mill"');
    expect(html).toContain('value="300"');
    expect(html).toContain('value="200"');
    expect(html).toContain('value="120"');
    expect(html).toContain('value="5000"');
    expect(html).toContain('value="24000"');
  });

  it('shows post options, work offsets, and default tools', () => {
    for (const value of ['grbl', 'linuxcnc', 'fanuc']) {
      expect(html).toContain(`value="${value}"`);
    }
    for (const material of ['aluminum_6061', 'mild_steel_1018', 'brass_360']) {
      expect(html).toContain(`value="${material}"`);
    }
    expect(text).toContain('Not specified (aluminum 6061 assumed)');
    for (const offset of ['G54', 'G55', 'G56', 'G57', 'G58', 'G59']) {
      expect(html).toContain(`value="${offset}"`);
    }
    expect(html).toContain('value="6 mm end mill"');
    expect(html).toContain('value="3 mm end mill"');
    expect(html).toContain('value="8 mm drill"');
    for (const toolType of ['end_mill', 'ball_end_mill', 'bull_end_mill', 'drill']) {
      expect(html).toContain(`value="${toolType}"`);
    }
    expect(html).toContain('BALL END MILL');
    expect(html).toContain('BULL END MILL');
    expect(text).toContain('3 tools');
    expect(text).toContain('sketch: 0 entities · 0 closed targets');
    expect(html).toContain('aeroforge.cadcam.studio.v1');
  });
});
