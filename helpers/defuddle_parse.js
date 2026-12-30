// defuddle_parse.js — parse a page that defuddle fetched itself with the defuddle package's own
// library, as `defuddle parse <url>` would: with the page's address, which its site rules
// (extractors) and its links go by (the command line reads HTML from stdin without one).
//
//     node defuddle_parse.js DIST URL < page.html
//
// DIST: the installed package's dist/ folder. Prints the result as JSON (the fields defuddle.py reads).
const [dist, url] = process.argv.slice(2);
const { Defuddle } = require(dist + '/node');
const { parseLinkedomHTML } = require(dist + '/utils/linkedom-compat');
let page = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', c => page += c).on('end', async () => {
  const r = await Defuddle(parseLinkedomHTML(page), url, { markdown: true, separateMarkdown: true });
  const keys = ['content', 'title', 'description', 'domain', 'favicon', 'image', 'language', 'metaTags',
                'parseTime', 'published', 'author', 'site', 'schemaOrgData', 'wordCount', 'contentMarkdown'];
  process.stdout.write(JSON.stringify(Object.fromEntries(keys.filter(k => r[k] !== undefined).map(k => [k, r[k]]))));
});
