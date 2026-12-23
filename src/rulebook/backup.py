"""Backup of app.db to a private GitHub repository, for hosts whose disk is lost at restart.

On only if BACKUP_REPO and GITHUB_TOKEN are set (config.py). Then:
- at start-up, if there is no local app.db, the latest backup is downloaded (restore_if_missing);
- after a change, `changed()` marks the database dirty; a watcher thread uploads a consistent
  snapshot (SQLite backup API, gzip) at most every BACKUP_DEBOUNCE_SECONDS.

Use a repository of its own, never the app's: a commit to the app's repository would redeploy
the app on most hosts. library.db is not backed up: it is rebuilt from library/.
Nothing here runs without the two settings, so local use and tests are unaffected.
"""

import base64
import gzip
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

import httpx

from rulebook import config, db, settings

FILE_IN_REPO = "app.db.gz"
_dirty = threading.Event()
_started = False


def _api(repo: str) -> str:
    return f"https://api.github.com/repos/{repo}/contents/{FILE_IN_REPO}"


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}


def restore_if_missing() -> bool:
    """Download the backup if app.db does not exist. True if something was restored.

    A failed download raises: starting with an empty database would later overwrite the backup.
    """
    target = config.backup_target()
    path = db.path("app")
    if not target or path.exists():
        return False
    repo, token = target
    response = httpx.get(_api(repo), headers=_headers(token), timeout=60)
    if response.status_code == 404:
        return False
    response.raise_for_status()
    raw = httpx.get(response.json()["download_url"], headers=_headers(token), timeout=120).content
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.decompress(raw))
    return True


def changed() -> None:
    """Note that app.db changed (cheap; the watcher uploads later)."""
    _dirty.set()


def upload_now() -> None:
    """Upload a consistent snapshot of app.db (one commit)."""
    target = config.backup_target()
    if not target:
        return
    repo, token = target
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "app.db"
        source = sqlite3.connect(db.path("app"))
        destination = sqlite3.connect(copy)
        source.backup(destination)
        source.close()
        destination.close()
        content = base64.b64encode(gzip.compress(copy.read_bytes())).decode()
    current = httpx.get(_api(repo), headers=_headers(token), timeout=60)
    body = {"message": "Backup of app.db", "content": content}
    if current.status_code == 200:
        body["sha"] = current.json()["sha"]
    httpx.put(_api(repo), headers=_headers(token), json=body, timeout=120).raise_for_status()


def start_watcher() -> None:
    """Start the thread that uploads after changes (only if the backup is configured)."""
    global _started
    if _started or not config.backup_target():
        return
    _started = True
    db.after_app_change = changed  # every change of people's work marks the backup dirty

    def loop() -> None:
        while True:
            _dirty.wait()
            time.sleep(settings.BACKUP_DEBOUNCE_SECONDS)
            _dirty.clear()
            try:
                upload_now()
            except Exception as error:  # noqa: BLE001 — retried at the next change
                print(f"Backup failed: {error}")
                _dirty.set()

    threading.Thread(target=loop, name="backup", daemon=True).start()


def flush() -> None:
    """Upload now if something changed since the last upload (at shutdown)."""
    if _started and _dirty.is_set():
        try:
            upload_now()
            _dirty.clear()
        except Exception as error:  # noqa: BLE001 — nothing more can be done at shutdown
            print(f"Backup at shutdown failed: {error}")
