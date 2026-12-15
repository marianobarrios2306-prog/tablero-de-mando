"""Actualiza macro.json y series.json solos, desde fuentes oficiales.

Fuentes: API del BCRA (inflación, reservas, dólar mayorista) y las series de
datos.gob.ar (catálogo SSPM: INDEC, Hacienda, ARCA, SIPA), que se cargan el día
que publica cada organismo. Un indicador se reemplaza solo si llega un período
más nuevo que el que tiene el tablero, y solo si pasa los controles; si no,
queda el dato anterior y el programa termina con error (GitHub avisa por mail).

Los indicadores sin serie oficial legible (deuda, pobreza, Gini, informalidad,
productividad, presión tributaria, reservas netas, cocientes sobre el PBI) se
siguen cargando a mano.

Uso:
  python actualizar_macro.py <carpeta>            actualiza y escribe
  python actualizar_macro.py <carpeta> --prueba   calcula todo y compara con lo cargado, sin escribir
"""
import csv, datetime as dt, io, json, math, pathlib, sys, urllib.request

CATALOGO = "https://infra.datos.gob.ar/catalog/sspm/data.json"
BCRA = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/{}?desde={}&limit=3000"
UA = {"User-Agent": "tablero-de-mando (actualizacion de datos publicos)"}
EXTRA = {"148.3_INIVELNAL_DICI_M_26", "149.1_TL_REGIADO_OCTU_0_16"}  # IPC nivel (detalle) y salarios registrados
MES = ["ene.", "feb.", "mar.", "abr.", "may.", "jun.", "jul.", "ago.", "sept.", "oct.", "nov.", "dic."]
MESC = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"]
MESL = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
POBLACION = {2025: 46.08e6, 2026: 46.47e6, 2027: 46.85e6}  # INDEC, proyecciones de población (total país)
HOY = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).date()


