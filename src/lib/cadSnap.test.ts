import { describe, expect, it } from 'vitest';
import { applySketchOperation, createSketchState, type CadSketchDocument, type CadSketchState } from './cadSketch';
import { findSnap, type SnapOptions } from './cadSnap';

function applyAll(state: CadSketchState, operations: unknown[]): CadSketchState {
  let current = state;
  for (const operation of operations) {
    const outcome = applySketchOperation(current, operation);
    if (!outcome.ok) throw new Error(`operation failed: ${outcome.error ?? 'unknown'}`);
    current = outcome.state;
  }
  return current;
}

function baseDoc(extra: unknown[] = []): CadSketchDocument {
  let state = createSketchState();
  state = applyAll(state, [
    { op: 'add_line', request_id: 'a1', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } },
    { op: 'add_line', request_id: 'a2', p1: { x: 5, y: -5 }, p2: { x: 5, y: 5 } },
    { op: 'add_circle', request_id: 'a3', center: { x: 20, y: 0 }, radius: 5 },
    { op: 'add_rectangle', request_id: 'a4', origin: { x: 30, y: 0 }, width: 10, height: 6 },
    { op: 'add_arc', request_id: 'a5', center: { x: 50, y: 0 }, radius: 5, startAngleDeg: 0, endAngleDeg: 90 },
    ...extra,
  ]);
  return state.document;
}

const ALL: SnapOptions = { tolerance: 0.6 };

