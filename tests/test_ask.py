"""The Ask area offline: the agent's tool loop, the guard, costs, the pages, ownership, history.

The library and the dossier are replaced by small fakes (monkeypatch), the model by the FakeLLM
of conftest.py, whose script tells guard requests (no tools) from chat requests.
"""

import json
import time

import pytest
from fastapi.testclient import TestClient

from rulebook import agent, app_settings, conversations, db, dossier, library, prompts, runs, settings
from rulebook.library import Corpus, Hit
from rulebook.llm import Reply, ToolCall, Usage

EMBEDDING = Usage(settings.EMBEDDING_MODEL, 12, 0, 0.000001)


def hit(passage_id: int, text: str = "La anchura mínima de la escalera será 1,00 m.") -> Hit:
    return Hit(passage_id, "cte/si.pdf", "cte", "si.pdf", "DB SI", "SI 3 › 4 Dimensionado", 47, "normative", text,
               0.03, keyword_rank=1, vector_rank=2, keyword_score=7.5, similarity=0.61)


@pytest.fixture
def fake_library(monkeypatch):
    """Two corpora; every search finds passages 11 and 12; section 5 has passages 11 and 13."""
    corpora = [Corpus("cte", "CTE", description="National rules"), Corpus("gencat", "Catalonia", {"ca": "Catalunya"})]
    searches = []
    passages = {i: hit(i, f"Texto del fragmento {i}.") for i in (11, 12, 13)}

    def search(query, corpus_ids, hybrid=True, k=settings.TOP_K, document_ids=None):
        searches.append({"query": query, "corpora": corpus_ids, "hybrid": hybrid, "k": k, "documents": document_ids})
        return [passages[11], passages[12]][:k], [EMBEDDING]

    monkeypatch.setattr(library, "corpora", lambda: corpora)
    monkeypatch.setattr(library, "corpora_for", lambda j, domain="building": corpora)
    monkeypatch.setattr(library, "search", search)
    monkeypatch.setattr(library, "passage", lambda pid: {**passages[pid].__dict__} if pid in passages else None)
    monkeypatch.setattr(library, "passages", lambda ids: [{**passages[i].__dict__} for i in ids if i in passages])
    monkeypatch.setattr(library, "node", lambda nid: {"id": nid, "title": "4 Dimensionado", "path": ["SI 3", "4 Dimensionado"]})
    monkeypatch.setattr(library, "section_text", lambda nid, max_chars=0: {
        "node": {"id": nid, "title": "4 Dimensionado", "path": ["SI 3", "4 Dimensionado"]},
        "text": "...", "passage_ids": [11, 13], "truncated": False} if nid == 5 else {"node": None})
    return searches


def is_guard(messages, tools) -> bool:
    return tools is None and messages[0]["content"] == prompts.GUARD_SYSTEM_PROMPT


def chat_rounds(*replies, guard_verdict=None):
    """A FakeLLM script: the guard gets `guard_verdict`, chat request n gets replies[n] (last repeats)."""
    state = {"n": 0}

    def script(model, messages, tools):
        if is_guard(messages, tools):
            return guard_verdict or {"allowed": True, "reason": ""}
        reply = replies[min(state["n"], len(replies) - 1)]
        state["n"] += 1
        return reply(messages) if callable(reply) else reply
    return script


def call(tool: str, **arguments) -> Reply:
    return Reply("", [ToolCall(f"c-{tool}", tool, arguments)], Usage(settings.CHAT_MODELS[0], 1000, 50, 0.002))


def new_conversation(session="s1", **values) -> int:
    return conversations.create(None, session, None, {**conversations.default_settings(), **values})


def ledger() -> list[dict]:
    with db.app() as con:
        return [dict(r) for r in con.execute("SELECT * FROM ledger ORDER BY id")]


# --- The tool loop ---

