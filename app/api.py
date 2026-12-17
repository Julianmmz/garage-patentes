"""API y panel web.

    uvicorn app.api:app --reload
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import CONFIG
from .datos import rango_datos, registrar_cobro, reporte
from .db import sesion
from .patentes import es_valida, normalizar

ESTATICOS = Path(__file__).parent / "static"

app = FastAPI(title="Control de patentes del garage")
CONFIG.fotos.mkdir(parents=True, exist_ok=True)
app.mount("/fotos", StaticFiles(directory=CONFIG.fotos), name="fotos")


@app.get("/", include_in_schema=False)
def panel():
    return FileResponse(ESTATICOS / "index.html")


@app.get("/api/reporte")
def api_reporte(desde: datetime | None = Query(None), hasta: datetime | None = Query(None)):
    with sesion(CONFIG.db) as con:
        if desde is None or hasta is None:
            ini, fin = rango_datos(con)
            if ini is None:
                ahora = datetime.now()
                ini, fin = (ahora - timedelta(hours=12)).isoformat(), ahora.isoformat()
            desde = desde or datetime.fromisoformat(ini).replace(minute=0, second=0)
            hasta = hasta or datetime.fromisoformat(fin) + timedelta(minutes=1)
        return reporte(con, CONFIG, desde, hasta)


class Cobro(BaseModel):
    hora: datetime
    patente: str = Field(min_length=6, max_length=9)
    monto: int = Field(ge=0)
    medio: str | None = None
    operador: str | None = None


@app.post("/api/cobros", status_code=201)
def api_cobro(c: Cobro):
    """Lo llama el sistema de caja (o se carga a mano) cada vez que se cobra."""
    patente = normalizar(c.patente)
    if not es_valida(patente):
        raise HTTPException(422, f"'{c.patente}' no es una patente argentina válida")
    with sesion(CONFIG.db) as con:
        id_ = registrar_cobro(con, c.hora.isoformat(), patente, c.monto, c.medio, c.operador)
    return {"id": id_, "patente": patente}
