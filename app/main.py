from __future__ import annotations

import json
import logging
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.session import SessionManager
from app.validation import RequestValidationError

logger = logging.getLogger("night_watch")


def create_app() -> FastAPI:
    app = FastAPI(title="Night Watch", version="1.0.0")
    session_manager = SessionManager()
    app.state.session_manager = session_manager

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/decide")
    async def decide(request: Request) -> JSONResponse:
        try:
            raw = await request.body()
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

        try:
            status_code, body = await session_manager.handle_event(payload)
            return JSONResponse(status_code=status_code, content=body)
        except RequestValidationError as exc:
            return JSONResponse(status_code=exc.status_code, content={"error": exc.error_code})
        except Exception:
            logger.exception("Unhandled error in /decide")
            return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})

    return app


app = create_app()
