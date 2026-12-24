from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import app.models  # noqa: F401
from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.calls import router as calls_router
from app.api.orders import router as orders_router
from app.api.public import build_service_status, router as public_router
from app.api.recordings import router as recordings_router
from app.api.telephony import router as telephony_router
from app.api.tickets import router as tickets_router
from app.api.transcripts import router as transcripts_router
from app.api.tts import router as tts_router
from app.api.voice import router as voice_router
from app.core.config import settings
from app.database.migrate import sync_database_schema


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        sync_database_schema()
    except Exception:
        # In unit tests where main DB may not be reachable, allow test fixtures to manage schema
        pass
    yield


app = FastAPI(title="Agentic AI Voice Support API", lifespan=lifespan)

origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Ticket-Key",
        "X-Voice-Worker-Key",
    ],
)

app.include_router(auth_router)
app.include_router(public_router)
app.include_router(tickets_router)
app.include_router(orders_router)
app.include_router(calls_router)
app.include_router(voice_router)
app.include_router(tts_router)
app.include_router(transcripts_router)
app.include_router(recordings_router)
app.include_router(admin_router)
app.include_router(telephony_router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/details")
def health_details():
    return build_service_status()