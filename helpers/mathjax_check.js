// mathjax_check.js — used by defuddle (lib/pdf_clean.py).
// JSON list of TeX formulas on stdin -> JSON list: null when it renders, else MathJax's error message
const {mathjax} = require('mathjax-full/js/mathjax.js');
const {TeX} = require('mathjax-full/js/input/tex.js');
const {SVG} = require('mathjax-full/js/output/svg.js');
const {liteAdaptor} = require('mathjax-full/js/adaptors/liteAdaptor.js');
const {RegisterHTMLHandler} = require('mathjax-full/js/handlers/html.js');
const {AllPackages} = require('mathjax-full/js/input/tex/AllPackages.js');
RegisterHTMLHandler(liteAdaptor());
// noundefined/noerrors would draw an unknown command or an error in red instead of reporting it
const packages = AllPackages.filter(p => !['noundefined', 'noerrors'].includes(p));
const doc = mathjax.document('', {InputJax: new TeX({packages, formatError: (jax, err) => { throw err; }}),
                                  OutputJax: new SVG({fontCache: 'none'})});
let input = '';
process.stdin.on('data', d => input += d).on('end', () => {
  process.stdout.write(JSON.stringify(JSON.parse(input).map(tex => {
    try { doc.convert(tex, {display: true}); return null; } catch (e) { return String(e.message || e); }
  })));
});
