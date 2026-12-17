"""Lectura de cámaras IP en vivo por RTSP.

Cada cámara tiene un hilo que lee el stream sin parar y guarda solo el último
cuadro. Si se analizara cada cuadro en el mismo hilo que lo lee, el buffer de
la cámara se llenaría y el sistema quedaría cada vez más atrasado. Así, el
análisis siempre toma el cuadro más reciente.

Si la cámara se corta, el hilo reintenta conectarse cada vez más espaciado
(1, 2, 4... hasta 10 segundos, para no perder autos) y el corte queda registrado.

    python -m app.cli vivo --entrada rtsp://usuario:clave@192.168.0.10:554/stream1 \\
                           --salida  rtsp://usuario:clave@192.168.0.11:554/stream1 --panel
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta

import cv2
import numpy as np

from .config import CONFIG, Config
from .db import sesion
from .lector import Lector
from .pasadas import estado_cuadro
from .procesar import Procesador

log = logging.getLogger("garage.vivo")

# RTSP por TCP: por UDP se pierden paquetes y llegan cuadros rotos.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")


def ocultar_clave(url: str) -> str:
    """rtsp://admin:secreto@host -> rtsp://admin:***@host, para los logs."""
    return re.sub(r"(//[^:/@]+):[^@/]*@", r"\1:***@", url)


class CamaraEnVivo:
    def __init__(self, nombre: str, url: str, espera_max: float = 10, timeout_ms: int = 10000):
        self.nombre = nombre
        self.url = url
        self.espera_max = espera_max
        self.timeout_ms = timeout_ms
        self.conectada = False
        self._ultimo: tuple[datetime, np.ndarray] | None = None
        self._n = 0                      # cuántos cuadros llegaron en total
        self._lock = threading.Lock()
        self._parar = threading.Event()
        self._hilo = threading.Thread(target=self._leer, name=f"rtsp-{nombre}", daemon=True)

    def iniciar(self) -> "CamaraEnVivo":
        self._hilo.start()
        return self

    def detener(self) -> None:
        self._parar.set()
        self._hilo.join(timeout=self.timeout_ms / 1000 + 2)

    @property
    def detenida(self) -> bool:
        return self._parar.is_set()

    def ultimo(self) -> tuple[datetime, np.ndarray, int] | None:
        with self._lock:
            if self._ultimo is None:
                return None
            return self._ultimo[0], self._ultimo[1], self._n

    def _abrir(self) -> cv2.VideoCapture:
        return cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, self.timeout_ms,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, self.timeout_ms,
        ])

    def _leer(self) -> None:
        espera = inicial = min(1.0, self.espera_max)
        while not self._parar.is_set():
            cap = self._abrir()
            if not cap.isOpened():
                log.warning("%s: no se pudo conectar a %s; reintento en %.0f s",
                            self.nombre, ocultar_clave(self.url), espera)
                cap.release()
                self._parar.wait(espera)
                espera = min(espera * 2, self.espera_max)
                continue
            log.info("%s: conectada (%s)", self.nombre, ocultar_clave(self.url))
            self.conectada = True
            espera = inicial
            while not self._parar.is_set():
                ok, cuadro = cap.read()
                if not ok or cuadro is None:
                    break
                with self._lock:
                    self._ultimo = (datetime.now(), cuadro)
                    self._n += 1
            self.conectada = False
            cap.release()
            if not self._parar.is_set():
                log.warning("%s: se cortó el stream; reconectando", self.nombre)
                self._parar.wait(espera)

    def cuadros(self, cada: float) -> Iterator[tuple[datetime, np.ndarray]]:
        """Entrega el cuadro más reciente cada `cada` segundos, hasta que se
        detenga la cámara. Si no llegó un cuadro nuevo, no entrega nada."""
        visto = -1
        proximo = time.monotonic()
        while not self._parar.is_set():
            # Si el análisis se atrasó, no se intenta "recuperar" cuadros viejos.
            proximo = max(proximo + cada, time.monotonic())
            self._parar.wait(max(0.0, proximo - time.monotonic()))
            ultimo = self.ultimo()
            if ultimo is None or ultimo[2] == visto:
                continue
            ts, cuadro, visto = ultimo
            yield ts, cuadro


