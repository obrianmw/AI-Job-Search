"""Background threads that work through the queue and refresh the vacancies every few hours."""
import logging
import threading
import time
from datetime import timedelta

from django.db import close_old_connections, transaction
from django.utils import timezone

from .control import server

log = logging.getLogger("agents")
mail_log = logging.getLogger("mailbox")
THREADS = 3


def claim():
    from jobs.models import Task
    if server.stopping:
        return None
    with transaction.atomic():
        task = Task.objects.filter(status="queued").order_by("pk").first()
        if task:
            task.status, task.started = "running", timezone.now()
            task.save(update_fields=["status", "started"])
        return task


def finish(task, ok, message):
    out = mail_log if task.agent == "Mailbox" else log
    out.log(logging.INFO if ok else logging.WARNING, "%s: %s. %s", task.agent, task.label, message)
    task.status, task.message, task.finished = "done" if ok else "failed", message or "", timezone.now()
    task.save(update_fields=["status", "message", "finished"])


def _work():
    from jobs.agents.pipeline import run
    while True:
        try:
            close_old_connections()
            task = claim()
            if task:
                log.info("%s: %s, started", task.agent, task.label)
                finish(task, *run(task))
                continue
        except Exception:
            log.exception("Worker problem")
        time.sleep(1.5)


def next_refresh(prefs, now):
    """When the next automatic refresh starts, or None if there won't be one. Pressing Refresh restarts the wait."""
    from jobs.models import SkillSet, Source, Task
    if not prefs.auto_refresh or not SkillSet.objects.filter(active=True).exists() or not Source.objects.filter(enabled=True).exists():
        return None
    due = prefs.last_search + timedelta(hours=prefs.refresh_hours) if prefs.last_search else now
    last = Task.objects.filter(kind="search", ref=None).order_by("-pk").first()
    if last and last.status == "failed" and last.finished:
        due = max(due, last.finished + timedelta(minutes=30))  # Such as no internet: don't wait the full time.
    return max(due, now)


def refresh_if_due(now):
    from jobs.agents.pipeline import enqueue, refresh_uploads
    from jobs.models import Preferences, Task
    due = next_refresh(Preferences.load(), now)
    if not due or due > now or Task.objects.filter(kind="search", ref=None, status__in=["queued", "running"]).exists():
        return False
    refresh_uploads(retry=False)  # Reading a failed upload again uses the AI, so only the button does that.
    enqueue("search", label="Automatic refresh", agent="Scout")
    return True


def mail_due(prefs, now):
    """Which mailbox jobs should start now. After a failure, waits an hour before trying again."""
    from jobs.agents.pipeline import alert_matches, tracked
    from jobs.models import Task
    if not prefs.mail_address:
        return []

    def failing(kind):
        last = Task.objects.filter(kind=kind).order_by("-pk").first()
        return last and last.status == "failed" and last.finished and now - last.finished < timedelta(hours=1)

    due = []
    scoring = Task.objects.filter(kind="score", status__in=["queued", "running"]).exists()
    if prefs.alerts and not scoring and not failing("alert") and alert_matches(prefs):
        due.append("alert")
    fresh = prefs.replies_checked and now - prefs.replies_checked < timedelta(minutes=15)
    if prefs.track_replies and not fresh and not failing("replies") and tracked().exists():
        due.append("replies")
    return due


def _schedule():
    from jobs.agents.pipeline import enqueue
    from jobs.models import Preferences
    while True:
        try:
            close_old_connections()
            now = timezone.localtime()
            refresh_if_due(now)
            for kind in mail_due(Preferences.load(), now):
                enqueue(kind, label={"alert": "Email you about strong matches", "replies": "Check your mailbox for replies"}[kind], agent="Mailbox")
        except Exception:
            log.exception("Scheduler problem")
        time.sleep(60)


def start():
    from jobs.models import Task
    Task.objects.filter(status="running").update(status="queued")  # Interrupted by a shutdown.
    for i in range(THREADS):
        threading.Thread(target=_work, daemon=True, name=f"agent-{i}").start()
    threading.Thread(target=_schedule, daemon=True, name="schedule").start()
