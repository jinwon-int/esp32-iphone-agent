import importlib
import os
import stat
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from hidagent import auth
from hidagent import client as client_module
from hidagent.client import IPhoneClient
from hidagent.screen import Screen

TOKEN = "test-token-1234567890"
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes, owners, symlinks and FIFOs")


@pytest.fixture(scope="module")
def app_module(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HIDAGENT_DATA", str(tmp_path_factory.mktemp("data")))
        mp.setenv("UI_TOKEN", TOKEN)
        mp.setenv("AIRPLAY_PIN", "4321")
        sys.modules.pop("hidagent.app", None)
        yield importlib.import_module("hidagent.app")  # no lifespan: UxPlay and the board port stay off
        sys.modules.pop("hidagent.app", None)


@pytest.fixture(scope="module")
def app(app_module):
    return app_module.app


def client(app, **kw):
    return TestClient(app, follow_redirects=False, **kw)


@pytest.mark.parametrize("method,path", [("get", "/"), ("get", "/api/status"), ("get", "/api/frame.jpg"),
                                         ("post", "/api/home"), ("post", "/api/agent/stop")])
def test_everything_but_static_files_needs_the_token(app, method, path):
    r = getattr(client(app), method)(path)
    assert r.status_code == 401


def test_static_files_are_public(app):
    assert client(app).get("/static/app.js").status_code == 200


def test_wrong_token_is_refused(app):
    c = client(app)
    assert c.get("/", params={"token": "nope"}).status_code == 401
    assert c.get("/api/status", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/", params={"token": "ünïcode"}).status_code == 401  # non-ASCII: no TypeError from compare_digest
    c.cookies.set("hidagent_token", "nope")
    assert c.get("/api/status").status_code == 401


def test_token_link_sets_a_strict_cookie_and_cleans_the_address(app):
    c = client(app)
    r = c.get("/", params={"token": TOKEN})
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert c.get("/").status_code == 200
    assert c.get("/api/status").json()["device"] is False


def test_bearer_header_works_for_scripts(app):
    r = client(app).get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200


def test_token_in_query_is_only_accepted_on_the_page(app):
    assert client(app).get("/api/status", params={"token": TOKEN}).status_code == 401


def test_stored_secret_is_created_once_and_reused(tmp_path, monkeypatch):
    monkeypatch.delenv("UI_TOKEN", raising=False)
    first = auth.ui_token(tmp_path)
    assert len(first) >= 32 and auth.ui_token(tmp_path) == first
    monkeypatch.setenv("UI_TOKEN", "from-env-0123456789")
    assert auth.ui_token(tmp_path) == "from-env-0123456789"


@posix_only
def test_stored_secret_is_private(tmp_path, monkeypatch):
    monkeypatch.delenv("UI_TOKEN", raising=False)
    auth.ui_token(tmp_path)
    assert stat.S_IMODE((tmp_path / "ui_token").stat().st_mode) == 0o600


def test_empty_stored_pin_is_replaced(tmp_path, monkeypatch):
    monkeypatch.delenv("AIRPLAY_PIN", raising=False)
    (tmp_path / "airplay_pin").write_text("")
    pin = auth.airplay_pin(tmp_path)
    assert len(pin) == 4 and pin.isdigit()
    assert auth.airplay_pin(tmp_path) == pin


@posix_only
def test_stored_secret_tightens_existing_file_permissions(tmp_path, monkeypatch):
    monkeypatch.delenv("AIRPLAY_PIN", raising=False)
    path = tmp_path / "airplay_pin"
    path.write_text("")
    path.chmod(0o644)
    auth.airplay_pin(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("value,expected", [("off", None), ("OFF", None), ("0042", "0042")])
def test_airplay_pin_from_env(tmp_path, monkeypatch, value, expected):
    monkeypatch.setenv("AIRPLAY_PIN", value)
    assert auth.airplay_pin(tmp_path) == expected


@pytest.mark.parametrize("value", ["123", "12345", "abcd"])
def test_airplay_pin_must_be_four_digits(tmp_path, monkeypatch, value):
    monkeypatch.setenv("AIRPLAY_PIN", value)
    with pytest.raises(ValueError):
        auth.airplay_pin(tmp_path)


SINK = "videorate ! jpegenc ! fdsink fd=9"


def test_uxplay_gets_pin_and_register(tmp_path):
    args = Screen("Agent", pin="4321", register=tmp_path / "reg").command(SINK)
    assert args[args.index("-pin") + 1] == "4321"
    assert args[args.index("-reg") + 1] == str(tmp_path / "reg")
    assert args[args.index("-vs") + 1] == SINK


def test_uxplay_without_pin_has_no_pin_flags():
    args = Screen("Agent").command(SINK)
    assert "-pin" not in args and "-reg" not in args


def test_uxplay_executable_still_comes_from_env(monkeypatch):
    monkeypatch.setenv("UXPLAY", "C:/msys64/ucrt64/bin/uxplay.exe")
    assert Screen("Agent", pin="4321").command(SINK)[0] == "C:/msys64/ucrt64/bin/uxplay.exe"


def test_server_screen_gets_the_pin(app_module):
    assert app_module.AIRPLAY_PIN == "4321"
    assert app_module.screen.pin == "4321"
    assert app_module.screen.register == app_module.DATA_DIR / "uxplay.register"


def test_standalone_receiver_applies_the_same_pin(tmp_path, monkeypatch):
    """With MIRROR_STREAM the receiver runs UxPlay, so it must ask for the pin too."""
    from hidagent import receiver

    made = {}

    class FakeScreen:
        def __init__(self, name, **kw):
            made.update(kw, name=name)

        def start(self):
            pass

    monkeypatch.setenv("HIDAGENT_DATA", str(tmp_path))
    monkeypatch.setenv("AIRPLAY_PIN", "0007")
    monkeypatch.setattr(receiver, "Screen", FakeScreen)
    monkeypatch.setattr(receiver, "serve", lambda screen, port: None)
    receiver.main()
    assert made["pin"] == "0007" and made["register"] == tmp_path / "uxplay.register"


# --- start-up log: where the token is kept, never its value ------------------------------------------------------


def test_startup_log_names_where_the_token_is_kept_never_its_value(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "UI_TOKEN_FROM_ENV", False)
    text = "\n".join(app_module.startup_notes(8890))
    assert app_module.UI_TOKEN not in text
    assert str(app_module.DATA_DIR / "ui_token") in text
    assert "AirPlay pin: 4321" in text
    monkeypatch.setattr(app_module, "UI_TOKEN_FROM_ENV", True)
    text = "\n".join(app_module.startup_notes(8890))
    assert app_module.UI_TOKEN not in text and "<your UI_TOKEN>" in text


# --- the CLI / MCP client sends the token ------------------------------------------------------------------------


@pytest.fixture
def no_token_env(tmp_path, monkeypatch):
    for env in ("IPHONE_AGENT_TOKEN", "UI_TOKEN"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("HIDAGENT_DATA", str(tmp_path))
    return tmp_path


def test_client_token_order(no_token_env, monkeypatch):
    assert client_module.find_token() is None
    (no_token_env / "ui_token").write_text("from-file-0123456789\n")
    assert client_module.find_token() == "from-file-0123456789"
    monkeypatch.setenv("UI_TOKEN", "from-ui-env-0123456789")
    assert client_module.find_token() == "from-ui-env-0123456789"
    monkeypatch.setenv("IPHONE_AGENT_TOKEN", "from-agent-env-0123456789")
    assert client_module.find_token() == "from-agent-env-0123456789"


def test_client_sends_the_token_as_a_bearer_header(no_token_env, monkeypatch):
    seen = []

    def respond(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"agent": {}})

    monkeypatch.setenv("IPHONE_AGENT_TOKEN", TOKEN)
    with IPhoneClient("http://legacy", transport=httpx.MockTransport(respond)) as c:
        c.status()
    with IPhoneClient("http://legacy", transport=httpx.MockTransport(respond), token="explicit-0123456789") as c:
        c.status()
    monkeypatch.delenv("IPHONE_AGENT_TOKEN")
    with IPhoneClient("http://legacy", transport=httpx.MockTransport(respond)) as c:
        c.status()
    assert seen == [f"Bearer {TOKEN}", "Bearer explicit-0123456789", None]


def test_the_found_token_opens_the_real_app(app, no_token_env, monkeypatch):
    monkeypatch.setenv("IPHONE_AGENT_TOKEN", TOKEN)
    c = client(app, headers={"Authorization": f"Bearer {client_module.find_token()}"})
    assert c.post("/api/agent/stop").status_code == 200  # no Origin header: a script, not a browser page


# --- regressions from the adversarial review ---------------------------------------------------------------------


@posix_only
def test_existing_secret_file_is_tightened_to_0600(tmp_path, monkeypatch):
    """Review L3: a non-empty 0644 token file used to be reused as is."""
    monkeypatch.delenv("UI_TOKEN", raising=False)
    path = tmp_path / "ui_token"
    path.write_text("k" * 32)
    path.chmod(0o644)
    assert auth.ui_token(tmp_path) == "k" * 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@posix_only
def test_secret_is_never_written_through_a_symlink(tmp_path, monkeypatch):
    """Review L3: a dangling symlink planted at the token path used to receive the new secret."""
    monkeypatch.delenv("UI_TOKEN", raising=False)
    victim = tmp_path / "elsewhere"
    (tmp_path / "ui_token").symlink_to(victim)
    with pytest.raises(OSError):
        auth.ui_token(tmp_path)
    assert not victim.exists()


@posix_only
def test_new_secret_file_is_never_readable_by_others(tmp_path, monkeypatch):
    """Review L3: the secret is written to a fresh 0600 file and moved in place (no write-then-chmod window)."""
    monkeypatch.delenv("UI_TOKEN", raising=False)
    modes = []
    real_replace = auth.os.replace

    def spy(src, dst):
        modes.append(stat.S_IMODE(auth.os.stat(src).st_mode))
        real_replace(src, dst)

    monkeypatch.setattr(auth.os, "replace", spy)
    auth.ui_token(tmp_path)
    assert modes == [0o600]
    assert [p.name for p in tmp_path.iterdir()] == ["ui_token"]  # no temp file left behind


def test_no_temp_file_is_left_behind(tmp_path, monkeypatch):
    monkeypatch.delenv("UI_TOKEN", raising=False)
    auth.ui_token(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["ui_token"]


@posix_only
def test_data_dir_is_private(tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o755)
    data.chmod(0o755)
    auth.private_dir(data)
    assert stat.S_IMODE(data.stat().st_mode) == 0o700


def test_data_dir_is_created(tmp_path):
    assert auth.private_dir(tmp_path / "a" / "b").is_dir()


def test_weak_ui_token_is_refused_from_env_and_replaced_in_file(tmp_path, monkeypatch):
    """Review L4."""
    monkeypatch.setenv("UI_TOKEN", "a")
    with pytest.raises(ValueError):
        auth.ui_token(tmp_path)
    monkeypatch.delenv("UI_TOKEN")
    (tmp_path / "ui_token").write_text("1")
    assert len(auth.ui_token(tmp_path)) >= auth.MIN_UI_TOKEN


@pytest.mark.parametrize("query", [f"token={TOKEN}", f"%74oken={TOKEN}", f"a=1&token={TOKEN}"])
def test_token_is_redacted_from_access_log_lines(app_module, query):
    """Review L5 (+ re-review: a percent-encoded name used to slip through)."""
    import logging

    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:1", "GET", f"/?{query}", "1.1", 303), None)
    app_module._RedactToken().filter(record)
    assert TOKEN not in record.getMessage() and "/?<redacted>" in record.getMessage()


def test_stale_cookie_does_not_block_a_good_bearer_header(app):
    """Review L6."""
    c = client(app)
    c.cookies.set("hidagent_token", "stale")
    assert c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


@pytest.mark.parametrize("headers", [{"Origin": "http://testserver:9999"}, {"Origin": "null"},
                                     {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}])
def test_cross_origin_changes_are_refused_even_with_the_cookie(app, headers):
    """Review L7: a page on another port of this host shares the SameSite cookie, so check the origin too."""
    c = client(app)
    c.get("/", params={"token": TOKEN})
    assert c.post("/api/agent/stop", headers=headers).status_code == 403


def test_same_origin_with_mixed_case_host_is_accepted(app):
    c = client(app, base_url="http://Hidagent.LOCAL:8890")
    c.get("/", params={"token": TOKEN})
    r = c.post("/api/agent/stop", headers={"Origin": "http://hidagent.local:8890"})
    assert r.status_code == 200


def test_same_origin_changes_are_accepted(app):
    c = client(app)
    c.get("/", params={"token": TOKEN})
    r = c.post("/api/agent/stop", headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200


# --- regressions from the re-review ------------------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "mkfifo") or not hasattr(__import__("signal"), "SIGALRM"), reason="POSIX FIFO")
def test_fifo_in_place_of_a_secret_does_not_hang(tmp_path, monkeypatch):
    """Re-review N3: opening a planted FIFO used to block forever."""
    import signal

    monkeypatch.delenv("UI_TOKEN", raising=False)
    os.mkfifo(tmp_path / "ui_token")
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError("hung on the FIFO")))
    signal.alarm(3)
    try:
        with pytest.raises(ValueError, match="not a regular file"):
            auth.ui_token(tmp_path)
    finally:
        signal.alarm(0)


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="counts open descriptors in /proc (Linux)")
def test_directory_in_place_of_a_secret_fails_without_leaking_a_descriptor(tmp_path, monkeypatch):
    monkeypatch.delenv("UI_TOKEN", raising=False)
    (tmp_path / "ui_token").mkdir()
    before = len(os.listdir("/proc/self/fd"))
    with pytest.raises(ValueError, match="not a regular file"):
        auth.ui_token(tmp_path)
    assert len(os.listdir("/proc/self/fd")) == before


@posix_only
def test_data_dir_of_another_user_is_refused(tmp_path, monkeypatch):
    """Re-review N4: a directory owned by someone else (maybe 0777) used to be used as is."""
    data = tmp_path / "shared"
    data.mkdir()
    data.chmod(0o777)
    monkeypatch.setattr(auth.os, "getuid", lambda: data.stat().st_uid + 1)
    with pytest.raises(PermissionError, match="another user"):
        auth.private_dir(data)
