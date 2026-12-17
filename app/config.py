"""Parámetros del sistema. Se pueden pisar con variables de entorno."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def _env(nombre: str, defecto):
    valor = os.environ.get(nombre)
    if valor is None:
        return defecto
    if isinstance(defecto, bool):
        return valor.strip().lower() in ("1", "true", "si", "sí", "yes")
    return type(defecto)(valor)


@dataclass(frozen=True)
class Tarifa:
    """Primera hora completa, después por fracción, con un tope por estadía."""
    precio_hora: int = 3000
    fraccion_min: int = 30
    tolerancia_min: int = 10   # minutos gratis antes de cobrar
    tope: int = 18000          # estadía máxima (p. ej. toda la noche)

    def calcular(self, minutos: float) -> int:
        if minutos <= self.tolerancia_min:
            return 0
        if minutos <= 60:
            return self.precio_hora
        extra = minutos - 60
        fracciones = -(-extra // self.fraccion_min)  # redondeo hacia arriba
        precio_fraccion = self.precio_hora * self.fraccion_min / 60
        return int(min(self.tope, self.precio_hora + fracciones * precio_fraccion))


@dataclass(frozen=True)
class Config:
    db: Path = field(default_factory=lambda: Path(_env("GARAGE_DB", str(RAIZ / "data" / "garage.db"))))
    fotos: Path = field(default_factory=lambda: Path(_env("GARAGE_FOTOS", str(RAIZ / "data" / "fotos"))))
    modelo_detector: str = _env("GARAGE_DETECTOR", "yolo-v9-t-384-license-plate-end2end")
    modelo_ocr: str = _env("GARAGE_OCR", "cct-s-v2-global-model")

    # Lectura
    confianza_minima: float = 0.6     # por debajo, la pasada se marca "dudosa"
    segundos_entre_pasadas: float = 4  # más de esto sin ver patente = otro auto

    # Conciliación
    minutos_gracia_cobro: int = 15     # el cobro puede cargarse un rato después de la salida
    diferencia_tolerada: int = 500     # pesos de diferencia que no generan alerta

    # Cámaras
    minutos_sin_senal: int = 20        # sin cuadros por más de esto = corte
    brillo_minimo: float = 18          # cuadro más oscuro que esto = tapada
    contraste_minimo: float = 6
    segundos_minimos_corte: float = 30  # cortes más cortos se ignoran

    # Cámaras en vivo (RTSP)
    rtsp_entrada: str = _env("GARAGE_RTSP_ENTRADA", "")
    rtsp_salida: str = _env("GARAGE_RTSP_SALIDA", "")
    segundos_entre_cuadros: float = 0.5  # cada cuánto se analiza un cuadro
    segundos_sin_senal_vivo: float = 60   # sin cuadros nuevos por más de esto = corte

    # Panel
    horas_sesion: float = 12          # después hay que volver a entrar
    # Poner en 1 cuando el panel se sirve por HTTPS: la cookie no viaja por HTTP.
    cookie_segura: bool = _env("GARAGE_COOKIE_SEGURA", False)

    # Copia fuera del garage (ver nube.py). Un bucket S3 o compatible, o una carpeta.
    nube_bucket: str = _env("GARAGE_NUBE_BUCKET", "")
    nube_prefijo: str = _env("GARAGE_NUBE_PREFIJO", "garage")
    nube_endpoint: str = _env("GARAGE_NUBE_ENDPOINT", "")   # R2, B2, MinIO; vacío = AWS
    nube_region: str = _env("GARAGE_NUBE_REGION", "")
    nube_carpeta: str = _env("GARAGE_NUBE_CARPETA", "")
    nube_cada: float = _env("GARAGE_NUBE_CADA", 60.0)       # segundos entre copias
    nube_minutos_atraso: int = 15     # sin copia por más de esto = aviso en el panel

    tarifa: Tarifa = field(default_factory=Tarifa)


CONFIG = Config()
