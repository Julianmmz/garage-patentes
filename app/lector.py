"""Detección de la patente (YOLOv9) y lectura de caracteres (OCR).

Los dos modelos son ONNX y corren en CPU. Se descargan solos la primera vez.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import numpy as np

from .config import CONFIG
from .patentes import limpiar, normalizar

logging.getLogger("open_image_models").setLevel(logging.WARNING)


@dataclass
class Lectura:
    texto: str              # normalizado al formato argentino
    texto_crudo: str        # lo que devolvió el OCR
    confianza: float        # confianza del OCR (el carácter menos seguro)
    confianza_det: float    # confianza del detector
    caja: tuple[int, int, int, int]


class Lector:
    def __init__(self, detector: str = CONFIG.modelo_detector, ocr: str = CONFIG.modelo_ocr):
        # Importación diferida: el resto del sistema (API, conciliación, tests)
        # funciona sin tener los modelos cargados.
        from fast_plate_ocr import LicensePlateRecognizer
        from open_image_models import create_detector

        self._det = create_detector(detector)
        self._ocr = LicensePlateRecognizer(ocr, device="cpu")
        # Con varias cámaras en vivo, cada una corre en su hilo y comparten los
        # modelos: se usan de a uno por vez.
        self._lock = threading.Lock()

    def leer(self, cuadro: np.ndarray) -> list[Lectura]:
        """Devuelve una lectura por cada patente encontrada en el cuadro (BGR)."""
        with self._lock:
            return self._leer(cuadro)

    def _leer(self, cuadro: np.ndarray) -> list[Lectura]:
        lecturas = []
        alto, ancho = cuadro.shape[:2]
        for det in self._det.predict(cuadro):
            b = det.bounding_box
            # Un pequeño margen ayuda al OCR con patentes recortadas justo.
            mx, my = int(b.width * 0.06), int(b.height * 0.1)
            x1, y1 = max(0, b.x1 - mx), max(0, b.y1 - my)
            x2, y2 = min(ancho, b.x2 + mx), min(alto, b.y2 + my)
            recorte = cuadro[y1:y2, x1:x2]
            if recorte.size == 0:
                continue
            pred = self._ocr.run(recorte, return_confidence=True)[0]
            crudo = limpiar(pred.plate)
            if len(crudo) < 5:
                # El detector a veces marca algo con forma de patente que no
                # tiene caracteres (un sticker, la zona vacía del paragolpes).
                continue
            probs = pred.char_probs[: len(crudo)] if pred.char_probs is not None else []
            lecturas.append(Lectura(
                texto=normalizar(crudo),
                texto_crudo=crudo,
                confianza=float(np.min(probs)) if len(probs) else 0.0,
                confianza_det=float(det.confidence),
                caja=(x1, y1, x2, y2),
            ))
        return lecturas
