from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import api, auth
from app.config import CONFIG
from app.db import sesion

CSRF = {"X-Garage": "1"}
CLAVE = "una-clave-larga"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = replace(CONFIG, db=tmp_path / "g.db", fotos=tmp_path / "fotos")
    c.fotos.mkdir()
    (c.fotos / "x_patente.jpg").write_bytes(b"\xff\xd8foto")
    (tmp_path / "secreto.jpg").write_bytes(b"no")
    monkeypatch.setattr(api, "CONFIG", c)
    monkeypatch.setattr(api, "por_usuario", auth.Limitador(maximo=5, ventana=300))
    monkeypatch.setattr(api, "por_ip", auth.Limitador(maximo=20, ventana=300))
    with sesion(c.db) as con:
        auth.crear_usuario(con, "Duena", CLAVE)
    return c


@pytest.fixture
def cliente(cfg):
    return TestClient(api.app)


def entrar(cliente, usuario="duena", clave=CLAVE):
    return cliente.post("/api/login", json={"usuario": usuario, "clave": clave}, headers=CSRF)


COBRO = {"hora": "2026-12-17T01:00:00", "patente": "ab123cd", "monto": 3000}


# --- Claves -------------------------------------------------------------------

def test_hash_de_clave():
    h = auth.hash_clave("una-clave-larga")
    assert h.startswith("scrypt$") and "una-clave" not in h
    assert auth.verificar_clave("una-clave-larga", h)
    assert not auth.verificar_clave("otra-clave-larga", h)
    assert auth.hash_clave("x" * 10) != auth.hash_clave("x" * 10)  # sal distinta
    assert not auth.verificar_clave("x", "basura")


def test_clave_corta_rechazada(tmp_path):
    with sesion(tmp_path / "g.db") as con:
        with pytest.raises(ValueError):
            auth.crear_usuario(con, "x", "corta")


# --- Sin sesión no se ve nada ---------------------------------------------------

@pytest.mark.parametrize("ruta", ["/api/reporte", "/api/camaras", "/api/yo", "/fotos/x_patente.jpg"])
def test_sin_sesion_401(cliente, ruta):
    assert cliente.get(ruta).status_code == 401


def test_panel_redirige_al_login(cliente):
    r = cliente.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert cliente.get("/login").status_code == 200


def test_sin_docs_publicas(cliente):
    assert cliente.get("/docs").status_code == 404
    assert cliente.get("/openapi.json").status_code == 404


# --- Login --------------------------------------------------------------------

def test_login_y_logout(cliente):
    r = entrar(cliente, usuario="  DUENA ")
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    yo = cliente.get("/api/yo").json()
    assert yo["usuario"] == "duena" and yo["rol"] == "dueno"
    assert cliente.get("/api/reporte").status_code == 200
    assert cliente.get("/", follow_redirects=False).status_code == 200

    assert cliente.post("/api/logout", headers=CSRF).status_code == 200
    assert cliente.get("/api/yo").status_code == 401


def test_logout_invalida_la_sesion_en_el_servidor(cliente):
    entrar(cliente)
    token = cliente.cookies.get(api.COOKIE)
    cliente.post("/api/logout", headers=CSRF)
    # Aunque alguien se haya guardado la cookie, ya no sirve.
    otro = TestClient(api.app, cookies={api.COOKIE: token})
    assert otro.get("/api/yo").status_code == 401


def test_clave_incorrecta_y_usuario_inexistente_dan_el_mismo_error(cliente):
    a = entrar(cliente, clave="mal-mal-mal")
    b = entrar(cliente, usuario="nadie", clave="mal-mal-mal")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_sin_encabezado_csrf(cliente):
    r = cliente.post("/api/login", json={"usuario": "duena", "clave": CLAVE})
    assert r.status_code == 403


def test_bloqueo_por_intentos(cliente):
    for _ in range(5):
        assert entrar(cliente, clave="mal-mal-mal").status_code == 401
    # Bloqueado aunque ahora ponga la clave correcta.
    r = entrar(cliente)
    assert r.status_code == 429 and "min" in r.json()["detail"]


def test_cambiar_clave_cierra_sesiones(cliente, cfg):
    entrar(cliente)
    with sesion(cfg.db) as con:
        auth.crear_usuario(con, "duena", "clave-nueva-larga")
    assert cliente.get("/api/yo").status_code == 401


def test_sesion_vencida(cliente, cfg, monkeypatch):
    monkeypatch.setattr(api, "CONFIG", replace(cfg, horas_sesion=-1))
    entrar(cliente)
    assert cliente.get("/api/yo").status_code == 401


def test_estado_login(cliente, cfg):
    assert cliente.get("/api/estado-login").json() == {"hay_usuarios": True}
    with sesion(cfg.db) as con:
        con.execute("DELETE FROM usuarios")
    assert cliente.get("/api/estado-login").json() == {"hay_usuarios": False}


# --- Fotos --------------------------------------------------------------------

def test_fotos_con_sesion_y_sin_salir_de_la_carpeta(cliente):
    entrar(cliente)
    assert cliente.get("/fotos/x_patente.jpg").content == b"\xff\xd8foto"
    assert cliente.get("/fotos/..%2Fsecreto.jpg").status_code == 404
    assert cliente.get("/fotos/no_existe.jpg").status_code == 404


# --- Cobros: sesión o token de la caja -------------------------------------------

def test_cobro_sin_autenticar(cliente):
    assert cliente.post("/api/cobros", json=COBRO).status_code == 401


def test_cobro_desde_el_panel_pide_csrf(cliente):
    entrar(cliente)
    assert cliente.post("/api/cobros", json=COBRO).status_code == 403
    r = cliente.post("/api/cobros", json=COBRO, headers=CSRF)
    assert r.status_code == 201 and r.json()["patente"] == "AB123CD"


def test_cobro_con_token_de_la_caja(cliente, cfg):
    with sesion(cfg.db) as con:
        token = auth.crear_token(con, "caja")
        assert token.startswith("gp_")
        # En la base no queda el token, solo su hash.
        assert token not in str([tuple(r) for r in con.execute("SELECT * FROM tokens_api")])
    r = cliente.post("/api/cobros", json=COBRO, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 201
    r = cliente.post("/api/cobros", json=COBRO, headers={"Authorization": "Bearer gp_falso"})
    assert r.status_code == 401
    # El token sirve solo para cargar cobros, no para ver el panel.
    assert cliente.get("/api/reporte", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_borrar_token(cfg):
    with sesion(cfg.db) as con:
        token = auth.crear_token(con, "caja")
        id_ = auth.listar_tokens(con)[0]["id"]
        assert auth.borrar_token(con, id_)
        assert auth.token_valido(con, token) is None


def test_encabezados_de_seguridad(cliente):
    r = cliente.get("/login")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_conexion_usable_desde_otro_hilo(cfg):
    """FastAPI abre la conexión de un pedido en un hilo y puede usarla en otro."""
    import threading

    resultado = []
    with sesion(cfg.db) as con:
        h = threading.Thread(target=lambda: resultado.append(auth.hay_usuarios(con)))
        h.start()
        h.join()
    assert resultado == [True]
