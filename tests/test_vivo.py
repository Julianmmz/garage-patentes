import time
from dataclasses import replace
from datetime import datetime, timedelta

import cv2
import numpy as np
import pytest

from app.config import Config
from app.datos import cortes_en_curso, periodo_por_defecto, reporte
from app.db import conectar
from app.vivo import CamaraEnVivo, ocultar_clave


def test_ocultar_clave():
    assert ocultar_clave("rtsp://admin:s3cr3t@10.0.0.5:554/stream1") == "rtsp://admin:***@10.0.0.5:554/stream1"
    assert ocultar_clave("rtsp://10.0.0.5/stream1") == "rtsp://10.0.0.5/stream1"


@pytest.fixture
def video(tmp_path):
    """Un video corto: la cámara 'en vivo' lo lee y, al terminar, se reconecta."""
    ruta = tmp_path / "cam.mp4"
    w = cv2.VideoWriter(str(ruta), cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
    for i in range(10):
        w.write(np.full((48, 64, 3), i * 20, np.uint8))
    w.release()
    return ruta


def test_camara_entrega_cuadros_y_se_reconecta(video):
    cam = CamaraEnVivo("entrada", str(video), espera_max=0.1).iniciar()
    try:
        cuadros = []
        limite = time.monotonic() + 5
        for ts, cuadro in cam.cuadros(0.01):
            cuadros.append(ts)
            if len(cuadros) >= 5 or time.monotonic() > limite:
                break
        assert len(cuadros) >= 5
        assert cuadros == sorted(cuadros)
        # El video tiene 10 cuadros: si llegaron más, se volvió a conectar.
        assert cam.ultimo()[2] > 10
    finally:
        cam.detener()
    assert cam.detenida


def test_camara_inexistente_no_bloquea(tmp_path):
    cam = CamaraEnVivo("salida", str(tmp_path / "no_existe.mp4"), espera_max=0.1).iniciar()
    time.sleep(0.3)
    assert cam.ultimo() is None and not cam.conectada
    cam.detener()


def _db(tmp_path, estado, desde, actualizado):
    con = conectar(tmp_path / "g.db")
    con.execute("INSERT INTO camaras VALUES (?,?,?,?,?)",
                ("salida", estado, desde.isoformat(), None, actualizado.isoformat()))
    return con


def test_corte_en_curso_aparece_en_el_reporte(tmp_path):
    ahora = datetime(2026, 12, 17, 3, 30)
    cfg = replace(Config(), db=tmp_path / "g.db")
    con = _db(tmp_path, "tapada", ahora - timedelta(minutes=5), ahora)
    cortes = cortes_en_curso(con, cfg, ahora - timedelta(hours=1), ahora, ahora=ahora)
    assert [(c["camara"], c["tipo"], c["en_curso"]) for c in cortes] == [("salida", "tapada", True)]


def test_corte_en_curso_ignora_cortes_breves_y_procesos_apagados(tmp_path):
    ahora = datetime(2026, 12, 17, 3, 30)
    cfg = Config()
    # Hace 10 s: menos que el mínimo.
    con = _db(tmp_path, "sin_senal", ahora - timedelta(seconds=10), ahora)
    assert cortes_en_curso(con, cfg, ahora - timedelta(hours=1), ahora, ahora=ahora) == []
    # El proceso de cámaras no actualiza hace 10 minutos: no se sabe nada, no se inventa un corte.
    con.execute("UPDATE camaras SET desde=?, actualizado=?",
                ((ahora - timedelta(hours=1)).isoformat(), (ahora - timedelta(minutes=10)).isoformat()))
    assert cortes_en_curso(con, cfg, ahora - timedelta(hours=1), ahora, ahora=ahora) == []


def test_reporte_con_corte_en_curso_avisa_que_sigue(tmp_path):
    cfg = replace(Config(), db=tmp_path / "g.db")
    ahora = datetime.now().replace(microsecond=0)
    con = _db(tmp_path, "sin_senal", ahora - timedelta(minutes=3), ahora)
    r = reporte(con, cfg, ahora - timedelta(hours=1), ahora + timedelta(minutes=1))
    detalles = [a["detalle"] for a in r["alertas"] if a["tipo"] == "corte_camara"]
    assert len(detalles) == 1 and "sigue así" in detalles[0]


def test_periodo_por_defecto_en_vivo_llega_hasta_ahora(tmp_path):
    ahora = datetime.now()
    con = _db(tmp_path, "ok", ahora, ahora)
    desde, hasta = periodo_por_defecto(con)
    assert abs((hasta - ahora).total_seconds()) < 5
    assert timedelta(hours=11) < hasta - desde <= timedelta(hours=13)
