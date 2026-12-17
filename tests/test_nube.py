import json
from dataclasses import replace

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app import api, auth, historial, nube
from app.config import CONFIG
from app.db import sesion

CSRF = {"X-Garage": "1"}
CLAVE = "una-clave-larga"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = replace(CONFIG, db=tmp_path / "g.db", fotos=tmp_path / "fotos",
                nube_bucket="", nube_carpeta=str(tmp_path / "nube"))
    c.fotos.mkdir()
    for n in ("a.jpg", "b.jpg", "b_patente.jpg"):
        (c.fotos / n).write_bytes(f"foto {n}".encode())
    (c.fotos / ".c.jpg.tmp").write_bytes(b"a medio escribir")
    monkeypatch.setattr(api, "CONFIG", c)
    monkeypatch.setattr(api, "por_usuario", auth.Limitador())
    monkeypatch.setattr(api, "por_ip", auth.Limitador())
    with sesion(c.db) as con:
        auth.crear_usuario(con, "duena", CLAVE)
        auth.crear_usuario(con, "pedro", CLAVE)
        auth.crear_usuario(con, "laura", CLAVE)
    return c


def subir(cfg, destino=None):
    with sesion(cfg.db) as con:
        return nube.sincronizar(con, destino or nube.destino_configurado(cfg), cfg)


def verificar(cfg, destino=None, **kw):
    with sesion(cfg.db) as con:
        return nube.verificar(con, destino or nube.destino_configurado(cfg), cfg, **kw)


def test_sube_fotos_e_historial_una_sola_vez(cfg, tmp_path):
    assert subir(cfg) == {"historial": 3, "fotos": 3}
    assert sorted(p.name for p in (tmp_path / "nube" / "fotos").iterdir()) == ["a.jpg", "b.jpg", "b_patente.jpg"]
    assert subir(cfg) == {"historial": 0, "fotos": 0}

    with sesion(cfg.db) as con:
        auth.borrar_usuario(con, "pedro", actor="duena")
        con.commit()
    (cfg.fotos / "d.jpg").write_bytes(b"nueva")
    assert subir(cfg) == {"historial": 1, "fotos": 1}
    tandas = sorted(p.name for p in (tmp_path / "nube" / "historial").iterdir())
    assert tandas == ["0000000001-0000000003.jsonl", "0000000004-0000000004.jsonl"]
    assert verificar(cfg)["ok"]


def test_nunca_pisa_lo_que_ya_subio(cfg, tmp_path):
    subir(cfg)
    # Se pierde la anotación de lo subido (o alguien la borra): no falla ni pisa.
    with sesion(cfg.db) as con:
        con.execute("DELETE FROM nube_subidos")
        con.execute("DELETE FROM nube_estado")
    (cfg.fotos / "a.jpg").write_bytes(b"otra foto")
    subir(cfg)
    assert (tmp_path / "nube" / "fotos" / "a.jpg").read_bytes() == b"foto a.jpg"
    assert verificar(cfg)["fotos_distintas"] == ["a.jpg"]


def test_detecta_y_recupera_fotos_borradas_o_cambiadas(cfg):
    subir(cfg)
    (cfg.fotos / "a.jpg").unlink()
    (cfg.fotos / "b.jpg").write_bytes(b"retocada")
    v = verificar(cfg)
    assert not v["ok"]
    assert v["fotos_borradas"] == ["a.jpg"] and v["fotos_distintas"] == ["b.jpg"]

    assert verificar(cfg, recuperar_fotos=True)["fotos_recuperadas"] == 2
    assert (cfg.fotos / "a.jpg").read_bytes() == b"foto a.jpg"
    assert (cfg.fotos / "b.jpg").read_bytes() == b"foto b.jpg"
    assert verificar(cfg)["ok"]