describe('CAD object snap engine', () => {
  it('snaps endpoints and midpoints, with intersections preferred over midpoints', () => {
    const doc = baseDoc();
    const endpoint = findSnap(doc, { x: 0.2, y: 0.1 }, ALL);
    expect(endpoint).toEqual({ point: { x: 0, y: 0 }, kind: 'endpoint', entityIds: ['ent-1'] });

    const crossing = findSnap(doc, { x: 5.1, y: 0.15 }, ALL);
    expect(crossing).not.toBeNull();
    expect(crossing?.kind).toBe('intersection');
    expect(crossing?.point.x).toBeCloseTo(5, 9);
    expect(crossing?.point.y).toBeCloseTo(0, 9);
    expect(crossing?.entityIds).toEqual(['ent-1', 'ent-2']);

    const midpointOnly = findSnap(doc, { x: 5, y: 0.2 }, { tolerance: 0.5, modes: ['midpoint'] });
    expect(midpointOnly).not.toBeNull();
    expect(midpointOnly?.kind).toBe('midpoint');
    expect(midpointOnly?.point.x).toBeCloseTo(5, 9);
    expect(midpointOnly?.point.y).toBeCloseTo(0, 9);
    expect(midpointOnly?.entityIds).toContain('ent-1');
  });

  it('snaps circle and rectangle centers, quadrants, endpoints, and midpoints', () => {
    const doc = baseDoc();
    expect(findSnap(doc, { x: 20.2, y: 0.1 }, { tolerance: 0.5, modes: ['center'] })).toMatchObject({
      point: { x: 20, y: 0 }, kind: 'center', entityIds: ['ent-3'],
    });
    const quadrant = findSnap(doc, { x: 25.2, y: 0.1 }, { tolerance: 0.5, modes: ['quadrant'] });
    expect(quadrant?.kind).toBe('quadrant');
    expect(quadrant?.point.x).toBeCloseTo(25, 6);
    expect(quadrant?.point.y).toBeCloseTo(0, 6);

    const rectCorner = findSnap(doc, { x: 30.1, y: 0.1 }, { tolerance: 0.5, modes: ['endpoint'] });
    expect(rectCorner).toMatchObject({ point: { x: 30, y: 0 }, kind: 'endpoint', entityIds: ['ent-4'] });
    const rectMid = findSnap(doc, { x: 35.1, y: 0.1 }, { tolerance: 0.5, modes: ['midpoint'] });
    expect(rectMid?.kind).toBe('midpoint');
    expect(rectMid?.point.x).toBeCloseTo(35, 6);
    const rectCenter = findSnap(doc, { x: 35.1, y: 3.1 }, { tolerance: 0.5, modes: ['center'] });
    expect(rectCenter).toMatchObject({ point: { x: 35, y: 3 }, kind: 'center', entityIds: ['ent-4'] });
  });

  it('snaps arc endpoints, midpoints, quadrants, centers, and respects the sweep', () => {
    const doc = baseDoc();
    const arcEnd = findSnap(doc, { x: 55.1, y: 0.1 }, { tolerance: 0.5, modes: ['endpoint'] });
    expect(arcEnd?.kind).toBe('endpoint');
    expect(arcEnd?.point.x).toBeCloseTo(55, 6);

    const arcMid = findSnap(doc, { x: 50 + 5 * Math.SQRT1_2, y: 5 * Math.SQRT1_2 + 0.05 }, { tolerance: 0.4, modes: ['midpoint'] });
    expect(arcMid?.kind).toBe('midpoint');
    expect(arcMid?.point.x).toBeCloseTo(50 + 5 * Math.SQRT1_2, 5);
    expect(arcMid?.point.y).toBeCloseTo(5 * Math.SQRT1_2, 5);

    const arcCenter = findSnap(doc, { x: 50.1, y: 0.1 }, { tolerance: 0.5, modes: ['center'] });
    expect(arcCenter).toMatchObject({ point: { x: 50, y: 0 }, kind: 'center', entityIds: ['ent-5'] });

    // (50, -5) is outside the 0..90 degree sweep, so no quadrant snap is offered there.
    expect(findSnap(doc, { x: 50.1, y: -4.9 }, { tolerance: 0.5, modes: ['quadrant'] })).toBeNull();
    const arcTopQuadrant = findSnap(doc, { x: 50.1, y: 4.9 }, { tolerance: 0.5, modes: ['quadrant'] });
    expect(arcTopQuadrant?.kind).toBe('quadrant');
    expect(arcTopQuadrant?.point.x).toBeCloseTo(50, 6);
    expect(arcTopQuadrant?.point.y).toBeCloseTo(5, 6);
  });

  it('finds line-circle and circle-circle intersections', () => {
    let state = createSketchState();
    state = applyAll(state, [
      { op: 'add_line', request_id: 'l1', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } },
      { op: 'add_circle', request_id: 'c1', center: { x: 5, y: 0 }, radius: 2 },
    ]);
    const lineCircle = findSnap(state.document, { x: 3.1, y: 0.1 }, { tolerance: 0.4, modes: ['intersection'] });
    expect(lineCircle).not.toBeNull();
    expect(lineCircle?.kind).toBe('intersection');
    expect(lineCircle?.point.x).toBeCloseTo(3, 6);
    expect(lineCircle?.point.y).toBeCloseTo(0, 6);
    expect(lineCircle?.entityIds).toEqual(['ent-1', 'ent-2']);

    let circleState = createSketchState();
    circleState = applyAll(circleState, [
      { op: 'add_circle', request_id: 'c1', center: { x: 0, y: 0 }, radius: 5 },
      { op: 'add_circle', request_id: 'c2', center: { x: 6, y: 0 }, radius: 5 },
    ]);
    const circleCircle = findSnap(circleState.document, { x: 3.1, y: 3.9 }, { tolerance: 0.4, modes: ['intersection'] });
    expect(circleCircle?.kind).toBe('intersection');
    expect(circleCircle?.point.x).toBeCloseTo(3, 6);
    expect(circleCircle?.point.y).toBeCloseTo(4, 6);
    expect(circleCircle?.entityIds).toEqual(['ent-1', 'ent-2']);
  });

  it('supports nearest snap and ellipse/spline snaps', () => {
    const doc = baseDoc();
    const nearest = findSnap(doc, { x: 2.5, y: 0.25 }, { tolerance: 0.5, modes: ['nearest'] });
    expect(nearest?.kind).toBe('nearest');
    expect(nearest?.point.x).toBeCloseTo(2.5, 6);
    expect(nearest?.point.y).toBeCloseTo(0, 6);
    expect(nearest?.entityIds).toEqual(['ent-1']);

    let state = createSketchState();
    state = applyAll(state, [
      { op: 'add_ellipse', request_id: 'e1', center: { x: 0, y: 0 }, radiusX: 10, radiusY: 4, rotationDeg: 90 },
      { op: 'add_spline', request_id: 's1', points: [{ x: 20, y: 0 }, { x: 30, y: 0 }] },
    ]);
    const ellipseDoc = state.document;
    expect(findSnap(ellipseDoc, { x: 0.1, y: 0.1 }, { tolerance: 0.5, modes: ['center'] })).toMatchObject({
      point: { x: 0, y: 0 }, kind: 'center', entityIds: ['ent-1'],
    });
    const rotatedQuadrant = findSnap(ellipseDoc, { x: 0.1, y: 10.1 }, { tolerance: 0.5, modes: ['quadrant'] });
    expect(rotatedQuadrant?.kind).toBe('quadrant');
    expect(rotatedQuadrant?.point.x).toBeCloseTo(0, 6);
    expect(rotatedQuadrant?.point.y).toBeCloseTo(10, 6);

    const splineEnd = findSnap(ellipseDoc, { x: 20.1, y: 0.1 }, { tolerance: 0.5, modes: ['endpoint'] });
    expect(splineEnd?.kind).toBe('endpoint');
    expect(splineEnd?.point.x).toBeCloseTo(20, 6);
    const splineMid = findSnap(ellipseDoc, { x: 25.1, y: 0.1 }, { tolerance: 0.5, modes: ['midpoint'] });
    expect(splineMid?.kind).toBe('midpoint');
    expect(splineMid?.point.x).toBeCloseTo(25, 4);
    expect(splineMid?.point.y).toBeCloseTo(0, 4);
  });

  it('ignores hidden layers, rejects bad options, and handles empty documents', () => {
    let state = createSketchState();
    state = applyAll(state, [
      { op: 'add_layer', request_id: 'l1', name: 'hidden', visible: false },
      { op: 'add_line', request_id: 'l2', layer: 'hidden', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } },
    ]);
    expect(findSnap(state.document, { x: 0.1, y: 0.1 }, ALL)).toBeNull();
    expect(findSnap(createSketchState().document, { x: 0, y: 0 }, ALL)).toBeNull();
    const doc = baseDoc();
    expect(findSnap(doc, { x: 0, y: 0 }, { tolerance: 0 })).toBeNull();
    expect(findSnap(doc, { x: 0, y: 0 }, { tolerance: Number.NaN })).toBeNull();
    expect(findSnap(doc, { x: 0, y: 0 }, { tolerance: 1, modes: [] })).toBeNull();
    expect(findSnap(doc, { x: 100, y: 100 }, ALL)).toBeNull();
  });
});
