"""Copia el corte de la semana del Monitor de Imagen al tablero. Lo corre los lunes una tarea programada de Claude en la nube.
Claude lee antes el artefacto completo (read_artifact, todas las partes); este programa toma esa lectura, controla, arma el PDF
y sube seguimientos.json e informe/monitor-imagen.pdf a una rama claude/imagen-*. La publica el flujo publicar-imagen.yml.
Uso: python3 actualizar/imagen_nube.py <versión leída> [--sin-subir]
Termina con SUBIDO, YA ESTABA, EN ESPERA (el monitor no tiene el corte de la semana) o ERROR (no sube nada)."""
import datetime as dt, glob, json, os, re, statistics as st, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
HOY = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).date()

def textos(x):
    if isinstance(x, str): yield x
    elif isinstance(x, dict):
        for v in x.values(): yield from textos(v)
    elif isinstance(x, list):
        for v in x: yield from textos(v)

def lecturas(ver):
    """Textos devueltos por read_artifact para esa versión: en la conversación o, si eran largos, en tool-results."""
    base = Path.home() / ".claude" / "projects"
    for f in sorted(base.rglob("*"), key=lambda f: f.stat().st_mtime, reverse=True):
        if not f.is_file() or f.suffix not in (".jsonl", ".txt", ".json"): continue
        t = f.read_text(encoding="utf-8", errors="replace")
        if ver + "#part" not in t: continue
        if f.suffix == ".jsonl":
            for l in t.splitlines():
                if ver in l and "untrusted-document" in l:
                    try: d = json.loads(l)
                    except ValueError: continue
                    if d.get("type") == "user": yield "\n".join(textos(d.get("message")))
        else:
            try: yield "\n".join(textos(json.loads(t)))
            except ValueError: yield t

def pagina(ver):
    P = {}
    for t in lecturas(ver):
        i = re.search(r"\n?<(untrusted-document-[0-9a-f]+)>(?=[^\n]*\n)(?!index\.html|Monitor)", t)
        cab = t[:i.start()] if i else ""
        if not i or ver not in cab: continue
        fin = t.find(f"</{i.group(1)}>", i.end())
        if fin < 0: continue
        o, n = re.search(r'[,{]"offset":(\d+)', cab), re.search(r'"next_offset":(\d+)', cab)
        P[int(o.group(1)) if o else 1] = (int(n.group(1)) if n else None, t[i.end():fin])
    h, k = "", 1
    while k:
        if k not in P: raise RuntimeError(f"falta leer el monitor desde la línea {k} (leídas: {sorted(P)})")
        k, parte = P[k]; h += parte
    if not h.startswith("<!doctype html>") or not h.rstrip().endswith("</html>"): raise RuntimeError("la lectura del monitor no está completa")
    return h

def fecha(c):
    d, m = map(int, c.split("/")); f = dt.date(HOY.year, m, d)
    return f if f <= HOY + dt.timedelta(days=2) else dt.date(HOY.year - 1, m, d)

def controlar(mon):
    u = mon["SEMANAS"][-1]
    for q in "km":
        E = [e[q] for e in mon["ENCUESTAS"] if e.get(q)]
        if len(E) < 5 or abs(len(E) - u[q]["c"]) > 1: raise RuntimeError(f"{q}: {len(E)} encuestas y el registro dice {u[q]['c']}")
        for z in "pn":
            v = [e[z] for e in E]
            if any(abs(a - b) > 0.11 for a, b in zip((min(v), max(v)), u[q][z])) or not 0 < min(v) <= max(v) < 100:
                raise RuntimeError(f"{q}: el rango {min(v)}-{max(v)} no coincide con el registro {u[q][z]}")

def datos(mon, paginas):
    """Mismo cálculo que extraer_seguimientos.py: cambia solo «imagen» y «seguimiento»; el resto del archivo queda igual."""
    f = RAIZ / "seguimientos.json"; out = json.loads(f.read_text(encoding="utf-8"))
    par = lambda x: [x["p"], x["n"]] if x else None
    enc = [{"c": e["c"], "k": par(e.get("k")), "m": par(e.get("m"))} for e in mon["ENCUESTAS"]]
    med = lambda xs, i: int(st.median([x[i] for x in xs]) * 10 + 0.5 + 1e-9) / 10
    ambos = [e for e in enc if e["k"] and e["m"]]
    def uno(q):
        X = [e[q] for e in enc if e[q]]
        return {"pos": med(X, 0), "neg": med(X, 1), "rango_neg": [min(x[1] for x in X), max(x[1] for x in X)], "n": len(X)}
    im = {"corte": mon["CORTE"]["datos"], "n": len(enc), "kicillof": uno("k"), "milei": uno("m"),
          "mano": sorted([{"c": e["c"], "k": e["k"][1], "m": e["m"][1]} for e in ambos], key=lambda x: x["k"] - x["m"]),
          "k_menos_rechazo": sum(1 for e in ambos if e["k"][1] < e["m"][1])}
    M = {s["corte"]: s.get("med") for s in out["seguimiento"]["semanas"]}
    u = mon["SEMANAS"][-1]["corte"]
    M[u] = {q: {"p": im[n]["pos"], "n": im[n]["neg"], "c": im[n]["n"]} for q, n in (("k", "kicillof"), ("m", "milei"))}
    out["imagen"] = im
    out["seguimiento"] = {"semanas": [{**w, "med": M.get(w["corte"])} for w in mon["SEMANAS"]],
                          "informe": {"corte": u, "paginas": paginas, "url": "informe/monitor-imagen.pdf"}}
    f.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return im