def test_detecta_lo_que_la_cadena_sola_no_ve(cfg):
    """Borrar los últimos registros o rehacer los hashes pasa la verificación
    local, pero no la comparación con la copia."""
    subir(cfg)
    with sesion(cfg.db) as con:
        con.execute("DELETE FROM historial WHERE id = 3")
        assert historial.verificar(con)["integro"]          # la cadena local no se entera
    assert verificar(cfg)["historial_borrado"] == [3]

    with sesion(cfg.db) as con:
        # Alguien cambia el registro 2 y recalcula todos los hashes.
        con.execute("UPDATE historial SET actor = 'otro' WHERE id = 2")
        previo = historial._INICIO
        for r in con.execute("SELECT * FROM historial ORDER BY id").fetchall():
            h = historial._hash(previo, r["hora"], r["actor"], r["accion"], r["objetivo"], r["detalle"], r["ip"])
            con.execute("UPDATE historial SET hash = ? WHERE id = ?", (h, r["id"]))
            previo = h
        assert historial.verificar(con)["integro"]
    v = verificar(cfg)
    assert v["historial_distinto"] == [2] and v["historial_borrado"] == [3]
    assert v["historial_nube_integro"]


def test_detecta_copia_del_historial_alterada(cfg, tmp_path):
    subir(cfg)
    tanda = next((tmp_path / "nube" / "historial").iterdir())
    filas = [json.loads(l) for l in tanda.read_text().splitlines()]
    filas[1]["actor"] = "otro"
    tanda.write_text("".join(json.dumps(f) + "\n" for f in filas))
    v = verificar(cfg)
    assert not v["historial_nube_integro"] and v["historial_nube_roto_en"] == 2


def test_un_error_queda_anotado(cfg):
    class SinInternet(nube.Carpeta):
        def subir(self, clave, datos):
            raise OSError("sin conexión")

    with pytest.raises(OSError):
        subir(cfg, SinInternet(cfg.nube_carpeta))
    with sesion(cfg.db) as con:
        e = nube.estado(con, cfg)
    assert "sin conexión" in e["ultimo_error"] and e["ultima_ok"] is None and e["atrasada"]
    assert e["pendientes"] == {"fotos": 3, "historial": 3}

    subir(cfg)
    with sesion(cfg.db) as con:
        e = nube.estado(con, cfg)
    assert e["ultimo_error"] is None and not e["atrasada"]
    assert e["pendientes"] == {"fotos": 0, "historial": 0}


def test_s3(cfg, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "prueba")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "prueba")
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="garage-copia")
        c = replace(cfg, nube_bucket="garage-copia", nube_region="us-east-1", nube_carpeta="")
        assert subir(c) == {"historial": 3, "fotos": 3}
        s3 = boto3.client("s3", region_name="us-east-1")
        claves = sorted(o["Key"] for o in s3.list_objects_v2(Bucket="garage-copia")["Contents"])
        assert claves == ["garage/fotos/a.jpg", "garage/fotos/b.jpg", "garage/fotos/b_patente.jpg",
                          "garage/historial/0000000001-0000000003.jsonl"]

        with sesion(c.db) as con:
            con.execute("DELETE FROM nube_subidos")
        (c.fotos / "a.jpg").unlink()
        assert subir(c)["fotos"] == 2                       # las otras ya estaban: no falla
        assert verificar(c)["fotos_borradas"] == ["a.jpg"]
        assert verificar(c, recuperar_fotos=True)["fotos_recuperadas"] == 1
        assert verificar(c)["ok"]


def test_panel_solo_para_el_dueno(cfg):
    subir(cfg)
    d = TestClient(api.app)
    d.post("/api/login", json={"usuario": "duena", "clave": CLAVE}, headers=CSRF)
    e = d.get("/api/nube").json()
    assert e["configurada"] and e["destino"].startswith("carpeta")
    assert d.get("/api/nube/verificar").json()["ok"]

    p = TestClient(api.app)
    p.post("/api/login", json={"usuario": "pedro", "clave": CLAVE}, headers=CSRF)
    assert p.get("/api/nube").status_code == 403
    assert p.get("/api/nube/verificar").status_code == 403


def test_panel_sin_copia_configurada(cfg, monkeypatch):
    monkeypatch.setattr(api, "CONFIG", replace(cfg, nube_carpeta=""))
    d = TestClient(api.app)
    d.post("/api/login", json={"usuario": "duena", "clave": CLAVE}, headers=CSRF)
    assert d.get("/api/nube").json()["configurada"] is False
    assert d.get("/api/nube/verificar").status_code == 409
