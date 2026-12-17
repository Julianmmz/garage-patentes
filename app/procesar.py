"""Procesa cuadros de las cámaras y guarda las pasadas en la base.

Dos fuentes posibles:
- una carpeta con fotos por cámara: <carpeta>/entrada/2026-12-16T21-05-00_0.jpg
  (lo que guarda una cámara IP con captura por movimiento + una foto de control
  cada pocos minutos)
- un video, indicando la cámara y la hora de inicio.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from .config import CONFIG, Config
from .lector import Lector
from .pasadas import Agrupador, Pasada, estado_cuadro


def _escribir_jpg(ruta: Path, imagen: np.ndarray, params: list[int] | None = None) -> None:
    """Escribe en un temporal y lo renombra: la copia a la nube nunca ve una
    foto a medio escribir (y lo que sube no se puede corregir después)."""
    ok, datos = cv2.imencode(".jpg", imagen, params or [])
    if not ok:
        raise ValueError(f"No se pudo codificar {ruta.name}")
    temporal = ruta.with_name(f".{ruta.name}.tmp")
    temporal.write_bytes(datos.tobytes())
    temporal.replace(ruta)

_NOMBRE = re.compile(r"(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})")


def cuadros_de_carpeta(carpeta: Path, camara: str) -> Iterator[tuple[datetime, np.ndarray]]:
    archivos = []
    for f in (carpeta / camara).glob("*.jpg"):
        m = _NOMBRE.search(f.name)
        if m:
            archivos.append((datetime.fromisoformat(f"{m[1]}T{m[2]}:{m[3]}:{m[4]}"), f))
    for ts, f in sorted(archivos):
        cuadro = cv2.imread(str(f))
        if cuadro is not None:
            yield ts, cuadro


def cuadros_de_video(video: Path, inicio: datetime, cada: float = 0.5) -> Iterator[tuple[datetime, np.ndarray]]:
    """Toma un cuadro cada `cada` segundos del video."""
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    salto = max(1, int(round(fps * cada)))
    n = 0
    while True:
        ok, cuadro = cap.read()
        if not ok:
            break
        if n % salto == 0:
            yield inicio + timedelta(seconds=n / fps), cuadro
        n += 1
    cap.release()


class Procesador:
    def __init__(self, con: sqlite3.Connection, cfg: Config = CONFIG, lector: Lector | None = None):
        self.con = con
        self.cfg = cfg
        self.lector = lector or Lector(cfg.modelo_detector, cfg.modelo_ocr)
        cfg.fotos.mkdir(parents=True, exist_ok=True)

    def procesar(self, camara: str, cuadros: Iterator[tuple[datetime, np.ndarray]],
                 sin_senal: timedelta | None = None) -> dict:
        """Lee las patentes de una secuencia de cuadros de una cámara.

        `sin_senal` es el hueco entre cuadros que cuenta como corte. Para fotos
        de control cada 10 minutos el valor por defecto es 20 minutos; con una
        cámara en vivo, que manda varios cuadros por segundo, conviene mucho menos.
        """
        sin_senal = sin_senal or timedelta(minutes=self.cfg.minutos_sin_senal)
        agrupador = Agrupador(self.cfg.segundos_entre_pasadas)
        stats = {"cuadros": 0, "pasadas": 0, "cortes": 0}
        ultimo: datetime | None = None
        tapada_desde: datetime | None = None

        for ts, cuadro in cuadros:
            stats["cuadros"] += 1
            # Salud de la cámara: huecos sin imágenes o cuadros a oscuras.
            if ultimo and ts - ultimo > sin_senal:
                stats["cortes"] += self._corte(camara, ultimo, ts, "sin_senal")
            ultimo = ts
            if estado_cuadro(cuadro, self.cfg.brillo_minimo, self.cfg.contraste_minimo) == "tapada":
                tapada_desde = tapada_desde or ts
                continue
            if tapada_desde:
                stats["cortes"] += self._corte(camara, tapada_desde, ts, "tapada")
                tapada_desde = None

            lecturas = self.lector.leer(cuadro)
            for pasada in agrupador.agregar(camara, ts, lecturas, cuadro):
                self._guardar(pasada)
                stats["pasadas"] += 1

        if tapada_desde and ultimo:
            stats["cortes"] += self._corte(camara, tapada_desde, ultimo, "tapada")
        for pasada in agrupador.cerrar_todo():
            self._guardar(pasada)
            stats["pasadas"] += 1
        self.con.commit()
        return stats

    def _corte(self, camara: str, desde: datetime, hasta: datetime, tipo: str) -> int:
        """Guarda un corte. Los muy cortos (un reflejo, un cuadro negro suelto)
        no cuentan. Devuelve 1 si se guardó."""
        if (hasta - desde).total_seconds() < self.cfg.segundos_minimos_corte:
            return 0
        self.con.execute("INSERT INTO cortes_camara (camara, desde, hasta, tipo) VALUES (?,?,?,?)",
                         (camara, desde.isoformat(), hasta.isoformat(), tipo))
        self.con.commit()  # en vivo, el panel lo tiene que ver enseguida
        return 1

    def _guardar(self, p: Pasada) -> None:
        patente, confianza = p.resultado()
        base = f"{p.inicio:%Y%m%d_%H%M%S}_{p.camara}_{patente or 'NN'}"
        foto = recorte = None
        if p.mejor_cuadro is not None and p.mejor_lectura is not None:
            x1, y1, x2, y2 = p.mejor_lectura.caja
            cuadro = p.mejor_cuadro.copy()
            recorte_img = cuadro[y1:y2, x1:x2].copy()
            cv2.rectangle(cuadro, (x1, y1), (x2, y2), (0, 200, 255), 3)
            alto = 540
            cuadro = cv2.resize(cuadro, (int(cuadro.shape[1] * alto / cuadro.shape[0]), alto))
            foto, recorte = f"{base}.jpg", f"{base}_patente.jpg"
            _escribir_jpg(self.cfg.fotos / foto, cuadro, [cv2.IMWRITE_JPEG_QUALITY, 82])
            _escribir_jpg(self.cfg.fotos / recorte, recorte_img)
        lecturas = [{"texto": l.texto, "crudo": l.texto_crudo,
                     "confianza": round(l.confianza, 3), "det": round(l.confianza_det, 3)}
                    for l in p.lecturas]
        self.con.execute(
            "INSERT INTO pasadas (camara, inicio, fin, patente, confianza, lecturas, foto, recorte) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (p.camara, p.inicio.isoformat(), p.fin.isoformat(), patente, confianza,
             json.dumps(lecturas), foto, recorte))
        self.con.commit()
