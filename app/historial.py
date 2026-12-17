"""Historial de cambios de usuarios y accesos.

Registra quién creó, borró o cambió usuarios y tokens, y los ingresos al panel.
No hay forma de editarlo ni borrarlo desde el sistema.

Cada registro guarda un hash que incluye el hash del registro anterior (una
cadena). Si alguien con acceso a la base modifica o borra un registro del medio,
la cadena se rompe y el panel lo muestra. No impide la modificación, pero la
deja en evidencia ante un cambio hecho a mano (por ejemplo, con un editor de
SQLite). Tiene dos límites: borrar los últimos registros no rompe la cadena, y
alguien que conozca este esquema puede recalcular todos los hashes. Para eso
hace falta además una copia de la base fuera del garage.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime

ACCIONES = {
    "usuario_creado", "usuario_borrado", "rol_cambiado", "clave_cambiada",
    "token_creado", "token_revocado", "ingreso", "ingreso_fallido",
}
INGRESOS = ("ingreso", "ingreso_fallido")
_INICIO = "0" * 64


def _hash(previo: str, hora: str, actor: str, accion: str, objetivo: str | None,
          detalle: str | None, ip: str | None) -> str:
    texto = "|".join([previo, hora, actor, accion, objetivo or "", detalle or "", ip or ""])
    return hashlib.sha256(texto.encode()).hexdigest()


def registrar(con: sqlite3.Connection, actor: str, accion: str, objetivo: str | None = None,
              detalle: str | None = None, ip: str | None = None) -> None:
    """Agrega un registro. No hace commit: va en la misma transacción que el
    cambio que registra, así no puede quedar uno sin el otro."""
    if accion not in ACCIONES:
        raise ValueError(f"Acción desconocida: {accion}")
    if not con.in_transaction:
        # Toma el bloqueo de escritura antes de leer el último hash: otro
        # proceso (la terminal y el servidor a la vez) no puede meterse en el medio.
        con.execute("BEGIN IMMEDIATE")
    fila = con.execute("SELECT hash FROM historial ORDER BY id DESC LIMIT 1").fetchone()
    previo = fila[0] if fila else _INICIO
    hora = datetime.now().isoformat(timespec="seconds")
    con.execute(
        "INSERT INTO historial (hora, actor, accion, objetivo, detalle, ip, hash) VALUES (?,?,?,?,?,?,?)",
        (hora, actor, accion, objetivo, detalle, ip,
         _hash(previo, hora, actor, accion, objetivo, detalle, ip)))


def listar(con: sqlite3.Connection, limite: int = 200, incluir_ingresos: bool = True) -> list[dict]:
    filtro = "" if incluir_ingresos else f"WHERE accion NOT IN {INGRESOS}"
    return [dict(r) for r in con.execute(
        f"SELECT id, hora, actor, accion, objetivo, detalle, ip FROM historial {filtro} "
        "ORDER BY id DESC LIMIT ?", (limite,))]


def verificar(con: sqlite3.Connection) -> dict:
    """Recalcula la cadena. {'integro': bool, 'registros': n, 'roto_en': id | None}."""
    previo, n = _INICIO, 0
    for r in con.execute("SELECT * FROM historial ORDER BY id"):
        n += 1
        if _hash(previo, r["hora"], r["actor"], r["accion"], r["objetivo"], r["detalle"], r["ip"]) != r["hash"]:
            return {"integro": False, "registros": n, "roto_en": r["id"]}
        previo = r["hash"]
    return {"integro": True, "registros": n, "roto_en": None}
