"""Runs, the cost ledger, accounts and app settings."""

import pytest

from rulebook import app_settings, costs, runs, users
from rulebook.llm import Usage


def test_run_records_events_and_result():
    def work(run):
        run.emit("status", text="step 1")
        run.delta("Hel")
        run.delta("lo")
        return {"answer": "Hello"}

    run_id = runs.start("test", work, wait=True)
    events = runs.events(run_id)
    assert [e["type"] for e in events][0] == "status"
    assert "".join(e["payload"]["text"] for e in events if e["type"] == "delta") == "Hello"
    assert events[-1] == {"seq": len(events), "type": "done", "payload": {"answer": "Hello"}}
    assert runs.get(run_id)["status"] == "done"
    assert runs.events(run_id, after=len(events)) == []


def test_failed_run_reports_error():
    def work(run):
        raise RuntimeError("boom")

    run_id = runs.start("test", work, wait=True)
    assert runs.get(run_id)["status"] == "failed"
    assert runs.events(run_id)[-1]["type"] == "failed"


def test_ledger_sums_per_user_and_session():
    costs.record(Usage("m", 10, 5, 0.25), owner_id=1)
    costs.record(Usage("m", 10, 5, 0.5), session_id="s1")
    costs.record(Usage("m", 10, 5, 9.0), owner_id=1, account="library")
    assert costs.spent(1, None) == 0.25
    assert costs.spent(None, "s1") == 0.5


def test_accounts():
    user_id = users.create("Ana", "secret1", "Ana P.")
    assert users.authenticate("ana", "secret1")["id"] == user_id
    assert users.authenticate("ana", "wrong") is None
    with pytest.raises(users.AccountError):
        users.create("ana", "another")
    with pytest.raises(users.AccountError):
        users.create("x", "secret1")


def test_app_settings_are_checked():
    saved = app_settings.save({"model": "no/such-model", "top_k": 99, "spending_limit": 2, "guard": False})
    assert saved["model"] == app_settings.DEFAULTS["model"]
    assert saved["top_k"] == app_settings.DEFAULTS["top_k"]
    assert saved["spending_limit"] == 2.0 and saved["guard"] is False
    assert app_settings.load() == saved
    assert app_settings.reset() == app_settings.DEFAULTS


def test_one_running_answer_per_conversation():
    import threading

    import pytest

    gate = threading.Event()
    first = runs.start("answer", lambda run: gate.wait(5) and None, conversation_id=7)
    with pytest.raises(runs.Busy):
        runs.start("answer", lambda run: None, conversation_id=7)
    runs.start("answer", lambda run: None, conversation_id=8, wait=True)  # another conversation is fine
    gate.set()
    for _ in range(100):
        if runs.is_finished(first):
            break
        import time

        time.sleep(0.05)
    runs.start("answer", lambda run: None, conversation_id=7, wait=True)  # free again


def test_failure_codes():
    assert runs.failure_code(KeyError("OPENROUTER_API_KEY is not set")) == "no_key"
    assert runs.failure_code(RuntimeError("x")) == "failed"
