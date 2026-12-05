"""Shared secrets: the web UI token and the AirPlay pin.

Nothing here is clever on purpose. Secrets come from the environment or, if unset, are generated once and kept in
the data directory (readable by this user only), so they survive restarts.

On Windows the POSIX-only hardening (owner check, mode bits, O_NOFOLLOW/O_NONBLOCK) is skipped: files under the
user's profile are already private to that user by default ACLs.
"""

import hmac
import os
import re
import secrets
import stat
from collections.abc import Callable
from pathlib import Path

MIN_UI_TOKEN = 16
POSIX = os.name == "posix"


def redact_query(text: str) -> str:
    """Replace every URL query string (?…) with ?<redacted>."""
    return re.sub(r"\?[^\s\"]+", "?<redacted>", text)


def same(a: str, b: str) -> bool:
    """Constant-time comparison (also safe for non-ASCII input, which hmac.compare_digest rejects for str)."""
    return hmac.compare_digest(a.encode(), b.encode())


def private_dir(path: Path) -> Path:
    """Create the data directory readable by this user only (and tighten an existing one we own).

    Refuses a directory owned by someone else: files in it (secrets, calibration) could be swapped under us.
    """
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if POSIX:
        if path.stat().st_uid != os.getuid():
            raise PermissionError(f"{path} belongs to another user: set HIDAGENT_DATA to a directory of your own")
        path.chmod(0o700)
    return path


def _read_private(path: Path) -> str:
    """The file's text, after making sure it is a regular file only we can read. "" if it does not exist."""
    # O_NOFOLLOW: a planted symlink fails here (ELOOP); O_NONBLOCK: a planted FIFO cannot hang us
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular file")
        if POSIX:
            os.fchmod(fd, 0o600)
        f = os.fdopen(fd, encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with f:
        return f.read().strip()


def _write_private(path: Path, value: str) -> None:
    """Write to a new 0600 temp file (never through a symlink, never briefly readable), then move it in place."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(value + "\n")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def stored(env: str, path: Path, make: Callable[[], str], valid: Callable[[str], bool] = bool) -> str:
    """$env if set, else the value kept in `path`, else a new one from make() saved there (mode 0600).

    A kept value that fails valid() (e.g. emptied or too short) is replaced by a new one; $env is returned as is.
    """
    if value := os.environ.get(env, "").strip():
        return value
    if (value := _read_private(path)) and valid(value):
        return value
    value = make()
    _write_private(path, value)
    return value


def ui_token(data_dir: Path) -> str:
    token = stored("UI_TOKEN", data_dir / "ui_token", lambda: secrets.token_urlsafe(24),
                   lambda t: len(t) >= MIN_UI_TOKEN)
    if len(token) < MIN_UI_TOKEN:
        raise ValueError(f"UI_TOKEN must be at least {MIN_UI_TOKEN} characters")
    return token


def airplay_pin(data_dir: Path) -> str | None:
    """A fixed 4-digit AirPlay pin, or None when AIRPLAY_PIN=off."""
    if os.environ.get("AIRPLAY_PIN", "").strip().lower() == "off":
        return None
    pin = stored("AIRPLAY_PIN", data_dir / "airplay_pin", lambda: f"{secrets.randbelow(10000):04d}",
                 lambda p: re.fullmatch(r"\d{4}", p) is not None)
    if not re.fullmatch(r"\d{4}", pin):
        raise ValueError("AIRPLAY_PIN must be 4 digits (or 'off')")
    return pin
