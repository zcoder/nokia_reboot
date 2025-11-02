import json
import os
import sys
import requests

# Ensure repo root is on sys.path for imports
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.fastmile_service import FastmileClient


class _MockResp:
    def __init__(self, ok=True, status=200, data=None):
        self.ok = ok
        self.status_code = status
        self._data = data

    def json(self):
        if isinstance(self._data, dict):
            return self._data
        raise json.JSONDecodeError("no", "no", 0)


# Basic monkeypatchable Session stub
class _MockSession(requests.Session):
    def __init__(self):
        super().__init__()
        self._calls = []

    def get(self, url, timeout=8):
        self._calls.append(("GET", url))
        if url.endswith("/login_web_app.cgi?nonce"):
            return _MockResp(data={"nonce": "AAA=", "randomKey": "BBB="})
        return _MockResp(ok=False, status=404, data={})

    def post(self, url, headers=None, data=None, timeout=8):
        self._calls.append(("POST", url, data))
        if url.endswith("/login_web_app.cgi"):
            return _MockResp(data={"sid": "abc123", "token": "csrf-token", "result": 0})
        if url.endswith("/reboot_web_app.cgi"):
            return _MockResp(data={"ok": 1})
        return _MockResp(ok=False, status=404, data={})


def test_reboot_happy_path(monkeypatch):
    s = _MockSession()
    monkeypatch.setattr("app.fastmile_service.requests.Session", lambda: s)
    c = FastmileClient(host="192.168.1.1", username="admin", password="pass")
    c.reboot()
    urls = [u[1] for u in s._calls if u[0] in ("GET", "POST")]
    assert any(u.endswith("/login_web_app.cgi?nonce") for u in urls)
    assert any(u.endswith("/reboot_web_app.cgi") for u in urls)
