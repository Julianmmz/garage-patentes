"""Copia de las fotos y del historial fuera del garage.

Sube a un bucket compatible con S3 (AWS S3, Cloudflare R2, Backblaze B2, MinIO)
o a una carpeta (por ejemplo, un disco de red en otro lugar).

La idea es que lo que ya se subió no se pueda cambiar desde el garage:

- Cada archivo se sube con "If-None-Match: *": si ya existe en la nube, el
  servidor lo rechaza. El sistema nunca pisa ni borra nada de lo que subió.
- El historial, las pasadas, los cobros y los cortes de cámara se suben en tandas
  nuevas (`cobros/2026-12-18/0000000001-0000000050.jsonl`), nunca reescribiendo
  una anterior.
- Con una clave de acceso que no pueda borrar (y, mejor, con bloqueo de objetos
  en el bucket), quien tenga la computadora del garage tampoco puede borrar la copia.

`verificar` compara la copia con la base y las fotos de acá: encuentra lo que se
borró o se cambió en el garage después de subirse (un cobro, una pasada, una
foto, un registro del historial aunque se hayan rehecho los hashes).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from . import historial
from .config import CONFIG, Config

log = logging.getLogger("garage.nube")
TANDA = 500   # filas por archivo como máximo


def _f(hora: str) -> str:
    return hora[:16].replace("T", " ")


@dataclass(frozen=True)
class Tabla:
    """Una tabla que se copia. Las filas solo se agregan: nunca se editan ni se
    borran desde el sistema, así que cualquier diferencia con la copia es un
    cambio hecho por fuera."""
    nombre: str                       # carpeta en la nube y nombre en los resultados
    tabla: str
    columnas: tuple[str, ...]
    resumen: Callable[[dict], str]    # cómo mostrar una fila a una persona


TABLAS = (
    Tabla("historial", "historial", ("id", "hora", "actor", "accion", "objetivo", "detalle", "ip", "hash"),
          lambda r: f"{_f(r['hora'])} {r['actor']}: {r['accion']} {r['objetivo'] or ''}".strip()),
    Tabla("pasadas", "pasadas", ("id", "camara", "inicio", "fin", "patente", "confianza", "lecturas",
                                 "foto", "recorte"),
          lambda r: f"{_f(r['inicio'])} {r['camara']} {r['patente']}"),
    Tabla("cobros", "cobros", ("id", "hora", "patente", "monto", "medio", "operador", "cargado_por"),
          lambda r: f"{_f(r['hora'])} {r['patente']} ${r['monto']:,}".replace(",", ".")
          + f" (cargó {r['cargado_por'] or '?'})"),
    Tabla("cortes", "cortes_camara", ("id", "camara", "desde", "hasta", "tipo"),
          lambda r: f"{r['camara']} {r['tipo'].replace('_', ' ')} de {_f(r['desde'])} a {r['hasta'][11:16]}"),
)


class Destino(Protocol):
    nombre: str

    def subir(self, clave: str, datos: bytes) -> bool:
        """True si lo subió; False si ya existía (y no lo tocó)."""

    def listar(self, prefijo: str) -> dict[str, str]:
        """{clave: md5 en hexadecimal} de lo que hay bajo `prefijo`."""

    def leer(self, clave: str) -> bytes: ...


def _md5(datos: bytes) -> str:
    return hashlib.md5(datos, usedforsecurity=False).hexdigest()


class Carpeta:
    """Destino en una carpeta. Sirve para un disco de red y para las pruebas."""

    def __init__(self, ruta: Path):
        self.ruta = Path(ruta)
        self.nombre = f"carpeta {self.ruta}"

    def subir(self, clave: str, datos: bytes) -> bool:
        destino = self.ruta / clave
        destino.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(destino, "xb") as f:   # "x": falla si ya existe
                f.write(datos)
        except FileExistsError:
            return False
        return True

    def listar(self, prefijo: str) -> dict[str, str]:
        base = self.ruta / prefijo
        if not base.exists():
            return {}
        return {p.relative_to(self.ruta).as_posix(): _md5(p.read_bytes())
                for p in base.rglob("*") if p.is_file()}

    def leer(self, clave: str) -> bytes:
        return (self.ruta / clave).read_bytes()


class S3:
    """Bucket compatible con S3. Las credenciales salen de las variables
    AWS_ACCESS_KEY_ID y AWS_SECRET_ACCESS_KEY (o de la configuración de AWS)."""

    def __init__(self, bucket: str, prefijo: str = "", endpoint: str = "", region: str = ""):
        import boto3
        from botocore.config import Config as BotoConfig

        self.bucket, self.prefijo = bucket, prefijo.strip("/")
        self.nombre = f"s3://{bucket}/{self.prefijo}".rstrip("/")
        self.cliente = boto3.client(
            "s3", endpoint_url=endpoint or None, region_name=region or None,
            config=BotoConfig(
                connect_timeout=10, read_timeout=60, retries={"max_attempts": 3},
                # R2, B2 y otros no aceptan todas las sumas de verificación nuevas
                # de AWS: se manda Content-MD5, que entienden todos.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required"))

    def _clave(self, clave: str) -> str:
        return f"{self.prefijo}/{clave}" if self.prefijo else clave

    def subir(self, clave: str, datos: bytes) -> bool:
        from botocore.exceptions import ClientError

        md5 = base64.b64encode(hashlib.md5(datos, usedforsecurity=False).digest()).decode()
        try:
            self.cliente.put_object(Bucket=self.bucket, Key=self._clave(clave), Body=datos,
                                    ContentMD5=md5, IfNoneMatch="*")
        except ClientError as e:
            if e.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412:
                return False
            raise
        return True

    def listar(self, prefijo: str) -> dict[str, str]:
        quitar = len(self._clave(""))
        res = {}
        for pagina in self.cliente.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=self._clave(prefijo)):
            for o in pagina.get("Contents", []):
                # Subidos de una sola vez, el ETag es el MD5 del contenido.
                res[o["Key"][quitar:]] = o["ETag"].strip('"')
        return res

    def leer(self, clave: str) -> bytes:
        return self.cliente.get_object(Bucket=self.bucket, Key=self._clave(clave))["Body"].read()


def destino_configurado(cfg: Config = CONFIG) -> Destino | None:
    if cfg.nube_bucket:
        return S3(cfg.nube_bucket, cfg.nube_prefijo, cfg.nube_endpoint, cfg.nube_region)
    if cfg.nube_carpeta:
        return Carpeta(Path(cfg.nube_carpeta))
    return None


# --- Estado -------------------------------------------------------------------

def _leer_estado(con: sqlite3.Connection, clave: str) -> str | None:
    fila = con.execute("SELECT valor FROM nube_estado WHERE clave = ?", (clave,)).fetchone()
    return fila[0] if fila else None


def _guardar_estado(con: sqlite3.Connection, clave: str, valor: str | None) -> None:
    con.execute("INSERT INTO nube_estado (clave, valor) VALUES (?, ?) "
                "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor", (clave, valor))


def _ahora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _fotos_locales(cfg: Config) -> list[Path]:
    if not cfg.fotos.exists():
        return []
    # Los archivos que empiezan con "." son temporales (se están escribiendo).
    return sorted(p for p in cfg.fotos.glob("*.jpg") if not p.name.startswith("."))


def pendientes(con: sqlite3.Connection, cfg: Config = CONFIG) -> dict:
    subidas = {r[0] for r in con.execute("SELECT clave FROM nube_subidos")}
    res = {"fotos": sum(1 for p in _fotos_locales(cfg) if f"fotos/{p.name}" not in subidas)}
    for t in TABLAS:
        hasta = int(_leer_estado(con, f"{t.nombre}_hasta") or 0)
        res[t.nombre] = con.execute(f"SELECT COUNT(*) FROM {t.tabla} WHERE id > ?", (hasta,)).fetchone()[0]
    return res


def estado(con: sqlite3.Connection, cfg: Config = CONFIG) -> dict:
    destino = destino_configurado(cfg)
    ultima_ok = _leer_estado(con, "ultima_ok")
    atrasada = destino is not None and (
        ultima_ok is None or
        datetime.fromisoformat(ultima_ok) < datetime.now() - timedelta(minutes=cfg.nube_minutos_atraso))
    return {
        "configurada": destino is not None,
        "destino": destino.nombre if destino else None,
        "ultima_ok": ultima_ok,
        "ultimo_intento": _leer_estado(con, "ultimo_intento"),
        "ultimo_error": _leer_estado(con, "ultimo_error"),
        "atrasada": atrasada,
        "pendientes": pendientes(con, cfg),
    }


# --- Subida -------------------------------------------------------------------

def _subir_tabla(con: sqlite3.Connection, destino: Destino, t: Tabla) -> int:
    subidos = 0
    while True:
        hasta = int(_leer_estado(con, f"{t.nombre}_hasta") or 0)
        filas = [dict(r) for r in con.execute(
            f"SELECT {', '.join(t.columnas)} FROM {t.tabla} WHERE id > ? ORDER BY id LIMIT ?",
            (hasta, TANDA))]
        if not filas:
            return subidos
        # La fecha de subida en la ruta permite verificar solo lo de los últimos días.
        clave = f"{t.nombre}/{date.today().isoformat()}/{filas[0]['id']:010d}-{filas[-1]['id']:010d}.jsonl"
        datos = "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in filas).encode()
        if not destino.subir(clave, datos):
            # Ya estaba (se subió y se cortó antes de anotarlo). No se pisa:
            # si no coincide con la base, `verificar` lo va a mostrar.
            log.warning("%s ya estaba en la nube", clave)
        _guardar_estado(con, f"{t.nombre}_hasta", str(filas[-1]["id"]))
        con.commit()
        subidos += len(filas)


def _subir_fotos(con: sqlite3.Connection, destino: Destino, cfg: Config) -> int:
    subidas = {r[0] for r in con.execute("SELECT clave FROM nube_subidos")}
    n = 0
    for p in _fotos_locales(cfg):
        clave = f"fotos/{p.name}"
        if clave in subidas:
            continue
        datos = p.read_bytes()
        if not destino.subir(clave, datos):
            log.warning("%s ya estaba en la nube", clave)
        con.execute("INSERT OR IGNORE INTO nube_subidos (clave, md5, subido) VALUES (?,?,?)",
                    (clave, _md5(datos), _ahora()))
        con.commit()  # foto por foto: si se corta internet, no se vuelve a subir lo hecho
        n += 1
    return n


def sincronizar(con: sqlite3.Connection, destino: Destino, cfg: Config = CONFIG) -> dict:
    """Sube lo que falta. Si algo falla, lo anota en el estado y lo relanza.
    Devuelve cuánto subió de cada cosa: {'historial': n, 'pasadas': n, ..., 'fotos': n}."""
    _guardar_estado(con, "ultimo_intento", _ahora())
    con.commit()
    try:
        res = {t.nombre: _subir_tabla(con, destino, t) for t in TABLAS}
        res["fotos"] = _subir_fotos(con, destino, cfg)
    except Exception as e:
        con.rollback()
        _guardar_estado(con, "ultimo_error", f"{_ahora()}: {type(e).__name__}: {e}"[:500])
        con.commit()
        raise
    _guardar_estado(con, "ultima_ok", _ahora())
    _guardar_estado(con, "ultimo_error", None)
    con.commit()
    return res


def describir(cantidades: dict) -> str:
    nombres = {"pasadas": ("pasada", "pasadas"), "cobros": ("cobro", "cobros"),
               "cortes": ("corte de cámara", "cortes de cámara"), "fotos": ("foto", "fotos"),
               "historial": ("registro del historial", "registros del historial")}
    partes = [f"{n} {nombres[k][n != 1]}" for k, n in cantidades.items() if n]
    return ", ".join(partes) or "nada"


def seguir(cfg: Config = CONFIG, parar: threading.Event | None = None) -> None:
    """Sincroniza cada `nube_cada` segundos hasta que se active `parar`."""
    from .db import sesion

    destino = destino_configurado(cfg)
    if destino is None:
        return
    parar = parar or threading.Event()
    log.info("Copia en %s cada %ss", destino.nombre, cfg.nube_cada)
    while not parar.is_set():
        try:
            with sesion(cfg.db) as con:
                res = sincronizar(con, destino, cfg)
            if any(res.values()):
                log.info("Copia: %s", describir(res))
        except Exception as e:  # sin internet, credenciales vencidas...: se reintenta
            log.warning("No se pudo hacer la copia: %s", e)
        parar.wait(cfg.nube_cada)


# --- Verificación -------------------------------------------------------------

def _en_ventana(clave: str, desde: str | None) -> bool:
    """Las tandas llevan la fecha de subida en la ruta; las que no (versiones
    anteriores) se revisan siempre."""
    if desde is None:
        return True
    partes = clave.split("/")
    return len(partes) < 3 or partes[1] >= desde


def _comparar(con: sqlite3.Connection, destino: Destino, t: Tabla, desde: str | None) -> tuple[dict, dict]:
    nube: dict[int, dict] = {}
    conflictos = []
    for clave in sorted(destino.listar(f"{t.nombre}/")):
        if not _en_ventana(clave, desde):
            continue
        for linea in destino.leer(clave).decode().splitlines():
            r = json.loads(linea)
            if r["id"] in nube and nube[r["id"]] != r:
                conflictos.append(r["id"])
            nube.setdefault(r["id"], r)

    locales = {}
    if nube:
        locales = {r["id"]: dict(r) for r in con.execute(
            f"SELECT {', '.join(t.columnas)} FROM {t.tabla} WHERE id BETWEEN ? AND ?",
            (min(nube), max(nube)))}
    borrados, distintos = [], []
    for id_ in sorted(nube):
        r = nube[id_]
        local = locales.get(id_)
        if local is None:
            borrados.append({"id": id_, "nube": t.resumen(r)})
        elif {c: local[c] for c in t.columnas} != {c: r.get(c) for c in t.columnas}:
            distintos.append({"id": id_, "nube": t.resumen(r), "garage": t.resumen(local)})
    return {"en_nube": len(nube), "borrados": borrados, "distintos": distintos,
            "conflictos": sorted(set(conflictos))}, nube


def _cadena_rota_en(nube: dict[int, dict], completa: bool) -> int | None:
    """Revisa la cadena de hashes de la copia del historial. Si solo se miran los
    últimos días, el primer registro no se puede comprobar (falta el anterior)."""
    ids = sorted(nube)
    for i, id_ in enumerate(ids):
        r = nube[id_]
        if i == 0:
            if id_ == 1:
                previo = historial._INICIO
            elif completa:
                return id_
            else:
                continue
        elif id_ != ids[i - 1] + 1:
            return id_
        else:
            previo = nube[ids[i - 1]]["hash"]
        if historial._hash(previo, r["hora"], r["actor"], r["accion"], r["objetivo"],
                           r["detalle"], r["ip"]) != r["hash"]:
            return id_
    return None


def verificar(con: sqlite3.Connection, destino: Destino, cfg: Config = CONFIG,
              recuperar_fotos: bool = False, dias: int | None = None) -> dict:
    """Compara la copia con lo que hay en el garage.

    - tablas[nombre]: filas que están en la nube y en la base faltan (`borrados`)
      o tienen otro contenido (`distintos`), con cómo eran en la copia.
    - historial_nube_integro: la cadena de hashes de la copia está bien.
    - fotos_borradas / fotos_distintas: fotos subidas que acá ya no están o
      cambiaron. Con `recuperar_fotos`, se bajan de la nube.
    - dias: revisar solo lo subido en los últimos `dias` días (más rápido).
    """
    desde = None if dias is None else (date.today() - timedelta(days=dias)).isoformat()
    tablas, rotos = {}, None
    for t in TABLAS:
        tablas[t.nombre], filas = _comparar(con, destino, t, desde)
        if t.nombre == "historial":
            rotos = _cadena_rota_en(filas, completa=desde is None)

    fotos_nube = {c: m for c, m in destino.listar("fotos/").items()
                  if desde is None or not c[6:14].isdigit() or c[6:14] >= desde.replace("-", "")}
    fotos_borradas, fotos_distintas, recuperadas = [], [], 0
    for clave, md5 in sorted(fotos_nube.items()):
        local = cfg.fotos / clave.removeprefix("fotos/")
        if not local.exists():
            fotos_borradas.append(local.name)
        elif _md5(local.read_bytes()) != md5:
            fotos_distintas.append(local.name)
        else:
            continue
        if recuperar_fotos:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(destino.leer(clave))
            recuperadas += 1

    integro = rotos is None and not tablas["historial"]["conflictos"]
    ok = integro and not (fotos_borradas or fotos_distintas) and not any(
        x["borrados"] or x["distintos"] or x["conflictos"] for x in tablas.values())
    return {
        "ok": ok,
        "desde": desde,
        "tablas": tablas,
        "historial_nube_integro": integro,
        "historial_nube_roto_en": rotos,
        "fotos_en_nube": len(fotos_nube),
        "fotos_borradas": fotos_borradas,
        "fotos_distintas": fotos_distintas,
        "fotos_recuperadas": recuperadas,
    }
