from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import api, auth, historial
from app.config import CONFIG
from app.db import sesion

CSRF = {"X-Garage": "1"}
CLAVE = "una-clave-larga"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = replace(CONFIG, db=tmp_path / "g.db", fotos=tmp_path / "fotos")
    c.fotos.mkdir()
    monkeypatch.setattr(api, "CONFIG", c)
    monkeypatch.setattr(api, "por_usuario", auth.Limitador())
    monkeypatch.setattr(api, "por_ip", auth.Limitador())
    with sesion(c.db) as con:
        auth.crear_usuario(con, "duena", CLAVE)           # desde la terminal
        auth.crear_usuario(con, "pedro", CLAVE)
    return c


def entrar(usuario, clave=CLAVE):
    c = TestClient(api.app)
    c.post("/api/login", json={"usuario": usuario, "clave": clave}, headers=CSRF)
    return c


def acciones(cfg, ingresos=True):
    with sesion(cfg.db) as con:
        return [(r["actor"], r["accion"], r["objetivo"], r["detalle"])
                for r in reversed(historial.listar(con, 100, ingresos))]


def test_registra_cambios_con_quien_los_hizo(cfg):
    d = entrar("duena")
    d.post("/api/usuarios", json={"usuario": "laura", "clave": CLAVE, "rol": "encargado"}, headers=CSRF)
    d.patch("/api/usuarios/laura", json={"rol": "dueno"}, headers=CSRF)
    d.patch("/api/usuarios/laura", json={"clave": "otra-clave-larga"}, headers=CSRF)
    d.delete("/api/usuarios/pedro", headers=CSRF)
    token = d.post("/api/tokens", json={"nombre": "caja"}, headers=CSRF).json()["token"]
    id_ = d.get("/api/tokens").json()[0]["id"]
    d.delete(f"/api/tokens/{id_}", headers=CSRF)

    assert acciones(cfg, ingresos=False) == [
        ("terminal", "usuario_creado", "duena", "rol dueño"),
        ("terminal", "usuario_creado", "pedro", "rol encargado"),
        ("duena", "usuario_creado", "laura", "rol encargado"),
        ("duena", "rol_cambiado", "laura", "de encargado a dueño"),
        ("duena", "clave_cambiada", "laura", None),
        ("duena", "usuario_borrado", "pedro", "era encargado"),
        ("duena", "token_creado", "caja", f"id {id_}"),
        ("duena", "token_revocado", "caja", f"id {id_}"),
    ]
    with sesion(cfg.db) as con:
        texto = str([tuple(r) for r in con.execute("SELECT * FROM historial")])
    # Nunca se guardan claves ni tokens.
    assert CLAVE not in texto and "otra-clave-larga" not in texto and token not in texto


def test_cambios_que_no_se_hacen_no_se_registran(cfg):
    d = entrar("duena")
    antes = acciones(cfg)
    d.patch("/api/usuarios/duena", json={"rol": "encargado"}, headers=CSRF)   # único dueño: rechazado
    d.patch("/api/usuarios/pedro", json={"rol": "encargado"}, headers=CSRF)   # ya era encargado
    entrar("pedro").post("/api/usuarios", json={"usuario": "x1", "clave": CLAVE, "rol": "dueno"},
                         headers=CSRF)                                          # sin permiso
    assert acciones(cfg) == antes + [("pedro", "ingreso", "pedro", None)]


def test_registra_ingresos_y_fallidos_sin_guardar_lo_escrito(cfg):
    entrar("duena")
    entrar("duena", clave="mal-mal-mal")
    entrar("mi-clave-secreta", clave="lo-que-sea-1")   # alguien puso la clave en el usuario
    registros = acciones(cfg)[-3:]
    assert registros == [
        ("duena", "ingreso", "duena", None),
        ("duena", "ingreso_fallido", "duena", "clave incorrecta"),
        ("?", "ingreso_fallido", None, "usuario inexistente"),
    ]
    assert "mi-clave-secreta" not in str(acciones(cfg))
    with sesion(cfg.db) as con:
        assert all(r["ip"] for r in historial.listar(con, 3))


def test_solo_el_dueno_ve_el_historial(cfg):
    assert entrar("pedro").get("/api/historial").status_code == 403
    assert TestClient(api.app).get("/api/historial").status_code == 401
    r = entrar("duena").get("/api/historial?ingresos=false").json()
    # 2 usuarios creados + los ingresos de pedro y de la dueña
    assert r["integridad"] == {"integro": True, "registros": 4, "roto_en": None}
    assert all(x["accion"] not in historial.INGRESOS for x in r["registros"])
    assert r["registros"][0]["id"] > r["registros"][-1]["id"]   # lo más nuevo primero


def test_no_se_puede_editar_por_la_api(cfg):
    d = entrar("duena")
    for metodo in ("post", "put", "patch", "delete"):
        assert getattr(d, metodo)("/api/historial", headers=CSRF).status_code == 405


def test_detecta_modificaciones_hechas_a_mano(cfg):
    entrar("duena")
    with sesion(cfg.db) as con:
        assert historial.verificar(con)["integro"]
        # Alguien edita la base para ocultar quién creó un usuario.
        con.execute("UPDATE historial SET actor = 'pedro' WHERE id = 1")
        con.commit()
        assert historial.verificar(con) == {"integro": False, "registros": 1, "roto_en": 1}


def test_detecta_registros_borrados_del_medio(cfg):
    entrar("duena")
    with sesion(cfg.db) as con:
        con.execute("DELETE FROM historial WHERE id = 2")
        con.commit()
        v = historial.verificar(con)
    assert not v["integro"] and v["roto_en"] == 3
    assert entrar("duena").get("/api/historial").json()["integridad"]["integro"] is False


def test_accion_desconocida(cfg):
    with sesion(cfg.db) as con, pytest.raises(ValueError):
        historial.registrar(con, "x", "borrar_todo")
