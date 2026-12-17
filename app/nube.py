"""Copia de las fotos y del historial fuera del garage.

Sube a un bucket compatible con S3 (AWS S3, Cloudflare R2, Backblaze B2, MinIO)
o a una carpeta (por ejemplo, un disco de red en otro lugar).

La idea es que lo que ya se subió no se pueda cambiar desde el garage:

- Cada archivo se sube con "If-None-Match: *": si ya existe en la nube, el
  servidor lo rechaza. El sistema nunca pisa ni borra nada de lo que subió.
- El historial se sube en tandas nuevas (`historial/0000000001-0000000050.jsonl`),
  nunca reescribiendo una anterior.
- Con una clave de acceso que no pueda borrar (y, mejor, con bloqueo de objetos
  en el bucket), quien tenga la computadora del garage tampoco puede borrar la copia.

`verificar` compara la copia con la base y las fotos de acá: encuentra lo que se
borró o se cambió en el garage después de subirse, que es justo lo que la cadena
de hashes del historial no puede detectar por sí sola.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from . import historial
from .config import CONFIG, Config

log = logging.getLogger("garage.nube")
TANDA_HISTORIAL = 500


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
    hasta = int(_leer_estado(con, "historial_hasta") or 0)
    return {
        "fotos": sum(1 for p in _fotos_locales(cfg) if f"fotos/{p.name}" not in subidas),
        "historial": con.execute("SELECT COUNT(*) FROM historial WHERE id > ?", (hasta,)).fetchone()[0],
    }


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

def _subir_historial(con: sqlite3.Connection, destino: Destino) -> int:
    subidos = 0
    while True:
        hasta = int(_leer_estado(con, "historial_hasta") or 0)
        filas = [dict(r) for r in con.execute(
            "SELECT id, hora, actor, accion, objetivo, detalle, ip, hash FROM historial "
            "WHERE id > ? ORDER BY id LIMIT ?", (hasta, TANDA_HISTORIAL))]
        if not filas:
            return subidos
        clave = f"historial/{filas[0]['id']:010d}-{filas[-1]['id']:010d}.jsonl"
        datos = "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in filas).encode()
        if not destino.subir(clave, datos):
            # Ya estaba (se subió y se cortó antes de anotarlo). No se pisa:
            # si no coincide con la base, `verificar` lo va a mostrar.
            log.warning("%s ya estaba en la nube", clave)
        _guardar_estado(con, "historial_hasta", str(filas[-1]["id"]))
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
    """Sube lo que falta. Si algo falla, lo anota en el estado y lo relanza."""
    _guardar_estado(con, "ultimo_intento", _ahora())
    con.commit()
    try:
        res = {"historial": _subir_historial(con, destino), "fotos": _subir_fotos(con, destino, cfg)}
    except Exception as e:
        con.rollback()
        _guardar_estado(con, "ultimo_error", f"{_ahora()}: {type(e).__name__}: {e}"[:500])
        con.commit()
        raise
    _guardar_estado(con, "ultima_ok", _ahora())
    _guardar_estado(con, "ultimo_error", None)
    con.commit()
    return res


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
            if res["fotos"] or res["historial"]:
                log.info("Copia: %s fotos y %s registros del historial", res["fotos"], res["historial"])
        except Exception as e:  # sin internet, credenciales vencidas...: se reintenta
            log.warning("No se pudo hacer la copia: %s", e)
        parar.wait(cfg.nube_cada)


# --- Verificación -------------------------------------------------------------

def verificar(con: sqlite3.Connection, destino: Destino, cfg: Config = CONFIG,
              recuperar_fotos: bool = False) -> dict:
    """Compara la copia con lo que hay en el garage.

    - historial_borrado / historial_distinto: registros que están en la nube y
      en la base faltan o tienen otro contenido.
    - historial_nube_integro: la cadena de hashes de la copia está bien.
    - fotos_borradas / fotos_distintas: fotos subidas que acá ya no están o
      cambiaron. Con `recuperar_fotos`, se bajan de la nube.
    """
    nube: dict[int, dict] = {}
    conflictos = []
    for clave in sorted(destino.listar("historial/")):
        for linea in destino.leer(clave).decode().splitlines():
            r = json.loads(linea)
            if r["id"] in nube and nube[r["id"]] != r:
                conflictos.append(r["id"])
            nube.setdefault(r["id"], r)

    roto_en, previo = None, historial._INICIO
    for esperado, id_ in enumerate(sorted(nube), start=1):
        r = nube[id_]
        if id_ != esperado or historial._hash(previo, r["hora"], r["actor"], r["accion"], r["objetivo"],
                                              r["detalle"], r["ip"]) != r["hash"]:
            roto_en = id_
            break
        previo = r["hash"]

    locales = {r["id"]: r["hash"] for r in con.execute("SELECT id, hash FROM historial")}
    borrados = sorted(i for i in nube if i not in locales)
    distintos = sorted(i for i in nube if i in locales and locales[i] != nube[i]["hash"])

    fotos_nube = destino.listar("fotos/")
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

    ok = not (conflictos or roto_en or borrados or distintos or fotos_borradas or fotos_distintas)
    return {
        "ok": ok,
        "historial_en_nube": len(nube),
        "historial_nube_integro": roto_en is None and not conflictos,
        "historial_nube_roto_en": roto_en,
        "historial_conflictos": conflictos,
        "historial_borrado": borrados,
        "historial_distinto": distintos,
        "fotos_en_nube": len(fotos_nube),
        "fotos_borradas": fotos_borradas,
        "fotos_distintas": fotos_distintas,
        "fotos_recuperadas": recuperadas,
    }
