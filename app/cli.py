"""Línea de comandos.

    python -m app.cli procesar --carpeta demo/data/cuadros
    python -m app.cli procesar --video entrada.mp4 --camara entrada --inicio 2026-12-16T20:00
    python -m app.cli importar --cobros cobros.csv --abonados abonados.csv
    python -m app.cli reporte
    python -m app.cli vivo --entrada rtsp://... --salida rtsp://... --panel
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
    from .datos import periodo_por_defecto, rango_datos, reporte

    with sesion(CONFIG.db) as con:
        if rango_datos(con)[0] is None:
            raise SystemExit("No hay pasadas en la base.")
        d, h = periodo_por_defecto(con)
        desde = datetime.fromisoformat(args.desde) if args.desde else d
        hasta = datetime.fromisoformat(args.hasta) if args.hasta else h
        r = reporte(con, CONFIG, desde, hasta)
    s = r["resumen"]
    pesos = lambda n: f"${n:,}".replace(",", ".")
    print(f"\nPeríodo {desde:%d/%m %H:%M} a {hasta:%d/%m %H:%M}")
    print(f"Vehículos: {s['vehiculos']} ({s['clientes']} clientes) | Esperado: {pesos(s['esperado'])} | "
          f"Cobrado: {pesos(s['cobrado'])} | En riesgo: {pesos(s['en_riesgo'])}\n")
    for a in r["alertas"]:
        print(f"[{a['gravedad'].upper():5}] {a['hora'][11:16]} {a['patente'] or '':8} {a['detalle']}")


def _vivo(args) -> None:
    import logging
    import threading

    from .vivo import correr

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                        datefmt="%H:%M:%S")
    # Por variable de entorno, la clave de la cámara no queda en el historial de la terminal.
    urls = {"entrada": args.entrada or CONFIG.rtsp_entrada, "salida": args.salida or CONFIG.rtsp_salida}
    urls = {k: v for k, v in urls.items() if v}
    if not urls:
        raise SystemExit("Indicá al menos una cámara: --entrada/--salida o GARAGE_RTSP_ENTRADA/SALIDA")
    if args.panel:
        import uvicorn
        threading.Thread(target=uvicorn.run, args=("app.api:app",),
                         kwargs={"host": "0.0.0.0", "port": args.puerto, "log_level": "warning"},
                         daemon=True).start()
        print(f"Panel en http://localhost:{args.puerto}")
    correr(urls, duracion=args.duracion)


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

    s = sub.add_parser("vivo", help="leer cámaras IP en vivo por RTSP")
    s.add_argument("--entrada", help="URL RTSP de la cámara de entrada")
    s.add_argument("--salida", help="URL RTSP de la cámara de salida")
    s.add_argument("--panel", action="store_true", help="levantar también el panel web")
    s.add_argument("--puerto", type=int, default=8000)
    s.add_argument("--duracion", type=float, help="segundos (para pruebas); sin esto, hasta Ctrl+C")
    s.set_defaults(fn=_vivo)

    s = sub.add_parser("demo", help="turno simulado de punta a punta")
    s.add_argument("--puerto", type=int, default=8000)
    s.add_argument("--sin-servidor", action="store_true")
    s.set_defaults(fn=_demo)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
