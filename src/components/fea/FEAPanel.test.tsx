import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { FEAPanel } from './FEAPanel';

const strip = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('FEAPanel', () => {
  const html = renderToStaticMarkup(<FEAPanel />);
  const text = strip(html);

  it('renders the required controls and defaults', () => {
    for (const testId of [
      'fea-panel',
      'fea-part-source',
      'fea-length',
      'fea-height',
      'fea-thickness',
      'fea-modulus',
      'fea-poisson',
      'fea-load',
      'fea-mesh-x',
      'fea-mesh-y',
      'fea-run',
    ]) {
      expect(html).toContain(`data-testid="${testId}"`);
    }
    expect(html).toMatch(/data-testid="fea-length"[^>]*value="120"/);
    expect(html).toMatch(/data-testid="fea-height"[^>]*value="80"/);
    expect(html).toMatch(/data-testid="fea-thickness"[^>]*value="6"/);
    expect(html).toMatch(/data-testid="fea-modulus"[^>]*value="210000"/);
    expect(html).toMatch(/data-testid="fea-load"[^>]*value="100"/);
    expect(html).not.toContain('data-testid="fea-result"');
    expect(html).not.toContain('data-testid="fea-error"');
  });

  it('states the part source and the simplified FEA limits', () => {
    expect(text).toContain('default mounting bracket dimensions');
    expect(text).toContain('2-D plane-stress strip check');
    expect(text).toContain('not certified FEA');
    expect(text).toContain('ignores holes, fillets, fixtures, 3-D bending');
    expect(text).toContain('Euler-Bernoulli beam theory');
    expect(text).toContain('Run FEA check');
  });
});
