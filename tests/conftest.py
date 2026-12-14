"""Every test runs cut off from the real Sarvam: the project's .env (which holds
a real API key) is never read, no Sarvam settings or team numbers leak in from
the environment, the campaign watcher thread never starts, and any HTTP call to
sarvam.ai that a test did not fake fails loudly."""
import httpx
import pytest

from app.sarvam import client as sv


@pytest.fixture(autouse=True)
def _no_real_sarvam(monkeypatch, tmp_path):
    monkeypatch.setattr(sv, "ENV_FILE", tmp_path / "no.env")
    for k in ("SARVAM_API_KEY", "SARVAM_ORG_ID", "SARVAM_WORKSPACE_ID", "VASTU_TEST_NUMBERS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VASTU_WATCH", "0")
    real_send = httpx.Client.send

    def guarded(self, request, *a, **kw):
        if "sarvam.ai" in request.url.host and not isinstance(self._transport, httpx.MockTransport):
            raise AssertionError(f"a test tried to reach the real Sarvam: {request.method} {request.url.path}")
        return real_send(self, request, *a, **kw)
    monkeypatch.setattr(httpx.Client, "send", guarded)
