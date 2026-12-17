"""Reglas de formato de las patentes argentinas.

- Formato viejo (1995-2016): 3 letras + 3 números  -> ABC123
- Formato Mercosur (2016-):  2 letras + 3 números + 2 letras -> AB123CD

El OCR confunde caracteres parecidos (O/0, I/1, B/8, S/5...). Como cada
posición del formato es solo letra o solo número, se puede corregir según la
posición: un "0" donde va una letra casi seguro es una "O".
"""

from __future__ import annotations

import re

VIEJA = re.compile(r"^[A-Z]{3}[0-9]{3}$")
MERCOSUR = re.compile(r"^[A-Z]{2}[0-9]{3}[A-Z]{2}$")

PLANTILLAS = {
    6: "LLLNNN",   # viejo
    7: "LLNNNLL",  # Mercosur
}

A_LETRA = {"0": "O", "1": "I", "2": "Z", "4": "A", "5": "S", "6": "G", "7": "T", "8": "B"}
A_NUMERO = {v: k for k, v in A_LETRA.items()} | {"D": "0", "Q": "0", "U": "0", "L": "1"}

# Pares que el OCR suele confundir: una diferencia entre ellos "cuesta" menos.
_PARECIDOS = {frozenset(p) for p in [
    ("O", "0"), ("O", "D"), ("O", "Q"), ("D", "0"), ("Q", "0"), ("I", "1"), ("L", "1"), ("B", "8"),
    ("S", "5"), ("Z", "2"), ("G", "6"), ("T", "7"), ("A", "4"), ("0", "8"),
    ("3", "8"), ("6", "8"), ("5", "6"), ("M", "N"), ("H", "N"), ("C", "G"),
    ("E", "F"), ("K", "X"), ("V", "Y"), ("U", "V"), ("P", "R"),
]}


def limpiar(texto: str) -> str:
    """Saca espacios, guiones y caracteres de relleno del OCR."""
    return re.sub(r"[^A-Z0-9]", "", texto.upper())


def normalizar(texto: str) -> str:
    """Corrige confusiones según la posición. Si no encaja en ningún formato,
    devuelve el texto limpio sin tocar."""
    t = limpiar(texto)
    plantilla = PLANTILLAS.get(len(t))
    if plantilla is None:
        return t
    salida = []
    for c, tipo in zip(t, plantilla):
        if tipo == "L" and c.isdigit():
            c = A_LETRA.get(c, c)
        elif tipo == "N" and c.isalpha():
            c = A_NUMERO.get(c, c)
        salida.append(c)
    return "".join(salida)


def formato(patente: str) -> str | None:
    """'vieja', 'mercosur' o None si no es una patente argentina válida."""
    if VIEJA.match(patente):
        return "vieja"
    if MERCOSUR.match(patente):
        return "mercosur"
    return None


def es_valida(patente: str) -> bool:
    return formato(patente) is not None


def mostrar(patente: str) -> str:
    """AB123CD -> 'AB 123 CD', ABC123 -> 'ABC 123'."""
    f = formato(patente)
    if f == "mercosur":
        return f"{patente[:2]} {patente[2:5]} {patente[5:]}"
    if f == "vieja":
        return f"{patente[:3]} {patente[3:]}"
    return patente


def distancia(a: str, b: str) -> float:
    """Distancia de edición donde cambiar caracteres parecidos cuesta 0,5.

    Sirve para decidir si un cobro cargado como 'OIL150' y una lectura
    'OIL158' son probablemente el mismo auto."""
    filas = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        nueva = [float(i)]
        for j, cb in enumerate(b, 1):
            if ca == cb:
                costo = 0.0
            elif frozenset((ca, cb)) in _PARECIDOS:
                costo = 0.5
            else:
                costo = 1.0
            nueva.append(min(filas[j] + 1, nueva[j - 1] + 1, filas[j - 1] + costo))
        filas = nueva
    return filas[-1]


def parecidas(a: str, b: str, umbral: float = 1.0) -> bool:
    return a != b and distancia(a, b) <= umbral
