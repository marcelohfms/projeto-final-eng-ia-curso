"""Painel de gestão público: /painel (página) e /painel/dados (JSON agregado).

Só existe com banco (DATABASE_URL); sem ele, as duas rotas respondem 404.
"""

import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.db.dashboard import CachedDashboard

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/painel")

PAGE = (Path(__file__).parent / "painel.html").read_text(encoding="utf-8")


def _dashboard(request: Request) -> CachedDashboard:
    dashboard = getattr(request.app.state, "dashboard", None)
    if dashboard is None:
        raise HTTPException(status_code=404)
    return dashboard


@router.get("", response_class=HTMLResponse)
async def painel(request: Request) -> HTMLResponse:
    _dashboard(request)
    return HTMLResponse(PAGE, headers={"Cache-Control": "no-cache"})


@router.get("/dados")
async def painel_dados(request: Request) -> JSONResponse:
    dashboard = _dashboard(request)
    try:
        data = await dashboard.get()
    except Exception:
        logger.exception("Falha ao montar os dados do painel")
        raise HTTPException(status_code=503, detail="Dados do painel indisponíveis no momento")
    return JSONResponse(data, headers={"Cache-Control": "public, max-age=60"})
