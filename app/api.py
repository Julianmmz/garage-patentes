"""API y panel web.

    uvicorn app.api:app

Todo pide haber entrado con usuario y clave, salvo la página de login. La caja
puede cargar cobros con un token de API en lugar de una sesión.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import auth
from .config import CONFIG
from .datos import camaras, periodo_por_defecto, registrar_cobro, reporte
from .db import sesion
from .patentes import es_valida, normalizar

ESTATICOS = Path(__file__).parent / "static"
COOKIE = "garage_sesion"
# Los pedidos que cambian algo tienen que traer este encabezado. Un formulario
# de otro sitio no puede agregarlo, así que no puede actuar con la sesión del
# usuario (CSRF).
ENCABEZADO_CSRF = "x-garage"
_FOTO = re.compile(r"^[\w.-]+\.jpg$")

log = logging.getLogger("garage.api")
# Sin /docs: no hace falta mostrarle la API a quien no entró.
app = FastAPI(title="Control de patentes del garage", docs_url=None, redoc_url=None, openapi_url=None)
por_usuario = auth.Limitador(maximo=5, ventana=300)
por_ip = auth.Limitador(maximo=20, ventana=300)


def _con():
    with sesion(CONFIG.db) as con:
        yield con


def _token_sesion(request: Request) -> str | None:
    return request.cookies.get(COOKIE)


def usuario_actual(request: Request, con=Depends(_con)) -> str:
    usuario = auth.usuario_de_sesion(con, _token_sesion(request))
    if usuario is None:
        raise HTTPException(401, "Hay que iniciar sesión.")
    return usuario


def _exigir_csrf(request: Request) -> None:
    if request.headers.get(ENCABEZADO_CSRF) != "1":
        raise HTTPException(403, "Pedido rechazado.")


@app.middleware("http")
async def encabezados_seguridad(request: Request, call_next):
    respuesta = await call_next(request)
    respuesta.headers.setdefault("X-Frame-Options", "DENY")
    respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
    respuesta.headers.setdefault("Referrer-Policy", "same-origin")
    return respuesta


# --- Páginas ------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def panel(request: Request, con=Depends(_con)):
    if auth.usuario_de_sesion(con, _token_sesion(request)) is None:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(ESTATICOS / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/login", include_in_schema=False)
def pagina_login():
    return FileResponse(ESTATICOS / "login.html")


# --- Sesión -------------------------------------------------------------------

class Credenciales(BaseModel):
    usuario: str = Field(max_length=64)
    clave: str = Field(max_length=256)


@app.get("/api/estado-login")
def estado_login(con=Depends(_con)):
    """Para la página de login: avisa si todavía no se creó ningún usuario."""
    return {"hay_usuarios": auth.hay_usuarios(con)}


@app.post("/api/login")
def login(datos: Credenciales, request: Request, response: Response, con=Depends(_con)):
    _exigir_csrf(request)
    usuario = datos.usuario.strip().lower()
    ip = request.client.host if request.client else "?"
    espera = max(por_usuario.bloqueado(usuario), por_ip.bloqueado(ip))
    if espera:
        raise HTTPException(429, f"Demasiados intentos. Probá de nuevo en {int(espera // 60) + 1} min.")
    if auth.autenticar(con, usuario, datos.clave) is None:
        por_usuario.fallo(usuario)
        por_ip.fallo(ip)
        log.warning("Ingreso fallido: usuario=%r ip=%s", usuario, ip)
        raise HTTPException(401, "Usuario o clave incorrectos.")
    por_usuario.exito(usuario)
    token = auth.abrir_sesion(con, usuario, CONFIG.horas_sesion)
    response.set_cookie(COOKIE, token, max_age=int(CONFIG.horas_sesion * 3600), httponly=True,
                        samesite="strict", secure=CONFIG.cookie_segura, path="/")
    log.info("Ingreso: usuario=%r ip=%s", usuario, ip)
    return {"usuario": usuario}


@app.post("/api/logout")
def logout(request: Request, response: Response, con=Depends(_con)):
    _exigir_csrf(request)
    auth.cerrar_sesion(con, _token_sesion(request))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/yo")
def yo(usuario: str = Depends(usuario_actual)):
    return {"usuario": usuario}


# --- Datos --------------------------------------------------------------------

@app.get("/api/reporte")
def api_reporte(desde: datetime | None = Query(None), hasta: datetime | None = Query(None),
                usuario: str = Depends(usuario_actual), con=Depends(_con)):
    if desde is None or hasta is None:
        d, h = periodo_por_defecto(con)
        desde, hasta = desde or d, hasta or h
    return reporte(con, CONFIG, desde, hasta)


@app.get("/api/camaras")
def api_camaras(usuario: str = Depends(usuario_actual), con=Depends(_con)):
    """Estado de las cámaras en vivo (vacío si no se usa `vivo`)."""
    return camaras(con)


@app.get("/fotos/{nombre}")
def foto(nombre: str, usuario: str = Depends(usuario_actual)):
    # Solo nombres simples: nada de "../" para leer otros archivos.
    if not _FOTO.match(nombre):
        raise HTTPException(404)
    ruta = CONFIG.fotos / nombre
    if not ruta.is_file():
        raise HTTPException(404)
    return FileResponse(ruta, headers={"Cache-Control": "private, max-age=3600"})


class Cobro(BaseModel):
    hora: datetime
    patente: str = Field(min_length=6, max_length=9)
    monto: int = Field(ge=0)
    medio: str | None = Field(None, max_length=40)
    operador: str | None = Field(None, max_length=60)


@app.post("/api/cobros", status_code=201)
def api_cobro(c: Cobro, request: Request, con=Depends(_con)):
    """Lo llama el sistema de caja con su token (Authorization: Bearer ...),
    o una persona desde el panel con su sesión."""
    autorizacion = request.headers.get("authorization", "")
    if autorizacion.lower().startswith("bearer "):
        if auth.token_valido(con, autorizacion[7:].strip()) is None:
            raise HTTPException(401, "Token inválido.")
    else:
        if auth.usuario_de_sesion(con, _token_sesion(request)) is None:
            raise HTTPException(401, "Hay que iniciar sesión.")
        _exigir_csrf(request)
    patente = normalizar(c.patente)
    if not es_valida(patente):
        raise HTTPException(422, f"'{c.patente}' no es una patente argentina válida")
    id_ = registrar_cobro(con, c.hora.isoformat(), patente, c.monto, c.medio, c.operador)
    con.commit()
    return {"id": id_, "patente": patente}
