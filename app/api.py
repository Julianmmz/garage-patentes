"""API y panel web.

    uvicorn app.api:app

Todo pide haber entrado con usuario y clave, salvo la página de login. La caja
puede cargar cobros con un token de API en lugar de una sesión.

Lo que puede hacer cada rol está en `auth.PERMISOS` y se controla acá, en el
servidor: el panel solo oculta lo que el servidor ya no manda.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import auth, historial, nube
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


def usuario_actual(request: Request, con=Depends(_con)) -> dict:
    usuario = auth.usuario_de_sesion(con, _token_sesion(request))
    if usuario is None:
        raise HTTPException(401, "Hay que iniciar sesión.")
    return usuario


def requiere(permiso: str):
    def dependencia(usuario: dict = Depends(usuario_actual)) -> dict:
        if not auth.puede(usuario["rol"], permiso):
            raise HTTPException(403, "Tu usuario no tiene permiso para esto.")
        return usuario
    return dependencia


def _sin_plata(r: dict) -> dict:
    """Saca los montos del reporte para quien no puede verlos."""
    for k in ("esperado", "cobrado", "en_riesgo"):
        r["resumen"].pop(k, None)
    for a in r["alertas"]:
        a["monto"], a["plata"] = 0, ""
    for e in r["estadias"]:
        e["esperado"] = e["cobrado"] = None
    r["cobros"] = [{k: v for k, v in c.items() if k != "monto"} for c in r["cobros"]]
    return r


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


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
    ip = _ip(request)
    espera = max(por_usuario.bloqueado(usuario), por_ip.bloqueado(ip))
    if espera:
        raise HTTPException(429, f"Demasiados intentos. Probá de nuevo en {int(espera // 60) + 1} min.")
    if auth.autenticar(con, usuario, datos.clave) is None:
        por_usuario.fallo(usuario)
        por_ip.fallo(ip)
        log.warning("Ingreso fallido: usuario=%r ip=%s", usuario, ip)
        # Si el usuario no existe no se guarda lo que se escribió: a veces la
        # gente pone la clave en el campo del usuario.
        if auth.rol_de(con, usuario):
            historial.registrar(con, usuario, "ingreso_fallido", usuario, "clave incorrecta", ip)
        else:
            historial.registrar(con, "?", "ingreso_fallido", None, "usuario inexistente", ip)
        con.commit()  # se guarda aunque el pedido termine en error
        raise HTTPException(401, "Usuario o clave incorrectos.")
    por_usuario.exito(usuario)
    token = auth.abrir_sesion(con, usuario, CONFIG.horas_sesion)
    historial.registrar(con, usuario, "ingreso", usuario, None, ip)
    con.commit()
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
def yo(usuario: dict = Depends(usuario_actual)):
    return {**usuario, "nombre_rol": auth.NOMBRE_ROL[usuario["rol"]],
            "permisos": sorted(auth.PERMISOS[usuario["rol"]])}


# --- Datos --------------------------------------------------------------------

@app.get("/api/reporte")
def api_reporte(desde: datetime | None = Query(None), hasta: datetime | None = Query(None),
                usuario: dict = Depends(requiere("ver_panel")), con=Depends(_con)):
    if desde is None or hasta is None:
        d, h = periodo_por_defecto(con)
        desde, hasta = desde or d, hasta or h
    r = reporte(con, CONFIG, desde, hasta)
    return r if auth.puede(usuario["rol"], "ver_plata") else _sin_plata(r)


@app.get("/api/camaras")
def api_camaras(usuario: dict = Depends(requiere("ver_panel")), con=Depends(_con)):
    """Estado de las cámaras en vivo (vacío si no se usa `vivo`)."""
    return camaras(con)


@app.get("/fotos/{nombre}")
def foto(nombre: str, usuario: dict = Depends(requiere("ver_panel"))):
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
        nombre_token = auth.token_valido(con, autorizacion[7:].strip())
        if nombre_token is None:
            raise HTTPException(401, "Token inválido.")
        cargado_por = f"token:{nombre_token}"
    else:
        usuario = auth.usuario_de_sesion(con, _token_sesion(request))
        if usuario is None:
            raise HTTPException(401, "Hay que iniciar sesión.")
        if not auth.puede(usuario["rol"], "cargar_cobros"):
            raise HTTPException(403, "Tu usuario no tiene permiso para esto.")
        _exigir_csrf(request)
        cargado_por = usuario["usuario"]
    patente = normalizar(c.patente)
    if not es_valida(patente):
        raise HTTPException(422, f"'{c.patente}' no es una patente argentina válida")
    id_ = registrar_cobro(con, c.hora.isoformat(), patente, c.monto, c.medio, c.operador, cargado_por)
    con.commit()
    return {"id": id_, "patente": patente}


# --- Administración (solo dueño) -------------------------------------------------

class NuevoUsuario(BaseModel):
    usuario: str = Field(max_length=40)
    clave: str = Field(max_length=256)
    rol: str


class CambioUsuario(BaseModel):
    rol: str | None = None
    clave: str | None = Field(None, max_length=256)


def _error_usuario(e: auth.ErrorUsuario):
    raise HTTPException(400, str(e))


@app.get("/api/usuarios")
def api_usuarios(usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    return auth.listar_usuarios(con)


@app.post("/api/usuarios", status_code=201)
def api_crear_usuario(datos: NuevoUsuario, request: Request,
                      usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    _exigir_csrf(request)
    if auth.rol_de(con, datos.usuario) is not None:
        raise HTTPException(409, "Ya existe ese usuario.")
    try:
        rol = auth.crear_usuario(con, datos.usuario, datos.clave, datos.rol,
                                 actor=usuario["usuario"], ip=_ip(request))
    except auth.ErrorUsuario as e:
        _error_usuario(e)
    log.info("Usuario creado: %r (%s) por %r", datos.usuario, rol, usuario["usuario"])
    return {"usuario": datos.usuario.strip().lower(), "rol": rol}


@app.patch("/api/usuarios/{nombre}")
def api_cambiar_usuario(nombre: str, datos: CambioUsuario, request: Request,
                        usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    _exigir_csrf(request)
    if auth.rol_de(con, nombre) is None:
        raise HTTPException(404, "No existe ese usuario.")
    try:
        if datos.clave:
            auth.crear_usuario(con, nombre, datos.clave, actor=usuario["usuario"], ip=_ip(request))
        if datos.rol:
            auth.cambiar_rol(con, nombre, datos.rol, actor=usuario["usuario"], ip=_ip(request))
    except auth.ErrorUsuario as e:
        _error_usuario(e)
    log.info("Usuario modificado: %r por %r", nombre, usuario["usuario"])
    return {"usuario": nombre, "rol": auth.rol_de(con, nombre)}


@app.delete("/api/usuarios/{nombre}")
def api_borrar_usuario(nombre: str, request: Request,
                       usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    _exigir_csrf(request)
    if nombre.strip().lower() == usuario["usuario"]:
        raise HTTPException(400, "No podés borrar tu propio usuario.")
    try:
        if not auth.borrar_usuario(con, nombre, actor=usuario["usuario"], ip=_ip(request)):
            raise HTTPException(404, "No existe ese usuario.")
    except auth.ErrorUsuario as e:
        _error_usuario(e)
    log.info("Usuario borrado: %r por %r", nombre, usuario["usuario"])
    return {"ok": True}


class NuevoToken(BaseModel):
    nombre: str = Field(min_length=1, max_length=40)


@app.get("/api/tokens")
def api_tokens(usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    return auth.listar_tokens(con)


@app.post("/api/tokens", status_code=201)
def api_crear_token(datos: NuevoToken, request: Request,
                    usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    _exigir_csrf(request)
    log.info("Token creado: %r por %r", datos.nombre, usuario["usuario"])
    return {"token": auth.crear_token(con, datos.nombre.strip(), actor=usuario["usuario"], ip=_ip(request))}


@app.delete("/api/tokens/{id_}")
def api_borrar_token(id_: str, request: Request,
                     usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    _exigir_csrf(request)
    if not auth.borrar_token(con, id_, actor=usuario["usuario"], ip=_ip(request)):
        raise HTTPException(404, "No existe ese token.")
    log.info("Token borrado: %s por %r", id_, usuario["usuario"])
    return {"ok": True}


@app.get("/api/historial")
def api_historial(ingresos: bool = Query(True), limite: int = Query(200, ge=1, le=2000),
                  usuario: dict = Depends(requiere("administrar")), con=Depends(_con)):
    """Cambios de usuarios y tokens, e ingresos al panel. Solo lectura: no hay
    forma de editar ni borrar registros desde la API."""
    return {"registros": historial.listar(con, limite, ingresos), "integridad": historial.verificar(con)}


@app.get("/api/nube")
def api_nube(_: dict = Depends(requiere("administrar")), con=Depends(_con)):
    return nube.estado(con, CONFIG)


@app.get("/api/nube/verificar")
def api_nube_verificar(dias: int | None = Query(None, ge=1, le=3650),
                       _: dict = Depends(requiere("administrar")), con=Depends(_con)):
    """Compara con la copia (solo lee: no recupera fotos; eso, desde la terminal)."""
    destino = nube.destino_configurado(CONFIG)
    if destino is None:
        raise HTTPException(409, "No hay copia en la nube configurada.")
    try:
        return nube.verificar(con, destino, CONFIG, dias=dias)
    except Exception as e:
        log.warning("No se pudo verificar la copia: %s", e)
        raise HTTPException(502, "No se pudo leer la copia en la nube. Probá más tarde.")
