import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { SAMPLE_ASSEMBLY_PARAMETERS, SAMPLE_GENERAL_PARAMETERS } from '../../lib/advancedCadCam';
import FeatureTreeEditor, {
  appendAssemblyMate,
  appendFeature,
  formatStructuredJson,
  moveFeature,
  parseStructuredJson,
  removeFeatureAt,
  removeMateAt,
  renameAssemblyComponent,
  replaceFeatureAt,
  setAssemblyName,
  setFeatureField,
  setMateField,
} from './FeatureTreeEditor';

function generalWith(features: unknown[]): Record<string, unknown> {
  return { features };
}

describe('structured CAD parameter helpers', () => {
  it('parses valid JSON and reports invalid or non-object JSON without throwing', () => {
    expect(parseStructuredJson('{"features":[{"type":"box"}]}').error).toBeNull();
    expect(parseStructuredJson('{"features":[{"type":"box"}]}').parameters).toEqual({
      features: [{ type: 'box' }],
    });
    expect(parseStructuredJson('').error).toMatch(/empty/i);
    expect(parseStructuredJson('{"features": [}').error).toMatch(/could not be parsed/i);
    expect(parseStructuredJson('[1, 2, 3]').error).toMatch(/JSON object/i);
  });

  it('adds, removes, reorders, and replaces features without mutating the input', () => {
    const original = generalWith([{ type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.006 }]);
    const appended = appendFeature(original, 'hole');
    expect((original.features as unknown[]).length).toBe(1);
    expect((appended.features as unknown[]).length).toBe(2);
    expect((appended.features as Array<Record<string, unknown>>)[1]).toMatchObject({
      type: 'hole',
      diameter_m: 0.005,
      position_m: [0, 0, 0],
      through: true,
    });

    const empty = generalWith([]);
    expect((appendFeature(empty, 'hole').features as unknown[]).length).toBe(0);
    expect((appendFeature(empty, 'cylinder').features as unknown[]).length).toBe(1);

    const moved = moveFeature(appended, 1, 'up');
    expect((moved.features as Array<Record<string, unknown>>)[0].type).toBe('hole');
    expect((moved.features as Array<Record<string, unknown>>)[1].type).toBe('box');
    expect((moveFeature(appended, 0, 'up').features as Array<Record<string, unknown>>)[0].type).toBe('box');

    const removed = removeFeatureAt(appended, 0);
    expect((removed.features as Array<Record<string, unknown>>)).toHaveLength(1);
    expect((removed.features as Array<Record<string, unknown>>)[0].type).toBe('hole');

    const replaced = replaceFeatureAt(appended, 0, { type: 'sphere', radius_m: 0.005 });
    expect((replaced.features as Array<Record<string, unknown>>)[0].type).toBe('sphere');
  });

  it('updates feature fields, prunes extrude shape fields, and enforces hole depth rules', () => {
    let extrude = generalWith([{
      type: 'extrude',
      shape: 'rectangle',
      height_m: 0.01,
      width_m: 0.02,
      depth_m: 0.01,
      translate_m: [0.001, 0, 0],
    }]);
    extrude = setFeatureField(extrude, 0, 'shape', 'circle');
    expect((extrude.features as Array<Record<string, unknown>>)[0]).toEqual({
      type: 'extrude',
      shape: 'circle',
      height_m: 0.01,
      radius_m: 0.005,
      translate_m: [0.001, 0, 0],
    });
    extrude = setFeatureField(extrude, 0, 'height_m', 0.025);
    expect((extrude.features as Array<Record<string, unknown>>)[0].height_m).toBe(0.025);

    let hole = generalWith([
      { type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.006 },
      { type: 'hole', diameter_m: 0.005, position_m: [0, 0, 0], through: true },
    ]);
    hole = setFeatureField(hole, 1, 'through', false);
    expect((hole.features as Array<Record<string, unknown>>)[1].through).toBe(false);
    expect((hole.features as Array<Record<string, unknown>>)[1].depth_m).toBe(0.002);
    hole = setFeatureField(hole, 1, 'depth_m', 0.003);
    expect((hole.features as Array<Record<string, unknown>>)[1].depth_m).toBe(0.003);
    hole = setFeatureField(hole, 1, 'through', true);
    expect((hole.features as Array<Record<string, unknown>>)[1]).not.toHaveProperty('depth_m');
    hole = setFeatureField(hole, 1, 'axis', undefined);
    expect((hole.features as Array<Record<string, unknown>>)[1]).not.toHaveProperty('axis');

    const formatted = formatStructuredJson(hole);
    expect(JSON.parse(formatted)).toEqual(hole);
    expect(formatted).toContain('\n  ');
  });

  it('edits assembly names, renames components in mates, and manages coincident/distance/angle mates', () => {
    const base = JSON.parse(JSON.stringify(SAMPLE_ASSEMBLY_PARAMETERS)) as Record<string, unknown>;
    const renamed = setAssemblyName(base, 'main-assembly');
    expect(renamed.name).toBe('main-assembly');
    expect(setAssemblyName(renamed, '').name).toBeUndefined();

    const withComponentRename = renameAssemblyComponent(base, 1, 'right-arm');
    const components = withComponentRename.components as Array<Record<string, unknown>>;
    const mates = withComponentRename.mates as Array<Record<string, unknown>>;
    expect(components[1].name).toBe('right-arm');
    expect(mates[0].component).toBe('right-arm');
    expect(mates[0].target).toBe('left');

    const withMate = appendAssemblyMate(base);
    expect(withMate.mates as unknown[]).toHaveLength(2);
    const distance = setMateField(withMate, 1, 'type', 'distance');
    expect((distance.mates as Array<Record<string, unknown>>)[1]).toMatchObject({
      type: 'distance',
      axis: [1, 0, 0],
      offset_m: 0,
    });
    const offset = setMateField(distance, 1, 'offset_m', 0.005);
    expect((offset.mates as Array<Record<string, unknown>>)[1].offset_m).toBe(0.005);
    const angle = setMateField(offset, 1, 'type', 'angle');
    expect((angle.mates as Array<Record<string, unknown>>)[1]).toMatchObject({
      type: 'angle',
      axis: 'z',
      angle_deg: 0,
    });
    expect((angle.mates as Array<Record<string, unknown>>)[1]).not.toHaveProperty('offset_m');
    expect((angle.mates as Array<Record<string, unknown>>)[1]).not.toHaveProperty('component_point_m');
    const adjustedAngle = setMateField(setMateField(angle, 1, 'axis', 'x'), 1, 'angle_deg', 45);
    expect((adjustedAngle.mates as Array<Record<string, unknown>>)[1]).toMatchObject({
      type: 'angle',
      axis: 'x',
      angle_deg: 45,
    });
    const backToDistance = setMateField(adjustedAngle, 1, 'type', 'distance');
    expect((backToDistance.mates as Array<Record<string, unknown>>)[1]).toMatchObject({
      type: 'distance',
      axis: [1, 0, 0],
      offset_m: 0,
    });
    expect((backToDistance.mates as Array<Record<string, unknown>>)[1]).not.toHaveProperty('angle_deg');
    const coincident = setMateField(backToDistance, 1, 'type', 'coincident');
    expect((coincident.mates as Array<Record<string, unknown>>)[1]).not.toHaveProperty('axis');
    expect((coincident.mates as Array<Record<string, unknown>>)[1]).not.toHaveProperty('offset_m');
    expect((coincident.mates as Array<Record<string, unknown>>)[1]).not.toHaveProperty('angle_deg');
    expect((setMateField(coincident, 1, 'target', 'left').mates as unknown[])).toHaveLength(2);
    const removed = removeMateAt(coincident, 0);
    expect(removed.mates as unknown[]).toHaveLength(1);
    expect(removeMateAt({ components: components }, 0).mates).toBeUndefined();
  });
});

