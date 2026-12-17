"""Genera un turno de noche simulado: fotos de las cámaras, cobros y abonados.

El guion incluye los casos que el sistema tiene que detectar:
autos que pagan bien, uno que sale sin pagar, uno al que se le cobró de menos,
una cámara tapada mientras sale un auto, un abono vencido, errores de tipeo en
la caja y lecturas difíciles de noche.

    python -m demo.generar_demo [carpeta_salida]
"""

from __future__ import annotations

import csv
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import cv2

from .escena import componer, cuadro_tapado

INICIO = datetime(2026, 12, 16, 20, 0)
FIN = datetime(2026, 12, 17, 8, 0)
TAPADA = (datetime(2026, 12, 17, 3, 10), datetime(2026, 12, 17, 3, 48))  # cámara de salida


def h(texto: str) -> datetime:
    """'21:05' -> fecha del turno (después de medianoche pasa al día siguiente)."""
    hh, mm = map(int, texto.split(":"))
    base = INICIO.date() if hh >= 12 else FIN.date()
    return datetime.combine(base, datetime.min.time()).replace(hour=hh, minute=mm)


@dataclass
class Auto:
    patente: str
    entrada: str | None
    salida: str | None
    cobro: tuple[str, str, int] | None = None   # (hora, patente tipeada en caja, monto)
    dificil: bool = False
    caso: str = ""


GUION = [
    Auto("JKL983", None, "20:05", ("20:04", "JKL983", 6000),
         caso="Entró antes del turno: hay salida pero no entrada"),
    Auto("AA555ZZ", "20:01", "07:58", caso="Personal del garage"),
    Auto("AF482KJ", "20:12", "22:47", ("22:45", "AF482KJ", 9000), caso="Cliente, cobro correcto"),
    Auto("HGT872", "20:30", "06:55", caso="Abonado mensual"),
    Auto("AE905BS", "21:05", "21:58", ("21:57", "AE905BS", 3000), caso="Cliente, cobro correcto"),
    Auto("KPQ318", "21:40", "23:15", caso="SALE SIN COBRO"),
    Auto("AD771PR", "22:20", "03:02", ("03:01", "AD771PR", 3000),
         caso="SE COBRÓ DE MENOS (4 h 42 min, se cargó 1 h)"),
    Auto("OIL150", "23:05", "00:20", ("00:19", "OIL150", 4500), dificil=True,
         caso="Lectura difícil de noche: la votación entre cuadros la corrige"),
    Auto("AC310TG", "23:50", "01:10", ("01:12", "AC310TC", 4500),
         caso="Error de tipeo en la caja (G por C): se empareja igual, con nota"),
    Auto("GHJ459", "01:30", "03:25", caso="SALE CON LA CÁMARA DE SALIDA TAPADA, sin cobro"),
    Auto("AG602LM", "04:10", "05:05", ("05:06", "AG602LM", 3000), caso="Cliente, cobro correcto"),
    Auto("MNB204", "05:40", "07:30", caso="ABONO VENCIDO y sin cobro"),
    Auto("AB123CD", "06:10", None, caso="Sigue adentro al cierre del turno"),
]
COBRO_SUELTO = ("02:15", "AE999XK", 3000)  # cobro sin ningún auto que coincida

ABONADOS = [
    {"patente": "HGT872", "nombre": "Martínez (cochera 12)", "tipo": "mensual", "vence": "2027-01-10"},
    {"patente": "MNB204", "nombre": "Gómez (cochera 4)", "tipo": "mensual", "vence": "2026-12-01"},
    {"patente": "AA555ZZ", "nombre": "Camioneta del garage", "tipo": "personal", "vence": ""},
]


def es_noche(t: datetime) -> bool:
    return t.hour >= 20 or t.hour < 7


def generar(salida: Path) -> dict:
    for cam in ("entrada", "salida"):
        (salida / "cuadros" / cam).mkdir(parents=True, exist_ok=True)
        for f in (salida / "cuadros" / cam).glob("*.jpg"):
            f.unlink()

    def guardar(cam: str, t: datetime, img, n: int = 0) -> None:
        nombre = f"{t:%Y-%m-%dT%H-%M-%S}_{n}.jpg"
        cv2.imwrite(str(salida / "cuadros" / cam / nombre), img, [cv2.IMWRITE_JPEG_QUALITY, 85])

    def tapada(cam: str, t: datetime) -> bool:
        return cam == "salida" and TAPADA[0] <= t < TAPADA[1]

    seed = 0
    for i, auto in enumerate(GUION):
        tono = (i * 37) % 180
        for cam, hora in (("entrada", auto.entrada), ("salida", auto.salida)):
            if hora is None:
                continue
            t0 = h(hora).replace(second=(i * 7) % 50)
            # La cámara toma 3 cuadros por pasada, uno por segundo.
            for n in range(3):
                t = t0 + timedelta(seconds=n)
                seed += 1
                if tapada(cam, t):
                    img = cuadro_tapado(seed)
                else:
                    img = componer(auto.patente, seed=seed, noche=es_noche(t), tono=tono,
                                   dificil=auto.dificil and n < 2)
                guardar(cam, t, img, n)

    # Foto de control cada 10 minutos (sin auto), para detectar cortes.
    t = INICIO
    while t <= FIN:
        for cam in ("entrada", "salida"):
            seed += 1
            img = cuadro_tapado(seed) if tapada(cam, t) else componer(None, seed=seed, noche=es_noche(t))
            guardar(cam, t, img, 9)
        t += timedelta(minutes=10)

    with open(salida / "cobros.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["hora", "patente", "monto", "medio", "operador"])
        cobros = [a.cobro for a in GUION if a.cobro] + [COBRO_SUELTO]
        for hora, patente, monto in sorted(cobros, key=lambda c: h(c[0])):
            w.writerow([h(hora).isoformat(), patente, monto,
                        "efectivo" if monto < 5000 else "transferencia", "sereno_noche"])

    with open(salida / "abonados.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["patente", "nombre", "tipo", "vence"])
        w.writeheader()
        w.writerows(ABONADOS)

    with open(salida / "guion.md", "w", encoding="utf-8") as f:
        f.write("# Guion del turno simulado\n\n| Patente | Entra | Sale | Caso |\n|---|---|---|---|\n")
        for a in GUION:
            f.write(f"| {a.patente} | {a.entrada or '—'} | {a.salida or '—'} | {a.caso} |\n")
        f.write(f"\nCámara de salida tapada de {TAPADA[0]:%H:%M} a {TAPADA[1]:%H:%M}.\n")
        f.write(f"Cobro suelto sin auto: {COBRO_SUELTO[1]} a las {COBRO_SUELTO[0]}.\n")

    total = sum(1 for _ in (salida / "cuadros").rglob("*.jpg"))
    return {"cuadros": total, "autos": len(GUION), "desde": INICIO, "hasta": FIN}


if __name__ == "__main__":
    destino = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "data"
    print(generar(destino))
