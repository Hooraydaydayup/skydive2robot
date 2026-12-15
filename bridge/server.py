"""Loopback-only HTTP + WebSocket entry point for one control episode."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import secrets

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
import uvicorn

from bridge.session import Session
from mock.scenarios import INSTRUCTIONS

ROOT = Path(__file__).resolve().parents[1]


def local(host):
    name, _, port = host.partition(":")
    return name in ("127.0.0.1", "localhost") and (not port or port.isdecimal())


def app_for(args, root=ROOT):
    token = secrets.token_hex(24)
    cookie = f"skydive_{args.port}"
    if args.backend == "robodojo":
        from bridge.live import LiveSession
        session = LiveSession(args, root)
    else:
        session = Session(args, root)

    @asynccontextmanager
    async def lifespan(app):
        await session.initialize()
        yield
        await session.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        if not local(request.headers.get("host", "")):
            return Response(status_code=403)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
                "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        })
        return response

    @app.get("/health")
    async def health():
        return {"backend": args.backend, "episode_id": session.episode_id, "status": session.status,
                "control_mode": session.mode}

    @app.get("/")
    async def index():
        response = FileResponse(ROOT / "frontend/index.html")
        response.set_cookie(cookie, token, httponly=True, samesite="strict")
        return response

    @app.get("/app.js")
    async def javascript():
        return FileResponse(ROOT / "frontend/app.js", media_type="text/javascript")

    @app.get("/style.css")
    async def stylesheet():
        return FileResponse(ROOT / "frontend/style.css")

    @app.websocket("/ws")
    async def control(ws: WebSocket):
        host = ws.headers.get("host", "")
        if (not local(host) or ws.headers.get("origin") != "http://" + host
                or not secrets.compare_digest(ws.cookies.get(cookie, "").encode(), token.encode())):
            await ws.close(code=1008)
            return
        await ws.accept()
        queue = session.connect()
        if queue is None:
            await ws.close(code=4009, reason="Controller already connected")
            return

        async def send():
            while (msg := await queue.get()) is not None:
                await asyncio.wait_for(ws.send_json(msg), timeout=5)

        async def receive():
            while True:
                data = await ws.receive()
                if session.outbox is not queue or data["type"] == "websocket.disconnect":
                    return
                raw = data.get("text")
                if not raw or len(raw) > 1024:
                    await ws.close(code=1008)
                    return
                session.submit(raw)

        tasks = (asyncio.create_task(send()), asyncio.create_task(receive()))
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError, asyncio.TimeoutError):
            pass
        finally:
            if session.outbox is queue:
                session.disconnect()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await ws.close()
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass

    return app


def options():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--backend", choices=["mock","robodojo"], default="mock")
    parser.add_argument("--control-mode", choices=("step", "hold"), default="step")
    parser.add_argument("--operator", choices=["human", "script", "skydive"], default="human")
    parser.add_argument("--scenario", choices=list(INSTRUCTIONS), default="pickup")
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--step-ms", type=int, default=55)
    parser.add_argument("--display-fps", type=int, default=30)
    parser.add_argument("--no-progress-limit", type=int, default=16)
    args = parser.parse_args()
    if not (1 <= args.port <= 65535 and 1 <= args.display_fps <= 120 and
            1 <= args.step_ms <= 2000 and 1 <= args.max_steps <= 10000 and
            1 <= args.no_progress_limit <= 1000):
        parser.error("Invalid port, motion timing, display target or episode limits")
    return args


if __name__ == "__main__":
    config = options()
    uvicorn.run(app_for(config), host="127.0.0.1", port=config.port, ws="websockets",
                ws_max_size=2048, ws_max_queue=4, ws_ping_interval=2, ws_ping_timeout=4,
                proxy_headers=False, access_log=False, log_level="warning")
