// Deterministic 2-D linear-elastic plane-stress finite-element check.
//
// This is a small constant-strain-triangle (CST) solver for a cantilever strip.
// It is a real numerical solution of the plane-stress equations, not a fitted
// formula, and it is validated against Euler-Bernoulli beam theory for slender
// strips. It is a simplified engineering check only: it does not model holes,
// fillets, fixtures, 3-D bending, contact, plasticity, buckling, or dynamics,
// and it is not certified FEA or a design approval.

import type { CadPartDesign } from './cadPartDesign';
import { BRACKET_DEFAULT_MM } from './cadJobRequest';

export const FEA_PLATE_SCHEMA = 'aeroforge.fea-plate.v1' as const;
export const FEA_BEAM_THEORY_TOLERANCE_PERCENT = 5;
export const FEA_DEFAULT_MESH = { elementsX: 48, elementsY: 8 } as const;

export interface FeaPlateInput {
  lengthMm: number;
  heightMm: number;
  thicknessMm: number;
  elasticModulusMpa: number;
  poissonRatio: number;
  loadN: number;
  elementsX: number;
  elementsY: number;
}

export interface FeaPlateResult {
  schema: typeof FEA_PLATE_SCHEMA;
  input: FeaPlateInput;
  tipDeflectionMm: number;
  beamTheoryDeflectionMm: number;
  relativeErrorPercent: number;
  agreesWithinTolerance: boolean;
  maxDisplacementMm: number;
  maxVonMisesMpa: number;
  mesh: { nodes: number; elements: number; dof: number };
  assumptions: string[];
}

export interface FeaStripDimensions {
  lengthMm: number;
  heightMm: number;
  thicknessMm: number;
  source: 'saved-cad-part' | 'default-part';
  note: string;
}

export const FEA_ASSUMPTIONS: readonly string[] = [
  'Linear elastic, small-deformation plane-stress model.',
  '2-D cantilever strip idealization; holes, fillets, fixtures, and 3-D bending are not modelled.',
  'Load is a uniform transverse shear at the free end, not a distributed pressure.',
  'Result is a simplified engineering check, not a certified FEA or design approval.',
];

const MIN = {
  lengthMm: 10,
  heightMm: 2,
  thicknessMm: 0.5,
  elasticModulusMpa: 100,
  poissonRatio: 0,
  loadN: 0,
  elementsX: 2,
  elementsY: 2,
};

const MAX = {
  lengthMm: 4000,
  heightMm: 2000,
  thicknessMm: 500,
  elasticModulusMpa: 1_000_000,
  poissonRatio: 0.49,
  loadN: 10_000_000,
  elementsX: 48,
  elementsY: 12,
};

function requireFiniteNumber(value: unknown, name: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(`${name} must be a finite number.`);
  }
  return value;
}

function requireRange(value: number, name: string, min: number, max: number): void {
  if (!(value >= min && value <= max)) {
    throw new Error(`${name} must be between ${min} and ${max}.`);
  }
}

function requirePositive(value: number, name: string): void {
  if (!(value > 0)) {
    throw new Error(`${name} must be greater than zero.`);
  }
}

function requireIntegerInRange(value: number, name: string, min: number, max: number): void {
  if (!Number.isInteger(value)) {
    throw new Error(`${name} must be an integer.`);
  }
  requireRange(value, name, min, max);
}

export function validateFeaPlateInput(input: FeaPlateInput): FeaPlateInput {
  if (typeof input !== 'object' || input === null) {
    throw new Error('FEA input must be an object.');
  }
  const lengthMm = requireFiniteNumber(input.lengthMm, 'Length');
  const heightMm = requireFiniteNumber(input.heightMm, 'Height');
  const thicknessMm = requireFiniteNumber(input.thicknessMm, 'Thickness');
  const elasticModulusMpa = requireFiniteNumber(input.elasticModulusMpa, 'Elastic modulus');
  const poissonRatio = requireFiniteNumber(input.poissonRatio, 'Poisson ratio');
  const loadN = requireFiniteNumber(input.loadN, 'Load');
  const elementsX = requireFiniteNumber(input.elementsX, 'Mesh columns');
  const elementsY = requireFiniteNumber(input.elementsY, 'Mesh rows');

  requireRange(lengthMm, 'Length (mm)', MIN.lengthMm, MAX.lengthMm);
  requireRange(heightMm, 'Height (mm)', MIN.heightMm, MAX.heightMm);
  requireRange(thicknessMm, 'Thickness (mm)', MIN.thicknessMm, MAX.thicknessMm);
  requireRange(elasticModulusMpa, 'Elastic modulus (MPa)', MIN.elasticModulusMpa, MAX.elasticModulusMpa);
  requireRange(poissonRatio, 'Poisson ratio', MIN.poissonRatio, MAX.poissonRatio);
  requirePositive(loadN, 'Load (N)');
  requireRange(loadN, 'Load (N)', MIN.loadN, MAX.loadN);
  requireIntegerInRange(elementsX, 'Mesh columns', MIN.elementsX, MAX.elementsX);
  requireIntegerInRange(elementsY, 'Mesh rows', MIN.elementsY, MAX.elementsY);

  return {
    lengthMm,
    heightMm,
    thicknessMm,
    elasticModulusMpa,
    poissonRatio,
    loadN,
    elementsX,
    elementsY,
  };
}

