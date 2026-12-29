// @vitest-environment node
/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { outsideInCss, outsideInHtml } from '../../scripts/check-outside.mjs';

describe('the check for outside addresses', () => {
  it('names what a page or a stylesheet would fetch from another site', () => {
    expect(outsideInHtml('<link rel="preconnect" href="https://fonts.gstatic.com">')).toHaveLength(1);
    expect(outsideInHtml("<script src='//cdn.example/x.js'></script>")).toHaveLength(1);
    expect(outsideInHtml('<img srcset="/a.png 1x, https://x.example/b.png 2x">')).toHaveLength(1);
    expect(outsideInHtml('<style>body{background:url(http://x.example/p.png)}</style>')).toHaveLength(1);
    expect(outsideInCss("@import 'https://fonts.googleapis.com/css2';")).toHaveLength(1);
    expect(outsideInCss('@font-face{src:url("https://x.example/f.woff2")}')).toHaveLength(1);
  });

  it('leaves the app own files, pictures in the style itself and links alone', () => {
    expect(outsideInHtml('<script type="module" src="/assets/a.js"></script>')).toEqual([]);
    expect(outsideInHtml('<a href="https://example.org">read more</a>')).toEqual([]);
    expect(outsideInCss('/* https://tailwindcss.com */ a{background:url(data:image/svg+xml;base64,x)}')).toEqual([]);
    expect(outsideInCss('@font-face{src:url(/assets/inter.woff2)}')).toEqual([]);
  });

  it('finds nothing in the page as written', () => {
    expect(outsideInHtml(readFileSync('index.html', 'utf8'))).toEqual([]);
    expect(outsideInCss(readFileSync('src/index.css', 'utf8'))).toEqual([]);
  });
});
