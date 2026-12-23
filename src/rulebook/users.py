"""Accounts: create, check passwords, roles. Passwords are stored as bcrypt hashes in app.db.

The app works without an account (a visitor's work is kept for their browser session). With an
account, projects, conversations and costs are kept for good. One or more admins (role
"admin") manage the library and the app settings.

Command line (admin accounts and password resets, never through the browser):
    uv run python -m rulebook.users add <username> [--admin] [--name "Full name"]
    uv run python -m rulebook.users password <username>
    uv run python -m rulebook.users list
"""

import argparse
import getpass
import re
from datetime import datetime, timezone

import bcrypt

from rulebook import db, settings

USERNAME = re.compile(r"^[a-z0-9_.-]{2,32}$")
MAX_PASSWORD_BYTES = 72  # bcrypt's limit: longer passwords are refused, not silently cut


class AccountError(ValueError):
    """A wrong username or password; the message is a key of locales/*/auth.toml."""


def _check_password(password: str) -> None:
    if len(password) < 6:
        raise AccountError("auth.short_password")
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        raise AccountError("auth.long_password")


def _hash(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def create(username: str, password: str, name: str = "", role: str = settings.USER_ROLE) -> int:
    """Create an account and return its id. Raises AccountError."""
    username = username.strip().lower()
    if not USERNAME.match(username):
        raise AccountError("auth.bad_username")
    _check_password(password)
    with db.app() as con:
        if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise AccountError("auth.taken")
        cur = con.execute(
            "INSERT INTO users (username, name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
            (username, name.strip() or username, _hash(password), role, datetime.now(timezone.utc).isoformat()),
        )
        return int(cur.lastrowid)


def authenticate(username: str, password: str) -> dict | None:
    """The user's row as a dict if the password is right, else None."""
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        return None
    with db.app() as con:
        row = con.execute("SELECT * FROM users WHERE username=?", (username.strip().lower(),)).fetchone()
    if row and bcrypt.checkpw(password.encode(), row["password_hash"].encode()):
        return dict(row)
    return None


def get(user_id: int | None) -> dict | None:
    if user_id is None:
        return None
    with db.app() as con:
        row = con.execute("SELECT id, username, name, role, created_at, session_version FROM users WHERE id=?",
                          (user_id,)).fetchone()
    return dict(row) if row else None


def set_password(username: str, password: str) -> None:
    """Set a new password; every browser still logged in with the old one is logged out."""
    _check_password(password)
    with db.app() as con:
        if not con.execute("UPDATE users SET password_hash=?, session_version=session_version+1 WHERE username=?",
                           (_hash(password), username)).rowcount:
            raise AccountError("auth.unknown_user")


def end_sessions(user_id: int) -> None:
    """Log the user out everywhere: cookies carry the session version, and older ones are refused."""
    with db.app() as con:
        con.execute("UPDATE users SET session_version=session_version+1 WHERE id=?", (user_id,))


def all_users() -> list[dict]:
    with db.app() as con:
        return [dict(r) for r in con.execute("SELECT id, username, name, role, created_at FROM users ORDER BY username")]


def is_admin(user: dict | None) -> bool:
    return bool(user) and user.get("role") == settings.ADMIN_ROLE


def main() -> None:
    parser = argparse.ArgumentParser(prog="rulebook.users")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("username")
    add.add_argument("--admin", action="store_true")
    add.add_argument("--name", default="")
    sub.add_parser("password").add_argument("username")
    sub.add_parser("list")
    args = parser.parse_args()
    if args.command == "list":
        for user in all_users():
            print(f"{user['username']:<20} {user['role']:<6} {user['name']}")
        return
    password = getpass.getpass("Password: ")
    if getpass.getpass("Again: ") != password:
        raise SystemExit("The passwords differ.")
    if args.command == "add":
        create(args.username, password, args.name, settings.ADMIN_ROLE if args.admin else settings.USER_ROLE)
    else:
        set_password(args.username, password)
    print("Saved.")


if __name__ == "__main__":
    main()


def adopt_session(session_id: str, user_id: int) -> None:
    """Work done before logging in or registering (projects, conversations, runs, costs) moves to the account."""
    with db.app() as con:
        for table in ("projects", "conversations", "ledger", "runs"):
            con.execute(f"UPDATE {table} SET owner_id=?, session_id=NULL WHERE session_id=? AND owner_id IS NULL",
                        (user_id, session_id))
