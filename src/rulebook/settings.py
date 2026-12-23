"""Constants of the app in one place: folders, models, search and agent parameters, limits.

Only constants, no logic. Secrets and environment variables are read in config.py.
Values the admin may change in the app (defaults of a conversation, spending limit, guard)
are only the *defaults* here; app_settings.py stores the admin's choice.
"""

from pathlib import Path

# --- Folders (resolved from this file, so they work from any working directory) ---
PROJECT_ROOT = Path(__file__).resolve().parents[2]
LIBRARY_DIR = PROJECT_ROOT / "library"  # Original documents, one sub-folder per corpus id.
CORPORA_FILE = PROJECT_ROOT / "corpora.toml"  # The corpora (document types) and their jurisdiction.
TEMPLATES_FILE = PROJECT_ROOT / "templates.toml"  # Document templates for the work product.
DATA_DIR = PROJECT_ROOT / "data"
LIBRARY_DB = DATA_DIR / "library.db"  # Derived from LIBRARY_DIR (rebuildable); committed.
APP_DB = DATA_DIR / "app.db"  # Users, projects, conversations, runs, costs. Git-ignored, backed up.
FONTS_DIR = PROJECT_ROOT / "assets" / "fonts"  # DejaVu Sans for PDF export (≥ ≤ → –).
LOCALES_DIR = Path(__file__).resolve().parent / "locales"

# --- Languages of the interface (code → name in English, told to the models) ---
LANGUAGES = {"en": "English", "ca": "Catalan", "de": "German"}
DEFAULT_LANGUAGE = "en"

# --- Roles ---
ADMIN_ROLE = "admin"
USER_ROLE = "user"

# --- Models (OpenRouter ids) ---
CHAT_MODELS = (  # The user may pick one per conversation; the first is the default.
    "anthropic/claude-haiku-5.5",
    "anthropic/claude-sonnet-5.5",
    "openai/gpt-6.1-sol",
)
GUARD_MODEL = "anthropic/claude-haiku-5.5"  # Checks each question for prompt injection and scope.
DOSSIER_MODEL = "anthropic/claude-haiku-5.5"  # Fact extraction and triage of a project.
TEMPERATURE = 0.0  # The assistant quotes rules and values: it should not vary them.
EMBEDDING_MODEL = "openai/text-embedding-3-small"  # Multilingual. Changing it = re-embedding.
EMBEDDING_BATCH_SIZE = 100
EMBEDDING_PRICE_PER_MILLION_TOKENS = 0.02  # USD, for estimates (checked 2026-11-24).

# --- Passages (characters). A passage never spans two pages or two sections. ---
PASSAGE_SIZE = 1000
PASSAGE_OVERLAP = 150

# --- Search (defaults of the per-conversation settings, and their limits) ---
TOP_K = 6  # Passages per search.
TOP_K_MAX = 12
MAX_SEARCHES = 4  # Searches per answer.
MAX_SEARCHES_MAX = 8
CANDIDATES_PER_SEARCH = 20  # Fetched by each of keyword and vector search before merging.
RRF_CONSTANT = 60
HYBRID = True  # Keyword + vector search (vector part only where embeddings exist).

# --- Agent ---
MAX_HISTORY_MESSAGES = 12
MAX_AGENT_ROUNDS = 15  # Safety net against a looping model (one round = one model request).
MAX_SECTION_CHARS = 24_000  # Longest section text returned by read_section in one call.

# --- Dossier ---
TRIAGE_OUTLINE_DEPTH = 2  # Levels of each document's tree shown to the triage model.
TRIAGE_PARALLEL_CALLS = 8
CHECK_SECTION_CHARS = 12_000  # Text of one section given to the compliance check.
CHECK_PROJECT_CHARS = 16_000  # Text of the project's documents given to the compliance check.
CHECK_MIN_SECTION_CHARS = 80  # A section with less text of its own (only a heading) is not checked.
CHECK_MAX_REQUIREMENTS = 8  # Requirements listed per section.
# Measured on the library (2026-12-23): Spanish and Catalan text gives about 2.3 characters per
# token, and the model writes about 3,300 tokens per section (it reasons before the JSON).
CHECK_CHARS_PER_TOKEN = 2.3
CHECK_OUTPUT_TOKENS = 3300

# --- Limits ---
SPENDING_LIMIT_USD = 1.00  # Default per user; the admin can change it.
MAX_QUESTION_LENGTH = 2_000
MAX_UPLOAD_MB = 25
ALLOWED_EXTENSIONS = (".pdf", ".txt", ".md")
MAX_PROJECT_INPUT_CHARS = 30_000
MAX_DOCUMENT_CHARS = 30_000  # Longest work product.

# --- Sessions and backup ---
SESSION_DAYS = 30
BACKUP_DEBOUNCE_SECONDS = 60  # Wait this long after a change before uploading a backup.