describe('FeatureTreeEditor rendering', () => {
  it('renders the general feature tree with readable labels, units, and controls', () => {
    const html = renderToStaticMarkup(
      <FeatureTreeEditor
        template="general-3d"
        value={JSON.stringify(SAMPLE_GENERAL_PARAMETERS)}
        onChange={() => {}}
      />,
    );
    expect(html).toContain('Feature tree editor');
    expect(html).toContain('Structured edits write back to the JSON below');
    expect(html).toContain('data-testid="cad-feature-add-type"');
    expect(html).toContain('data-testid="cad-feature-add"');
    expect(html).toContain('data-testid="cad-feature-count"');
    expect(html).toContain('3 of 24 features');
    expect(html).toContain('data-testid="cad-feature-0"');
    expect(html).toContain('data-testid="cad-feature-1"');
    expect(html).toContain('data-testid="cad-feature-2"');
    expect(html).toContain('Box');
    expect(html).toContain('Torus');
    expect(html).toContain('Hole');
    expect(html).toContain('Length (mm)');
    expect(html).toContain('Major radius (mm)');
    expect(html).toContain('Through hole');
    expect(html).toContain('data-testid="cad-feature-0-length_m"');
    expect(html).toContain('data-testid="cad-feature-1-major_radius_m"');
    expect(html).toContain('data-testid="cad-feature-2-position_m-x"');
    expect(html).toContain('data-testid="cad-feature-2-through"');
    expect(html).toContain('data-testid="cad-feature-remove-2"');
    expect(html).not.toContain('data-testid="cad-structured-error"');
  });

  it('shows an inline error for partial JSON and keeps unsupported features editable as JSON', () => {
    const invalid = renderToStaticMarkup(
      <FeatureTreeEditor template="general-3d" value={'{"features": ['} onChange={() => {}} />,
    );
    expect(invalid).toContain('data-testid="cad-structured-error"');
    expect(invalid).toContain('JSON could not be parsed');
    expect(invalid).toContain('The raw JSON is unchanged');
    expect(invalid).not.toContain('data-testid="cad-feature-add"');

    const unsupported = renderToStaticMarkup(
      <FeatureTreeEditor
        template="general-3d"
        value={JSON.stringify(generalWith([
          { type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.006 },
          { type: 'mystery', value: 1 },
        ]))}
        onChange={() => {}}
      />,
    );
    expect(unsupported).toContain('data-testid="cad-structured-error"');
    expect(unsupported).toContain('unknown feature type');
    expect(unsupported).toContain('data-testid="cad-feature-json-1"');
  });

  it('shows contract validation errors without disabling the add controls', () => {
    const html = renderToStaticMarkup(
      <FeatureTreeEditor template="general-3d" value={JSON.stringify(generalWith([]))} onChange={() => {}} />,
    );
    expect(html).toContain('data-testid="cad-structured-error"');
    expect(html).toContain('Validation:');
    expect(html).toContain('1 to 24 features');
    expect(html).toContain('No features yet');
    expect(html).toContain('data-testid="cad-feature-add"');
    const select = html.match(/<select[^>]*data-testid="cad-feature-add-type"[^>]*>([\s\S]*?)<\/select>/)?.[1] ?? '';
    expect(select).toContain('Box');
    expect(select).toContain('Cylinder');
    expect(select).not.toContain('Hole');
  });

  it('renders the assembly name, component summary, and editable mate rows', () => {
    const html = renderToStaticMarkup(
      <FeatureTreeEditor
        template="assembly-3d"
        value={JSON.stringify(SAMPLE_ASSEMBLY_PARAMETERS)}
        onChange={() => {}}
      />,
    );
    expect(html).toContain('Assembly component and mate editor');
    expect(html).toContain('data-testid="cad-assembly-name"');
    expect(html).toContain('left-right-pair');
    expect(html).toContain('data-testid="cad-assembly-component-0"');
    expect(html).toContain('data-testid="cad-assembly-component-name-1"');
    expect(html).toContain('1 feature');
    expect(html).toContain('data-testid="cad-assembly-mate-0"');
    expect(html).toContain('data-testid="cad-mate-type-0"');
    expect(html).toContain('Coincident · points meet');
    expect(html).toContain('Distance · offset along axis');
    expect(html).toContain('Angle · rotate relative to target');
    expect(html).toContain('data-testid="cad-mate-0-component-point-x"');
    expect(html).toContain('data-testid="cad-mate-0-target-point-z"');
    expect(html).toContain('data-testid="cad-mate-add"');
    expect(html).toContain('data-testid="cad-mate-remove-0"');
    expect(html).not.toContain('data-testid="cad-structured-error"');
  });

  it('renders editable axis and angle controls for angle mates', () => {
    const angleAssembly = {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'z', angle_deg: 90 }],
    };
    const html = renderToStaticMarkup(
      <FeatureTreeEditor
        template="assembly-3d"
        value={JSON.stringify(angleAssembly)}
        onChange={() => {}}
      />,
    );
    expect(html).toContain('data-testid="cad-mate-0-angle-axis"');
    expect(html).toContain('data-testid="cad-mate-0-angle"');
    expect(html).toContain('Rotation axis (target frame)');
    expect(html).toContain('Angle (deg)');
    expect(html).toContain('value="90"');
    expect(html).not.toContain('data-testid="cad-mate-0-component-point-x"');
    expect(html).not.toContain('data-testid="cad-structured-error"');
  });

  it('shows mate JSON fallback and parse errors for malformed assembly JSON', () => {
    const malformed = renderToStaticMarkup(
      <FeatureTreeEditor template="assembly-3d" value="{broken" onChange={() => {}} />,
    );
    expect(malformed).toContain('data-testid="cad-structured-error"');
    expect(malformed).not.toContain('data-testid="cad-mate-add"');
  });
});
