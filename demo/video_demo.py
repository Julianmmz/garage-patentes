"""Genera un video corto de una cámara, para probar la lectura en vivo por RTSP.

Pasa un auto cada pocos segundos. Se puede transmitir como si fuera una cámara
IP con un servidor RTSP (mediamtx) y ffmpeg; ver el README.

    python -m demo.video_demo demo/data/entrada.mp4 AF482KJ KPQ318 OIL150
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2

from .escena import componer

FPS = 10


def generar(destino: Path, patentes: list[str], segundos_por_auto: int = 8,
            segundos_visible: int = 3, noche: bool = False) -> Path:
    destino.parent.mkdir(parents=True, exist_ok=True)
    vacio = componer(None, seed=0, noche=noche)
    alto, ancho = vacio.shape[:2]
    video = cv2.VideoWriter(str(destino), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (ancho, alto))
    seed = 1
    for i, patente in enumerate(patentes):
        for n in range(segundos_por_auto * FPS):
            seed += 1
            if n < segundos_visible * FPS:
                # Cada pocos cuadros cambia el ruido, como una cámara real.
                cuadro = componer(patente, seed=seed // 3, noche=noche, tono=(i * 37) % 180)
            else:
                cuadro = componer(None, seed=seed // 5, noche=noche)
            video.write(cuadro)
    video.release()
    return destino


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    print(generar(Path(sys.argv[1]), sys.argv[2:]))
