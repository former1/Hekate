from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.templating import Jinja2Templates

from app import db


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(lifespan=lifespan)

try:
    from app.webhooks import router as webhook_router  # Omer's file; may not exist yet
    app.include_router(webhook_router)
except ImportError:
    pass

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


@app.get("/")
def dashboard(request: Request):
    return templates.TemplateResponse(request, "dashboard.html", {})
