import asyncio
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.browser import close_active_context
from app.controller import controller
from app.scraper import event_stream

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Upwork Freelancer Finder")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
async def status() -> dict:
    return {
        "running": controller.is_running,
        "waiting_for_cloudflare": controller.waiting_for_cloudflare,
    }


@app.post("/api/cloudflare-continue")
async def cloudflare_continue() -> dict:
    controller.signal_cloudflare_continue()
    return {"ok": True, "message": "Continue signal sent"}


@app.post("/api/stop")
async def stop() -> dict:
    controller.request_stop()
    await close_active_context()
    return {"ok": True, "message": "Stop requested — browser closed."}


@app.get("/api/run")
async def run(
    keyword: str = Query(..., min_length=1),
    start_page: int = Query(1, ge=1),
) -> StreamingResponse:
    if controller.is_running:
        async def busy() -> asyncio.AsyncIterator[str]:
            yield 'data: {"type":"error","message":"A scrape is already running."}\n\n'

        return StreamingResponse(busy(), media_type="text/event-stream")

    return StreamingResponse(
        event_stream(keyword, start_page=start_page),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
