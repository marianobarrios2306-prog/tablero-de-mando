/* Saca los datos del monitor (<carpeta>/monitor_vivo.html, copia fiel del artefacto) a <carpeta>/monitor_datos.json.
   Solo evalúa los literales de datos, no el resto de la página. */
const fs = require('fs'), vm = require('vm'), path = require('path');
const dir = process.argv[2], h = fs.readFileSync(path.join(dir, 'monitor_vivo.html'), 'utf8');
const lit = (n) => { const m = new RegExp('^const ' + n + ' = ', 'm').exec(h); if (!m) throw new Error('falta ' + n);
  const a = m.index + m[0].length, cierre = h[a] === '[' ? ']' : '}', re = /[\]}];/g; re.lastIndex = a;
  for (let x; (x = re.exec(h));) { if (h[x.index] !== cierre) continue; try { return vm.runInNewContext('(' + h.slice(a, x.index + 1) + ')', {}, { timeout: 2000 }); } catch (e) { if (x.index - a > 60000) throw e; } }
  throw new Error('sin cierre ' + n); };
const d = Object.fromEntries(['CORTE', 'ENCUESTAS', 'SERIES', 'SEMANAS'].map((n) => [n, lit(n)]));
fs.writeFileSync(path.join(dir, 'monitor_datos.json'), JSON.stringify(d, null, 1));
console.log(d.CORTE.datos, d.ENCUESTAS.length, 'encuestas', d.SEMANAS.length, 'semanas, última', d.SEMANAS.at(-1).corte, 'atlas', d.SERIES.atlas.meses.length);
