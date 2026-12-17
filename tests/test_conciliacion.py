from datetime import datetime

from app.conciliacion import conciliar
from app.config import Config, Tarifa

CFG = Config()
FIN = datetime(2026, 12, 17, 8, 0)


def pasada(camara, hora, patente, conf=0.99):
    iso = f"2026-12-17T{hora}:00"
    return {"camara": camara, "inicio": iso, "fin": iso, "patente": patente, "confianza": conf,
            "foto": None, "recorte": None}


def cobro(hora, patente, monto):
    return {"hora": f"2026-12-17T{hora}:00", "patente": patente, "monto": monto}


def tipos(r):
    return sorted(a["tipo"] for a in r["alertas"])


def test_tarifa():
    t = Tarifa(precio_hora=3000, fraccion_min=30, tolerancia_min=10, tope=18000)
    assert t.calcular(5) == 0
    assert t.calcular(40) == 3000
    assert t.calcular(61) == 4500
    assert t.calcular(95) == 6000
    assert t.calcular(60 * 12) == 18000


def test_cobro_correcto_no_genera_alertas():
    r = conciliar([pasada("entrada", "01:00", "AB123CD"), pasada("salida", "02:00", "AB123CD")],
                  [], [cobro("02:00", "AB123CD", 3000)], [], CFG, FIN)
    assert tipos(r) == []
    assert r["estadias"][0]["estado"] == "ok"


def test_salida_sin_cobro():
    r = conciliar([pasada("entrada", "01:00", "AB123CD"), pasada("salida", "02:30", "AB123CD")],
                  [], [], [], CFG, FIN)
    assert tipos(r) == ["salida_sin_cobro"]
    assert r["alertas"][0]["monto"] == 4500  # 1 h 30 min


def test_cobro_menor():
    r = conciliar([pasada("entrada", "01:00", "AB123CD"), pasada("salida", "04:00", "AB123CD")],
                  [], [cobro("04:00", "AB123CD", 3000)], [], CFG, FIN)
    assert tipos(r) == ["cobro_menor"]
    assert r["alertas"][0]["monto"] == 9000 - 3000


def test_abonado_no_paga_y_vencido_si():
    abonados = [{"patente": "ABC123", "tipo": "mensual", "vence": "2027-01-01"},
                {"patente": "XYZ789", "tipo": "mensual", "vence": "2026-12-01", "nombre": "Gómez"}]
    r = conciliar([pasada("entrada", "01:00", "ABC123"), pasada("salida", "03:00", "ABC123"),
                   pasada("entrada", "01:00", "XYZ789"), pasada("salida", "03:00", "XYZ789")],
                  [], [], abonados, CFG, FIN)
    assert tipos(r) == ["abonado_vencido", "salida_sin_cobro"]


def test_error_de_ocr_entre_entrada_y_salida_se_empareja():
    r = conciliar([pasada("entrada", "01:00", "DIL150", 0.9), pasada("salida", "02:00", "OIL150")],
                  [], [cobro("02:00", "OIL150", 3000)], [], CFG, FIN)
    assert tipos(r) == []
    assert r["estadias"][0]["patente"] == "OIL150"


def test_cobro_con_error_de_tipeo_se_asocia():
    r = conciliar([pasada("entrada", "01:00", "AC310TG"), pasada("salida", "02:00", "AC310TG")],
                  [], [cobro("02:00", "AC310TC", 3000)], [], CFG, FIN)
    assert tipos(r) == []
    assert r["estadias"][0]["notas"]


def test_sin_salida_con_camara_tapada():
    cortes = [{"camara": "salida", "desde": "2026-12-17T03:10:00", "hasta": "2026-12-17T03:50:00",
               "tipo": "tapada"}]
    r = conciliar([pasada("entrada", "01:30", "GHJ459")], cortes, [], [], CFG, FIN)
    assert tipos(r) == ["corte_camara", "sin_salida_con_corte"]


def test_lectura_dudosa_y_cobro_sin_vehiculo():
    r = conciliar([pasada("entrada", "01:00", "AB123CD", 0.3), pasada("salida", "02:00", "AB123CD", 0.3)],
                  [], [cobro("02:00", "AB123CD", 3000), cobro("03:00", "KPQ318", 3000)], [], CFG, FIN)
    assert tipos(r) == ["cobro_sin_vehiculo", "lectura_dudosa"]
