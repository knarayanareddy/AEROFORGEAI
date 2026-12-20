import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { parseJobState, parseServerEvent } from './jobContract';

const fixtures = resolve(import.meta.dirname, '..', '..', 'fixtures', 'durable-contract');

describe('durable store contract fixtures', () => {
  it('accepts the mapped job state fixture', () => {
    const fixture = JSON.parse(readFileSync(resolve(fixtures, 'job-state.json'), 'utf8'));
    expect(parseJobState(fixture)).toEqual(fixture);
  });

  it('accepts the mapped event fixture from the SSE shape', () => {
    const fixture = JSON.parse(readFileSync(resolve(fixtures, 'job-event.json'), 'utf8'));
    expect(parseServerEvent({ ...fixture, id: String(fixture.id) }))
      .toEqual({ schema: 1, ...fixture });
  });
});