AUTO = """<script>(async()=>{try{const d=await buildPdf(), b=d.output('blob');
await fetch('/pdf',{method:'POST',headers:{'X-Corte':SEMANAS[SEMANAS.length-1].corte,'X-Paginas':String(d.getNumberOfPages())},body:b});}
catch(e){await fetch('/error',{method:'POST',body:String(e&&e.stack||e)});}})()</script>"""

def pdf(h, corte):
    """Arma el informe con el mismo código que usa el botón del monitor. El generador (jsPDF) va incluido en actualizar/lib."""
    h = re.sub(r'<script src="[^"]*(jspdf[^"/]*\.js)"></script>', r'<script src="/lib/\1"></script>', h)
    h = re.sub(r'<link [^>]*fonts\.g[^>]*>', "", h).replace("</body>", AUTO + "</body>")
    R, listo = {}, threading.Event()
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            lib = AQUI / "lib" / Path(self.path).name
            b = h.encode() if self.path == "/" else lib.read_bytes() if self.path.startswith("/lib/") and lib.is_file() else None
            self.send_response(200 if b else 404); self.send_header("Content-Type", "text/html; charset=utf-8" if self.path == "/" else "text/javascript"); self.end_headers()
            if b: self.wfile.write(b)
        def do_POST(self):
            b = self.rfile.read(int(self.headers["Content-Length"])); self.send_response(204); self.end_headers()
            if self.path == "/pdf": R.update(pdf=b, corte=self.headers["X-Corte"], paginas=int(self.headers["X-Paginas"]))
            else: R["error"] = b.decode(errors="replace")[:300]
            listo.set()
        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    chrome = os.environ.get("CHROME") or next((c for c in sorted(glob.glob("/opt/pw-browsers/chromium*/chrome-linux*/chrome")) + ["/usr/bin/google-chrome", "/opt/pw-browsers/chromium"] if os.path.isfile(c)), None)
    if not chrome: raise RuntimeError("no encontré Chrome")
    modo = [] if os.environ.get("CON_VENTANA") else ["--headless=new", "--no-sandbox", "--disable-gpu"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as perfil:
        p = subprocess.Popen([chrome, *modo, "--no-first-run", f"--user-data-dir={perfil}", f"http://127.0.0.1:{srv.server_port}/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try: ok = listo.wait(90)
        finally: p.terminate(); p.wait(15); srv.shutdown()
    if not ok or "pdf" not in R: raise RuntimeError("no se pudo armar el PDF: " + R.get("error", "Chrome no respondió"))
    if R["corte"] != corte or R["paginas"] < 4 or len(R["pdf"]) < 50000 or not R["pdf"].startswith(b"%PDF"): raise RuntimeError("el PDF no cierra")
    b = R["pdf"]
    try:
        import fitz
        b = fitz.open(stream=b, filetype="pdf").tobytes(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True)
    except ImportError: pass
    (RAIZ / "informe" / "monitor-imagen.pdf").write_bytes(b)
    return R["paginas"]

def git(*a):
    r = subprocess.run(["git", "-C", str(RAIZ), *a], capture_output=True, text=True, encoding="utf-8")
    if r.returncode: raise RuntimeError(f"git {a[0]}: {r.stderr.strip()[-400:]}")
    return r.stdout

def main():
    ver, subir = sys.argv[1].split("#")[0], "--sin-subir" not in sys.argv
    F = ["seguimientos.json", "informe/monitor-imagen.pdf"]
    try:
        h = pagina(ver)
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "monitor_vivo.html").write_text(h, encoding="utf-8", newline="")
            r = subprocess.run(["node", str(AQUI / "leer_monitor.js"), t], capture_output=True, text=True, encoding="utf-8")
            if r.returncode: raise RuntimeError("no pude leer los datos del monitor: " + r.stderr[-300:])
            mon = json.loads((Path(t) / "monitor_datos.json").read_text(encoding="utf-8"))
        corte = mon["SEMANAS"][-1]["corte"]
        if fecha(corte) < HOY - dt.timedelta(days=HOY.weekday()): print(f"EN ESPERA: el monitor sigue en el corte {corte}"); return 2
        ant = json.loads((RAIZ / "seguimientos.json").read_text(encoding="utf-8"))["seguimiento"]["semanas"][-1]["corte"]
        if subir and ant == corte and "--forzar" not in sys.argv: print(f"YA ESTABA publicado el corte {corte}"); return 0
        controlar(mon); im = datos(mon, pdf(h, corte))
        for n in ("kicillof", "milei"): print(f"{n}: positiva {im[n]['pos']}, negativa {im[n]['neg']}, {im[n]['n']} encuestas")
        print("Novedades:", mon["SEMANAS"][-1]["nov"])
        if not subir: print(f"LISTO sin subir, corte {corte}"); return 0
        rama = f"claude/imagen-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M}"
        git("checkout", "-q", "-B", rama); git("add", *F)
        git("commit", "-q", "-m", f"Tablero de imagen: corte {corte}", "--", *F); git("push", "origin", f"HEAD:refs/heads/{rama}")
        print(f"SUBIDO corte {corte} en la rama {rama}"); return 0
    except Exception as e:
        subprocess.run(["git", "-C", str(RAIZ), "checkout", "-q", "HEAD", "--", *F]) if subir else None
        print(f"ERROR: {e or type(e).__name__}"); return 1

sys.exit(main())