interface MeshNode {
  x: number;
  y: number;
}

interface TriangleElement {
  nodes: [number, number, number];
  area: number;
  b: Float64Array; // 3 x 6 strain-displacement matrix (row-major)
}

function buildMesh(
  lengthMm: number,
  heightMm: number,
  elementsX: number,
  elementsY: number,
): { nodes: MeshNode[]; elements: TriangleElement[]; cols: number; rows: number } {
  const cols = elementsX + 1;
  const rows = elementsY + 1;
  const nodes: MeshNode[] = [];
  for (let j = 0; j < rows; j += 1) {
    const y = (heightMm * j) / elementsY;
    for (let i = 0; i < cols; i += 1) {
      const x = (lengthMm * i) / elementsX;
      nodes.push({ x, y });
    }
  }
  const nodeAt = (i: number, j: number) => j * cols + i;
  const makeElement = (n1: number, n2: number, n3: number): TriangleElement => {
    const a = nodes[n1];
    const b = nodes[n2];
    const c = nodes[n3];
    const twiceArea = (b.x - a.x) * (c.y - a.y) - (c.x - a.x) * (b.y - a.y);
    const area = Math.abs(twiceArea) / 2;
    if (!(area > 0)) throw new Error('FEA mesh contains a degenerate triangle.');
    // All elements are generated in counter-clockwise order, so twiceArea > 0.
    const sign = twiceArea > 0 ? 1 : -1;
    const b1 = (b.y - c.y) * sign;
    const b2 = (c.y - a.y) * sign;
    const b3 = (a.y - b.y) * sign;
    const c1 = (c.x - b.x) * sign;
    const c2 = (a.x - c.x) * sign;
    const c3 = (b.x - a.x) * sign;
    const scale = 1 / (2 * area);
    const B = new Float64Array(18);
    // Row 0: d/dx
    B[0] = b1 * scale;
    B[2] = b2 * scale;
    B[4] = b3 * scale;
    // Row 1: d/dy
    B[7] = c1 * scale;
    B[9] = c2 * scale;
    B[11] = c3 * scale;
    // Row 2: shear
    B[12] = c1 * scale;
    B[13] = b1 * scale;
    B[14] = c2 * scale;
    B[15] = b2 * scale;
    B[16] = c3 * scale;
    B[17] = b3 * scale;
    return { nodes: [n1, n2, n3], area, b: B };
  };

  const elements: TriangleElement[] = [];
  for (let j = 0; j < elementsY; j += 1) {
    for (let i = 0; i < elementsX; i += 1) {
      const n00 = nodeAt(i, j);
      const n10 = nodeAt(i + 1, j);
      const n11 = nodeAt(i + 1, j + 1);
      const n01 = nodeAt(i, j + 1);
      elements.push(makeElement(n00, n10, n11));
      elements.push(makeElement(n00, n11, n01));
    }
  }
  return { nodes, elements, cols, rows };
}

function planeStressMatrix(elasticModulusMpa: number, poissonRatio: number): Float64Array {
  const factor = elasticModulusMpa / (1 - poissonRatio * poissonRatio);
  const D = new Float64Array(9);
  D[0] = factor;
  D[1] = factor * poissonRatio;
  D[3] = factor * poissonRatio;
  D[4] = factor;
  D[8] = factor * ((1 - poissonRatio) / 2);
  return D;
}