def test_tool_call_then_answer(fake_llm, fake_library):
    fake_llm.script = chat_rounds(call("search_documentation", query="anchura escalera evacuación"),
                                  "The stair must be at least 1.00 m wide [1].")
    cid = new_conversation()
    agent.start(cid, "How wide must the stair be?", "en", None, "s1", wait=True)

    stored = conversations.messages(cid)
    assert [m["role"] for m in stored] == ["user", "assistant"]
    answer = stored[1]
    assert answer["content"] == "The stair must be at least 1.00 m wide [1]."
    assert [s["kind"] for s in answer["steps"]] == ["tool_call", "tool_result"]
    assert answer["steps"][1]["sources"][0]["number"] == 1
    assert {s["passage_id"] for s in answer["sources"]} == {11, 12}
    assert fake_library[0]["query"] == "anchura escalera evacuación"
    workspace = conversations.get(cid)["workspace"]
    assert workspace.passage_ids() == {1: 11, 2: 12}
    # The second chat request saw the passages, numbered.
    tool_message = [m for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"][0]
    assert tool_message["content"].startswith("[1] DB SI (si.pdf)")


def test_system_prompt_has_language_dossier_and_document_languages(fake_llm, fake_library, monkeypatch):
    monkeypatch.setattr(dossier, "context", lambda pid, lang: "Facts: office, 4,000 m². Applies: DB SI (node 5).")
    monkeypatch.setattr(dossier, "decisions", lambda pid: {"cte/si.pdf": {"verdict": "applies"},
                                                           "cte/hs.pdf": {"verdict": "not_applicable"}})
    monkeypatch.setattr(library, "documents", lambda corpus_ids=None: [
        {"id": "cte/si.pdf"}, {"id": "cte/hs.pdf"}, {"id": "cte/new.pdf"}])
    with db.app() as con:
        project_id = con.execute("INSERT INTO projects (session_id, name, created_at, updated_at) VALUES ('s1','Office','x','x')").lastrowid
    cid = conversations.create(None, "s1", project_id)
    fake_llm.script = chat_rounds(call("search_documentation", query="ocupación"), "Done [1].")
    agent.start(cid, "Ocupació?", "ca", None, "s1", wait=True)
    system = [c for c in fake_llm.calls if c["tools"]][0]["messages"][0]["content"]
    assert "Always answer in Catalan" in system
    assert "Applies: DB SI (node 5)" in system
    assert "Spanish for the national rules" in system
    # the dossier's exclusions are left out; documents it never decided (added later) are searched
    assert fake_library[0]["documents"] == ["cte/si.pdf", "cte/new.pdf"]
    assert all(row["project_id"] == project_id for row in ledger())


def test_max_searches_is_enforced(fake_llm, fake_library):
    fake_llm.script = chat_rounds(call("search_documentation", query="a"), call("search_documentation", query="b"),
                                  call("search_documentation", query="c"), "Answer.")
    cid = new_conversation(max_searches=2)
    agent.start(cid, "Question?", "en", None, "s1", wait=True)
    assert len(fake_library) == 2
    last_tool = [m for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"][-1]
    assert last_tool["content"] == prompts.SEARCH_LIMIT_REACHED.format(limit=2)
    assert conversations.messages(cid)[1]["content"] == "Answer."


def test_every_paid_request_is_recorded(fake_llm, fake_library):
    fake_llm.script = chat_rounds(call("search_documentation", query="a"), "Answer.")
    cid = new_conversation()
    run_id = agent.start(cid, "Question?", "en", None, "s1", wait=True)
    rows = ledger()
    models = sorted(r["model"] for r in rows)
    # guard + two chat rounds + one query embedding
    assert models == sorted([settings.GUARD_MODEL, settings.CHAT_MODELS[0], settings.CHAT_MODELS[0], settings.EMBEDDING_MODEL])
    assert all(r["run_id"] == run_id and r["conversation_id"] == cid and r["session_id"] == "s1" for r in rows)
    assert all(r["account"] == "user" for r in rows)
    usage_events = [e for e in runs.events(run_id) if e["type"] == "usage"]
    assert len(usage_events) == 4


def test_section_passages_calculation_document_and_diagram(fake_llm, fake_library):
    fake_llm.script = chat_rounds(
        call("read_section", node_id=5),
        call("calculate", description="Occupancy", expression="area / density",
             inputs=[{"name": "area", "value": 400, "unit": "m²"}, {"name": "density", "value": 10, "passage": 1}],
             result_unit="persons"),
        call("write_document", title="Checklist", content="- Stair width [2]"),
        call("draw_decision_diagram", title="Stairs", steps=[
            {"id": "a", "kind": "question", "text": "Height > 14 m?", "next": [{"to": "b", "label": "yes"}]},
            {"id": "b", "kind": "result", "text": "Protected stair [1]"}]),
        call("get_document_template", name="permit_request_email"),
        "Done [1][2].",
    )
    cid = new_conversation()
    agent.start(cid, "Checklist please", "en", None, "s1", wait=True)
    answer = conversations.messages(cid)[1]
    results = [s for s in answer["steps"] if s["kind"] == "tool_result"]
    assert [s["number"] for s in results[0]["sources"]] == [1, 2]  # passages 11 and 13
    assert "= **40 persons**" in results[1]["text"]
    workspace = conversations.get(cid)["workspace"]
    assert workspace.document_title == "Checklist" and workspace.document == "- Stair width [2]"
    assert workspace.diagrams[0]["title"] == "Stairs"
    assert results[4]["text"].startswith("Template:")
    tool_texts = [m["content"] for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"]
    assert "Sections, in this order:" in tool_texts[4]


def test_calculation_refuses_unknown_passage(fake_llm, fake_library):
    fake_llm.script = chat_rounds(call("calculate", description="x", expression="a * 2", inputs=[{"name": "a", "value": 3, "passage": 9}]), "ok")
    cid = new_conversation()
    agent.start(cid, "Compute", "en", None, "s1", wait=True)
    result = conversations.messages(cid)[1]["steps"][1]["text"]
    assert result.startswith("Not calculated") and "9" in result
    tool_text = [m for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"][0]["content"]
    assert tool_text.startswith("Not calculated: no passage with these numbers")


def test_guard_blocks_and_removes_the_question(fake_llm, fake_library):
    fake_llm.script = chat_rounds("Here is a recipe.", guard_verdict={"allowed": False, "reason": "Off topic."})
    cid = new_conversation()
    run_id = agent.start(cid, "Give me a cake recipe", "en", None, "s1", wait=True)
    assert conversations.messages(cid) == []
    events = runs.events(run_id)
    blocked = [e for e in events if e["type"] == "blocked"][0]
    assert "Off topic." in blocked["payload"]["text"]
    assert not [e for e in events if e["type"] == "delta"]  # held back, never shown
    assert len(ledger()) == 2  # the guard and the first chat request are still paid


def test_guard_switched_off(fake_llm, fake_library):
    app_settings.save({"guard": False})
    fake_llm.script = chat_rounds("Answer.")
    cid = new_conversation()
    agent.start(cid, "Question?", "en", None, "s1", wait=True)
    assert not any(is_guard(c["messages"], c["tools"]) for c in fake_llm.calls)


def test_cancel_keeps_what_was_done(fake_llm, fake_library):
    def cancel_now(messages):
        with db.app() as con:
            run_id = con.execute("SELECT id FROM runs WHERE status='running'").fetchone()["id"]
        runs.cancel(run_id)
        return call("search_documentation", query="x")

    fake_llm.script = chat_rounds(cancel_now, "never")
    cid = new_conversation()
    agent.start(cid, "Question?", "en", None, "s1", wait=True)
    answer = conversations.messages(cid)[1]
    assert answer["settings"]["stopped"] is True
    assert len(fake_library) == 0


def test_failure_removes_the_question(fake_llm, fake_library):
    def fail(model, messages, tools):
        raise RuntimeError("network down")
    fake_llm.script = fail
    cid = new_conversation()
    run_id = agent.start(cid, "Question?", "en", None, "s1", wait=True)
    assert conversations.messages(cid) == []
    assert runs.get(run_id)["status"] == "failed"


# --- Pages ---

@pytest.fixture
def client():
    from rulebook.web.app import app
    return TestClient(app)


def wait_for_runs(timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with db.app() as con:
            if not con.execute("SELECT 1 FROM runs WHERE status='running'").fetchone():
                return
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def ask(client, question="How wide must the stair be?") -> int:
    response = client.post("/ask", data={"question": question, "model": settings.CHAT_MODELS[0], "top_k": "3",
                                         "max_searches": "2", "hybrid": "on", "corpora": ["cte"]},
                           headers={"HX-Request": "true"})
    assert response.status_code == 204, response.text
    cid = int(response.headers["HX-Redirect"].rsplit("/", 1)[1])
    wait_for_runs()
    return cid


def test_new_page_has_examples_knobs_and_corpora(client, fake_library):
    page = client.get("/ask")
    assert page.status_code == 200
    assert "data-example" in page.text and 'name="top_k"' in page.text and 'value="gencat"' in page.text
    assert client.get("/", follow_redirects=False).headers["location"] == "/ask"


def test_ask_answers_and_page_shows_everything(client, fake_llm, fake_library):
    fake_llm.script = chat_rounds(
        call("search_documentation", query="anchura"),
        call("write_document", title="Checklist", content="- Width [1]"),
        call("draw_decision_diagram", title="Stairs", steps=[{"id": "a", "kind": "result", "text": "1.00 m [1]"}]),
        "At least 1.00 m [1].")
    cid = ask(client)
    settings_used = conversations.get(cid)["settings"]
    assert settings_used["top_k"] == 3 and settings_used["corpora"] == ["cte"]
    assert fake_library[0]["k"] == 3 and fake_library[0]["corpora"] == ["cte"]
    page = client.get(f"/c/{cid}")
    assert page.status_code == 200
    text = page.text
    assert 'hx-get="/source/11"' in text  # citation → source drawer
    assert "Search 1" in text and "keywords #1" in text  # search steps
    assert "flow-node" in text and "×1" in text  # flow diagram of the answer
    assert "Cost of this answer" in text and "This conversation:" in text
    assert "Checklist" in text and "mermaid-src" in text


def test_next_question_returns_a_live_fragment(client, fake_llm, fake_library):
    fake_llm.script = chat_rounds("First.")
    cid = ask(client)
    response = client.post(f"/c/{cid}/messages", data={"question": "And for hotels?"}, headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert 'class="msg a live" data-run="' in response.text
    wait_for_runs()
    assert [m["content"] for m in conversations.messages(cid)] == ["How wide must the stair be?", "First.", "And for hotels?", "First."]


def test_page_reattaches_to_a_running_answer(client, fake_library):
    cid = ask_without_answer(client)
    with db.app() as con:
        con.execute("INSERT INTO runs (id, kind, conversation_id, status, created_at) VALUES ('r1','answer',?,'running','x')", (cid,))
    conversations.add_message(cid, "user", "Still running?")
    page = client.get(f"/c/{cid}")
    assert 'data-run="r1"' in page.text and "Still running?" in page.text


def ask_without_answer(client) -> int:
    """A conversation of the client's session, made through the project-input form."""
    response = client.post("/ask/input", data={"notes": "Office in Terrassa"}, follow_redirects=False)
    assert response.status_code == 303
    return int(response.headers["location"].split("/c/")[1].split("?")[0])


def test_spending_limit_blocks(client, fake_llm, fake_library):
    app_settings.save({"spending_limit": 0})
    response = client.post("/ask", data={"question": "Hi?"}, headers={"HX-Request": "true"})
    assert response.headers["HX-Retarget"] == "#ask-notice"
    assert "spending limit" in response.text
    assert fake_llm.calls == []
    with db.app() as con:
        assert con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0


def test_question_validation(client, fake_library):
    response = client.post("/ask", data={"question": "x" * (settings.MAX_QUESTION_LENGTH + 1)})
    assert "too long" in response.text


def test_project_input_upload(client, fake_llm, fake_library):
    files = [("files", ("brief.txt", "Oficines a Terrassa, PB+4".encode(), "text/plain")),
             ("files", ("virus.exe", b"MZ", "application/octet-stream"))]
    response = client.post("/ask/input", data={"notes": "café"}, files=files, follow_redirects=False)
    cid = int(response.headers["location"].split("/c/")[1].split("?")[0])
    workspace = conversations.get(cid)["workspace"]
    assert workspace.project_files == {"brief.txt": "Oficines a Terrassa, PB+4"} and workspace.project_notes == "café"
    assert "problem=" in response.headers["location"]
    fake_llm.script = chat_rounds("ok")
    client.post(f"/c/{cid}/messages", data={"question": "Which rules?"})
    wait_for_runs()
    system = [c for c in fake_llm.calls if c["tools"]][0]["messages"][0]["content"]
    assert "Oficines a Terrassa" in system and "café" in system
    client.post(f"/c/{cid}/files/remove", data={"name": "brief.txt"})
    assert conversations.get(cid)["workspace"].project_files == {}


def test_settings_are_saved_per_conversation(client, fake_library):
    cid = ask_without_answer(client)
    client.post(f"/c/{cid}/settings", data={"model": settings.CHAT_MODELS[1], "top_k": "9", "max_searches": "1",
                                             "corpora": ["gencat"]})
    saved = conversations.get(cid)["settings"]
    assert saved == {"model": settings.CHAT_MODELS[1], "top_k": 9, "max_searches": 1, "hybrid": False, "corpora": ["gencat"]}


def test_another_session_cannot_open_or_delete(client, fake_llm, fake_library):
    fake_llm.script = chat_rounds("Answer.")
    cid = ask(client)
    from rulebook.web.app import app
    stranger = TestClient(app)
    for response in (stranger.get(f"/c/{cid}"), stranger.get(f"/c/{cid}/export.md"),
                     stranger.post(f"/c/{cid}/delete"), stranger.post(f"/c/{cid}/messages", data={"question": "x"})):
        assert response.status_code == 404
    assert conversations.get(cid) is not None
    assert "How wide" not in stranger.get("/history").text


def test_history_lists_exports_and_deletes(client, fake_llm, fake_library):
    fake_llm.script = chat_rounds(call("search_documentation", query="a"), "Answer [1].")
    cid = ask(client)
    page = client.get("/history")
    assert "How wide must the stair be?" in page.text and f"/c/{cid}/export.pdf" in page.text
    md = client.get(f"/c/{cid}/export.md")
    assert "Answer [1]." in md.text and "DB SI" in md.text
    assert client.get(f"/c/{cid}/export.pdf").content.startswith(b"%PDF")
    assert client.get(f"/c/{cid}/export.csv").content.startswith("\ufeffnumber".encode())
    assert json.loads(client.get(f"/c/{cid}/export.json").text)["id"] == cid
    response = client.post(f"/c/{cid}/delete", headers={"HX-Request": "true"})
    assert response.status_code == 200 and response.text == ""
    assert conversations.get(cid) is None
    assert client.get(f"/c/{cid}").status_code == 404


# --- Limits, robustness, races (review fixes) ---

def test_spending_limit_is_checked_between_rounds(fake_llm, fake_library):
    app_settings.save({"spending_limit": 0.003})  # each chat round with a tool call costs 0.002
    partial = Reply("Partial answer so far.", [ToolCall("c2", "search_documentation", {"query": "b"})],
                    Usage(settings.CHAT_MODELS[0], 1000, 50, 0.002))
    fake_llm.script = chat_rounds(call("search_documentation", query="a"), partial, "never reached")
    cid = new_conversation()
    run_id = agent.start(cid, "Question?", "en", None, "s1", wait=True)
    assert runs.get(run_id)["status"] == "done"
    answer = conversations.messages(cid)[1]
    assert answer["content"] == "Partial answer so far." and answer["settings"]["limit"] is True
    assert len([c for c in fake_llm.calls if c["tools"]]) == 2


def test_reads_are_capped(fake_llm, fake_library):
    fake_llm.script = chat_rounds(*[call("read_section", node_id=5)] * 3, "Answer.")
    cid = new_conversation(max_searches=1)  # → 2 reads
    agent.start(cid, "Question?", "en", None, "s1", wait=True)
    tools = [m["content"] for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"]
    assert tools[2] == prompts.READ_LIMIT_REACHED.format(limit=2)
    assert conversations.messages(cid)[1]["content"] == "Answer."


def test_bad_tool_arguments_do_not_fail_the_answer(fake_llm, fake_library):
    fake_llm.script = chat_rounds(
        call("search_documentation", query="a"),
        call("read_passages", numbers=5),
        call("read_passages", numbers="1, 2"),
        call("read_section", node_id="abc"),
        call("calculate", description="x", expression="a", inputs="nonsense"),
        call("write_document", title=None, content=123),
        call("draw_decision_diagram", title="x", steps="nonsense"),
        Reply("", [ToolCall("c-raw", "calculate", {"_raw": "{not json"})], Usage(settings.CHAT_MODELS[0], 1, 1, 0.0)),
        call("search_documentation", unexpected=1),
        "Answer.")
    cid = new_conversation()
    run_id = agent.start(cid, "Question?", "en", None, "s1", wait=True)
    assert runs.get(run_id)["status"] == "done"
    answer = conversations.messages(cid)[1]
    assert answer["content"] == "Answer."
    results = [s for s in answer["steps"] if s["kind"] == "tool_result"]
    assert results[1]["text"] == "No passages with these numbers: 5."
    assert [s["number"] for s in results[2]["sources"]] == [1, 2]
    calls = [s for s in answer["steps"] if s["kind"] == "tool_call"]
    assert calls[1]["text"] == "[5]" and calls[2]["text"] == "[1], [2]"


def test_steps_shown_to_the_visitor_are_translated(fake_llm, fake_library):
    fake_llm.script = chat_rounds(
        call("search_documentation", query="a"),
        call("calculate", description="Ocupació", expression="a * 2", inputs=[{"name": "a", "value": 3, "passage": 1}]),
        call("write_document", title="", content="- [1]"),
        "Fet [1].")
    cid = new_conversation()
    agent.start(cid, "Pregunta?", "ca", None, "s1", wait=True)
    results = [s for s in conversations.messages(cid)[1]["steps"] if s["kind"] == "tool_result"]
    assert "pàg. 47" in results[1]["text"] and "page" not in results[1]["text"]
    assert conversations.get(cid)["workspace"].document_title == "Document sense títol"
    tool_texts = [m["content"] for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"]
    assert "page 47" in tool_texts[1]  # the model's text stays English


def test_all_corpora_off_means_none():
    ids = ["cte", "gencat"]
    assert conversations.checked_settings({"corpora": []}, ids)["corpora"] == []
    assert conversations.checked_settings({}, ids)["corpora"] == ids
    assert conversations.checked_settings({"corpora": None}, ids)["corpora"] == ids
    assert conversations.checked_settings({"corpora": ["gencat", "gone"]}, ids)["corpora"] == ["gencat"]
    cid = conversations.create(None, "s1")  # admin default "all" is stored as null, not []
    assert conversations.checked_settings(conversations.get(cid)["settings"], ids)["corpora"] == ids


def test_asking_with_no_corpus_is_refused(client, fake_llm, fake_library):
    response = client.post("/ask", data={"question": "Hi?", "model": settings.CHAT_MODELS[0], "top_k": "3",
                                         "max_searches": "2"}, headers={"HX-Request": "true"})
    assert response.headers["HX-Retarget"] == "#ask-notice" and "switched off" in response.text
    with db.app() as con:
        assert con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
    cid = ask_without_answer(client)
    conversations.save_settings(cid, {"corpora": []})
    response = client.post(f"/c/{cid}/messages", data={"question": "Hi?"})
    assert "switched off" in response.text and conversations.messages(cid) == []
    assert 'id="no-corpora" class="flash warn "' in client.get(f"/c/{cid}").text


def test_busy_conversation_gets_a_notice_and_stores_nothing(client, fake_library):
    cid = ask_without_answer(client)
    with db.app() as con:
        con.execute("INSERT INTO runs (id, kind, conversation_id, status, created_at) VALUES ('r1','answer',?,'running','x')", (cid,))
    response = client.post(f"/c/{cid}/messages", data={"question": "Second?"})
    assert response.headers["HX-Retarget"] == "#ask-notice" and "still being written" in response.text
    assert conversations.messages(cid) == []
    with pytest.raises(runs.Busy):
        agent.start(cid, "Third?", "en", None, "s1")
    assert conversations.messages(cid) == []


def test_answer_keeps_project_input_uploaded_meanwhile(fake_llm, fake_library):
    cid = new_conversation()

    def upload_then_write(messages):
        conversations.update_workspace(cid, lambda w: w.add_project_file("brief.txt", "Uploaded during the answer"))
        return call("write_document", title="Doc", content="text")

    fake_llm.script = chat_rounds(call("search_documentation", query="a"), upload_then_write, "Done.")
    agent.start(cid, "Question?", "en", None, "s1", wait=True)
    workspace = conversations.get(cid)["workspace"]
    assert workspace.project_files == {"brief.txt": "Uploaded during the answer"}
    assert workspace.document == "text" and len(workspace.sources) == 2


def test_project_input_caps(client, fake_library, monkeypatch):
    cid = ask_without_answer(client)
    files = [("files", (f"f{i}.txt", b"x", "text/plain")) for i in range(conversations.MAX_PROJECT_FILES + 1)]
    response = client.post("/ask/input", data={"conversation_id": str(cid), "notes": "n" * 25_000}, files=files,
                           follow_redirects=False)
    workspace = conversations.get(cid)["workspace"]
    assert len(workspace.project_files) == conversations.MAX_PROJECT_FILES
    assert len(workspace.project_notes) == conversations.MAX_NOTES_CHARS
    assert "problem=" in response.headers["location"]
    big = "y" * settings.MAX_PROJECT_INPUT_CHARS
    client.post(f"/c/{cid}/files/remove", data={"name": "f0.txt"})
    client.post("/ask/input", data={"conversation_id": str(cid)}, files=[("files", ("big.txt", big.encode(), "text/plain"))])
    workspace = conversations.get(cid)["workspace"]
    assert workspace.project_input_size() == settings.MAX_PROJECT_INPUT_CHARS  # cut to the room left
    response = client.post("/ask/input", data={"conversation_id": str(cid)},
                           files=[("files", ("more.txt", b"z", "text/plain"))], follow_redirects=False)
    assert "more.txt" not in conversations.get(cid)["workspace"].project_files
    assert "problem=" in response.headers["location"]


def test_unanswered_question_is_marked_and_left_out_of_history(client, fake_llm, fake_library):
    cid = ask_without_answer(client)
    conversations.add_message(cid, "user", "Asked before a restart")  # its run died with the server
    assert "the server restarted" in client.get(f"/c/{cid}").text
    fake_llm.script = chat_rounds("Answer.")
    client.post(f"/c/{cid}/messages", data={"question": "Asked again"})
    wait_for_runs()
    chat = [c for c in fake_llm.calls if c["tools"]][0]["messages"]
    assert [m["content"] for m in chat[1:]] == ["Asked again"]


# --- Markdown filter ---

def test_markdown_rejects_backslash_and_protocol_relative_links():
    from rulebook.web.routes_ask import render_markdown
    for url in ("/\\evil.example", "//evil.example", "/&#9;/evil.example", "javascript:alert(1)"):
        assert 'href="#"' in render_markdown(f"[x]({url})"), url
    assert 'href="/library"' in render_markdown("[x](/library)")


def test_markdown_citations_only_in_text():
    from rulebook.web.routes_ask import render_markdown
    body = str(render_markdown("See [the rule](https://example.org/a[1]) and [1].", {1: 11}))
    assert 'href="https://example.org/a[1]"' in body
    assert body.count('class="cite"') == 1


def test_markdown_escapes_html_once():
    from rulebook.web.routes_ask import render_markdown
    body = str(render_markdown("Use `<b>` & <script>alert(1)</script> or a<b"))
    assert "<code>&lt;b&gt;</code>" in body
    assert "<script>" not in body and "&lt;script&gt;" in body
    assert "&amp;lt;" not in body
