#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fastmile reboot service.
- Logs into Nokia Fastmile Web UI and posts reboot command once per day.
- Works with both .../login_web_app.cgi & .../login_app.cgi (and corresponding reboot endpoints).
- Pure HTTP, with short timeouts and simple retries.

Environment:
  FASTMILE_HOST        (default: 192.168.1.1)
  FASTMILE_USERNAME    (required)
  FASTMILE_PASSWORD    (required) - or FASTMILE_PASSWORD_FILE
  REBOOT_AT            (default: 04:00) - HH:MM (container local time, set TZ if needed)
  RETRY_COUNT          (default: 3)
  RETRY_BACKOFF_SEC    (default: 2)
  LOG_LEVEL            (default: INFO)

Run:
  python app/fastmile_service.py   # daemon: waits and reboots daily at REBOOT_AT
  python app/fastmile_service.py --once   # single reboot now (useful for tests/CI)
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import os
import random
import signal
import sys
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import requests


# ----------------------------- utils -----------------------------

def _b64url_escape(b64: str) -> str:
    """Router-specific base64url escape: + -> -, / -> _, = -> ."""
    return b64.replace("+", "-").replace("/", "_").replace("=", ".")


def _sha256_b64(v1: str, v2: str) -> str:
    """sha256 of 'v1:v2' then standard base64 (string)."""
    h = hashlib.sha256(f"{v1}:{v2}".encode("utf-8")).digest()
    return base64.b64encode(h).decode("ascii")


def _sha256url(v1: str, v2: str) -> str:
    """sha256 + base64 + custom base64url escaping (as per Fastmile login)."""
    return _b64url_escape(_sha256_b64(v1, v2))


def _random16_b64url() -> str:
    """16 random bytes -> base64 -> custom url escape."""
    b = os.urandom(16)
    return _b64url_escape(base64.b64encode(b).decode("ascii"))


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ----------------------------- HTTP client -----------------------------


@dataclass
class Endpoints:
    login: str
    reboot: str


class FastmileClient:
    """Encapsulates login + reboot sequence for Nokia Fastmile Web UI."""

    # Try both flavors (different firmwares use different cgi names)
    LOGIN_CANDIDATES = ("/login_web_app.cgi", "/login_app.cgi")
    REBOOT_CANDIDATES = ("/reboot_web_app.cgi", "/reboot_app.cgi")

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        retry_count: int = 3,
        retry_backoff_sec: int = 2,
        logger: Optional[logging.Logger] = None,
    ):
        self.host = host.strip().strip("/")
        self.base = f"http://{self.host}"
        self.username = username
        self.password = password
        self.retry_count = max(1, retry_count)
        self.retry_backoff_sec = max(1, retry_backoff_sec)
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "fastmile-rebooter/1.0"})
        self.timeout = 8  # seconds
        self.log = logger or logging.getLogger("fastmile")

    # --------- discovery ---------

    def _discover_login(self) -> Tuple[str, Dict[str, str]]:
        """Find working login endpoint and return (path, nonce_payload)."""
        last_err = None
        for path in self.LOGIN_CANDIDATES:
            url = f"{self.base}{path}?nonce"
            try:
                r = self.s.get(url, timeout=self.timeout)
                if r.ok:
                    data = r.json()
                    if "nonce" in data and "randomKey" in data:
                        self.log.debug("Using login endpoint: %s", path)
                        return path, {"nonce": data["nonce"], "randomKey": data["randomKey"]}
            except Exception as e:
                last_err = e
        raise RuntimeError(f"Cannot discover login endpoint on {self.base} (last_err={last_err})")

    def _discover_reboot(self) -> str:
        """We don't have a GET probe; we'll try POST later and fallback on 404/400."""
        return self.REBOOT_CANDIDATES[0]

    # --------- login + reboot ---------

    def _login_once(self) -> Tuple[str, str, str]:
        """
        Perform single login attempt.
        Returns: (sid, csrf_token, login_path)
        """
        login_path, nonce_obj = self._discover_login()
        nonce = nonce_obj["nonce"]
        random_key = nonce_obj["randomKey"]

        # Some firmware variants use lower(password) when computing initial hash.
        # Try both: lowercased and original, to maximize compatibility.
        pass_variants = [self.password.lower(), self.password]

        last_error = None
        for pass_input in pass_variants:
            try:
                user_pass_hash = _sha256_b64(self.username, pass_input)  # base64 string
                user_pass_nonce_hash = _sha256url(user_pass_hash, nonce)

                payload = {
                    "userhash": _sha256url(self.username, nonce),
                    "RandomKeyhash": _sha256url(random_key, nonce),
                    "response": user_pass_nonce_hash,
                    "nonce": _b64url_escape(nonce),
                    "enckey": _random16_b64url(),
                    "enciv": _random16_b64url(),
                }

                r = self.s.post(f"{self.base}{login_path}", data=payload, timeout=self.timeout)
                if not r.ok:
                    raise RuntimeError(f"Login HTTP {r.status_code}")

                try:
                    j = r.json()
                except json.JSONDecodeError:
                    raise RuntimeError("Login: non-JSON response")

                sid = j.get("sid")
                token = j.get("token")
                result = j.get("result")

                # Some firmwares include explicit result code (0 for ok).
                if (sid and token) or result == 0:
                    if sid:
                        self.s.cookies.set("sid", sid, domain=self.host)
                    if token and sid:
                        self.log.debug("Login success (variant: %s)", "lower" if pass_input == self.password.lower() else "original")
                        return sid, token, login_path
                    # If result==0 but fields absent, still raise to try next variant
                # Otherwise continue to next variant
            except Exception as e:
                last_error = e
                continue

        raise RuntimeError(f"Login failed (tried both variants). Last error: {last_error}")

    def login(self) -> Tuple[str, str]:
        """Retrying login wrapper. Returns (sid, csrf_token)."""
        for attempt in range(1, self.retry_count + 1):
            try:
                sid, token, _ = self._login_once()
                self.log.info("Login OK (sid received)")
                return sid, token
            except Exception as e:
                self.log.warning("Login attempt %d/%d failed: %s", attempt, self.retry_count, e)
                if attempt == self.retry_count:
                    raise
                time.sleep(self.retry_backoff_sec)
        raise RuntimeError("Unreachable")

    def reboot(self) -> None:
        """Login then POST reboot. Falls back to alt endpoint if first fails."""
        sid, token = self.login()
        headers = {"Cookie": f"sid={sid}"}
        reboot_path = self._discover_reboot()
        tried = []

        for path in (reboot_path, self.REBOOT_CANDIDATES[1]):
            if path in tried:
                continue
            tried.append(path)
            try:
                r = self.s.post(
                    f"{self.base}{path}",
                    headers=headers,
                    data={"csrf_token": token},
                    timeout=self.timeout,
                )
                if r.ok:
                    self.log.info("Reboot requested successfully via %s", path)
                    return
                else:
                    self.log.warning("Reboot via %s failed: HTTP %s", path, r.status_code)
            except requests.RequestException as e:
                self.log.warning("Reboot via %s exception: %s", path, e)

        raise RuntimeError("Reboot failed via all known endpoints")


