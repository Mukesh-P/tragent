"""FastAPI entry point. `make dev` or `uvicorn app.main:app --reload`."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api.routes import router
from .config import get_settings
from .database import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


settings = get_settings()

app = FastAPI(
    title="Tragent",
    version="0.1.0",
    description=(
        "A markets research agent. Collects news and price data across India, "
        "the US, Singapore and Malaysia plus the global commodity, currency and "
        "rates complex; scores it into driver states; enumerates the full "
        "scenario space; and reasons over the result with Claude.\n\n"
        "Research only — never order generation. Algotra integration is defined "
        "but deliberately disabled."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")


@app.get("/")
def root() -> JSONResponse:
    return JSONResponse(
        {
            "app": "Tragent",
            "docs": "/docs",
            "start_here": "/api/health",
            "llm_configured": settings.llm_configured,
        }
    )
