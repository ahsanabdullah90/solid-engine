// The built page must ask no other site for a script, a style, a font or a picture: the app works
// without the internet and says nothing to anyone by opening.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const OUTSIDE = /^\s*(?:https?:)?\/\//i;
// Tags that make the browser fetch something by itself. A link the person clicks is not one.
const FETCHING = /<(?:script|link|img|source|video|audio|iframe|embed|object|image|use)\b[^>]*>/gi;
const ADDRESS = /\b(?:src|href|srcset|poster|data)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi;
const IN_CSS = /(?:url\(\s*|@import\s+)(?:"([^"]*)"|'([^']*)'|([^)\s;]+))/gi;

const value = (match) => match[1] ?? match[2] ?? match[3] ?? '';

/** Outside addresses a stylesheet, or a style inside a page, would fetch. */
export function outsideInCss(css) {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '');
  return [...text.matchAll(IN_CSS)].map(value).filter((address) => OUTSIDE.test(address));
}

/** Outside addresses a page would fetch. */
export function outsideInHtml(html) {
  const text = html.replace(/<!--[\s\S]*?-->/g, '');
  const tags = [...text.matchAll(FETCHING)].map((match) => match[0]);
  const addresses = tags
    .flatMap((tag) => [...tag.matchAll(ADDRESS)].map(value))
    .flatMap((list) => list.split(','));
  return [...addresses.filter((address) => OUTSIDE.test(address)), ...outsideInCss(text)];
}

function files(folder) {
  return readdirSync(folder, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory() ? files(join(folder, entry.name)) : [join(folder, entry.name)],
  );
}

function check(dist) {
  const found = [];
  for (const file of files(dist)) {
    const kind = file.endsWith('.html') ? outsideInHtml : file.endsWith('.css') ? outsideInCss : null;
    if (kind) found.push(...kind(readFileSync(file, 'utf8')).map((address) => `${file}: ${address}`));
  }
  if (found.length) {
    console.error(`The built screens would ask other sites for files:\n${found.join('\n')}`);
    process.exit(1);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) check('dist');
