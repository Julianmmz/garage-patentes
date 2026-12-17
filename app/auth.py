"""Usuarios, sesiones y tokens de la API.

- Las claves se guardan con scrypt (de la biblioteca estándar) y sal propia.
- La sesión es un token al azar en una cookie HttpOnly. En la base se guarda solo
  su hash: si alguien copia la base, no puede usar las sesiones abiertas.
- La caja carga cobros con un token de API (`Authorization: Bearer ...`), que
  se crea desde la línea de comandos y se muestra una sola vez.
- Después de varios intentos fallidos, ese usuario queda bloqueado unos minutos.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta

# scrypt: costo pensado para que probar claves por fuerza bruta sea lento.
_N, _R, _P = 2**14, 8, 1
CLAVE_MINIMA = 10


def hash_clave(clave: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.scrypt(clave.encode(), salt=sal, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(sal).decode()}${base64.b64encode(h).decode()}"


def verificar_clave(clave: str, guardado: str) -> bool:
    try:
        _, n, r, p, sal, h = guardado.split("$")
        calculado = hashlib.scrypt(clave.encode(), salt=base64.b64decode(sal),
                                   n=int(n), r=int(r), p=int(p), dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calculado, base64.b64decode(h))


# Hash de una clave que no existe: se usa cuando el usuario no existe, para
# que la respuesta tarde lo mismo y no revele qué usuarios hay.
_HASH_FALSO = hash_clave(secrets.token_urlsafe(16))


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _ahora() -> datetime:
    return datetime.now().replace(microsecond=0)


# --- Usuarios -----------------------------------------------------------------

def crear_usuario(con: sqlite3.Connection, usuario: str, clave: str) -> None:
    usuario = usuario.strip().lower()
    if not usuario:
        raise ValueError("Falta el nombre de usuario.")
    if len(clave) < CLAVE_MINIMA:
        raise ValueError(f"La clave tiene que tener al menos {CLAVE_MINIMA} caracteres.")
    con.execute(
        "INSERT INTO usuarios (usuario, clave_hash, creado) VALUES (?,?,?) "
        "ON CONFLICT(usuario) DO UPDATE SET clave_hash=excluded.clave_hash",
        (usuario, hash_clave(clave), _ahora().isoformat()))
    # Cambiar la clave cierra las sesiones abiertas de ese usuario.
    con.execute("DELETE FROM sesiones WHERE usuario = ?", (usuario,))
    con.commit()


def borrar_usuario(con: sqlite3.Connection, usuario: str) -> bool:
    cur = con.execute("DELETE FROM usuarios WHERE usuario = ?", (usuario.strip().lower(),))
    con.commit()
    return cur.rowcount > 0


def listar_usuarios(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT usuario, creado, ultimo_ingreso FROM usuarios ORDER BY usuario")]


def hay_usuarios(con: sqlite3.Connection) -> bool:
    return con.execute("SELECT 1 FROM usuarios LIMIT 1").fetchone() is not None


def autenticar(con: sqlite3.Connection, usuario: str, clave: str) -> str | None:
    """Devuelve el usuario normalizado si la clave es correcta."""
    usuario = usuario.strip().lower()
    fila = con.execute("SELECT clave_hash FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()
    ok = verificar_clave(clave, fila["clave_hash"] if fila else _HASH_FALSO)
    return usuario if (fila and ok) else None


# --- Sesiones -----------------------------------------------------------------

def abrir_sesion(con: sqlite3.Connection, usuario: str, horas: float) -> str:
    token = secrets.token_urlsafe(32)
    ahora = _ahora()
    con.execute("DELETE FROM sesiones WHERE expira < ?", (ahora.isoformat(),))
    con.execute("INSERT INTO sesiones VALUES (?,?,?,?)",
                (_sha(token), usuario, ahora.isoformat(), (ahora + timedelta(hours=horas)).isoformat()))
    con.execute("UPDATE usuarios SET ultimo_ingreso = ? WHERE usuario = ?", (ahora.isoformat(), usuario))
    con.commit()
    return token


def usuario_de_sesion(con: sqlite3.Connection, token: str | None) -> str | None:
    if not token:
        return None
    fila = con.execute("SELECT usuario, expira FROM sesiones WHERE token_hash = ?",
                       (_sha(token),)).fetchone()
    if fila is None or datetime.fromisoformat(fila["expira"]) < _ahora():
        return None
    return fila["usuario"]


def cerrar_sesion(con: sqlite3.Connection, token: str | None) -> None:
    if token:
        con.execute("DELETE FROM sesiones WHERE token_hash = ?", (_sha(token),))
        con.commit()


# --- Tokens de API ------------------------------------------------------------

def crear_token(con: sqlite3.Connection, nombre: str) -> str:
    token = "gp_" + secrets.token_urlsafe(32)
    con.execute("INSERT INTO tokens_api VALUES (?,?,?)", (_sha(token), nombre, _ahora().isoformat()))
    con.commit()
    return token


def token_valido(con: sqlite3.Connection, token: str | None) -> str | None:
    """Devuelve el nombre del token (p. ej. 'caja') si es válido."""
    if not token:
        return None
    fila = con.execute("SELECT nombre FROM tokens_api WHERE token_hash = ?", (_sha(token),)).fetchone()
    return fila["nombre"] if fila else None


def listar_tokens(con: sqlite3.Connection) -> list[dict]:
    return [{"id": r["token_hash"][:8], "nombre": r["nombre"], "creado": r["creado"]}
            for r in con.execute("SELECT * FROM tokens_api ORDER BY creado")]


def borrar_token(con: sqlite3.Connection, id_: str) -> bool:
    """Borra por los primeros caracteres del hash, como los muestra `listar_tokens`."""
    if len(id_) < 8:
        return False
    cur = con.execute("DELETE FROM tokens_api WHERE token_hash LIKE ?", (id_ + "%",))
    con.commit()
    return cur.rowcount > 0


# --- Bloqueo por intentos fallidos ----------------------------------------------

class Limitador:
    """Bloquea un usuario después de `maximo` intentos fallidos en `ventana`
    segundos. Se guarda en memoria: alcanza para un panel con pocos usuarios."""

    def __init__(self, maximo: int = 5, ventana: float = 300):
        self.maximo = maximo
        self.ventana = ventana
        self._fallos: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recientes(self, clave: str, ahora: float) -> list[float]:
        return [t for t in self._fallos.get(clave, []) if ahora - t < self.ventana]

    def bloqueado(self, clave: str) -> float:
        """Segundos que faltan para poder intentar de nuevo (0 = no bloqueado)."""
        ahora = time.monotonic()
        with self._lock:
            fallos = self._recientes(clave, ahora)
            self._fallos[clave] = fallos
            if len(fallos) < self.maximo:
                return 0
            return self.ventana - (ahora - fallos[0])

    def fallo(self, clave: str) -> None:
        ahora = time.monotonic()
        with self._lock:
            self._fallos[clave] = self._recientes(clave, ahora) + [ahora]

    def exito(self, clave: str) -> None:
        with self._lock:
            self._fallos.pop(clave, None)