function solveLinearSystem(matrix: Float64Array, rhs: Float64Array, size: number): Float64Array {
  let maxAbs = 0;
  for (let index = 0; index < matrix.length; index += 1) {
    const value = Math.abs(matrix[index]);
    if (value > maxAbs) maxAbs = value;
  }
  if (!(maxAbs > 0)) throw new Error('FEA stiffness matrix is empty or singular.');
  const threshold = maxAbs * 1e-13;
  const A = matrix;
  const f = rhs;
  for (let k = 0; k < size; k += 1) {
    let pivot = k;
    let pivotValue = Math.abs(A[k * size + k]);
    for (let row = k + 1; row < size; row += 1) {
      const candidate = Math.abs(A[row * size + k]);
      if (candidate > pivotValue) {
        pivotValue = candidate;
        pivot = row;
      }
    }
    if (!(pivotValue > threshold) || !Number.isFinite(pivotValue)) {
      throw new Error('FEA stiffness matrix is singular; check constraints and mesh.');
    }
    if (pivot !== k) {
      for (let col = k; col < size; col += 1) {
        const temp = A[k * size + col];
        A[k * size + col] = A[pivot * size + col];
        A[pivot * size + col] = temp;
      }
      const tempF = f[k];
      f[k] = f[pivot];
      f[pivot] = tempF;
    }
    const diagonal = A[k * size + k];
    for (let row = k + 1; row < size; row += 1) {
      const entry = A[row * size + k];
      if (entry === 0) continue;
      const factor = entry / diagonal;
      A[row * size + k] = 0;
      for (let col = k + 1; col < size; col += 1) {
        A[row * size + col] -= factor * A[k * size + col];
      }
      f[row] -= factor * f[k];
    }
  }
  const solution = new Float64Array(size);
  for (let row = size - 1; row >= 0; row -= 1) {
    let sum = f[row];
    for (let col = row + 1; col < size; col += 1) {
      sum -= A[row * size + col] * solution[col];
    }
    solution[row] = sum / A[row * size + row];
  }
  for (let index = 0; index < size; index += 1) {
    if (!Number.isFinite(solution[index])) {
      throw new Error('FEA solver produced a non-finite displacement.');
    }
  }
  return solution;
}

/**
 * Solve the plane-stress cantilever strip and compare the free-end deflection
 * with Euler-Bernoulli beam theory. Units are mm, N, MPa.
 */
