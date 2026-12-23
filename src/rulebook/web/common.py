"""What every page needs: who is visiting (user or anonymous session, language), the template
engine with the translation function, and access rules.

The visitor is kept in one signed cookie ("rb"): an anonymous session id, the user id after
login and the interface language. Signed with config.session_secret(), so it cannot be forged.
"""

import json
import secrets
from urllib.parse import quote
from dataclasses import dataclass, field
from functools import lru_cache

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadData, URLSafeTimedSerializer
from jinja2 import pass_context
from markupsafe import Markup

from rulebook import app_settings, config, costs, i18n, settings, users

COOKIE = "rb"
templates = Jinja2Templates(directory=str(settings.PROJECT_ROOT / "src" / "rulebook" / "web" / "templates"))
templates.env.globals["usd"] = costs.format_usd  # also inside imported macros


@lru_cache(maxsize=1)
def _serializer() -> URLSafeTimedSerializer:
    """Signs and checks the cookie; made on the first request (see config.session_secret)."""
    return URLSafeTimedSerializer(config.session_secret(), salt="rulebook-session")


@dataclass
class Visitor:
    """The person behind a request."""

    session_id: str
    lang: str = settings.DEFAULT_LANGUAGE
    user: dict | None = None
    changed: bool = field(default=False, repr=False)  # cookie must be written

    @property
    def user_id(self) -> int | None:
        return self.user["id"] if self.user else None

    @property
    def is_admin(self) -> bool:
        return users.is_admin(self.user)

    def t(self, key: str, **values) -> str:
        return i18n.t(key, self.lang, **values)

    def owns(self, row: dict | None) -> bool:
        """True if a project or conversation row belongs to this visitor."""
        if row is None:
            return False
        if row.get("owner_id") is not None:
            return row["owner_id"] == self.user_id
        return row.get("session_id") == self.session_id

    def spent(self) -> float:
        return costs.spent(self.user_id, self.session_id)

    def limit(self) -> float:
        return app_settings.load()["spending_limit"]


def read_visitor(request: Request) -> Visitor:
    """The visitor of this request (cached on request.state)."""
    if hasattr(request.state, "visitor"):
        return request.state.visitor
    data: dict = {}
    raw = request.cookies.get(COOKIE)
    if raw:
        try:
            data = _serializer().loads(raw, max_age=settings.SESSION_DAYS * 86400)
        except BadData:  # forged, expired or damaged: a fresh anonymous visitor
            data = {}
        if not isinstance(data, dict):
            data = {}
    visitor = Visitor(session_id=data.get("sid") or secrets.token_hex(16), lang=data.get("lang") or _browser_language(request))
    visitor.user = users.get(data.get("uid"))
    visitor.changed = not raw or visitor.session_id != data.get("sid")
    if visitor.user and visitor.user["session_version"] != data.get("sv"):
        # Logged out elsewhere or the password changed since this cookie was written: anonymous now,
        # with a fresh session so that nothing of the account stays visible.
        visitor.user, visitor.session_id, visitor.changed = None, secrets.token_hex(16), True
    request.state.visitor = visitor
    return visitor


def signed_note(text: str) -> str:
    """A message for the next page, put in its URL; signed so that a crafted link cannot make the
    page show text of someone else's choosing."""
    return _serializer().dumps({"note": text})


def read_note(value: str) -> str:
    """The text of a `signed_note`, or "" if missing, forged or older than an hour."""
    try:
        data = _serializer().loads(value, max_age=3600) if value else {}
    except BadData:
        return ""
    return str(data.get("note", "")) if isinstance(data, dict) else ""


def cookie_value(visitor: Visitor) -> str:
    sv = visitor.user["session_version"] if visitor.user else None
    return _serializer().dumps({"sid": visitor.session_id, "uid": visitor.user_id, "sv": sv, "lang": visitor.lang})


def _browser_language(request: Request) -> str:
    header = request.headers.get("accept-language", "").lower()
    for part in header.split(","):
        code = part.split(";")[0].strip()[:2]
        if code in settings.LANGUAGES:
            return code
    return settings.DEFAULT_LANGUAGE


def render(request: Request, template: str, status_code: int = 200, **context) -> HTMLResponse:
    """Render a template with the visitor, `t` and the common values."""
    visitor = read_visitor(request)
    context.update(request=request, visitor=visitor, t=visitor.t, lang=visitor.lang, languages=settings.LANGUAGES)
    return templates.TemplateResponse(request, template, context, status_code=status_code)


def attachment(file_name: str) -> dict:
    """A download header that works for any file name: an ASCII fallback plus the UTF-8 name (RFC 6266)."""
    stem, dot, ext = file_name.rpartition(".")
    stem, ext = (stem, ext) if dot else (file_name, "")
    ascii_stem = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "_" for c in stem).strip("_") or "download"
    ascii_name = f"{ascii_stem}.{ext}" if ext else ascii_stem
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(file_name)}"}


def require_admin(request: Request) -> Visitor:
    visitor = read_visitor(request)
    if not visitor.is_admin:
        raise HTTPException(403, visitor.t("common.admin_only"))
    return visitor


def tojson(value) -> Markup:
    """JSON for a <script type="application/json"> block (safe against </script>)."""
    return Markup(json.dumps(value, ensure_ascii=False).replace("</", "<\\/"))


def format_number(value, lang: str) -> str:
    """Thousands grouped as the language writes them: 30,000 (en) / 30.000 (ca, de)."""
    text = f"{int(value or 0):,}"
    return text if lang == "en" else text.replace(",", ".")


@pass_context
def _num(context, value) -> str:
    return format_number(value, context.get("lang", settings.DEFAULT_LANGUAGE))


templates.env.filters["tojson_safe"] = tojson
templates.env.filters["num"] = _num  # {{ n | num }}
