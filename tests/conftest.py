"""Every test runs on fresh temporary databases and a fake model: no API key, no network."""

import pytest

from rulebook import db, i18n, llm


@pytest.fixture(autouse=True)
def fresh_databases(tmp_path, monkeypatch):
    db.configure(tmp_path / "library.db", tmp_path / "app.db")
    monkeypatch.delenv("BACKUP_REPO", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    fake = llm.FakeLLM()
    llm.use(fake)
    i18n.reload()
    yield fake
    llm.use(None)


@pytest.fixture
def fake_llm(fresh_databases):
    """The FakeLLM installed for this test; set `.script` to control its replies."""
    return fresh_databases
