"""ASGI entry point: REST API under /api, MCP server at /mcp. Run: uv run uvicorn app.main:app --reload"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.genie_routes import router as genie_router
from app.api.group_routes import router as group_router
from app.api.routes import router
from app.config import ROOT
from app.errors import TwiggyError
from app.mcp_server import build_mcp_app, mcp
from app.seed import init_db

mcp_app = build_mcp_app()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    # The MCP app is mounted below, and mounted apps don't get lifespan events, so its session
    # manager is started here.
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)


@app.exception_handler(TwiggyError)
async def twiggy_error(_: Request, exc: TwiggyError):
    return JSONResponse(
        {"error": exc.code, "message": exc.message, **exc.details}, status_code=exc.status_code
    )


@app.get("/api/health")
def health():
    return {"ok": True}


app.include_router(router)
app.include_router(genie_router)
app.include_router(group_router)

STATIC = ROOT / "app" / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def genie_page():
    return FileResponse(STATIC / "index.html")


@app.get("/g/{code}", include_in_schema=False)
def group_page(code: str):
    return FileResponse(STATIC / "group.html")


# Last, so /api routes match first; the MCP app answers /mcp.
app.mount("/", mcp_app)
