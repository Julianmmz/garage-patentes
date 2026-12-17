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

-- Estado actual de cada cámara en vivo (una fila por cámara).
CREATE TABLE IF NOT EXISTS camaras (
    nombre        TEXT PRIMARY KEY,
    estado        TEXT NOT NULL,        -- 'ok', 'sin_senal' o 'tapada'
    desde         TEXT NOT NULL,        -- desde cuándo está en ese estado
    ultimo_cuadro TEXT,
    actualizado   TEXT NOT NULL
);

-- Personas que pueden entrar al panel.
CREATE TABLE IF NOT EXISTS usuarios (
    usuario        TEXT PRIMARY KEY,
    clave_hash     TEXT NOT NULL,       -- scrypt, con sal
    creado         TEXT NOT NULL,
    ultimo_ingreso TEXT
);

-- Sesiones abiertas. Se guarda el hash del token, no el token.
CREATE TABLE IF NOT EXISTS sesiones (
    token_hash  TEXT PRIMARY KEY,
    usuario     TEXT NOT NULL REFERENCES usuarios(usuario) ON DELETE CASCADE,
    creada      TEXT NOT NULL,
    expira      TEXT NOT NULL
);

-- Tokens para sistemas (la caja) que cargan cobros por la API.
CREATE TABLE IF NOT EXISTS tokens_api (
    token_hash  TEXT PRIMARY KEY,
    nombre      TEXT NOT NULL,
    creado      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS abonados (
    patente  TEXT PRIMARY KEY,
    nombre   TEXT,
    tipo     TEXT NOT NULL DEFAULT 'mensual',   -- mensual, personal, proveedor
    vence    TEXT                               -- fecha ISO; NULL = no vence
);
"""


def conectar(ruta: Path) -> sqlite3.Connection:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    # Con cámaras en vivo escriben varios hilos y lee el panel: WAL permite
    # leer mientras se escribe, y el timeout espera en lugar de fallar.
    # check_same_thread=False: FastAPI puede abrir la conexión en un hilo y usarla
    # en otro durante el mismo pedido. Cada conexión la usa un solo pedido a la vez.
    con = sqlite3.connect(ruta, timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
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
