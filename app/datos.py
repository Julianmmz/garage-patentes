"""Lectura de la base para el reporte e importación de cobros y abonados."""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .conciliacion import conciliar
from .config import Config
from .patentes import normalizar


def reporte(con: sqlite3.Connection, cfg: Config, desde: datetime, hasta: datetime) -> dict:
    d, h = desde.isoformat(), hasta.isoformat()
    pasadas = [dict(r) for r in con.execute(
        "SELECT * FROM pasadas WHERE inicio BETWEEN ? AND ? ORDER BY inicio", (d, h))]
    cortes = [dict(r) for r in con.execute(
        "SELECT camara, desde, hasta, tipo FROM cortes_camara WHERE hasta >= ? AND desde <= ? "
        "ORDER BY desde", (d, h))]
    cortes += cortes_en_curso(con, cfg, desde, hasta)
    cobros = [dict(r) for r in con.execute(
        "SELECT * FROM cobros WHERE hora BETWEEN ? AND ? ORDER BY hora", (d, h))]
    abonados = [dict(r) for r in con.execute("SELECT * FROM abonados")]
    r = conciliar(pasadas, cortes, cobros, abonados, cfg, fin_turno=hasta)
    r["periodo"] = {"desde": d, "hasta": h}
    r["cobros"] = cobros
    return r


def camaras(con: sqlite3.Connection, ahora: datetime | None = None) -> list[dict]:
    """Estado de las cámaras en vivo. `activa` es False si el proceso que las
    lee no actualizó el estado hace rato (está apagado)."""
    ahora = ahora or datetime.now()
    filas = [dict(r) for r in con.execute("SELECT * FROM camaras ORDER BY nombre")]
    for f in filas:
        f["activa"] = (ahora - datetime.fromisoformat(f["actualizado"])).total_seconds() < 60
    return filas


def cortes_en_curso(con: sqlite3.Connection, cfg: Config, desde: datetime, hasta: datetime,
                    ahora: datetime | None = None) -> list[dict]:
    """Una cámara cortada o tapada ahora mismo todavía no tiene su corte guardado
    (se guarda cuando vuelve). Se agrega como corte abierto para que el panel lo
    muestre y la conciliación lo tenga en cuenta."""
    ahora = ahora or datetime.now()
    cortes = []
    for c in camaras(con, ahora):
        if not c["activa"] or c["estado"] == "ok":
            continue
        inicio = datetime.fromisoformat(c["desde"])
        minimo = cfg.segundos_sin_senal_vivo if c["estado"] == "sin_senal" else cfg.segundos_minimos_corte
        if (ahora - inicio).total_seconds() < minimo or inicio > hasta or ahora < desde:
            continue
        cortes.append({"camara": c["nombre"], "desde": c["desde"],
                       "hasta": min(ahora, hasta).isoformat(timespec="seconds"),
                       "tipo": c["estado"], "en_curso": True})
    return cortes


def periodo_por_defecto(con: sqlite3.Connection) -> tuple[datetime, datetime]:
    """Las últimas 12 horas: hasta ahora si hay cámaras en vivo, si no hasta el
    último dato guardado (así el demo muestra su turno)."""
    ahora = datetime.now()
    ini, fin = rango_datos(con)
    if any(c["activa"] for c in camaras(con, ahora)) or fin is None:
        hasta = ahora
    else:
        hasta = datetime.fromisoformat(fin) + timedelta(minutes=1)
    desde = (hasta - timedelta(hours=12)).replace(minute=0, second=0, microsecond=0)
    if ini is not None:
        desde = max(desde, datetime.fromisoformat(ini).replace(minute=0, second=0, microsecond=0))
    return desde, hasta.replace(microsecond=0)


def rango_datos(con: sqlite3.Connection) -> tuple[str | None, str | None]:
    fila = con.execute("SELECT MIN(inicio), MAX(fin) FROM pasadas").fetchone()
    return fila[0], fila[1]


def registrar_cobro(con: sqlite3.Connection, hora: str, patente: str, monto: int,
                    medio: str | None = None, operador: str | None = None,
                    cargado_por: str | None = None) -> int:
    cur = con.execute(
        "INSERT INTO cobros (hora, patente, monto, medio, operador, cargado_por) VALUES (?,?,?,?,?,?)",
        (datetime.fromisoformat(hora).isoformat(), normalizar(patente), int(monto), medio, operador,
         cargado_por))
    return cur.lastrowid


def importar_cobros(con: sqlite3.Connection, archivo: Path) -> int:
    """CSV con columnas: hora, patente, monto[, medio, operador]."""
    n = 0
    with open(archivo, newline="", encoding="utf-8") as f:
        for fila in csv.DictReader(f):
            registrar_cobro(con, fila["hora"], fila["patente"], int(fila["monto"]),
                            fila.get("medio"), fila.get("operador"), f"importado:{archivo.name}")
            n += 1
    return n


def importar_abonados(con: sqlite3.Connection, archivo: Path) -> int:
    """CSV con columnas: patente, nombre, tipo, vence."""
    n = 0
    with open(archivo, newline="", encoding="utf-8") as f:
        for fila in csv.DictReader(f):
            con.execute(
                "INSERT OR REPLACE INTO abonados (patente, nombre, tipo, vence) VALUES (?,?,?,?)",
                (normalizar(fila["patente"]), fila.get("nombre"), fila.get("tipo") or "mensual",
                 fila.get("vence") or None))
            n += 1
    return n
