"""Base SQLite: pasadas de la cámara, estado de las cámaras, cobros y abonados."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pasadas (
    id          INTEGER PRIMARY KEY,
    camara      TEXT NOT NULL,          -- 'entrada' o 'salida'
    inicio      TEXT NOT NULL,          -- ISO 8601
    fin         TEXT NOT NULL,
    patente     TEXT NOT NULL,          -- resultado de la votación
    confianza   REAL NOT NULL,
    lecturas    TEXT NOT NULL,          -- JSON con cada lectura individual
    foto        TEXT,                   -- cuadro completo
    recorte     TEXT                    -- recorte de la patente
);
CREATE INDEX IF NOT EXISTS ix_pasadas_inicio ON pasadas(inicio);

CREATE TABLE IF NOT EXISTS cortes_camara (
    id      INTEGER PRIMARY KEY,
    camara  TEXT NOT NULL,
    desde   TEXT NOT NULL,
    hasta   TEXT NOT NULL,
    tipo    TEXT NOT NULL               -- 'sin_senal' o 'tapada'
);

CREATE TABLE IF NOT EXISTS cobros (
    id        INTEGER PRIMARY KEY,
    hora      TEXT NOT NULL,
    patente   TEXT NOT NULL,
    monto     INTEGER NOT NULL,
    medio     TEXT,                     -- efectivo, transferencia, etc.
    operador  TEXT                      -- quién lo cargó
);
CREATE INDEX IF NOT EXISTS ix_cobros_hora ON cobros(hora);

CREATE TABLE IF NOT EXISTS abonados (
    patente  TEXT PRIMARY KEY,
    nombre   TEXT,
    tipo     TEXT NOT NULL DEFAULT 'mensual',   -- mensual, personal, proveedor
    vence    TEXT                               -- fecha ISO; NULL = no vence
);
"""


def conectar(ruta: Path) -> sqlite3.Connection:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ruta)
    con.row_factory = sqlite3.Row
    con.executescript(ESQUEMA)
    return con


@contextmanager
def sesion(ruta: Path):
    con = conectar(ruta)
    try:
        yield con
        con.commit()
    finally:
        con.close()
