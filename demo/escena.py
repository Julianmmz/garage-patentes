"""Genera fotos sintéticas de autos con patentes argentinas para el demo.

Se parte de una foto real de un auto (demo/assets/auto_base.png), se tapa su
patente original y se pega una patente argentina dibujada, en formato viejo
(ABC 123) o Mercosur (AB 123 CD). Después se varía el color, la luz, el ruido y
el desenfoque para que cada cuadro sea distinto, como pasa con una cámara real.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).parent / "assets"
# La fuente viene con el repo, así el demo dibuja igual en Linux, Windows y macOS
# (con otra fuente el OCR podría leer distinto).
FUENTES = [
    ASSETS / "fuentes" / "DejaVuSansMono-Bold.ttf",
    ASSETS / "fuentes" / "DejaVuSans-Bold.ttf",
]

# Patente original de la foto base, en la imagen escalada x2.
_PATENTE_ORIGINAL = (612, 372, 776, 422)
_CENTRO = (694, 397)


def _fuente(tamano: int) -> ImageFont.FreeTypeFont:
    for ruta in FUENTES:
        if Path(ruta).exists():
            return ImageFont.truetype(str(ruta), tamano)
    return ImageFont.load_default(tamano)


def dibujar_patente(texto: str) -> Image.Image:
    """Dibuja una patente argentina. El formato se deduce del texto."""
    texto = texto.replace(" ", "").upper()
    if len(texto) == 7:  # Mercosur: AB123CD
        ancho, alto = 400, 130
        img = Image.new("RGB", (ancho, alto), "white")
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, ancho - 1, 30], fill=(0, 51, 153))
        d.text((ancho // 2, 15), "REPUBLICA ARGENTINA", fill="white",
               font=_fuente(18), anchor="mm")
        d.text((ancho // 2, 82), f"{texto[:2]} {texto[2:5]} {texto[5:]}",
               fill="black", font=_fuente(70), anchor="mm")
        d.rectangle([0, 0, ancho - 1, alto - 1], outline="black", width=4)
    else:  # Formato viejo: ABC123
        ancho, alto = 294, 129
        img = Image.new("RGB", (ancho, alto), (15, 15, 15))
        d = ImageDraw.Draw(img)
        d.text((ancho // 2, 16), "ARGENTINA", fill="white", font=_fuente(16), anchor="mm")
        d.text((ancho // 2, 78), f"{texto[:3]} {texto[3:]}", fill="white",
               font=_fuente(74), anchor="mm")
        d.rectangle([3, 3, ancho - 4, alto - 4], outline="white", width=3)
    return img


def _base() -> np.ndarray:
    img = cv2.imread(str(ASSETS / "auto_base.png"))
    img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    x1, y1, x2, y2 = _PATENTE_ORIGINAL
    # Tapar la patente original con el color del paragolpes.
    color = np.median(img[y1 - 30:y1 - 8, x1:x2].reshape(-1, 3), axis=0)
    img[y1:y2, x1:x2] = color
    return img


_BASE_CACHE: np.ndarray | None = None


def componer(patente: str | None, *, seed: int, noche: bool = False, tono: int = 0,
             dificil: bool = False) -> np.ndarray:
    """Devuelve un cuadro BGR con el auto y la patente dada.

    patente=None da una escena sin patente visible (foto de control).
    dificil=True agrega más desenfoque y ruido, para provocar errores de OCR."""
    global _BASE_CACHE
    if _BASE_CACHE is None:
        _BASE_CACHE = _base()
    rng = np.random.default_rng(seed)
    img = _BASE_CACHE.copy()

    # Color del auto: girar el tono de toda la imagen (cambia el auto y el fondo).
    if tono:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.int16)
        hsv[..., 0] = (hsv[..., 0] + tono) % 180
        hsv[..., 1] = np.clip(hsv[..., 1] + 60, 0, 255)
        img = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    if patente is None:
        return _ruido(img, rng, noche, dificil)

    placa = cv2.cvtColor(np.array(dibujar_patente(patente)), cv2.COLOR_RGB2BGR)
    alto = 52
    ancho = int(placa.shape[1] * alto / placa.shape[0])
    placa = cv2.resize(placa, (ancho, alto), interpolation=cv2.INTER_AREA)

    # Leve perspectiva, distinta en cada cuadro.
    j = rng.uniform(-3, 3, size=(4, 2)).astype(np.float32)
    src = np.float32([[0, 0], [ancho, 0], [ancho, alto], [0, alto]])
    cx = _CENTRO[0] + rng.integers(-6, 7)
    cy = _CENTRO[1] + rng.integers(-3, 4)
    dst = np.float32([[cx - ancho / 2, cy - alto / 2], [cx + ancho / 2, cy - alto / 2],
                      [cx + ancho / 2, cy + alto / 2], [cx - ancho / 2, cy + alto / 2]]) + j
    m = cv2.getPerspectiveTransform(src, dst)
    h, w = img.shape[:2]
    warp = cv2.warpPerspective(placa, m, (w, h))
    mascara = cv2.warpPerspective(np.full((alto, ancho), 255, np.uint8), m, (w, h)) > 0
    img[mascara] = warp[mascara]
    return _ruido(img, rng, noche, dificil)


def _ruido(img: np.ndarray, rng: np.random.Generator, noche: bool, dificil: bool) -> np.ndarray:
    # Luz, desenfoque y ruido de cámara.
    if noche:
        img = (img.astype(np.float32) * rng.uniform(0.35, 0.5)).astype(np.uint8)
        ruido = 14
    else:
        img = cv2.convertScaleAbs(img, alpha=rng.uniform(0.85, 1.1), beta=rng.uniform(-15, 15))
        ruido = 6
    k = int(rng.choice([1, 3, 3, 5])) if noche else int(rng.choice([1, 1, 3]))
    if dificil:
        k, ruido = 7, ruido + 12
    if k > 1:
        img = cv2.GaussianBlur(img, (k, k), 0)
    img = np.clip(img.astype(np.int16) + rng.normal(0, ruido, img.shape), 0, 255).astype(np.uint8)
    return img


def cuadro_tapado(seed: int) -> np.ndarray:
    """Cuadro casi negro: simula una cámara tapada o sin señal."""
    rng = np.random.default_rng(seed)
    h, w = _BASE_CACHE.shape[:2] if _BASE_CACHE is not None else (662, 1036)
    return np.clip(rng.normal(8, 3, (h, w, 3)), 0, 255).astype(np.uint8)
