"""Controla que el tablero de imagen tenga el corte de la semana. Si no lo tiene, termina en error y GitHub avisa por mail.
Uso: python actualizar/vigia_imagen.py [AAAA-MM-DD, solo para probar]"""
import datetime as dt, json, sys
from pathlib import Path

hoy = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).date()
lunes = hoy - dt.timedelta(days=hoy.weekday())
s = json.loads((Path(__file__).resolve().parent.parent / "seguimientos.json").read_text(encoding="utf-8"))["seguimiento"]
semana, pdf = s["semanas"][-1]["corte"], s["informe"]["corte"]
d, m = map(int, semana.split("/"))
corte = dt.date(hoy.year, m, d)
if corte > hoy + dt.timedelta(days=2): corte = dt.date(hoy.year - 1, m, d)  # corte de diciembre mirado en enero
if corte < lunes: sys.exit(f"TABLERO DE IMAGEN ATRASADO: sigue en el corte {semana} y la semana empezó el {lunes:%d/%m}")
if pdf != semana: sys.exit(f"El informe PDF es del corte {pdf} y los datos son del {semana}")
print(f"Al día: corte {semana}")
