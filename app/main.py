import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.database import Base, engine
from app.routers import admin, auth, calls, catalog, contact, diagnostics, shop, voice

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()

@asynccontextmanager
async def lifespan(_: FastAPI):
    # Creates missing tables. For schema changes in production, add Alembic migrations.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    lifespan=lifespan,
    title=f"{settings.APP_NAME} API",
    description="Hybrid / EV battery diagnostic, repair & shop – with an AI phone agent.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", tags=["health"])
def health():
    return {"status": "ok", "app": settings.APP_NAME, "llm": settings.LLM_PROVIDER}


for r in (catalog.router, shop.router, diagnostics.router, contact.router, auth.router, calls.router, voice.router, admin.router):
    app.include_router(r)
