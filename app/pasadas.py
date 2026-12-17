"""Agrupa los cuadros de un mismo auto en una "pasada" y vota la patente.

Una cámara ve el mismo auto en varios cuadros. Leer cada cuadro por separado
genera errores sueltos (un 0 leído como 8 en un cuadro borroso). Juntando todas
las lecturas de la pasada y votando carácter por carácter, pesado por la
confianza, esos errores sueltos se cancelan.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from .lector import Lectura
from .patentes import es_valida, parecidas


@dataclass
class Pasada:
    camara: str
    inicio: datetime
    fin: datetime
    lecturas: list[Lectura] = field(default_factory=list)
    mejor_cuadro: np.ndarray | None = None
    mejor_lectura: Lectura | None = None

    def agregar(self, ts: datetime, lectura: Lectura, cuadro: np.ndarray) -> None:
        self.fin = ts
        self.lecturas.append(lectura)
        puntaje = lectura.confianza * lectura.confianza_det
        if self.mejor_lectura is None or puntaje > self.mejor_lectura.confianza * self.mejor_lectura.confianza_det:
            self.mejor_lectura = lectura
            self.mejor_cuadro = cuadro

    def resultado(self) -> tuple[str, float]:
        return votar(self.lecturas)


def votar(lecturas: list[Lectura]) -> tuple[str, float]:
    """Devuelve (patente, confianza 0-1) combinando varias lecturas."""
    if not lecturas:
        return "", 0.0
    # Se prefieren las lecturas con formato argentino válido.
    candidatas = [l for l in lecturas if es_valida(l.texto)] or lecturas
    # Votar solo entre lecturas del largo más frecuente (6 = vieja, 7 = Mercosur).
    largos = Counter()
    for l in candidatas:
        largos[len(l.texto)] += l.confianza
    largo = largos.most_common(1)[0][0]
    candidatas = [l for l in candidatas if len(l.texto) == largo]

    texto = []
    acuerdo_min = 1.0
    for i in range(largo):
        pesos: dict[str, float] = defaultdict(float)
        for l in candidatas:
            # Al cuadrado: una lectura muy segura pesa más que dos dudosas.
            pesos[l.texto[i]] += max(l.confianza, 0.05) ** 2
        ganador, peso = max(pesos.items(), key=lambda kv: kv[1])
        texto.append(ganador)
        acuerdo_min = min(acuerdo_min, peso / sum(pesos.values()))
    patente = "".join(texto)

    coinciden = [l.confianza for l in candidatas if l.texto == patente]
    base = float(np.median(coinciden)) if coinciden else float(np.median([l.confianza for l in candidatas]))
    # Una sola lectura vale menos que varias que coinciden.
    respaldo = min(1.0, 0.75 + 0.125 * len(coinciden))
    confianza = base * acuerdo_min * respaldo
    if not es_valida(patente):
        confianza *= 0.5
    return patente, round(confianza, 3)


class Agrupador:
    """Recibe lecturas en orden de tiempo y emite pasadas terminadas."""

    def __init__(self, segundos_entre_pasadas: float):
        self.gap = segundos_entre_pasadas
        self._abiertas: dict[str, Pasada] = {}

    def agregar(self, camara: str, ts: datetime, lecturas: list[Lectura],
                cuadro: np.ndarray) -> list[Pasada]:
        cerradas = []
        actual = self._abiertas.get(camara)
        if actual and (ts - actual.fin).total_seconds() > self.gap:
            cerradas.append(self._abiertas.pop(camara))
            actual = None
        for lectura in lecturas:
            actual = self._abiertas.get(camara)
            if actual is not None:
                previa, _ = actual.resultado()
                # Misma ventana de tiempo pero otra patente: es otro auto.
                if previa and lectura.texto != previa and not parecidas(lectura.texto, previa, 2.0):
                    cerradas.append(self._abiertas.pop(camara))
                    actual = None
            if actual is None:
                actual = Pasada(camara=camara, inicio=ts, fin=ts)
                self._abiertas[camara] = actual
            actual.agregar(ts, lectura, cuadro)
        return cerradas

    def cerrar_todo(self) -> list[Pasada]:
        cerradas = list(self._abiertas.values())
        self._abiertas.clear()
        return cerradas


def estado_cuadro(cuadro: np.ndarray, brillo_min: float, contraste_min: float) -> str:
    """'ok' o 'tapada' según brillo y contraste del cuadro."""
    gris = cuadro.mean(axis=2) if cuadro.ndim == 3 else cuadro
    if gris.mean() < brillo_min or gris.std() < contraste_min:
        return "tapada"
    return "ok"