export function solveCantileverPlate(rawInput: FeaPlateInput): FeaPlateResult {
  const input = validateFeaPlateInput(rawInput);
  const { lengthMm, heightMm, thicknessMm, elasticModulusMpa, poissonRatio, loadN } = input;
  const { nodes, elements, cols, rows } = buildMesh(
    lengthMm,
    heightMm,
    input.elementsX,
    input.elementsY,
  );
  const nodeCount = nodes.length;
  const totalDof = nodeCount * 2;
  const freeIndex = new Int32Array(totalDof).fill(-1);
  let freeCount = 0;
  for (let node = 0; node < nodeCount; node += 1) {
    const column = node % cols;
    const uDof = node * 2;
    const vDof = uDof + 1;
    if (column === 0) {
      // Fixed edge (x = 0): both displacement components are zero.
      continue;
    }
    freeIndex[uDof] = freeCount;
    freeCount += 1;
    freeIndex[vDof] = freeCount;
    freeCount += 1;
  }
  if (freeCount === 0) throw new Error('FEA model has no free degrees of freedom.');

  const D = planeStressMatrix(elasticModulusMpa, poissonRatio);
  const stiffness = new Float64Array(freeCount * freeCount);

  for (const element of elements) {
    const localDofs = new Array<number>(6);
    for (let corner = 0; corner < 3; corner += 1) {
      const node = element.nodes[corner];
      localDofs[corner * 2] = node * 2;
      localDofs[corner * 2 + 1] = node * 2 + 1;
    }
    const B = element.b;
    const area = element.area;
    // Compute D * B (3 x 6), then B^T * (D * B).
    const DB = new Float64Array(18);
    for (let row = 0; row < 3; row += 1) {
      for (let col = 0; col < 6; col += 1) {
        let sum = 0;
        for (let k = 0; k < 3; k += 1) {
          sum += D[row * 3 + k] * B[k * 6 + col];
        }
        DB[row * 6 + col] = sum;
      }
    }
    const scale = thicknessMm * area;
    for (let row = 0; row < 6; row += 1) {
      const globalRow = freeIndex[localDofs[row]];
      if (globalRow < 0) continue;
      for (let col = 0; col < 6; col += 1) {
        const globalCol = freeIndex[localDofs[col]];
        if (globalCol < 0) continue;
        let value = 0;
        for (let k = 0; k < 3; k += 1) {
          value += B[k * 6 + row] * DB[k * 6 + col];
        }
        stiffness[globalRow * freeCount + globalCol] += value * scale;
      }
    }
  }

  const rhs = new Float64Array(freeCount);
  const rightNodes = rows;
  const nodalLoad = loadN / rightNodes;
  for (let j = 0; j < rows; j += 1) {
    const node = j * cols + (cols - 1);
    const vIndex = freeIndex[node * 2 + 1];
    if (vIndex >= 0) rhs[vIndex] -= nodalLoad;
  }
  const freeSolution = solveLinearSystem(stiffness, rhs, freeCount);

  const ux = new Float64Array(nodeCount);
  const uy = new Float64Array(nodeCount);
  let maxDisplacementMm = 0;
  for (let node = 0; node < nodeCount; node += 1) {
    const uIndex = freeIndex[node * 2];
    const vIndex = freeIndex[node * 2 + 1];
    ux[node] = uIndex >= 0 ? freeSolution[uIndex] : 0;
    uy[node] = vIndex >= 0 ? freeSolution[vIndex] : 0;
    const magnitude = Math.hypot(ux[node], uy[node]);
    if (magnitude > maxDisplacementMm) maxDisplacementMm = magnitude;
  }

  // Von Mises stress per CST element (plane stress).
  let maxVonMisesMpa = 0;
  for (const element of elements) {
    const localU = new Float64Array(6);
    for (let corner = 0; corner < 3; corner += 1) {
      const node = element.nodes[corner];
      localU[corner * 2] = ux[node];
      localU[corner * 2 + 1] = uy[node];
    }
    const strain = new Float64Array(3);
    for (let row = 0; row < 3; row += 1) {
      let sum = 0;
      for (let col = 0; col < 6; col += 1) {
        sum += element.b[row * 6 + col] * localU[col];
      }
      strain[row] = sum;
    }
    const sx = D[0] * strain[0] + D[1] * strain[1];
    const sy = D[3] * strain[0] + D[4] * strain[1];
    const txy = D[8] * strain[2];
    const vonMises = Math.sqrt(Math.max(0, sx * sx - sx * sy + sy * sy + 3 * txy * txy));
    if (vonMises > maxVonMisesMpa) maxVonMisesMpa = vonMises;
  }

  // Free-end centre node deflection (transverse component).
  const centerRow = Math.floor(rows / 2);
  const tipNode = centerRow * cols + (cols - 1);
  const tipDeflectionMm = Math.abs(uy[tipNode]);

  const secondMoment = (thicknessMm * heightMm * heightMm * heightMm) / 12;
  const beamTheoryDeflectionMm =
    (loadN * lengthMm * lengthMm * lengthMm) / (3 * elasticModulusMpa * secondMoment);
  const relativeErrorPercent =
    (Math.abs(tipDeflectionMm - beamTheoryDeflectionMm) / beamTheoryDeflectionMm) * 100;

  return {
    schema: FEA_PLATE_SCHEMA,
    input: { ...input },
    tipDeflectionMm,
    beamTheoryDeflectionMm,
    relativeErrorPercent,
    agreesWithinTolerance: relativeErrorPercent <= FEA_BEAM_THEORY_TOLERANCE_PERCENT,
    maxDisplacementMm,
    maxVonMisesMpa,
    mesh: { nodes: nodeCount, elements: elements.length, dof: freeCount },
    assumptions: [...FEA_ASSUMPTIONS],
  };
}

/**
 * Derive strip dimensions from a saved CAD part. The mounting bracket maps to
 * length × width × thickness with holes and fillets ignored; the wedge uses a
 * fixed 4000 × 1000 mm strip with an assumed 6 mm thickness.
 */
export function feaStripFromDesign(design: CadPartDesign | null): FeaStripDimensions {
  if (design && design.template === 'mounting-bracket-3d') {
    return {
      lengthMm: design.bracket.lengthMm,
      heightMm: design.bracket.widthMm,
      thicknessMm: design.bracket.thicknessMm,
      source: 'saved-cad-part',
      note: 'Simplified strip from saved mounting-bracket-3d parameters (holes and corner fillets ignored).',
    };
  }
  if (design && design.template === 'wedge-2d') {
    return {
      lengthMm: 4000,
      heightMm: 1000,
      thicknessMm: 6,
      source: 'saved-cad-part',
      note: 'Saved wedge-2d outline approximated as a 4000 × 1000 × 6 mm strip; thickness is an assumed default.',
    };
  }
  return {
    lengthMm: BRACKET_DEFAULT_MM.lengthMm,
    heightMm: BRACKET_DEFAULT_MM.widthMm,
    thicknessMm: BRACKET_DEFAULT_MM.thicknessMm,
    source: 'default-part',
    note: 'Using default mounting bracket dimensions (no saved CAD part yet).',
  };
}