# ----------------------------- service (daily schedule) -----------------------------


def _parse_hhmm(s: str) -> Tuple[int, int]:
    h, m = s.strip().split(":")
    hh, mm = int(h), int(m)
    if not (0 <= hh < 24 and 0 <= mm < 60):
        raise ValueError("REBOOT_AT must be HH:MM 24h")
    return hh, mm


def _sleep_until(hh: int, mm: int) -> None:
    """Sleep until next occurrence of hh:mm in local container time."""
    now = dt.datetime.now()
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += dt.timedelta(days=1)
    delta = (target - now).total_seconds()
    time.sleep(delta)


def _get_password_from_env() -> str:
    pwd = os.getenv("FASTMILE_PASSWORD")
    pwd_file = os.getenv("FASTMILE_PASSWORD_FILE")
    if not pwd and pwd_file:
        with open(pwd_file, "r", encoding="utf-8") as f:
            pwd = f.read().strip()
    if not pwd:
        raise RuntimeError("Password not provided (FASTMILE_PASSWORD or FASTMILE_PASSWORD_FILE)")
    return pwd


def run_daemon() -> None:
    host = os.getenv("FASTMILE_HOST", "192.168.1.1")
    username = os.getenv("FASTMILE_USERNAME")
    password = _get_password_from_env()
    reboot_at = os.getenv("REBOOT_AT", "04:00")
    retry_count = int(os.getenv("RETRY_COUNT", "3"))
    retry_backoff = int(os.getenv("RETRY_BACKOFF_SEC", "2"))

    if not username:
        raise RuntimeError("FASTMILE_USERNAME is required")

    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    log = logging.getLogger("fastmile")

    client = FastmileClient(
        host=host,
        username=username,
        password=password,
        retry_count=retry_count,
        retry_backoff_sec=retry_backoff,
        logger=log,
    )

    # graceful shutdown
    stop = {"flag": False}

    def _sigterm(*_):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _sigterm)
    signal.signal(signal.SIGINT, _sigterm)

    hh, mm = _parse_hhmm(reboot_at)
    log.info("Service started. Next run at %02d:%02d (set TZ env if needed).", hh, mm)

    while not stop["flag"]:
        _sleep_until(hh, mm)
        if stop["flag"]:
            break
        try:
            log.info("Reboot scheduled run at %s", _now_iso())
            client.reboot()
            log.info("Reboot command sent. Sleeping ~24h.")
        except Exception as e:
            log.error("Reboot failed: %s", e)
        # jitter to avoid exact same second each day
        time.sleep(3 + random.random() * 3)


def run_once() -> None:
    host = os.getenv("FASTMILE_HOST", "192.168.1.1")
    username = os.getenv("FASTMILE_USERNAME")
    password = _get_password_from_env()
    if not username:
        raise RuntimeError("FASTMILE_USERNAME is required")

    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s | %(levelname)s | %(message)s")
    client = FastmileClient(host, username, password, logger=logging.getLogger("fastmile"))
    client.reboot()


if __name__ == "__main__":
    if "--once" in sys.argv:
        run_once()
    else:
        run_daemon()

