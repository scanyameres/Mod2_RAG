"""The admin's settings page: only admins, settings saved for everyone, accounts."""

from fastapi.testclient import TestClient

from rulebook import app_settings, library, settings, users
from rulebook.web.app import app


def _client(monkeypatch, admin: bool) -> TestClient:
    monkeypatch.setattr(library, "corpora", lambda: [library.Corpus(id="cte", name="CTE"), library.Corpus(id="poum", name="POUM")])
    users.create("boss" if admin else "pat", "secret1", role=settings.ADMIN_ROLE if admin else settings.USER_ROLE)
    client = TestClient(app)
    client.post("/login", data={"username": "boss" if admin else "pat", "password": "secret1"})
    return client


def test_only_admins(monkeypatch):
    assert TestClient(app).get("/settings").status_code == 403
    assert _client(monkeypatch, admin=False).get("/settings").status_code == 403
    assert _client(monkeypatch, admin=True).get("/settings").status_code == 200


def test_save_and_reset(monkeypatch):
    client = _client(monkeypatch, admin=True)
    response = client.post("/settings", data={"corpora": ["cte"], "top_k": "9", "max_searches": "7",
                                              "model": settings.CHAT_MODELS[1], "spending_limit": "2.5", "guard": "on"})
    assert response.status_code == 200  # followed the redirect
    saved = app_settings.load()
    assert saved["corpora"] == ["cte"] and saved["top_k"] == 9 and saved["max_searches"] == 7
    assert saved["model"] == settings.CHAT_MODELS[1] and saved["spending_limit"] == 2.5
    assert saved["hybrid"] is False and saved["guard"] is True
    client.post("/settings/reset")
    assert app_settings.load() == app_settings.DEFAULTS


def test_accounts(monkeypatch):
    client = _client(monkeypatch, admin=True)
    client.post("/settings/accounts", data={"username": "ana", "password": "abcdef", "name": "Ana"})
    assert users.authenticate("ana", "abcdef")
    assert client.post("/settings/accounts", data={"username": "ana", "password": "abcdef"}).status_code == 400
    client.post("/settings/accounts/password", data={"username": "ana", "password": "ghijkl"})
    assert users.authenticate("ana", "ghijkl") and not users.authenticate("ana", "abcdef")
    page = client.get("/settings").text
    assert "Ana" in page
