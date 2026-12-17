"""Usuarios, sesiones y tokens de la API.

- Las claves se guardan con scrypt (de la biblioteca estándar) y sal propia.
- La sesión es un token al azar en una cookie HttpOnly. En la base se guarda solo
  su hash: si alguien copia la base, no puede usar las sesiones abiertas.
- La caja carga cobros con un token de API (`Authorization: Bearer ...`), que
  se crea desde la línea de comandos y se muestra una sola vez.
- Después de varios intentos fallidos, ese usuario queda bloqueado unos minutos.

Roles:
- dueño: ve todo y administra usuarios y tokens.
- encargado: ve todo el panel, montos incluidos, y carga cobros (quedan
  firmados con su usuario), pero no administra usuarios ni tokens.

Los montos dependen del permiso "ver_plata": si se lo saca de un rol, la API
deja de mandarle tarifas, lo cobrado y los totales.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta

from . import historial

# scrypt: costo pensado para que probar claves por fuerza bruta sea lento.
_N, _R, _P = 2**14, 8, 1
CLAVE_MINIMA = 10

ROLES = ("dueno", "encargado")
NOMBRE_ROL = {"dueno": "dueño", "encargado": "encargado"}
# Qué puede hacer cada rol. Para cambiar lo que ve el encargado, tocar acá.
PERMISOS = {
    "dueno": {"ver_panel", "cargar_cobros", "ver_plata", "administrar"},
    "encargado": {"ver_panel", "cargar_cobros", "ver_plata"},
}


class ErrorUsuario(ValueError):
    """Un pedido sobre usuarios que no se puede hacer (con un mensaje para mostrar)."""


def puede(rol: str, permiso: str) -> bool:
    return permiso in PERMISOS.get(rol, set())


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

def _rol_valido(rol: str) -> str:
    rol = rol.replace("ñ", "n").strip().lower()
    if rol not in ROLES:
        raise ErrorUsuario("El rol tiene que ser 'dueño' o 'encargado'.")
    return rol


def _cantidad_duenos(con: sqlite3.Connection) -> int:
    return con.execute("SELECT COUNT(*) FROM usuarios WHERE rol = 'dueno'").fetchone()[0]


def rol_de(con: sqlite3.Connection, usuario: str) -> str | None:
    fila = con.execute("SELECT rol FROM usuarios WHERE usuario = ?", (usuario.strip().lower(),)).fetchone()
    return fila["rol"] if fila else None


def crear_usuario(con: sqlite3.Connection, usuario: str, clave: str, rol: str | None = None,
                  actor: str = "terminal", ip: str | None = None) -> str:
    """Crea el usuario o, si ya existe, le cambia la clave (y el rol, si se indica).

    Sin rol: el primer usuario es dueño y los siguientes, encargados.
    Devuelve el rol con el que quedó."""
    usuario = usuario.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", usuario):
        raise ErrorUsuario("El usuario tiene que tener de 2 a 40 letras sin tilde, números, '.', '-' o '_'.")
    if len(clave) < CLAVE_MINIMA:
        raise ErrorUsuario(f"La clave tiene que tener al menos {CLAVE_MINIMA} caracteres.")
    actual = rol_de(con, usuario)
    if rol is None:
        rol = actual or ("encargado" if hay_usuarios(con) else "dueno")
    rol = _rol_valido(rol)
    if actual == "dueno" and rol != "dueno" and _cantidad_duenos(con) == 1:
        raise ErrorUsuario("Es el único dueño: primero hay que crear otro.")
    con.execute(
        "INSERT INTO usuarios (usuario, clave_hash, rol, creado) VALUES (?,?,?,?) "
        "ON CONFLICT(usuario) DO UPDATE SET clave_hash=excluded.clave_hash, rol=excluded.rol",
        (usuario, hash_clave(clave), rol, _ahora().isoformat()))
    # Cambiar la clave cierra las sesiones abiertas de ese usuario.
    con.execute("DELETE FROM sesiones WHERE usuario = ?", (usuario,))
    if actual is None:
        historial.registrar(con, actor, "usuario_creado", usuario, f"rol {NOMBRE_ROL[rol]}", ip)
    else:
        historial.registrar(con, actor, "clave_cambiada", usuario, None, ip)
        if actual != rol:
            historial.registrar(con, actor, "rol_cambiado", usuario,
                                f"de {NOMBRE_ROL[actual]} a {NOMBRE_ROL[rol]}", ip)
    con.commit()
    return rol


def cambiar_rol(con: sqlite3.Connection, usuario: str, rol: str,
                actor: str = "terminal", ip: str | None = None) -> None:
    usuario = usuario.strip().lower()
    rol = _rol_valido(rol)
    actual = rol_de(con, usuario)
    if actual is None:
        raise ErrorUsuario("No existe ese usuario.")
    if actual == "dueno" and rol != "dueno" and _cantidad_duenos(con) == 1:
        raise ErrorUsuario("Es el único dueño: primero hay que crear otro.")
    if actual == rol:
        return
    con.execute("UPDATE usuarios SET rol = ? WHERE usuario = ?", (rol, usuario))
    historial.registrar(con, actor, "rol_cambiado", usuario,
                        f"de {NOMBRE_ROL[actual]} a {NOMBRE_ROL[rol]}", ip)
    con.commit()


def borrar_usuario(con: sqlite3.Connection, usuario: str,
                   actor: str = "terminal", ip: str | None = None) -> bool:
    usuario = usuario.strip().lower()
    rol = rol_de(con, usuario)
    if rol == "dueno" and _cantidad_duenos(con) == 1:
        raise ErrorUsuario("Es el único dueño: no se puede borrar.")
    cur = con.execute("DELETE FROM usuarios WHERE usuario = ?", (usuario,))
    if cur.rowcount:
        historial.registrar(con, actor, "usuario_borrado", usuario, f"era {NOMBRE_ROL[rol]}", ip)
    con.commit()
    return cur.rowcount > 0


def listar_usuarios(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT usuario, rol, creado, ultimo_ingreso FROM usuarios ORDER BY rol, usuario")]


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


def usuario_de_sesion(con: sqlite3.Connection, token: str | None) -> dict | None:
    """{'usuario', 'rol'} si la sesión es válida. El rol se lee en cada pedido:
    un cambio de rol vale enseguida, sin tener que volver a entrar."""
    if not token:
        return None
    fila = con.execute(
        "SELECT s.usuario, s.expira, u.rol FROM sesiones s JOIN usuarios u USING (usuario) "
        "WHERE s.token_hash = ?", (_sha(token),)).fetchone()
    if fila is None or datetime.fromisoformat(fila["expira"]) < _ahora():
        return None
    return {"usuario": fila["usuario"], "rol": fila["rol"]}


def cerrar_sesion(con: sqlite3.Connection, token: str | None) -> None:
    if token:
        con.execute("DELETE FROM sesiones WHERE token_hash = ?", (_sha(token),))
        con.commit()


# --- Tokens de API ------------------------------------------------------------

def crear_token(con: sqlite3.Connection, nombre: str, actor: str = "terminal",
                ip: str | None = None) -> str:
    token = "gp_" + secrets.token_urlsafe(32)
    con.execute("INSERT INTO tokens_api VALUES (?,?,?)", (_sha(token), nombre, _ahora().isoformat()))
    historial.registrar(con, actor, "token_creado", nombre, f"id {_sha(token)[:8]}", ip)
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


def borrar_token(con: sqlite3.Connection, id_: str, actor: str = "terminal",
                 ip: str | None = None) -> bool:
    """Borra por los primeros caracteres del hash, como los muestra `listar_tokens`."""
    if len(id_) < 8 or not re.fullmatch(r"[0-9a-f]+", id_):
        return False
    filas = con.execute("SELECT token_hash, nombre FROM tokens_api WHERE token_hash LIKE ?",
                        (id_ + "%",)).fetchall()
    if len(filas) != 1:  # ninguno, o el id es ambiguo
        return False
    con.execute("DELETE FROM tokens_api WHERE token_hash = ?", (filas[0]["token_hash"],))
    historial.registrar(con, actor, "token_revocado", filas[0]["nombre"], f"id {id_[:8]}", ip)
    con.commit()
    return True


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
