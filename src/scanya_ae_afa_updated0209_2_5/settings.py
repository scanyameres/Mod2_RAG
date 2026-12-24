"""Settings of the app in one place: folders, model names, chunking, search and agent
parameters, limits. Only constants, no logic. (API keys and clients are in config.py.)

When does a change take effect?
- Chunking and embedding settings: only after "Rebuild index" on the Knowledge base page,
  because they decide what is stored in the index.
- Everything else: at the next start of the app.
"""

from pathlib import Path

# --- Folders (resolved from this file, so they work from any working directory) ---
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CATEGORIES_FILE = PROJECT_ROOT / "categories.toml"
TEMPLATES_FILE = PROJECT_ROOT / "templates.toml"  # Document templates (templates.py).
DATA_DIR = PROJECT_ROOT / "data"
LIBRARY_DIR = DATA_DIR / "library"  # Knowledge-base files, one sub-folder per category.
INDEX_DIR = DATA_DIR / "index"  # LanceDB database (built from the library, can be rebuilt).
USERS_DIR = DATA_DIR / "users"  # History of logged-in users, one JSON file each (user_store.py).
AUTH_CONFIG_FILE = PROJECT_ROOT / "config.yaml"  # User accounts and login cookie (auth.py).
APP_SETTINGS_FILE = DATA_DIR / "app_settings.json"  # Settings saved by the admin (app_settings.py).
# DejaVu Sans, for the PDF of the work product (export.py): the PDF's built-in fonts lack
# characters like ≥ ≤ → –. Free to share (licence in that folder; copied from matplotlib).
FONTS_DIR = PROJECT_ROOT / "assets" / "fonts"

# Role (in config.yaml, "roles" of a user) that may manage the knowledge base and save the
# app settings. Accounts created in the app never get a role.
ADMIN_ROLE = "admin"

# --- Models (OpenRouter ids) ---
# Chat models the user can choose from, from cheap to expensive. The first one is the default.
# No OpenAI models: OpenAI refuses this OpenRouter account (see EMBEDDING_MODEL below).
CHAT_MODELS = (
    "anthropic/claude-haiku-5.5",
    "mistralai/mistral-5-flash",
    "google/gemini-3.8-flash",
    "anthropic/claude-sonnet-5.5",
)
# 0 = the model picks the most likely wording every time, so the same question gives (nearly)
# the same answer. Wanted here: the assistant quotes rules and values, it should not vary them.
TEMPERATURE = 0.0
# Multilingual. Not an OpenAI model: OpenAI refuses this OpenRouter account (403, "violation
# of provider Terms Of Service"). Changing it requires rebuilding the index (Knowledge base
# page), because vectors of different models cannot be compared.
EMBEDDING_MODEL = "qwen/qwen3-embedding-8b"
# Numbers per vector. Qwen gives 4096 by default, but can shorten its vectors with little
# loss; at 4096 the index file passes GitHub's 100 MB limit per file. Changing it also
# requires rebuilding the index.
EMBEDDING_DIMENSIONS = 1536
EMBEDDING_BATCH_SIZE = 100  # Texts per embedding request.
# USD per million tokens of EMBEDDING_MODEL on OpenRouter (checked 2026-12-24; update it with
# the model). Used for the estimate shown before documents are embedded, and for the cost of
# an embedding request when OpenRouter does not report it.
EMBEDDING_PRICE_PER_MILLION_TOKENS = 0.01

# --- Chunking (characters) ---
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150

# --- Search ---
TOP_K = 6  # Passages handed to the chat model per search (default of the slider in Settings).
TOP_K_MAX = 12  # Upper end of that slider. More passages = more tokens per request.
CANDIDATES_PER_SEARCH = 20  # Passages fetched by each of the two searches before merging.
RRF_CONSTANT = 60  # Usual constant of Reciprocal Rank Fusion (see retrieval.py).

# --- Agent ---
# Earlier messages sent along with a new question (older ones are dropped to limit tokens).
MAX_HISTORY_MESSAGES = 12
# Searches the model may make for one answer (default of the slider in Settings). After that
# the search tool refuses and tells the model to answer with what it has. Re-reading passages
# already found (read_passages) does not count: it costs no search.
MAX_SEARCHES = 4
MAX_SEARCHES_MAX = 8  # Upper end of that slider.
# Safety net: upper limit of steps per answer, so a confused model cannot loop forever. A tool
# round takes two steps (the model asks, the tool answers) and the final answer one. 30 leaves
# room for MAX_SEARCHES_MAX searches plus re-reading, writing the work product and refusals.
MAX_AGENT_STEPS = 30

# --- Guard (guard.py) ---
# Small, cheap model that checks each question for prompt injection and scope before the
# chosen chat model answers it. The cheapest model of the list on purpose: the check is a
# simple yes/no, and choosing a bigger chat model should not make it more expensive.
GUARD_MODEL = "anthropic/claude-haiku-5.5"
# Characters of the assistant's last answer shown to the guard, so it can judge follow-ups.
GUARD_CONTEXT_CHARS = 1_000

# --- Cost estimate per model (shown under the Model select box) ---
# Tokens of one typical answer, over all its requests to the chat model. A rough figure for
# comparing models: an answer needs 2-3 requests, each sends the system prompt and the history
# (about 1,300 tokens), and each search adds about 1,500 tokens of passages. Measured so far
# only with an empty knowledge base (about 2,400 input / 220 output tokens per answer).
TYPICAL_ANSWER_INPUT_TOKENS = 6_000
TYPICAL_ANSWER_OUTPUT_TOKENS = 300

# --- Spending limit ---
# Most a user may spend on answers (chat model, guard and search embeddings), in USD. Logged
# in: over all conversations in the user's history. Not logged in: over the browser session
# (a reload starts a new session, so set a limit on the API key at OpenRouter as well).
# Default only: the admin can change it in the app (app_settings.py).
SPENDING_LIMIT_USD = 1.00

# --- Limits (input validation) ---
MAX_QUESTION_LENGTH = 2_000  # Characters per chat message.
MAX_UPLOAD_MB = 25  # Per uploaded file (knowledge base and project input).
ALLOWED_EXTENSIONS = (".pdf", ".txt", ".md")
# Project input (the user's own files and notes) is sent to the chat model with every
# question, so its total length is capped. About 4 characters make one token.
MAX_PROJECT_INPUT_CHARS = 30_000
MAX_DOCUMENT_CHARS = 30_000  # Longest work product the assistant may write.
