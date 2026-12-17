"""Lectura de la base para el reporte e importación de cobros y abonados."""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime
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
    cobros = [dict(r) for r in con.execute(
        "SELECT * FROM cobros WHERE hora BETWEEN ? AND ? ORDER BY hora", (d, h))]
    abonados = [dict(r) for r in con.execute("SELECT * FROM abonados")]
    r = conciliar(pasadas, cortes, cobros, abonados, cfg, fin_turno=hasta)
    r["periodo"] = {"desde": d, "hasta": h}
    r["cobros"] = cobros
    return r


def rango_datos(con: sqlite3.Connection) -> tuple[str | None, str | None]:
    fila = con.execute("SELECT MIN(inicio), MAX(fin) FROM pasadas").fetchone()
    return fila[0], fila[1]


def registrar_cobro(con: sqlite3.Connection, hora: str, patente: str, monto: int,
                    medio: str | None = None, operador: str | None = None) -> int:
    cur = con.execute(
        "INSERT INTO cobros (hora, patente, monto, medio, operador) VALUES (?,?,?,?,?)",
        (datetime.fromisoformat(hora).isoformat(), normalizar(patente), int(monto), medio, operador))
    return cur.lastrowid


def importar_cobros(con: sqlite3.Connection, archivo: Path) -> int:
    """CSV con columnas: hora, patente, monto[, medio, operador]."""
    n = 0
    with open(archivo, newline="", encoding="utf-8") as f:
        for fila in csv.DictReader(f):
            registrar_cobro(con, fila["hora"], fila["patente"], int(fila["monto"]),
                            fila.get("medio"), fila.get("operador"))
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
