"""Web API + control page. Run with `python -m hidagent`."""

import asyncio
import logging
import os
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth
from .agent import Agent
from .debug import Trace
from .device import Device, DeviceError
from .llm import LLM
from .phone import Phone
from .screen import Screen

DATA_DIR = auth.private_dir(Path(os.environ.get("HIDAGENT_DATA", Path.home() / ".hidagent")))
DEBUG = os.environ.get("HIDAGENT_DEBUG") == "1"
log = logging.getLogger(__name__)

UI_TOKEN = auth.ui_token(DATA_DIR)
UI_TOKEN_FROM_ENV = bool(os.environ.get("UI_TOKEN", "").strip())
COOKIE = "hidagent_token"


class _RedactToken(logging.Filter):
    """Keep the token out of uvicorn's access log ("GET /?token=… HTTP/1.1"), however it is spelled or encoded:
    query strings are dropped from access log lines altogether (they carry nothing else worth keeping)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(auth.redact_query(a) if isinstance(a, str) else a for a in record.args)
        record.msg = auth.redact_query(str(record.msg))
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactToken())
# with MIRROR_STREAM the standalone receiver runs UxPlay and applies the pin itself (same data directory)
AIRPLAY_PIN = auth.airplay_pin(DATA_DIR)

device = Device()
# MIRROR_STREAM=127.0.0.1:8891 follows a standalone receiver (python -m hidagent.receiver) instead of running
# UxPlay here, so restarting the server keeps the phone's Screen Mirroring session
screen = Screen(os.environ.get("AIRPLAY_NAME", "iPhone Agent"), stream=os.environ.get("MIRROR_STREAM"),
                pidfile=DATA_DIR / "uxplay.pid", pin=AIRPLAY_PIN, register=DATA_DIR / "uxplay.register")
phone = Phone(device, DATA_DIR / "calibration.json", screen)
agent = Agent(phone, screen, LLM.from_env("ACTOR"), LLM.from_env("PLANNER"),
              Trace(DATA_DIR / "traces" if DEBUG else None))


def startup_notes(port) -> list[str]:
    """What the server logs at start-up: where the token is kept, never its value. Under systemd the log goes to
    the journal, which others may read (adm/systemd-journal groups, backups) and which outlives any token."""
    ui = "<your UI_TOKEN>" if UI_TOKEN_FROM_ENV else f"<the token in {DATA_DIR / 'ui_token'}>"
    return [f"web UI: http://<this computer>:{port}/?token={ui}",
            f"AirPlay pin: {AIRPLAY_PIN or 'off (any phone on the network may mirror to the receiver)'}"]


@asynccontextmanager
async def lifespan(_):
    server = await device.serve("0.0.0.0", int(os.environ.get("DEVICE_PORT", 7300)))
    for note in startup_notes(os.environ.get("PORT", 8890)):
        log.info("%s", note)
    screen.start()
    awake = asyncio.create_task(device.keep_awake(screen=screen))
    yield
    awake.cancel()
    screen.stop()
    server.close()


app = FastAPI(lifespan=lifespan)
class Static(StaticFiles):
    """Static files that browsers re-check on every load, so a new version shows up on refresh."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", Static(directory=Path(__file__).parent / "static"), name="static")

LOGIN = """<!doctype html><meta charset="utf-8"><title>iPhone Agent</title>
<body style="font:16px system-ui;max-width:36em;margin:4em auto;padding:0 1em">
<h1>Token required</h1><p>Open the address with <code>?token=…</code>, using the token kept in
<code>~/.hidagent/ui_token</code> (or your <code>UI_TOKEN</code>). The server prints where it is when it starts.</p>"""


