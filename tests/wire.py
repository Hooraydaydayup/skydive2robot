"""Opt-in integration test. Use an ephemeral loopback port, never an operator run."""
import argparse
import asyncio
import base64
import http.client
import io
import json
from pathlib import Path
import socket
import tempfile
import time

from PIL import Image
import uvicorn
from websockets import connect, InvalidStatusCode

from bridge.server import app_for


def auth(port):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    conn.request("GET", "/")
    response = conn.getresponse()
    assert response.status == 200
    cookie = response.getheader("Set-Cookie").split(";")[0]
    response.read()
    for path in ("/results", "/docs", "/openapi.json", "/manifest.json", "/.env"):
        conn.request("GET", path)
        response = conn.getresponse()
        assert response.status == 404
        response.read()
    conn.close()
    return cookie


def check_frame(frame):
    assert set(frame) <= {"type", "episode_id", "observation_id", "status", "backend",
                          "instruction", "history", "control_mode", "display_fps", "arms", "images", "note"}
    assert set(frame["arms"]) == {"left", "right"}
    assert set(frame["images"]) == {"left", "right", "head"}
    for state in frame["arms"].values():
        assert set(state) == {"xyz", "quat", "opening"}
    if frame["type"] == "preview":
        assert set(frame) == {"type", "episode_id", "status", "display_fps", "arms", "images"}
        assert frame["status"] == "EXECUTING"
    for entry in frame.get("history", []):
        assert set(entry) == {"label", "outcome"}
    for img in frame["images"].values():
        with Image.open(io.BytesIO(base64.b64decode(img, validate=True))) as decoded:
            assert decoded.mode == "RGB" and decoded.format == "JPEG"
            decoded.verify()


async def main(root, idle_s):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        args = argparse.Namespace(run_id="wire", operator="script", scenario="pickup", backend="mock",
                                  port=port, step_ms=10, no_progress_limit=16, display_fps=30, max_steps=200)
        cfg = uvicorn.Config(app_for(args, root=root), log_level="error", ws="websockets")
        server = uvicorn.Server(cfg)
        service = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if service.done():
                        await service
                        raise RuntimeError("Server unavailable")
                    await asyncio.sleep(.05)
            url = f"127.0.0.1:{port}"
            cookie = await asyncio.to_thread(auth, port)
            def ws(origin="http://" + url, credentials=cookie):
                return connect("ws://" + url + "/ws", origin=origin, extra_headers={"Cookie":credentials})
            for bad in (ws(origin="http://localhost:1"), ws(credentials="")):
                try:
                    async with bad:
                        raise AssertionError("Untrusted connection accepted")
                except InvalidStatusCode as exc:
                    assert exc.status_code == 403
            folder = root / "results/wire"
            def summary():
                return json.loads((folder / "summary.json").read_text())
            async with ws() as client:
                async def receive():
                    return json.loads(await asyncio.wait_for(client.recv(), timeout=5))
                first = await receive()
                check_frame(first)
                assert first["status"] == "READY"
                start = time.monotonic()
                await asyncio.sleep(idle_s)
                measured_idle = time.monotonic()-start
                assert summary()["mock_steps"] == 0 and summary()["observation_id"] == 1
                assert len((folder / "observations.jsonl").read_text().splitlines()) == 1
                raw = dict(episode_id="wire", observation_id=1, command_id="test",
                           action="move_relative", arm="left", axis="y", delta_mm=10)
                await client.send(json.dumps(raw))
                await client.send(json.dumps(raw))
                duplicate = preview = False
                while True:
                    msg = await receive()
                    duplicate |= bool(msg.get("duplicate"))
                    if msg["type"] == "preview":
                        check_frame(msg)
                        assert msg["arms"]["left"]["xyz"][1] == 5
                        assert msg["images"]["left"] != first["images"]["left"]
                        preview = True
                    if msg["type"] == "observation":
                        check_frame(msg)
                        assert msg["arms"]["left"]["xyz"][1] == 10
                        assert msg["images"]["head"] != first["images"]["head"]
                        assert msg["images"]["left"] != first["images"]["left"]
                        assert msg["observation_id"] == 2
                        break
                assert preview and duplicate and summary()["mock_steps"] == 2
                await client.send(json.dumps({**raw, "command_id":"old"}))
                assert (await receive())["outcome"] == "rejected"
                await client.send(json.dumps({**raw, "command_id":"new", "observation_id":2,
                                              "delta_mm":100}))
                while (await receive()).get("status") != "EXECUTING":
                    pass
                await asyncio.sleep(.055)
            async with asyncio.timeout(5):
                while summary()["status"] != "PAUSED":
                    await asyncio.sleep(.02)
            after = summary()["mock_steps"]
            assert 2 < after < 22
            async with ws() as client:
                paused = await receive()
                check_frame(paused)
                assert paused["status"] == "PAUSED"
                await client.send(json.dumps(dict(action="resume", episode_id="wire", observation_id=3,
                                                  command_id="resume")))
                assert (await receive())["outcome"] == "accepted"
                assert (await receive())["status"] == "READY"
                await asyncio.sleep(.3)
                assert summary()["mock_steps"] == after
            print(json.dumps(dict(backend="mock", status="passed", idle_seconds=round(measured_idle, 2),
                                  idle_steps=0, idle_extra_frames=0, interrupted_after_steps=after-2,
                                  tests=["origin", "session", "routes", "whitelist", "jpeg", "preview", "idle",
                                         "duplicate", "stale", "disconnect_during_motion", "no_replay"])))
        finally:
            server.should_exit = True
            await service


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--idle", type=float, default=1)
    with tempfile.TemporaryDirectory() as work:
        asyncio.run(main(Path(work), parser.parse_args().idle))
