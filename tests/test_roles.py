import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import api, auth
from app.config import CONFIG
from app.db import conectar, sesion

CSRF = {"X-Garage": "1"}
CLAVE = "una-clave-larga"
COBRO = {"hora": "2026-12-17T01:30:00", "patente": "AB123CD", "monto": 3000, "operador": "sereno"}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = replace(CONFIG, db=tmp_path / "g.db", fotos=tmp_path / "fotos")
    c.fotos.mkdir()
    monkeypatch.setattr(api, "CONFIG", c)
    monkeypatch.setattr(api, "por_usuario", auth.Limitador())
    monkeypatch.setattr(api, "por_ip", auth.Limitador())
    with sesion(c.db) as con:
        assert auth.crear_usuario(con, "duena", CLAVE) == "dueno"       # el primero es dueño
        assert auth.crear_usuario(con, "pedro", CLAVE) == "encargado"   # los demás, encargados
        # Un turno mínimo: un auto que salió sin pagar y un cobro de otro.
        con.executemany("INSERT INTO pasadas (camara, inicio, fin, patente, confianza, lecturas) "
                        "VALUES (?,?,?,?,?, '[]')", [
                            ("entrada", "2026-12-17T01:00:00", "2026-12-17T01:00:02", "KPQ318", 0.99),
                            ("salida", "2026-12-17T02:30:00", "2026-12-17T02:30:02", "KPQ318", 0.99)])
        con.execute("INSERT INTO cobros (hora, patente, monto) VALUES ('2026-12-17T01:10:00', 'AE999XK', 2500)")
    return c


def cliente_de(usuario):
    c = TestClient(api.app)
    assert c.post("/api/login", json={"usuario": usuario, "clave": CLAVE}, headers=CSRF).status_code == 200
    return c


REPORTE = "/api/reporte?desde=2026-12-17T00:00:00&hasta=2026-12-17T06:00:00"


def test_dueno_ve_la_plata(cfg):
    r = cliente_de("duena").get(REPORTE).json()
    assert r["resumen"]["en_riesgo"] == 4500
    sin_cobro = next(a for a in r["alertas"] if a["tipo"] == "salida_sin_cobro")
    assert sin_cobro["monto"] == 4500 and "$4.500" in sin_cobro["plata"]
    assert r["cobros"][0]["monto"] == 2500


def test_encargado_ve_los_montos(cfg):
    r = cliente_de("pedro").get(REPORTE).json()
    assert r["resumen"]["en_riesgo"] == 4500
    assert next(a for a in r["alertas"] if a["tipo"] == "salida_sin_cobro")["monto"] == 4500
    assert r["cobros"][0]["monto"] == 2500


def test_rol_sin_ver_plata_no_recibe_montos(cfg, monkeypatch):
    """Si se le saca 'ver_plata' a un rol, la API deja de mandarle los montos."""
    monkeypatch.setitem(auth.PERMISOS, "encargado", {"ver_panel", "cargar_cobros"})
    c = cliente_de("pedro")
    texto = c.get(REPORTE).text
    r = c.get(REPORTE).json()
    # Ve que el auto salió sin pagar, pero no cuánto ni los totales.
    assert any(a["tipo"] == "salida_sin_cobro" for a in r["alertas"])
    assert "en_riesgo" not in r["resumen"] and "esperado" not in r["resumen"]
    assert all(a["monto"] == 0 and a["plata"] == "" for a in r["alertas"])
    assert all(e["esperado"] is None and e["cobrado"] is None for e in r["estadias"])
    assert all("monto" not in c_ for c_ in r["cobros"])
    assert "4.500" not in texto and "4500" not in texto and "2500" not in texto


def test_yo_informa_rol_y_permisos(cfg):
    yo = cliente_de("pedro").get("/api/yo").json()
    assert yo["rol"] == "encargado" and yo["nombre_rol"] == "encargado"
    assert "administrar" not in yo["permisos"]
    assert {"cargar_cobros", "ver_plata"} <= set(yo["permisos"])


@pytest.mark.parametrize("metodo,ruta,cuerpo", [
    ("get", "/api/usuarios", None),
    ("post", "/api/usuarios", {"usuario": "nuevo", "clave": CLAVE, "rol": "dueno"}),
    ("patch", "/api/usuarios/pedro", {"rol": "dueno"}),
    ("delete", "/api/usuarios/duena", None),
    ("get", "/api/tokens", None),
    ("post", "/api/tokens", {"nombre": "caja"}),
])
def test_encargado_no_administra(cfg, metodo, ruta, cuerpo):
    c = cliente_de("pedro")
    kwargs = {"headers": CSRF} | ({"json": cuerpo} if cuerpo else {})
    assert getattr(c, metodo)(ruta, **kwargs).status_code == 403


