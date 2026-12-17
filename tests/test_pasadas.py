from datetime import datetime, timedelta

import numpy as np

from app.lector import Lectura
from app.pasadas import Agrupador, estado_cuadro, votar


def lec(texto, conf=0.9):
    return Lectura(texto=texto, texto_crudo=texto, confianza=conf, confianza_det=0.8, caja=(0, 0, 10, 5))


def test_votacion_corrige_error_suelto():
    patente, conf = votar([lec("OIL158", 0.45), lec("OIL150", 0.97), lec("OIL150", 0.8)])
    assert patente == "OIL150"
    assert conf > 0.5


def test_votacion_prefiere_formato_valido():
    patente, _ = votar([lec("AB12CD", 0.99), lec("AB123CD", 0.7)])
    assert patente == "AB123CD"


def test_una_sola_lectura_vale_menos_que_varias():
    _, una = votar([lec("AB123CD", 0.9)])
    _, tres = votar([lec("AB123CD", 0.9)] * 3)
    assert tres > una


def test_agrupador_separa_por_tiempo_y_por_patente():
    t = datetime(2026, 1, 1, 10)
    cuadro = np.zeros((10, 10, 3), np.uint8)
    g = Agrupador(segundos_entre_pasadas=4)
    assert g.agregar("entrada", t, [lec("AB123CD")], cuadro) == []
    assert g.agregar("entrada", t + timedelta(seconds=1), [lec("AB123CD")], cuadro) == []
    # Otra patente muy distinta en la misma ventana: es otro auto.
    cerradas = g.agregar("entrada", t + timedelta(seconds=2), [lec("KPQ318")], cuadro)
    assert [p.resultado()[0] for p in cerradas] == ["AB123CD"]
    # Mucho tiempo después: se cierra la pasada anterior.
    cerradas = g.agregar("entrada", t + timedelta(minutes=5), [lec("AF482KJ")], cuadro)
    assert [p.resultado()[0] for p in cerradas] == ["KPQ318"]
    assert [p.resultado()[0] for p in g.cerrar_todo()] == ["AF482KJ"]


def test_cuadro_tapado():
    assert estado_cuadro(np.full((20, 20, 3), 5, np.uint8), 18, 6) == "tapada"
    ruido = np.random.default_rng(0).integers(0, 255, (20, 20, 3), dtype=np.uint8)
    assert estado_cuadro(ruido, 18, 6) == "ok"
