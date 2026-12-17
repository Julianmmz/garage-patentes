"""Cruza lo que vieron las cámaras con lo que se cobró.

Es el núcleo del sistema: arma las estadías (entrada + salida de cada auto),
calcula cuánto se tendría que haber cobrado y lo compara con los cobros
cargados. Cada diferencia se convierte en una alerta con la foto que la
respalda, para que una persona la confirme. El sistema no acusa a nadie por
su cuenta: el OCR se puede equivocar.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from .config import Config
from .patentes import parecidas

GRAVEDAD_ORDEN = {"alta": 0, "media": 1, "baja": 2, "info": 3}


@dataclass
class Alerta:
    tipo: str
    gravedad: str          # alta, media, baja, info
    hora: str
    patente: str | None
    detalle: str
    fotos: list[str] = field(default_factory=list)
    monto: int = 0         # plata en juego, si aplica
    plata: str = ""        # la parte del texto con montos (solo la ve el dueño)


@dataclass
class Estadia:
    patente: str
    entrada: str | None
    salida: str | None
    minutos: int | None
    categoria: str          # cliente, abonado, personal, proveedor
    esperado: int
    cobrado: int
    estado: str             # ok, sin_cobro, cobro_menor, adentro, revisar
    fotos: list[str] = field(default_factory=list)
    confianza: float = 1.0
    notas: list[str] = field(default_factory=list)


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _lapso(corte: dict) -> str:
    """'de 03:10 a 03:50', o 'desde las 03:10 y sigue así' si el corte está en curso."""
    if corte.get("en_curso"):
        return f"desde las {_dt(corte['desde']):%H:%M} y sigue así"
    return f"de {_dt(corte['desde']):%H:%M} a {_dt(corte['hasta']):%H:%M}"


def _pesos(n: int) -> str:
    return f"${n:,}".replace(",", ".")


def _fotos(*pasadas) -> list[str]:
    return [p[k] for p in pasadas if p for k in ("recorte", "foto") if p.get(k)]


def _buscar_abonado(patente: str, hora: datetime, abonados: dict[str, dict]):
    """Devuelve (abonado, coincidencia_exacta)."""
    candidato = abonados.get(patente)
    exacta = True
    if candidato is None:
        exacta = False
        candidato = next((a for p, a in abonados.items() if parecidas(patente, p)), None)
    if candidato is None:
        return None, True
    return candidato, exacta


def conciliar(pasadas: list[dict], cortes: list[dict], cobros: list[dict],
              abonados: list[dict], cfg: Config, fin_turno: datetime | None = None) -> dict:
    pasadas = sorted(pasadas, key=lambda p: p["inicio"])
    cobros = sorted(cobros, key=lambda c: c["hora"])
    abon = {a["patente"]: a for a in abonados}
    alertas: list[Alerta] = []
    estadias: list[Estadia] = []

    # 1) Armar estadías: cada salida se empareja con la entrada abierta de la
    #    misma patente (o una casi igual, por si el OCR erró un carácter).
    abiertas: list[dict] = []
    pares: list[tuple[dict | None, dict | None, bool]] = []  # (entrada, salida, aproximado)
    for p in pasadas:
        if p["camara"] == "entrada":
            abiertas.append(p)
            continue
        entrada = next((e for e in abiertas if e["patente"] == p["patente"]), None)
        aproximado = False
        if entrada is None:
            entrada = next((e for e in abiertas if parecidas(e["patente"], p["patente"])), None)
            aproximado = entrada is not None
        if entrada is not None:
            abiertas.remove(entrada)
        pares.append((entrada, p, aproximado))
    pares.extend((e, None, False) for e in abiertas)
    pares.sort(key=lambda par: (par[0] or par[1])["inicio"])

    cobros_libres = list(cobros)
    gracia = timedelta(minutes=cfg.minutos_gracia_cobro)

    for entrada, salida, aproximado in pares:
        ref = entrada or salida
        # Si hubo desacuerdo, se queda la lectura más confiable.
        lecturas = [x for x in (entrada, salida) if x]
        mejor = max(lecturas, key=lambda x: x["confianza"])
        patente = mejor["patente"]
        confianza = min(x["confianza"] for x in lecturas)
        hora_ref = _dt(ref["inicio"])
        fotos = _fotos(entrada, salida)
        notas = []
        if aproximado:
            notas.append(f"Entrada leída como {entrada['patente']} y salida como "
                         f"{salida['patente']}: se tomaron como el mismo auto.")

        abonado, exacto = _buscar_abonado(patente, hora_ref, abon)
        categoria = "cliente"
        if abonado:
            vence = abonado.get("vence")
            if vence and _dt(vence) < hora_ref:
                alertas.append(Alerta(
                    "abonado_vencido", "media", ref["inicio"], patente,
                    f"Abono de {abonado.get('nombre') or patente} vencido el {vence[:10]}: "
                    "se trata como cliente.", fotos))
            else:
                categoria = abonado.get("tipo") or "abonado"
                if categoria == "mensual":
                    categoria = "abonado"
                if not exacto:
                    notas.append(f"Coincide aproximadamente con el abonado {abonado['patente']}.")

        minutos = None
        if entrada and salida:
            minutos = int((_dt(salida["inicio"]) - _dt(entrada["inicio"])).total_seconds() // 60)
        esperado = cfg.tarifa.calcular(minutos) if (minutos is not None and categoria == "cliente") else 0

        # 2) Cobros de esta estadía: misma patente (o casi) entre la entrada
        #    y un rato después de la salida.
        desde = _dt(entrada["inicio"]) if entrada else hora_ref - timedelta(hours=24)
        hasta = (_dt(salida["inicio"]) + gracia) if salida else (fin_turno or datetime.max)
        asociados = []
        for c in list(cobros_libres):
            if not (desde <= _dt(c["hora"]) <= hasta):
                continue
            if c["patente"] == patente or (entrada and c["patente"] == entrada["patente"]) \
                    or (salida and c["patente"] == salida["patente"]):
                asociados.append(c)
            elif parecidas(c["patente"], patente):
                asociados.append(c)
                notas.append(f"Cobro cargado como {c['patente']}, leído por la cámara como {patente}.")
        for c in asociados:
            cobros_libres.remove(c)
        cobrado = sum(c["monto"] for c in asociados)

        # 3) Estado y alertas.
        estado = "ok"
        if salida is None:
            estado = "adentro"
            fin = fin_turno or _dt(pasadas[-1]["fin"])
            cortes_salida = [c for c in cortes if c["camara"] == "salida"
                             and _dt(c["hasta"]) > hora_ref and _dt(c["desde"]) < fin]
            if cortes_salida and categoria == "cliente":
                c = cortes_salida[0]
                estimado = cfg.tarifa.calcular((_dt(c["desde"]) - hora_ref).total_seconds() / 60)
                estado = "revisar"
                alertas.append(Alerta(
                    "sin_salida_con_corte", "alta", ref["inicio"], patente,
                    f"Entró a las {hora_ref:%H:%M} y no hay salida registrada, pero la cámara de "
                    f"salida {'está' if c.get('en_curso') else 'estuvo'} "
                    f"{'tapada' if c['tipo'] == 'tapada' else 'sin señal'} "
                    f"{_lapso(c)}. Verificar si el auto "
                    "sigue en el garage.", fotos, estimado - cobrado))
            else:
                alertas.append(Alerta(
                    "sigue_adentro", "info", ref["inicio"], patente,
                    f"Entró a las {hora_ref:%H:%M} y sigue adentro al cierre del turno.", fotos))
        elif entrada is None:
            estado = "revisar"
            alertas.append(Alerta(
                "salida_sin_entrada", "media", salida["inicio"], patente,
                "Salió pero no hay entrada registrada (pudo entrar antes del período, o la "
                "cámara de entrada no lo leyó).", fotos))
        elif categoria == "cliente":
            if cobrado == 0 and esperado > 0:
                estado = "sin_cobro"
                alertas.append(Alerta(
                    "salida_sin_cobro", "alta", salida["inicio"], patente,
                    f"Estuvo {minutos // 60} h {minutos % 60:02d} min "
                    f"({hora_ref:%H:%M} a {_dt(salida['inicio']):%H:%M}) y no hay ningún cobro "
                    "cargado.", fotos, esperado, f"Tarifa: {_pesos(esperado)}."))
            elif esperado - cobrado > cfg.diferencia_tolerada:
                estado = "cobro_menor"
                alertas.append(Alerta(
                    "cobro_menor", "alta", salida["inicio"], patente,
                    f"Estuvo {minutos // 60} h {minutos % 60:02d} min y lo cobrado no cubre la tarifa.",
                    fotos, esperado - cobrado,
                    f"Tarifa {_pesos(esperado)}, cobrado {_pesos(cobrado)}."))

        if confianza < cfg.confianza_minima:
            if estado == "ok":
                estado = "revisar"
            alertas.append(Alerta(
                "lectura_dudosa", "media", ref["inicio"], patente,
                f"Lectura con confianza baja ({confianza:.0%}). Confirmar la patente en la foto.",
                fotos))

        estadias.append(Estadia(
            patente=patente,
            entrada=entrada["inicio"] if entrada else None,
            salida=salida["inicio"] if salida else None,
            minutos=minutos, categoria=categoria, esperado=esperado, cobrado=cobrado,
            estado=estado, fotos=fotos, confianza=round(confianza, 3), notas=notas))

    for c in cobros_libres:
        alertas.append(Alerta(
            "cobro_sin_vehiculo", "baja", c["hora"], c["patente"],
            "Cobro sin un auto detectado que coincida (¿patente mal tipeada en la caja?).",
            plata=f"Monto: {_pesos(c['monto'])}."))

    for c in cortes:
        mins = int((_dt(c["hasta"]) - _dt(c["desde"])).total_seconds() // 60)
        que = "tapada o a oscuras" if c["tipo"] == "tapada" else "sin enviar imágenes"
        alertas.append(Alerta(
            "corte_camara", "alta", c["desde"], None,
            f"Cámara de {c['camara']} {que} {_lapso(c)} ({mins} min)."))

    alertas.sort(key=lambda a: (GRAVEDAD_ORDEN[a.gravedad], a.hora))
    clientes = [e for e in estadias if e.categoria == "cliente"]
    return {
        "resumen": {
            "vehiculos": len(estadias),
            "clientes": len(clientes),
            "abonados": len(estadias) - len(clientes),
            "esperado": sum(e.esperado for e in clientes),
            "cobrado": sum(c["monto"] for c in cobros),
            "en_riesgo": sum(a.monto for a in alertas if a.gravedad == "alta"),
            "alertas_altas": sum(a.gravedad == "alta" for a in alertas),
            "alertas": len([a for a in alertas if a.gravedad != "info"]),
        },
        "alertas": [asdict(a) for a in alertas],
        "estadias": [asdict(e) for e in estadias],
        "cortes": cortes,
    }
