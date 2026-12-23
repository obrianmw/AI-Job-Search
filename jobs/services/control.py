"""Server root password, controlled stop with a backup, and a record of runs that ended without one.

The password is chosen at the first start and kept only as a hash in data/server-root.properties. While the server runs
data/server-running.properties exists, refreshed every minute: if it is still there at the next start, the last run
ended without the root password (Task Manager, Windows shutting down, a power cut) and without a closing backup.
"""
import getpass
import logging
import os
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone

from django.conf import settings

from tools import control as shared

log = logging.getLogger("server")
audit = logging.getLogger("audit")
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60


class Refused(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def read_line(prompt):
    if sys.stdin and sys.stdin.isatty():
        return getpass.getpass(prompt)
    line = sys.stdin.readline() if sys.stdin else ""
    return line.rstrip("\r\n")


def start_check(read=read_line):
    """Returns None when the server may start, or the reason it may not."""
    if not os.path.exists(shared.ROOT_FILE):
        log.info("No server root password is set yet. Choose one: 12+ characters with upper and lower case, a number and a symbol.")
        first, second = read("New server root password: "), read("Repeat the root password: ")
        problem = shared.policy_problem(first)
        if problem:
            return f"The root password needs {problem}."
        if first != second:
            return "The two root passwords do not match."
        shared.write_root_password(first)
        audit.info("Server root password set at first start")
        return None
    if shared.verify(read("Server root password: ")):
        return None
    audit.warning("Wrong root password when starting the server")
    return "Server not started: wrong root password."


class ServerControl:
    def __init__(self, leave=os._exit):
        self.leave = leave
        self.fails, self.locked_until = 0, 0.0
        self.stopping = False
        self.started_at = None
        self.lock = threading.Lock()

    # Stop ------------------------------------------------------------------
    def try_stop(self, password):
        """Raises Refused, or starts the backup and stop and returns a message."""
        with self.lock:
            now = time.monotonic()
            if now < self.locked_until:
                raise Refused(f"Too many wrong root passwords. Try again after {int((self.locked_until - now) // 60) + 1} minute(s).", 429)
            if not isinstance(password, str) or not shared.verify(password):
                self.fails += 1
                if self.fails >= MAX_FAILS:
                    self.locked_until, self.fails = now + LOCK_SECONDS, 0
                audit.warning("Wrong root password to stop the server")
                raise Refused("Wrong root password. The server is still running.", 403)
            self.fails = 0
            if self.stopping:
                return "The server is already backing up and stopping."
            self.stopping = True  # From now on no changes are accepted, so the backup holds everything.
        audit.info("Server stopped with the root password")
        threading.Thread(target=self.finish_stop, name="stop").start()
        return "Backing up the whole system, then stopping."

    def finish_stop(self):
        time.sleep(0.6)  # Lets the answer reach the control program.
        try:
            backup()
        except Exception as exc:
            log.error("The automatic backup at stop FAILED: %s", exc)
        self.remove_marker()
        log.info("Server stopped.")
        logging.shutdown()
        self.leave(0)

    # Runs that ended without the root password -----------------------------
    def check_previous_run(self):
        from jobs.models import ServerIncident
        if not os.path.exists(shared.MARKER_FILE):
            return
        seen = shared.load_props(shared.MARKER_FILE).get("lastSeen", "")
        try:
            at = datetime.fromisoformat(seen.replace("Z", "+00:00"))
        except ValueError:
            at = datetime.now(timezone.utc)
        text = ("The server ended without the root password, so no closing backup was made. Windows was shut down or restarted while it "
                "ran, the process was ended, or the laptop lost power.")
        ServerIncident.objects.create(at=at, text=text)
        audit.warning("%s Last seen %s.", text, at.astimezone().strftime("%d %b %Y %H:%M"))
        self.remove_marker()

    def start_marker(self):
        self.started_at = now_iso()
        self.write_marker()

        def refresh():
            while not self.stopping:
                time.sleep(60)
                self.write_marker()
        threading.Thread(target=refresh, daemon=True, name="marker").start()

    def write_marker(self):
        with self.lock:
            if self.stopping:
                return
            try:
                shared.save_props(shared.MARKER_FILE, {"startedAt": self.started_at, "lastSeen": now_iso(), "pid": os.getpid()},
                                  "Present while the server runs; removed when it is stopped with the root password.")
            except OSError:
                pass

    def remove_marker(self):
        try:
            os.remove(shared.MARKER_FILE)
        except OSError:
            pass


def backup():
    """A full copy of the database, and each uploaded file once, in data/backups."""
    folder = settings.DATA_DIR / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"ai-job-search-{datetime.now():%Y%m%d-%H%M%S}-stop.sqlite3"
    log.info("Backing up the whole system before stopping...")
    source, copy = sqlite3.connect(settings.DATABASES["default"]["NAME"], timeout=30), sqlite3.connect(target)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    new = 0
    for path in settings.MEDIA_ROOT.rglob("*"):
        kept = folder / "files" / path.relative_to(settings.MEDIA_ROOT)
        if path.is_file() and not kept.exists():
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, kept)
            new += 1
    log.info("Backup complete: %s (and %d new file%s)", target.name, new, "s" * (new != 1))
    return target


server = ServerControl()