def _cross_origin(request: Request) -> bool:
    """A state-changing request a browser sent on behalf of another page (even one on this host, another port)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return True
    origin = request.headers.get("origin")
    return origin is not None and origin.split("://", 1)[-1].lower() != request.headers.get("host", "").lower()


@app.middleware("http")
async def require_token(request: Request, call_next):
    """Every page and API call needs the UI token: a cookie (set by opening /?token=…) or an Authorization header
    (the CLI and the MCP bridge send it, see client.py).

    The cookie is SameSite=Strict and changes are only accepted from this page's own origin, so other pages
    cannot drive the phone through the user's browser (no CSRF, no DNS rebinding).
    """
    path = request.url.path
    if path.startswith("/static/"):  # the page's own scripts and styles: nothing secret
        return await call_next(request)
    if path == "/" and (given := request.query_params.get("token")) is not None and auth.same(given, UI_TOKEN):
        response = RedirectResponse("/", status_code=303)  # drop the token from the address bar
        response.set_cookie(COOKIE, UI_TOKEN, max_age=30 * 86400, httponly=True, samesite="strict")
        return response
    if _cross_origin(request):
        return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
    header = request.headers.get("authorization", "")
    candidates = (request.cookies.get(COOKIE, ""), header[7:] if header[:7].lower() == "bearer " else "")
    if any(c and auth.same(c, UI_TOKEN) for c in candidates):  # either may be right (e.g. a stale cookie + header)
        return await call_next(request)
    if path == "/":
        return HTMLResponse(LOGIN, status_code=401)
    return JSONResponse({"detail": "unauthorized: open the web UI address with ?token=… first"}, status_code=401)


class Point(BaseModel):
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)


class Tap(Point):
    precise: bool = False  # find the pointer on screen and correct a miss before tapping (about 1 s slower)


class Swipe(BaseModel):
    x1: float = Field(ge=0, le=1, allow_inf_nan=False)
    y1: float = Field(ge=0, le=1, allow_inf_nan=False)
    x2: float = Field(ge=0, le=1, allow_inf_nan=False)
    y2: float = Field(ge=0, le=1, allow_inf_nan=False)


class Scroll(Point):
    lines: int = Field(ge=-100, le=100)


class Text(BaseModel):
    text: str


class KeyboardText(Text):
    text: str = Field(min_length=1, max_length=4000)


def check_keyboard(text, ascii_only=False):
    """One line, no control characters. Non-ASCII text is fine for typing (it is pasted), never for keys."""
    if (ascii_only and not text.isascii()) or any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in text):
        raise HTTPException(422, "keys must be printable ASCII" if ascii_only else "text must be one printable line")


manual_lock = asyncio.Lock()


def check_manual():
    if agent.running or manual_lock.locked():
        raise HTTPException(409, "phone is busy; stop the agent or wait for the current action")


async def act(action):
    check_manual()
    try:
        async with manual_lock:
            await action()
    except (DeviceError, RuntimeError) as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/api/status")
def status():
    return {"device": device.connected, "screen": screen.live, "calibrated": phone.calibrated,
            "debug": DEBUG, "trace": str(agent.trace.dir or ""), "aspect": round(screen.aspect, 4),
            "models": {"planner": agent.planner.model, "actor": agent.actor.model},
            "agent": {"running": agent.running, "task": agent.task, "steps": agent.steps}}


@app.get("/api/frame.jpg")
def frame():
    if not screen.live:
        raise HTTPException(404, "no live screen: start screen mirroring on the phone")
    return Response(screen.frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/steps/{index}.jpg")
def step_shot(index: int):
    if index not in agent.shots:
        raise HTTPException(404)
    return Response(agent.shots[index], media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/tap")
async def tap(p: Tap):
    return await act(lambda: phone.tap(p.x, p.y, aim=True) if p.precise else phone.tap(p.x, p.y))


@app.post("/api/swipe")
async def swipe(s: Swipe):
    return await act(lambda: phone.swipe(s.x1, s.y1, s.x2, s.y2))


@app.post("/api/scroll")
async def scroll(s: Scroll):
    return await act(lambda: phone.scroll(s.x, s.y, s.lines))


@app.post("/api/type")
async def type_text(t: KeyboardText):
    check_keyboard(t.text)
    return await act(lambda: phone.type(t.text))


@app.post("/api/key")
async def key(t: KeyboardText):
    check_keyboard(t.text, ascii_only=True)
    return await act(lambda: phone.key(t.text))


@app.post("/api/home")
async def home():
    return await act(phone.go_home)


@app.post("/api/back")
async def back():
    return await act(phone.go_back)


@app.post("/api/raw")
async def raw(t: Text):
    """Debug only: send one protocol line to the board as-is."""
    if not DEBUG:
        raise HTTPException(404)

    async def send():
        phone.forget_position()  # the server will not know where the pointer is, even if the board errs
        await device.send(t.text)
    return await act(send)


@app.post("/api/calibrate/start")
async def calibrate_start():
    """Calibrate the pointer. {"auto": true}: done by itself; otherwise the user clicks the pointer next."""
    check_manual()
    try:
        async with manual_lock:
            return {"ok": True, "auto": await phone.start_calibration(), "span": phone.span}
    except (DeviceError, RuntimeError) as e:
        raise HTTPException(409, str(e)) from e


@app.post("/api/calibrate/finish")
async def calibrate_finish(p: Point):
    check_manual()
    if not 0 < p.x < 1 or not 0 < p.y < 1:
        raise HTTPException(422, "calibration pointer must be inside the screen")
    phone.finish_calibration(p.x, p.y)
    return {"ok": True, "span": phone.span}


@app.post("/api/agent")
async def agent_start(t: Text):
    if manual_lock.locked():
        raise HTTPException(409, "phone is busy; wait for the current action")
    try:
        agent.start(t.text)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.post("/api/agent/stop")
async def agent_stop():
    """Emergency stop: cancel the agent and release the mouse button."""
    agent.stop()
    await asyncio.sleep(0.1)  # let a gesture in flight finish its own release
    # Emergency stop must stay available even while a direct action holds the lock.
    try:
        if device.connected:
            await phone.reset()
    except (DeviceError, RuntimeError) as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.post("/api/agent/clear")
def agent_clear():
    """Forget the last run (steps, screenshots, plan) so the page starts clean."""
    try:
        agent.clear()
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}
