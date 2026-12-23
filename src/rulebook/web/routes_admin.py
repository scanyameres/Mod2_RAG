"""The admin's settings page (/settings): what every user shares, plus accounts and costs.

- App settings: the defaults of a new conversation (corpora switched on, hybrid search,
  passages per search, searches per answer, model) and the app rules (spending limit per user,
  guard). Saved in app.db through app_settings.py.
- Accounts: every account with what it spent; the admin can create an account (also an admin)
  and set a new password for one. People can also create their own account on the login page.
- Costs: totals per model, for people's work and for building the library.
- Backup: whether app.db is copied to the private backup repository, and "back up now".
"""

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from rulebook import app_settings, backup, config, costs, library, settings, users
from rulebook.web.common import render, require_admin

router = APIRouter()

_MESSAGES = {"settings": "admin.saved", "reset": "admin.reset_done", "account": "admin.account_created",
             "password": "admin.password_set", "backup": "admin.backup_done"}


def _page(request: Request, message: str | None = None, error: str | None = None,
          backup_error: str | None = None, status_code: int = 200):
    """The settings page. `message`/`error` are translation keys; `backup_error` is free text."""
    visitor = require_admin(request)
    try:
        corpora = [(c.id, c.label(visitor.lang)) for c in library.corpora()]
    except Exception:  # noqa: BLE001 — a library not built yet must not hide the settings
        corpora = []
    accounts = [dict(u, spent=costs.spent(u["id"], None)) for u in users.all_users()]
    return render(
        request, "admin_settings.html", status_code=status_code,
        current=app_settings.load(), corpora=corpora, models=settings.CHAT_MODELS,
        top_k_max=settings.TOP_K_MAX, max_searches_max=settings.MAX_SEARCHES_MAX,
        accounts=accounts, admin_role=settings.ADMIN_ROLE,
        user_costs=costs.by_model("account='user'", ()), library_costs=costs.by_model("account='library'", ()),
        backup_on=config.backup_target() is not None,
        message=message, error=error, backup_error=backup_error,
    )


@router.get("/settings")
def settings_page(request: Request, saved: str = ""):
    return _page(request, message=_MESSAGES.get(saved))


@router.post("/settings")
async def save_settings(request: Request):
    require_admin(request)
    form = await request.form()
    app_settings.save({
        "corpora": form.getlist("corpora"),
        "hybrid": form.get("hybrid") == "on",
        "top_k": form.get("top_k"),
        "max_searches": form.get("max_searches"),
        "model": form.get("model"),
        "spending_limit": form.get("spending_limit"),
        "guard": form.get("guard") == "on",
    })
    backup.changed()
    return RedirectResponse("/settings?saved=settings", status_code=303)


@router.post("/settings/reset")
def reset_settings(request: Request):
    require_admin(request)
    app_settings.reset()
    backup.changed()
    return RedirectResponse("/settings?saved=reset", status_code=303)


@router.post("/settings/accounts")
def create_account(request: Request, username: str = Form(...), password: str = Form(...), name: str = Form(""),
                   admin: str = Form("")):
    require_admin(request)
    try:
        users.create(username, password, name, settings.ADMIN_ROLE if admin == "on" else settings.USER_ROLE)
    except users.AccountError as error:
        return _page(request, error=str(error), status_code=400)
    backup.changed()
    return RedirectResponse("/settings?saved=account#accounts", status_code=303)


@router.post("/settings/accounts/password")
def set_password(request: Request, username: str = Form(...), password: str = Form(...)):
    require_admin(request)
    try:
        users.set_password(username, password)
    except users.AccountError as error:
        return _page(request, error=str(error), status_code=400)
    backup.changed()
    return RedirectResponse("/settings?saved=password#accounts", status_code=303)


@router.post("/settings/backup")
def backup_now(request: Request):
    require_admin(request)
    try:
        backup.upload_now()
    except Exception as error:  # noqa: BLE001 — shown to the admin
        return _page(request, backup_error=str(error), status_code=502)
    return RedirectResponse("/settings?saved=backup#backup", status_code=303)
