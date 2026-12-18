"""Línea de comandos.

    python -m app.cli procesar --carpeta demo/data/cuadros
    python -m app.cli procesar --video entrada.mp4 --camara entrada --inicio 2026-12-16T20:00
    python -m app.cli importar --cobros cobros.csv --abonados abonados.csv
    python -m app.cli reporte
    python -m app.cli vivo --entrada rtsp://... --salida rtsp://... --panel
    python -m app.cli usuario crear NOMBRE --rol encargado   # pide la clave sin mostrarla
    python -m app.cli token crear caja          # token para que la caja cargue cobros
    python -m app.cli demo          # genera el turno simulado, lo procesa y levanta el panel
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import shutil
import sys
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
        texto = f"{a['detalle']} {a['plata']}".strip()
        print(f"[{a['gravedad'].upper():5}] {a['hora'][11:16]} {a['patente'] or '':8} {texto}")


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
    from . import nube

    parar_copia = threading.Event()
    if nube.destino_configurado() is not None:
        threading.Thread(target=nube.seguir, args=(CONFIG, parar_copia), daemon=True, name="nube").start()
    try:
        correr(urls, duracion=args.duracion)
    finally:
        parar_copia.set()


def _pedir_clave(stdin: bool) -> str:
    if stdin:  # para scripts: echo "clave" | python -m app.cli usuario crear x --clave-stdin
        return sys.stdin.readline().rstrip("\n")
    clave = getpass.getpass("Clave: ")
    if clave != getpass.getpass("Repetir clave: "):
        raise SystemExit("Las claves no coinciden.")
    return clave


def _usuario(args) -> None:
    from . import auth

    with sesion(CONFIG.db) as con:
        try:
            if args.accion == "crear":
                if not args.nombre:
                    raise SystemExit("Falta el nombre: usuario crear NOMBRE [--rol dueño|encargado]")
                existia = auth.rol_de(con, args.nombre) is not None
                rol = auth.crear_usuario(con, args.nombre, _pedir_clave(args.clave_stdin), args.rol)
                accion = "Se cambió la clave y se cerraron sus sesiones" if existia else "Creado"
                print(f"{accion}: '{args.nombre.lower()}' ({auth.NOMBRE_ROL[rol]}).")
            elif args.accion == "rol":
                if not (args.nombre and args.rol):
                    raise SystemExit("Uso: usuario rol NOMBRE --rol dueño|encargado")
                auth.cambiar_rol(con, args.nombre, args.rol)
                print(f"'{args.nombre.lower()}' ahora es {auth.NOMBRE_ROL[auth.rol_de(con, args.nombre)]}.")
            elif args.accion == "borrar":
                if not args.nombre:
                    raise SystemExit("Falta el nombre: usuario borrar NOMBRE")
                print("Borrado." if auth.borrar_usuario(con, args.nombre) else "No existe ese usuario.")
            else:
                for u in auth.listar_usuarios(con):
                    print(f"{u['usuario']:20} {auth.NOMBRE_ROL[u['rol']]:10} creado {u['creado'][:16]}  "
                          f"último ingreso {(u['ultimo_ingreso'] or 'nunca')[:16]}")
        except auth.ErrorUsuario as e:
            raise SystemExit(str(e))


def _token(args) -> None:
    from . import auth

    with sesion(CONFIG.db) as con:
        if args.accion == "crear":
            token = auth.crear_token(con, args.nombre or "caja")
            print("Token creado. Guardalo ahora: no se vuelve a mostrar.\n")
            print(f"  {token}\n")
            print("Uso: Authorization: Bearer <token> en POST /api/cobros")
        elif args.accion == "borrar":
            if not args.nombre:
                raise SystemExit("Indicá el id que muestra 'token listar'.")
            print("Borrado." if auth.borrar_token(con, args.nombre) else "No existe ese token.")
        else:
            for t in auth.listar_tokens(con):
                print(f"{t['id']}  {t['nombre']:20} creado {t['creado'][:16]}")


def _historial(args) -> None:
    from . import historial

    with sesion(CONFIG.db) as con:
        for r in reversed(historial.listar(con, args.limite, not args.sin_ingresos)):
            print(f"{r['hora'].replace('T', ' ')}  {r['actor']:12} {r['accion']:16} "
                  f"{r['objetivo'] or '':14} {r['detalle'] or ''}  {r['ip'] or ''}".rstrip())
        v = historial.verificar(con)
    if v["integro"]:
        print(f"\nHistorial íntegro ({v['registros']} registros).")
    else:
        raise SystemExit(f"\nATENCIÓN: el historial fue modificado. La cadena se rompe en el registro "
                         f"#{v['roto_en']}.")


def _nube(args) -> None:
    import logging

    from . import nube

    destino = nube.destino_configurado()
    if destino is None:
        raise SystemExit("No hay copia configurada: poné GARAGE_NUBE_BUCKET (y las credenciales) "
                         "o GARAGE_NUBE_CARPETA.")
    if args.accion == "subir" and args.seguir:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                            datefmt="%H:%M:%S")
        try:
            nube.seguir()
        except KeyboardInterrupt:
            pass
        return
    with sesion(CONFIG.db) as con:
        if args.accion == "subir":
            r = nube.sincronizar(con, destino)
            print(f"Subido a {destino.nombre}: {nube.describir(r)}.")
        elif args.accion == "estado":
            e = nube.estado(con)
            print(f"Destino: {e['destino']}")
            print(f"Última copia completa: {e['ultima_ok'] or 'nunca'}")
            if e["ultimo_error"]:
                print(f"Último error: {e['ultimo_error']}")
            print(f"Pendientes: {nube.describir(e['pendientes'])}")
        else:
            v = nube.verificar(con, destino, recuperar_fotos=args.recuperar_fotos, dias=args.dias)
            en_nube = {k: t["en_nube"] for k, t in v["tablas"].items()} | {"fotos": v["fotos_en_nube"]}
            desde = f" (subido desde el {v['desde']})" if v["desde"] else ""
            print(f"En la nube{desde}: {nube.describir(en_nube)}.")
            if not v["historial_nube_integro"]:
                print(f"La copia del historial está rota desde el registro #{v['historial_nube_roto_en']}.")
            nombres = {"historial": "Registros del historial", "pasadas": "Pasadas",
                       "cobros": "Cobros", "cortes": "Cortes de cámara"}
            for k, t in v["tablas"].items():
                if t["conflictos"]:
                    print(f"{nombres[k]} con dos versiones distintas en la nube: {t['conflictos']}")
                if t["borrados"]:
                    print(f"{nombres[k]} {'borradas' if k == 'pasadas' else 'borrados'} en el garage ({len(t['borrados'])}):")
                    for x in t["borrados"][:20]:
                        print(f"  #{x['id']}  {x['nube']}")
                if t["distintos"]:
                    print(f"{nombres[k]} {'cambiadas' if k == 'pasadas' else 'cambiados'} en el garage ({len(t['distintos'])}):")
                    for x in t["distintos"][:20]:
                        print(f"  #{x['id']}  en la copia: {x['nube']}  ·  en el garage: {x['garage']}")
            if v["fotos_borradas"]:
                print(f"Fotos borradas en el garage ({len(v['fotos_borradas'])}): "
                      + ", ".join(v["fotos_borradas"][:20]))
            if v["fotos_distintas"]:
                print(f"Fotos cambiadas en el garage ({len(v['fotos_distintas'])}): "
                      + ", ".join(v["fotos_distintas"][:20]))
            if v["fotos_recuperadas"]:
                print(f"Fotos recuperadas desde la nube: {v['fotos_recuperadas']}.")
            if not v["ok"]:
                raise SystemExit("\nATENCIÓN: lo que había en el garage no coincidía con la copia."
                                 if v["fotos_recuperadas"] else
                                 "\nATENCIÓN: lo que hay en el garage no coincide con la copia.")
            print("Todo coincide con la copia.")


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
    # Usuario para entrar al panel del demo. La clave se puede fijar con
    # GARAGE_DEMO_CLAVE; si no, se genera una al azar.
    from . import auth

    clave = os.environ.get("GARAGE_DEMO_CLAVE") or secrets.token_urlsafe(9)
    with sesion(CONFIG.db) as con:
        auth.crear_usuario(con, "demo", clave, "dueno")
        auth.crear_usuario(con, "encargado", clave, "encargado")
    print(f"\nPara entrar al panel (clave {clave}):")
    print("  usuario demo       → dueño: ve todo y administra usuarios")
    print("  usuario encargado  → encargado: ve el panel y carga cobros, sin administrar usuarios")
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

    s = sub.add_parser("usuario", help="usuarios del panel")
    s.add_argument("accion", choices=["crear", "listar", "rol", "borrar"])
    s.add_argument("nombre", nargs="?")
    s.add_argument("--rol", help="dueño o encargado (al crear: el primero es dueño, los demás encargados)")
    s.add_argument("--clave-stdin", action="store_true", help="leer la clave de la entrada estándar")
    s.set_defaults(fn=_usuario)

    s = sub.add_parser("token", help="tokens de API para la caja")
    s.add_argument("accion", choices=["crear", "listar", "borrar"])
    s.add_argument("nombre", nargs="?", help="al crear: un nombre (p. ej. caja); al borrar: el id")
    s.set_defaults(fn=_token)

    s = sub.add_parser("historial", help="cambios de usuarios, tokens e ingresos al panel")
    s.add_argument("--limite", type=int, default=50)
    s.add_argument("--sin-ingresos", action="store_true", help="solo cambios, sin los ingresos")
    s.set_defaults(fn=_historial)

    s = sub.add_parser("nube", help="copia de fotos e historial fuera del garage")
    s.add_argument("accion", choices=["subir", "estado", "verificar"])
    s.add_argument("--seguir", action="store_true", help="al subir: repetir cada GARAGE_NUBE_CADA segundos")
    s.add_argument("--recuperar-fotos", action="store_true",
                   help="al verificar: bajar de la nube las fotos borradas o cambiadas")
    s.add_argument("--dias", type=int, help="al verificar: solo lo subido en los últimos N días")
    s.set_defaults(fn=_nube)

    s = sub.add_parser("demo", help="turno simulado de punta a punta")
    s.add_argument("--puerto", type=int, default=8000)
    s.add_argument("--sin-servidor", action="store_true")
    s.set_defaults(fn=_demo)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
