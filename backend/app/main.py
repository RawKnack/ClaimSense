import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import get_settings
from app.db.database import Base, engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.upload_dir.mkdir(parents=True, exist_ok=True)

    from sqlalchemy import text
    has_pgvector = True
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    except Exception as err:
        logger.warning("pgvector extension unavailable: %s", err)
        has_pgvector = False

    if not has_pgvector:
        from app.db.models import PolicyEmbedding
        if PolicyEmbedding.__table__.name in Base.metadata.tables:
            Base.metadata.remove(PolicyEmbedding.__table__)

    Base.metadata.create_all(bind=engine)

    from app.services.policy_rag import load_policy_chunks
    load_policy_chunks()

    # Recover any claims left in PENDING/PROCESSING after an OOM or server restart
    from app.db.database import SessionLocal
    from app.db.models import Claim, ClaimStatus

    db = SessionLocal()
    try:
        stale = (
            db.query(Claim)
            .filter(Claim.status.in_([ClaimStatus.PENDING, ClaimStatus.PROCESSING]))
            .all()
        )
        for claim in stale:
            claim.status = ClaimStatus.FAILED
            claim.error_message = "Processing interrupted by server restart. Please retry adjudication."
        if stale:
            db.commit()
            logger.warning("Marked %d orphaned in-flight claim(s) as FAILED after restart.", len(stale))
    finally:
        db.close()

    db_name = settings.database_url.split("@")[-1] if "@" in settings.database_url else settings.database_url
    logger.info("Using database: %s", db_name)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    def root():
        return {
            "status": "ok",
            "app": settings.app_name,
            "version": "0.1.0",
            "docs": "/docs",
            "api_v1": settings.api_v1_prefix,
        }

    @app.head("/")
    def root_head():
        return None

    app.include_router(api_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