def bajar(url, timeout=120):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def marca(url):
    """Fecha y ETag del archivo en el servidor, para no volver a bajar lo que no cambió."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD"), timeout=30) as r:
            return (r.headers.get("ETag") or "") + "|" + (r.headers.get("Last-Modified") or "")
    except Exception:
        return ""


# ---------- formato, igual que el tablero ----------
def nf(v, d=0):
    s = f"{abs(v):,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("−" if v < 0 and float(s.replace(".", "").replace(",", ".")) != 0 else "") + s


def sg(v, d=1):
    return ("+" if v > 0 else "") + nf(v, d) if round(v, d) != 0 else nf(0, d)


def fl(v):
    return "▲" if v > 0 else "▼" if v < 0 else "="


def per_m(f):
    return f"{MES[f.month - 1]} {f.year % 100:02d}"


def per_q(f):
    q = (f.month - 1) // 3 + 1
    return f"{q}.{'er' if q in (1, 3) else 'º' if q == 2 else 'º'} trim. {f.year % 100:02d}".replace("2.º", "2.º").replace("4.º", "4.º")


def sl_m(f):
    return f"{MESC[f.month - 1]} {f.year % 100:02d}"


def sl_q(f):
    return f"{(f.month - 1) // 3 + 1}T {f.year % 100:02d}"


def fecha(s):
    return dt.date(int(s[:4]), int(s[5:7]), int(s[8:10]) if len(s) >= 10 else 1)


def mover(f, meses):
    m = f.year * 12 + f.month - 1 + meses
    return dt.date(m // 12, m % 12 + 1, 1)


def periodo_de(p):
    """Período de un texto ya cargado ('oct. 26', '2.º trim. 26', 'ago. 26 · SIPA', '3/12 · BCRA')."""
    p = (p or "").split(" · ")[0].split(" – ")[-1].strip()
    if len(p) == 5 and p[1:3] == "T ":  # '2T 26'
        return dt.date(2000 + int(p[3:]), 3 * int(p[0]) - 2, 1)
    for k, m in enumerate(MES):
        if p.startswith(m + " "):
            return dt.date(2000 + int(p.split()[-1]), k + 1, 1)
    if "trim." in p:
        q = int(p[0])
        return dt.date(2000 + int(p.split()[-1]), 3 * q - 2, 1)
    if "/" in p:
        d, m = p.split("/")[:2]
        return dt.date(HOY.year if int(m) <= HOY.month else HOY.year - 1, int(m), int(d))
    return None


# ---------- series ----------
class Serie:
    def __init__(self, pts):
        self.d = {fecha(a): b for a, b in pts}
        self.f = sorted(self.d)

    def __bool__(self):
        return bool(self.f)

    def u(self):
        return self.f[-1]

    def v(self, f):
        return self.d.get(f)

    def var(self, f, meses):
        a, b = self.d.get(f), self.d.get(mover(f, -meses))
        return None if a is None or b in (None, 0) else (a / b - 1) * 100

    def acum(self, f):
        return sum(self.d[x] for x in self.f if x.year == f.year and x <= f)


def series_datos(dir_, pedidos):
    """Baja del catálogo SSPM solo los CSV que cambiaron desde la última vez."""
    ruta = dir_ / "series.json"
    previo = json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else {"series": {}}
    out, mods = dict(previo["series"]), dict(previo.get("mod", {}))
    cat = json.loads(bajar(CATALOGO, 240))
    donde = {}
    for d in cat["dataset"]:
        for di in d.get("distribution", []):
            for f in di.get("field", []):
                if f.get("id") in pedidos:
                    donde[f["id"]] = (di["downloadURL"], f["title"])
    faltan = pedidos - set(donde)
    if faltan:
        print("no están en el catálogo:", ", ".join(sorted(faltan)))
    por_url = {}
    for sid, (url, col) in donde.items():
        por_url.setdefault(url, []).append((sid, col))
    cambio = False
    for url, cols in por_url.items():
        mod = marca(url)
        if mod and mods.get(url) == mod and all(sid in out for sid, _ in cols):
            continue
        try:
            filas = list(csv.DictReader(io.StringIO(bajar(url).decode("utf-8-sig"))))
        except Exception as e:
            print("no se pudo bajar", url, e)
            continue
        tcol = next(k for k in filas[0] if k.lower().startswith("indice_tiempo"))
        for sid, col in cols:
            pts = []
            for r in filas:
                v = (r.get(col) or "").strip()
                if v:
                    try:
                        pts.append([r[tcol][:10], round(float(v), 6)])
                    except ValueError:
                        pass
            if pts and pts != out.get(sid):
                out[sid], cambio = pts, True
                print(f"serie {sid}: hasta {pts[-1][0]}")
        if mods.get(url) != mod:
            mods[url], cambio = mod, True
    return out, mods, cambio


def serie_bcra(var, desde, mensual=False):
    r = json.loads(bajar(BCRA.format(var, desde)))  # las mensuales vienen al último día del mes: se pasan al día 1, como datos.gob.ar
    return Serie([[x["fecha"][:8] + "01" if mensual else x["fecha"], x["valor"]] for x in r["results"][0]["detalle"]])


# ---------- reglas por indicador ----------
def reglas(S, B):
    """Devuelve {nombre: función(item) -> dict con los campos nuevos, o None}."""
    ipc_ia, ipc_m = B.get("ipc_ia"), B.get("ipc_m")

    def real(nom, f):  # variación real i.a., deflactada por el IPC i.a. del mismo mes (BCRA sobre INDEC)
        p = ipc_ia.v(f) if ipc_ia else None
        return None if nom is None or p is None else ((1 + nom / 100) / (1 + p / 100) - 1) * 100

    def crec(sid, sidd, q):
        s, sd = S[sid], S[sidd]
        t = s.u(); lag = 12 if not q else 12
        ia, qq = s.var(t, lag), sd.var(t, 3 if q else 1)
        if ia is None or qq is None:
            return None
        ul = [x for x in s.f if x <= t][-(10 if q else 12):]
        return t, ia, qq, ul

    def pbi_like(item, sid, sidd, q=True):
        r = crec(sid, sidd, q)
        if not r:
            return None
        t, ia, qq, ul = r; s = S[sid]
        unidad = "trim." if q else "mens."
        return dict(per=t, v=f"{sg(ia)} % i.a.", p=(per_q if q else per_m)(t),
                    ch=f"{fl(qq)} {nf(abs(qq), 1)} % {unidad}", c=f"{fl(qq)} {sg(qq)} % {'trimestral' if q else 'mensual'} s.e.",
                    g=int(math.copysign(1, qq)) if qq else 0, s=[round(s.var(x, 12), 1) for x in ul], sl=[(sl_q if q else sl_m)(x) for x in ul],
                    nota=f"Serie: variación i.a. {(sl_q if q else sl_m)(ul[0])} – {(sl_q if q else sl_m)(ul[-1])}. Variación {'trimestral' if q else 'mensual'} desestacionalizada: {sg(qq)} %.")

    def flujo_pesos(item, sid, modo):
        s = S[sid]; t = s.u(); x = s.v(t) * 1e-6; prev = s.v(mover(t, -12))
        ia = s.var(t, 12); ac = s.acum(t) * 1e-6
        ul = s.f[-12:]
        base = dict(per=t, p=per_m(t), s=[round(s.v(f) * 1e-6, 3) for f in ul], sl=[sl_m(f) for f in ul])
        val = f"{'+' if x > 0 and modo == 'saldo' else '−' if x < 0 else ''}$ {nf(abs(x), 2)} bill."
        tramo = f"ene–{MESC[t.month - 1]}" if t.month > 1 else "enero"
        if modo == "saldo":
            comp = f"{fl(ia)} {nf(abs(ia), 0)} % i.a." if prev and prev > 0 and x > 0 else f"{per_m(mover(t, -12))}: {'+' if prev and prev > 0 else ''}$ {nf((prev or 0) * 1e-6, 2)} bill."
            return dict(base, v=val, ch=comp if len(comp) < 16 else "", c=f"{comp} · acum. {tramo} $ {nf(ac, 2)} bill.", g=1 if x > 0 else -1,
                        nota=f"Sector Público Nacional, base caja, en billones. Acumulado {tramo}: $ {nf(ac, 2)} bill.")
        r = real(ia, t)
        if r is None:
            return None
        if modo == "gasto":
            return dict(base, v=val, ch=f"{sg(r)} % real", c=f"{fl(ia)} {nf(abs(ia), 1)} % i.a. · {sg(r)} % real", g=0,
                        nota=f"Variación real: deflactada por el IPC i.a. de {MESL[t.month - 1]} ({nf(ipc_ia.v(t), 1)} %), cálculo propio.")
        return dict(base, v=val, ch=f"{fl(ia)} {nf(abs(ia), 1)} % i.a.", c=f"{fl(ia)} {nf(abs(ia), 1)} % i.a. · {sg(r)} % real", g=int(math.copysign(1, r)) if round(r, 1) else 0,
                    nota=f"Acumulado {tramo}: $ {nf(ac, 2)} bill. Variación real: deflactada por el IPC i.a. de {MESL[t.month - 1]} ({nf(ipc_ia.v(t), 1)} %), cálculo propio.")

    def usd_m(item, sid, modo):
        s = S[sid]; t = s.u(); x = s.v(t); ia = s.var(t, 12); ac = s.acum(t)
        tramo = f"ene–{MESC[t.month - 1]}" if t.month > 1 else "enero"
        if modo == "saldo":
            ul = s.f[-12:]
            return dict(per=t, p=per_m(t), v=f"{'+' if x > 0 else '−' if x < 0 else ''}USD {nf(abs(x), 0)} M", ch="", c=f"{fl(ac)} acum. {tramo} USD {nf(ac, 0)} M",
                        g=int(math.copysign(1, x)) if x else 0, s=[round(s.v(f)) for f in ul], sl=[sl_m(f) for f in ul],
                        nota=f"Serie: saldo mensual {sl_m(ul[0])} – {sl_m(ul[-1])}, en millones.")
        if ia is None:
            return None
        return dict(per=t, p=per_m(t), v=f"USD {nf(x, 0)} M", ch=f"{fl(ia)} {nf(abs(ia), 1)} % i.a.", c=f"{fl(ia)} {nf(abs(ia), 1)} % i.a. · acum. USD {nf(ac, 0)} M",
                    g=(int(math.copysign(1, ia)) if round(ia, 1) else 0) if modo == "expo" else 0)

    def tasa(item, sid, otras=None):
        s = S[sid]; t = s.u(); x = s.v(t) * 100; a = s.v(mover(t, -12))
        r = dict(per=t, p=per_q(t), v=f"{nf(x, 1)} %")
        if otras is None:
            return r
        d = x - a * 100
        ul = s.f[-5:]
        txt = " ".join(f"{k} {nf(S[o].v(t) * 100, 1)} %," for k, o in otras if S[o].v(t) is not None).rstrip(",")
        return dict(r, ch=f"{fl(d)} {nf(abs(d), 1)} p.p.", c=f"{fl(d)} {nf(abs(d), 1)} p.p. i.a.", g=-int(math.copysign(1, d)) if round(d, 1) else 0,
                    s=[round(s.v(f) * 100, 1) for f in ul], sl=[sl_q(f) for f in ul], nota=f"{txt}. Serie {sl_q(ul[0])} – {sl_q(ul[-1])}.")

    def canasta(item):
        s = S["150.1_CSTA_BATAL_0_D_20"]; t = s.u(); mm, ia = s.var(t, 1), s.var(t, 12)
        ul = s.f[-13:]
        return dict(per=t, p=per_m(t), v=f"$ {nf(s.v(t), 0)}", ch=f"{fl(mm)} {nf(abs(mm), 1)} % mens.", c=f"{fl(mm)} {nf(abs(mm), 1)} % mensual · {nf(ia, 1)} % i.a.",
                    g=-int(math.copysign(1, mm)) if round(mm, 1) else 0, s=[round(s.v(f)) for f in ul], sl=[sl_m(f) for f in ul],
                    nota="Canasta básica total, por adulto equivalente (línea de pobreza).")

    def salario(item):
        s, rg = S["149.1_TL_INDIIOS_OCTU_0_21"], S["149.1_TL_REGIADO_OCTU_0_16"]; t = s.u()
        r, rr = real(s.var(t, 12), t), real(rg.var(t, 12), t)
        mm, pm = rg.var(t, 1), ipc_m.v(t) if ipc_m else None
        if None in (r, rr, mm, pm):
            return None
        rm = ((1 + mm / 100) / (1 + pm / 100) - 1) * 100
        ul = [f for f in s.f if real(s.var(f, 12), f) is not None][-12:]
        return dict(per=t, p=per_m(t), v=f"{sg(r)} % i.a.", ch=f"reg. {sg(rr)} %", c=f"registrados {sg(rr)} % i.a. · {sg(rm)} % en el mes",
                    g=int(math.copysign(1, r)) if round(r, 1) else 0, s=[round(real(s.var(f, 12), f), 1) for f in ul], sl=[sl_m(f) for f in ul],
                    nota=f"Índice total {sg(s.var(t, 12))} % i.a. nominal; registrados {sg(rg.var(t, 12))} %. Deflactado por el IPC i.a. (BCRA sobre INDEC), cálculo propio. Serie: variación real i.a. del índice total.")

    def empleo_priv(item):
        s = S["151.1_AARIADOTAC_2012_M_26"]; t = s.u(); x = s.v(t)
        dic = dt.date(t.year - 1, 12, 1)
        d, ia = x - s.v(dic), s.var(t, 12)
        ul = s.f[-13:]
        return dict(per=t, p=f"{per_m(t)} · SIPA", v=f"{nf(x / 1000, 2)} M", ch=f"{fl(d)} {nf(abs(d), 0)} mil",
                    c=f"{fl(d)} {nf(abs(d), 0)} mil desde {per_m(dic)} · {sg(ia)} % i.a.", g=int(math.copysign(1, d)) if round(d) else 0,
                    s=[round(s.v(f) / 1000, 4) for f in ul], sl=[sl_m(f) for f in ul],
                    nota=f"Asalariados privados registrados, serie desestacionalizada (original: {nf(S['151.1_AARIADODAD_2012_M_31'].v(t) / 1000, 3)} M).")

    def pbi_nom(item):
        s = S["4.4_OGP_2004_T_17"]; t = s.u(); u4 = s.f[-4:]; prom = sum(s.v(f) for f in u4) / 4
        ul = s.f[-10:]
        return dict(per=t, p=per_q(t), v=f"$ {nf(s.v(t) * 1e-6, 0)} bill.", ch="", c=f"anualizado · últimos 4 trim.: $ {nf(prom * 1e-6, 1)} bill.", g=0,
                    s=[round(s.v(f) * 1e-6, 1) for f in ul], sl=[sl_q(f) for f in ul],
                    nota=f"Nivel trimestral anualizado. Últimos 4 trimestres ({sl_q(u4[0])} – {sl_q(u4[-1])}): $ {nf(prom * 1e-6, 1)} bill.")

    def pbi_pc(item):
        s, dol = S["4.4_OGP_2004_T_17"], B.get("dolar")
        t = s.u(); u4 = s.f[-4:]; prom = sum(s.v(f) for f in u4) / 4 * 1e6
        pob = POBLACION.get(t.year)
        fin = mover(t, 3)
        tc = [v for f, v in (dol.d.items() if dol else []) if u4[0] <= f < fin]
        if not pob or len(tc) < 150:
            return None
        pc = prom / pob; usd = pc / (sum(tc) / len(tc))
        return dict(per=t, p=f"{sl_q(u4[0])} – {sl_q(u4[-1])}", v=f"USD {nf(usd, 0)}", ch="", c=f"$ {nf(pc / 1e6, 1)} M por habitante · cálculo propio", g=0,
                    nota=f"PBI corriente de los últimos 4 trimestres sobre {nf(pob / 1e6, 2)} M de habitantes (proyección INDEC {t.year}), al dólar mayorista promedio del período (BCRA A 3500, {nf(sum(tc) / len(tc), 0)}).")

    def cuenta_cte(item):
        s = S["160.2_TL_CUENNTE_0_T_22"]; t = s.u(); x = s.v(t); a = s.v(mover(t, -12)); u4 = sum(s.v(f) for f in s.f[-4:])
        ul = s.f[-10:]
        def usd(v):
            return f"{'+' if v > 0 else '−' if v < 0 else ''}USD {nf(abs(v), 0)} M"
        return dict(per=t, p=per_q(t), v=usd(x), ch=f"{sl_q(mover(t, -12))}: {sg(a, 0)}", c=f"{sl_q(mover(t, -12))}: {usd(a)} · últimos 4 trim.: {usd(u4)}",
                    g=int(math.copysign(1, x)) if x else 0, s=[round(s.v(f)) for f in ul], sl=[sl_q(f) for f in ul],
                    nota=f"Serie {sl_q(ul[0])} – {sl_q(ul[-1])}, en millones de dólares.")

    def inflacion(item, k):
        s = B.get(k)
        if not s or len(s.f) < 13:
            return None
        t = s.u(); x, a = s.v(t), s.v(s.f[-2])
        d = x - a; ul = s.f[-12:]
        return dict(per=t, p=per_m(t), v=f"{nf(x, 1)} %", ch=None, c=f"{fl(d)} {nf(abs(d), 1)} p.p." + (f" vs {MES[s.f[-2].month - 1]}" if k == "ipc_m" else ""),
                    g=-int(math.copysign(1, d)) if round(d, 1) else 0, s=[round(s.v(f), 1) for f in ul], sl=[sl_m(f) for f in ul])

    def reservas(item):
        s = B.get("reservas")
        if not s:
            return None
        t = s.u(); sem = [f for i, f in enumerate(s.f) if i % 5 == 0 or f == t][-12:]
        return dict(per=t, p=f"{t.day}/{t.month} · BCRA", v=f"USD {nf(s.v(t), 0)} M", c="serie diaria BCRA", s=[s.v(f) for f in sem], diario=True)

    return {
        "Crecimiento del PBI": lambda i: pbi_like(i, "4.2_OGP_2004_T_17", "3.2_OGP_D_2004_T_17"),
        "EMAE": lambda i: pbi_like(i, "143.3_NO_PR_2004_A_21", "143.3_NO_PR_2004_A_31", q=False),
        "PBI nominal": pbi_nom,
        "PBI per cápita": pbi_pc,
        "Inflación mensual": lambda i: inflacion(i, "ipc_m"),
        "Inflación interanual": lambda i: inflacion(i, "ipc_ia"),
        "Canasta básica total": canasta,
        "Salario real": salario,
        "Resultado primario": lambda i: flujo_pesos(i, "379.9_SUPERAVIT_017__23_94", "saldo"),
        "Resultado financiero": lambda i: flujo_pesos(i, "379.9_RESULTADO_017__18_38", "saldo"),
        "Gasto primario": lambda i: flujo_pesos(i, "379.9_GTOS_PRIMA017__37_33", "gasto"),
        "Recaudación (ARCA)": lambda i: flujo_pesos(i, "172.3_TL_RECAION_M_0_0_17", "recaudacion"),
        "Reservas brutas": reservas,
        "Saldo comercial": lambda i: usd_m(i, "74.3_ISC_0_M_19", "saldo"),
        "Cuenta corriente": cuenta_cte,
        "Desempleo": lambda i: tasa(i, "45.2_ECTDT_0_T_33", [("Actividad", "43.2_ECTAT_0_T_33"), ("empleo", "44.2_ECTET_0_T_30")]),
        "Tasa de actividad": lambda i: tasa(i, "43.2_ECTAT_0_T_33"),
        "Tasa de empleo": lambda i: tasa(i, "44.2_ECTET_0_T_30"),
        "Empleo privado registrado": empleo_priv,
        "Inversión bruta fija": lambda i: dict(pbi_like(i, "4.2_DGIT_2004_T_25", "3.2_DGI_D_2004_T_19") or {}) or None,
        "Exportaciones": lambda i: usd_m(i, "74.3_IET_0_M_16", "expo"),
        "Importaciones": lambda i: usd_m(i, "74.3_IIT_0_M_25", "impo"),
    }


# ---------- controles ----------
def control(item, nuevo):
    """Rangos posibles y saltos fuera de lo normal; devuelve un texto si algo no cierra."""
    def num(t):
        t = (t or "").replace("≈", "").replace("+", "").replace("−", "-").replace("USD", "").replace("$", "").replace("%", "").replace("i.a.", "").replace("bill.", "").replace("M", "").strip()
        try:
            return float(t.replace(".", "").replace(",", "."))
        except ValueError:
            return None
    a, b = num(item.get("v")), num(nuevo.get("v"))
    if b is None or not math.isfinite(b):
        return "valor ilegible " + str(nuevo.get("v"))
    if "%" in nuevo["v"] and not -100 < b < 1000:
        return f"fuera de rango: {nuevo['v']}"
    if a not in (None, 0) and "i.a." not in nuevo["v"] and "%" not in nuevo["v"] and nuevo.get("p", "").count("/") == 0:
        r = abs(b / a)
        if not 0.4 < r < 2.5 and not (item["n"].startswith("Resultado") or item["n"] == "Saldo comercial" or item["n"] == "Cuenta corriente"):
            return f"salto fuera de lo normal: {item['v']} → {nuevo['v']}"
    if nuevo.get("per") and nuevo["per"] > HOY:
        return "período futuro " + str(nuevo["per"])
    return None


CORTO = {"A": "Actividad", "B": "Precios", "C": "Fiscal", "D": "Deuda", "E": "Sector externo", "F": "Empleo", "G": "Pobreza", "H": "Inversión", "I": "Comercio"}


def main():
    dir_ = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else ".").resolve()
    prueba = "--prueba" in sys.argv
    macro = json.loads((dir_ / "macro.json").read_text(encoding="utf-8"))
    pedidos = set(EXTRA)
    bloques = list(macro["bloques"])
    if (dir_ / "internacional.json").exists():
        bloques += json.loads((dir_ / "internacional.json").read_text(encoding="utf-8"))["bloques"]
    for b in bloques:
        for i in b["items"]:
            ds = i.get("ds")
            if ds and ":" not in ds["id"]:
                pedidos |= {ds["id"]} | ({ds["idd"]} if ds.get("idd") else set())
    series, mods, cambio_series = series_datos(dir_, pedidos)
    S = {k: Serie(v) for k, v in series.items() if ":" not in k}
    desde = (HOY - dt.timedelta(days=500)).isoformat()
    B, errores = {}, []
    for k, var in (("ipc_m", 27), ("ipc_ia", 28), ("reservas", 1), ("dolar", 5)):
        try:
            B[k] = serie_bcra(var, desde, mensual=k.startswith("ipc"))
        except Exception as e:
            errores.append(f"BCRA {var}: {e}")
    R = reglas(S, B)
    nuevos = []
    for b in macro["bloques"]:
        for i in b["items"]:
            f = R.get(i["n"])
            if not f:
                continue
            try:
                n = f(i)
            except Exception as e:
                errores.append(f"{i['n']}: no se pudo calcular ({type(e).__name__}: {e})")
                continue
            if not n:
                continue
            if prueba:
                print(f"\n{i['n']}  [{i.get('p')} → {n.get('p')}]")
                for k in ("v", "ch", "c", "g", "s"):
                    if k in n and n[k] != i.get(k):
                        print(f"   {k}: {i.get(k)!r}\n   {' ' * len(k)}  {n[k]!r}")
                continue
            viejo = i.get("per") and fecha(i["per"]) or periodo_de(i.get("p"))
            if viejo and n["per"] <= viejo and not (n.get("diario") and n["v"] != i.get("v")):
                continue
            mal = control(i, n)
            if mal:
                errores.append(f"{i['n']}: {mal} (queda el dato anterior)")
                continue
            per = n.pop("per"); n.pop("diario", None)
            i.update({k: v for k, v in n.items() if v is not None or k == "ch"})
            i["per"] = per.isoformat()
            if not n.get("p", "").endswith("BCRA"):
                i["nuevo"], i["nuevo_d"] = True, HOY.isoformat()
                if "nota" not in n:
                    i.pop("nota", None)
                ds = i.get("ds")
                if ds and ":" not in ds["id"]:
                    i["url"] = f"https://apis.datos.gob.ar/series/api/series/?ids={ds['id']}&format=csv"
                i["px"] = i["proximo"] = None
                nuevos.append((b, i))
    if prueba:
        print("\nerrores:", errores or "ninguno")
        return
    for b in macro["bloques"]:  # la marca de novedad dura una semana
        for i in b["items"]:
            if i.get("nuevo") and not i.get("nuevo_d"):
                i["nuevo_d"] = HOY.isoformat()
            if i.get("nuevo_d") and (HOY - fecha(i["nuevo_d"])).days > 7:
                i.pop("nuevo", None); i.pop("nuevo_d", None)
    if nuevos:
        b, i = nuevos[0]
        macro["ultimo_dato"] = f"{i['n']} ({i['p'].split(' · ')[0]}): {i['v']}" + (f" · {i['ch']}" if i.get("ch") else "") + " · fuente oficial"
        nov = [{"f": CORTO.get(b["l"], b["nombre"]), "x": f"{i['n']} de {i['p'].split(' · ')[0]}: {i['v']}" + (f", {i['c']}" if i.get("c") else ""), "d": HOY.isoformat()} for b, i in nuevos]
        viejas = [x for x in macro.get("novedades", []) if not x.get("d") or (HOY - fecha(x["d"])).days <= 10]
        macro["novedades"] = (nov + viejas)[:8]
        macro["actualizado"] = HOY.isoformat()
        print("actualizados:", ", ".join(i["n"] for _, i in nuevos))
    if nuevos or any(i.get("nuevo_d") for b in macro["bloques"] for i in b["items"]):
        (dir_ / "macro.json").write_text(json.dumps(macro, ensure_ascii=False, indent=1), encoding="utf-8")
    if cambio_series:
        previo = json.loads((dir_ / "series.json").read_text(encoding="utf-8")) if (dir_ / "series.json").exists() else {}
        (dir_ / "series.json").write_text(json.dumps({**previo, "actualizado": HOY.isoformat(), "series": series, "mod": mods}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if not nuevos and not cambio_series:
        print("sin datos nuevos")
    if errores:
        print("\nREVISAR:\n- " + "\n- ".join(errores))
        sys.exit(1)


if __name__ == "__main__":
    main()
