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
    operador    TEXT,                   -- quién cobró, según la caja
    cargado_por TEXT                    -- quién lo cargó en el sistema (usuario o token)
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
    rol            TEXT NOT NULL DEFAULT 'encargado',   -- 'dueno' o 'encargado'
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

-- Historial de cambios de usuarios y accesos (ver historial.py).
CREATE TABLE IF NOT EXISTS historial (
    id        INTEGER PRIMARY KEY,
    hora      TEXT NOT NULL,
    actor     TEXT NOT NULL,            -- quién lo hizo: usuario del panel o 'terminal'
    accion    TEXT NOT NULL,
    objetivo  TEXT,                     -- usuario o token afectado
    detalle   TEXT,
    ip        TEXT,
    hash      TEXT NOT NULL             -- encadenado con el registro anterior
);

-- Copia en la nube (ver nube.py): qué fotos se subieron y hasta dónde el historial.
CREATE TABLE IF NOT EXISTS nube_subidos (
    clave   TEXT PRIMARY KEY,           -- 'fotos/<archivo>'
    md5     TEXT NOT NULL,
    subido  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nube_estado (
    clave   TEXT PRIMARY KEY,
    valor   TEXT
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
    _migrar(con)
    return con


def _columnas(con: sqlite3.Connection, tabla: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({tabla})")}


def _migrar(con: sqlite3.Connection) -> None:
    """Agrega columnas nuevas a bases creadas con una versión anterior."""
    if "rol" not in _columnas(con, "usuarios"):
        # Antes no había roles y todos veían todo: los usuarios existentes
        # quedan como dueños para no quitarles acceso.
        con.execute("ALTER TABLE usuarios ADD COLUMN rol TEXT NOT NULL DEFAULT 'encargado'")
        con.execute("UPDATE usuarios SET rol = 'dueno'")
    if "cargado_por" not in _columnas(con, "cobros"):
        con.execute("ALTER TABLE cobros ADD COLUMN cargado_por TEXT")
    con.commit()


@contextmanager
def sesion(ruta: Path):
    con = conectar(ruta)
    try:
        yield con
        con.commit()
    finally:
        con.close()
