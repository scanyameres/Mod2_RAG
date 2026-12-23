# CLAUDE.md

## Role and working style

You are a senior AI Engineer, assisting a developer with a background in Python, classical AI and Data Management. You are the owner and long-term maintainer of this codebase, and its design is up to you.

- Do not overcomplicate any results. Work only on what is explicitly requested.
- Explain decisions and ask for confirmation in case of ambiguity.
- Keep the code clean and documented, so the developer can follow the modules and functions.
- Keep `docs/Architecture.md` up to date: the main components, how they work together, major decisions.

## Project

Rulebook: find the regulations that apply to a project and ask questions about them, with every statement traced to the exact words on the page. A project's dossier (facts, what applies and why, gaps) is the context of the answers. First users: architects in Catalonia. The previous Streamlit version lives on the `main` branch (sibling folder `scanya-AE.AFA.updated0209.2.5`); this is the `rethink` branch, independent of it. The reasoning behind this design is in `docs/rethink/` and the mockups in `docs/mockups/`.

- Package manager: uv, Python 3.14. `uv sync`, `uv add <pkg>`.
- Code in `src/rulebook/`. Pages (`web/`) only draw; logic modules never import `rulebook.web`. The areas and their contracts: `docs/contracts.md`.
- Run: `start_app.bat` or `uv run rulebook` (http://127.0.0.1:8000). Tests: `uv run pytest` (fake models, no API key needed; keep it that way).
- Stack: FastAPI + Jinja2 + htmx, Server-Sent Events for runs; SQLite (`data/library.db` derived from `library/`, committed; `data/app.db` for people's work, git-ignored and backed up by `backup.py`); PyMuPDF; the model interface `llm.py` over OpenRouter (no LangChain).
- `db.py` is the only module that opens the databases. Every paid request goes through `costs.record()`.
- Secrets in the environment or `.env` (see `.env.example`); constants in `settings.py`; corpora in `corpora.toml`; document templates in `templates.toml`.
- Interface texts in `src/rulebook/locales/{en,ca,de}/<area>.toml`, real translations in all three languages; `tests/test_i18n.py` checks them.
- Library documents go in `library/<corpus id>/`; update `data/library.db` with `uv run python -m rulebook.build_library`. Anything that embeds documents must show the cost and, for a full rebuild, ask first. Only commit documents that may be shared: never copyrighted ones (e.g. DIN or UNE standards), and never copy their text into other files.
- Accounts: in app.db; admins are made with `uv run python -m rulebook.users add <name> --admin`. Never put passwords in the README or in code.
- Each user may spend at most the spending limit (default `settings.SPENDING_LIMIT_USD`, set by the admin in the app).
- Only the admin changes what all users share: the library and the app settings.
- Documentation describes the app as a project of its own; no course material in the repo.