def test_cobros_quedan_firmados(cfg):
    assert cliente_de("pedro").post("/api/cobros", json=COBRO, headers=CSRF).status_code == 201
    with sesion(cfg.db) as con:
        token = auth.crear_token(con, "caja")
    TestClient(api.app).post("/api/cobros", json=COBRO, headers={"Authorization": f"Bearer {token}"})
    with sesion(cfg.db) as con:
        firmas = [r[0] for r in con.execute("SELECT cargado_por FROM cobros WHERE cargado_por IS NOT NULL")]
    assert firmas == ["pedro", "token:caja"]
    # El dueño ve quién cargó cada cobro.
    cobros = cliente_de("duena").get(REPORTE).json()["cobros"]
    assert {c["cargado_por"] for c in cobros} >= {"pedro", "token:caja"}


def test_dueno_administra_usuarios(cfg):
    c = cliente_de("duena")
    r = c.post("/api/usuarios", json={"usuario": "Laura", "clave": CLAVE, "rol": "encargado"}, headers=CSRF)
    assert r.status_code == 201 and r.json() == {"usuario": "laura", "rol": "encargado"}
    assert c.post("/api/usuarios", json={"usuario": "laura", "clave": CLAVE, "rol": "encargado"},
                  headers=CSRF).status_code == 409
    assert c.post("/api/usuarios", json={"usuario": "x y", "clave": CLAVE, "rol": "encargado"},
                  headers=CSRF).status_code == 400
    assert c.post("/api/usuarios", json={"usuario": "z1", "clave": CLAVE, "rol": "jefe"},
                  headers=CSRF).status_code == 400
    assert c.patch("/api/usuarios/laura", json={"rol": "dueño"}, headers=CSRF).json()["rol"] == "dueno"
    assert {u["usuario"]: u["rol"] for u in c.get("/api/usuarios").json()} == \
        {"duena": "dueno", "laura": "dueno", "pedro": "encargado"}
    assert c.delete("/api/usuarios/pedro", headers=CSRF).status_code == 200
    assert c.delete("/api/usuarios/pedro", headers=CSRF).status_code == 404


def test_el_cambio_de_rol_vale_enseguida(cfg):
    pedro = cliente_de("pedro")
    assert pedro.get("/api/usuarios").status_code == 403
    cliente_de("duena").patch("/api/usuarios/pedro", json={"rol": "dueno"}, headers=CSRF)
    assert pedro.get("/api/usuarios").status_code == 200   # sin volver a entrar


def test_borrar_usuario_cierra_su_sesion(cfg):
    pedro = cliente_de("pedro")
    cliente_de("duena").delete("/api/usuarios/pedro", headers=CSRF)
    assert pedro.get("/api/yo").status_code == 401


def test_siempre_queda_un_dueno(cfg):
    c = cliente_de("duena")
    assert c.delete("/api/usuarios/duena", headers=CSRF).status_code == 400   # a sí misma
    r = c.patch("/api/usuarios/duena", json={"rol": "encargado"}, headers=CSRF)
    assert r.status_code == 400 and "único dueño" in r.json()["detail"]
    with sesion(cfg.db) as con:
        with pytest.raises(auth.ErrorUsuario):
            auth.borrar_usuario(con, "duena")
        with pytest.raises(auth.ErrorUsuario):
            auth.crear_usuario(con, "duena", CLAVE, "encargado")


def test_dueno_crea_y_revoca_tokens(cfg):
    c = cliente_de("duena")
    token = c.post("/api/tokens", json={"nombre": "caja"}, headers=CSRF).json()["token"]
    id_ = c.get("/api/tokens").json()[0]["id"]
    caja = TestClient(api.app)
    auth_caja = {"Authorization": f"Bearer {token}"}
    assert caja.post("/api/cobros", json=COBRO, headers=auth_caja).status_code == 201
    assert c.delete(f"/api/tokens/{id_}", headers=CSRF).status_code == 200
    assert caja.post("/api/cobros", json=COBRO, headers=auth_caja).status_code == 401


def test_migracion_de_base_sin_roles(tmp_path):
    """Una base creada antes de los roles: sus usuarios quedan como dueños."""
    ruta = tmp_path / "vieja.db"
    vieja = sqlite3.connect(ruta)
    vieja.executescript("""
        CREATE TABLE usuarios (usuario TEXT PRIMARY KEY, clave_hash TEXT NOT NULL,
                               creado TEXT NOT NULL, ultimo_ingreso TEXT);
        INSERT INTO usuarios VALUES ('ana', 'x', '2026-01-01', NULL);
        CREATE TABLE cobros (id INTEGER PRIMARY KEY, hora TEXT NOT NULL, patente TEXT NOT NULL,
                             monto INTEGER NOT NULL, medio TEXT, operador TEXT);
    """)
    vieja.commit()
    vieja.close()
    con = conectar(ruta)
    assert auth.rol_de(con, "ana") == "dueno"
    assert "cargado_por" in {r[1] for r in con.execute("PRAGMA table_info(cobros)")}
    # Los usuarios nuevos ya no son dueños por defecto.
    assert auth.crear_usuario(con, "beto", CLAVE) == "encargado"