def estado_actual(camara: CamaraEnVivo, cfg: Config, ahora: datetime) -> tuple[str, datetime | None]:
    """('ok' | 'sin_senal' | 'tapada', hora del último cuadro)."""
    ultimo = camara.ultimo()
    if ultimo is None:
        return "sin_senal", None
    ts, cuadro, _ = ultimo
    if not camara.conectada or (ahora - ts).total_seconds() > cfg.segundos_sin_senal_vivo / 2:
        return "sin_senal", ts
    return estado_cuadro(cuadro, cfg.brillo_minimo, cfg.contraste_minimo), ts


def _vigilar(camaras: list[CamaraEnVivo], cfg: Config, parar: threading.Event, cada: float = 5) -> None:
    """Escribe el estado de cada cámara en la base, para que el panel muestre
    al instante si una cámara está cortada o tapada."""
    previo: dict[str, tuple[str, datetime]] = {}
    with sesion(cfg.db) as con:
        while not parar.is_set():
            ahora = datetime.now()
            for c in camaras:
                estado, ts = estado_actual(c, cfg, ahora)
                if c.nombre not in previo or previo[c.nombre][0] != estado:
                    # Al arrancar todavía se está conectando: avisar solo los cambios.
                    avisar = c.nombre in previo
                    # Si se cortó, el problema empezó con el último cuadro bueno.
                    inicio = ts if (estado == "sin_senal" and ts) else ahora
                    previo[c.nombre] = (estado, inicio)
                    if estado != "ok" and avisar:
                        log.warning("%s: %s", c.nombre, estado.replace("_", " "))
                con.execute(
                    "INSERT INTO camaras (nombre, estado, desde, ultimo_cuadro, actualizado) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(nombre) DO UPDATE SET estado=excluded.estado, "
                    "desde=excluded.desde, ultimo_cuadro=excluded.ultimo_cuadro, "
                    "actualizado=excluded.actualizado",
                    (c.nombre, estado, previo[c.nombre][1].isoformat(timespec="seconds"),
                     ts.isoformat(timespec="seconds") if ts else None,
                     ahora.isoformat(timespec="seconds")))
            con.commit()
            parar.wait(cada)


def correr(urls: dict[str, str], cfg: Config = CONFIG, duracion: float | None = None,
           lector: Lector | None = None) -> None:
    """Procesa las cámaras hasta Ctrl+C (o `duracion` segundos, para pruebas)."""
    lector = lector or Lector(cfg.modelo_detector, cfg.modelo_ocr)
    camaras = [CamaraEnVivo(nombre, url).iniciar() for nombre, url in urls.items()]
    parar = threading.Event()
    hilos = [threading.Thread(target=_vigilar, args=(camaras, cfg, parar), daemon=True)]

    def procesar(cam: CamaraEnVivo) -> None:
        # Cada hilo con su propia conexión: sqlite no comparte conexiones entre hilos.
        with sesion(cfg.db) as con:
            stats = Procesador(con, cfg, lector).procesar(
                cam.nombre, cam.cuadros(cfg.segundos_entre_cuadros),
                sin_senal=timedelta(seconds=cfg.segundos_sin_senal_vivo))
        log.info("%s: %s", cam.nombre, stats)

    for cam in camaras:
        hilos.append(threading.Thread(target=procesar, args=(cam,), name=f"proc-{cam.nombre}"))
    for h in hilos:
        h.start()
    try:
        if duracion is None:
            while True:
                time.sleep(1)
        else:
            time.sleep(duracion)
    except KeyboardInterrupt:
        log.info("Deteniendo...")
    finally:
        for cam in camaras:
            cam.detener()  # termina los iteradores: cada Procesador cierra sus pasadas
        parar.set()
        for h in hilos:
            h.join(timeout=10)
