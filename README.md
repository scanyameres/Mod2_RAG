# Rulebook

Find the building regulations that apply to your project, and ask about them. Every answer cites the exact passage, opened on its page with the words highlighted.

- **Projects.** Describe a project, or upload its brief. Rulebook extracts the decisive facts and checks every document of the library for the project's location. Each decision comes with a reason, and every exclusion is backed by a quote from the document's own scope. It also lists what the library lacks. When a fact changes, it shows what changed.
- **Ask.** Ask in English, Catalan or German, with or without a project. Answers cite passages, say when a passage is official commentary rather than binding text, and show how they were found: the search steps and the flow of tools. The assistant can also calculate, write documents from templates (checklists, letters) and draw decision diagrams. Conversations export to Markdown, CSV, JSON and PDF.
- **Library.** Today it holds the Spanish CTE, Catalan regulations and the POUM of Terrassa. Only the admin changes it.

Try the demo project ("Open the demo project" on the Projects page): an office building in Terrassa, already analysed.

## Run it

Requirements: [uv](https://docs.astral.sh/uv/) and an [OpenRouter](https://openrouter.ai) API key.

```
uv sync
copy .env.example .env      # then put your OPENROUTER_API_KEY in it
start_app.bat               # or: uv run rulebook   → http://127.0.0.1:8000
```

Without an account, your work is kept for your browser session. Create an account on the login page to keep it for good. To make an admin account, run `uv run python -m rulebook.users add <name> --admin` on the server.

## Library

Put PDFs in `library/<corpus id>/` (corpora are defined in `corpora.toml`), then run `build_library.bat` (or `uv run python -m rulebook.build_library`). This is free and takes seconds. Adding embeddings, so that search also finds passages with the same meaning in other words, is optional and paid. `--embed` shows the cost first and asks before spending. Only add documents that may be shared.

## Tests

`uv run pytest` runs offline, with a fake model; no API key is needed.

## Configuration

See `.env.example`:

- `OPENROUTER_API_KEY`: the model provider.
- `SESSION_SECRET`: optional; signs the login cookie. Without it, the app makes one and keeps it in its database.
- `BACKUP_REPO` + `GITHUB_TOKEN`: optional; a private repository for the backup of accounts, projects and conversations.

How it is built: [docs/Architecture.md](docs/Architecture.md).
