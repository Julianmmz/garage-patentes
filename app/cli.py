"""Línea de comandos.

    python -m app.cli procesar --carpeta demo/data/cuadros
    python -m app.cli procesar --video entrada.mp4 --camara entrada --inicio 2026-12-16T20:00
    python -m app.cli importar --cobros cobros.csv --abonados abonados.csv
    python -m app.cli reporte
    python -m app.cli demo          # genera el turno simulado, lo procesa y levanta el panel
"""

from __future__ import annotations

import argparse
import shutil
import time
from datetime import datetime
from pathlib import Path

from .config import CONFIG, RAIZ
from .db import sesion


def _procesar(args) -> None:
    from .procesar import Procesador, cuadros_de_carpeta, cuadros_de_video

    with sesion(CONFIG.db) as con:
        proc = Procesador(con)
        if args.video:
            if not (args.camara and args.inicio):
                raise SystemExit("Con --video hay que indicar --camara y --inicio")
            fuentes = [(args.camara, cuadros_de_video(Path(args.video), datetime.fromisoformat(args.inicio)))]
        else:
            carpeta = Path(args.carpeta)
            fuentes = [(cam, cuadros_de_carpeta(carpeta, cam)) for cam in ("entrada", "salida")
                       if (carpeta / cam).is_dir()]
        for camara, cuadros in fuentes:
            t = time.perf_counter()
            stats = proc.procesar(camara, cuadros)
            print(f"  {camara}: {stats['cuadros']} cuadros, {stats['pasadas']} pasadas, "
                  f"{stats['cortes']} cortes ({time.perf_counter() - t:.1f} s)")


def _importar(args) -> None:
    from .datos import importar_abonados, importar_cobros

    with sesion(CONFIG.db) as con:
        if args.abonados:
            print(f"  {importar_abonados(con, Path(args.abonados))} abonados")
        if args.cobros:
            print(f"  {importar_cobros(con, Path(args.cobros))} cobros")


def _reporte(args) -> None:
    from .datos import rango_datos, reporte

    with sesion(CONFIG.db) as con:
        ini, fin = rango_datos(con)
        if ini is None:
            raise SystemExit("No hay pasadas en la base.")
        desde = datetime.fromisoformat(args.desde or ini).replace(minute=0, second=0)
        hasta = datetime.fromisoformat(args.hasta or fin)
        r = reporte(con, CONFIG, desde, hasta)
    s = r["resumen"]
    pesos = lambda n: f"${n:,}".replace(",", ".")
    print(f"\nPeríodo {desde:%d/%m %H:%M} a {hasta:%d/%m %H:%M}")
    print(f"Vehículos: {s['vehiculos']} ({s['clientes']} clientes) | Esperado: {pesos(s['esperado'])} | "
          f"Cobrado: {pesos(s['cobrado'])} | En riesgo: {pesos(s['en_riesgo'])}\n")
    for a in r["alertas"]:
        print(f"[{a['gravedad'].upper():5}] {a['hora'][11:16]} {a['patente'] or '':8} {a['detalle']}")


def _demo(args) -> None:
    from demo.generar_demo import generar

    datos = RAIZ / "demo" / "data"
    print("1/4 Generando turno simulado...")
    print("   ", generar(datos))
    print("2/4 Base nueva...")
    CONFIG.db.unlink(missing_ok=True)
    shutil.rmtree(CONFIG.fotos, ignore_errors=True)
    print("3/4 Leyendo patentes (la primera vez descarga los modelos)...")
    _procesar(argparse.Namespace(video=None, carpeta=str(datos / "cuadros"), camara=None, inicio=None))
    _importar(argparse.Namespace(cobros=str(datos / "cobros.csv"), abonados=str(datos / "abonados.csv")))
    _reporte(argparse.Namespace(desde=None, hasta=None))
    if not args.sin_servidor:
        import uvicorn
        print(f"\n4/4 Panel en http://localhost:{args.puerto}")
        uvicorn.run("app.api:app", host="0.0.0.0", port=args.puerto)


def main() -> None:
    p = argparse.ArgumentParser(prog="garage", description="Control de patentes del garage")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("procesar", help="leer patentes de fotos o video")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--carpeta", help="carpeta con subcarpetas entrada/ y salida/")
    g.add_argument("--video")
    s.add_argument("--camara", choices=["entrada", "salida"])
    s.add_argument("--inicio", help="hora de inicio del video, ISO 8601")
    s.set_defaults(fn=_procesar)

    s = sub.add_parser("importar", help="cargar cobros y abonados desde CSV")
    s.add_argument("--cobros")
    s.add_argument("--abonados")
    s.set_defaults(fn=_importar)

    s = sub.add_parser("reporte", help="conciliación en la terminal")
    s.add_argument("--desde")
    s.add_argument("--hasta")
    s.set_defaults(fn=_reporte)

    s = sub.add_parser("demo", help="turno simulado de punta a punta")
    s.add_argument("--puerto", type=int, default=8000)
    s.add_argument("--sin-servidor", action="store_true")
    s.set_defaults(fn=_demo)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
