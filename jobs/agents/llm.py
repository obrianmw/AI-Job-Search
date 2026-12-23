"""The one place the agents get their answers from: Claude through the `claude` command, or the AI service chosen in Settings."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import keyring

from jobs.models import AICall, Preferences

from . import services
from .services import SERVICES, Choice, ServiceError

TIMEOUT = 420
VAULT = "AI Job Search AI key"
PAUSE_AFTER_REFUSAL = 120
_down = {"until": 0.0, "message": ""}
_lock = threading.Lock()

SIGN_IN = "Open PowerShell, type \"claude auth login --claudeai\", choose your Claude subscription in the browser, then press Check AI."

NOT_INSTALLED = "Claude Code isn't installed on this laptop. Install it and sign in, or choose another AI service in Settings."


class AIError(Exception):
    """This request failed; trying again may work."""


class AIUnavailable(AIError):
    """No request will work until the user fixes something."""


def _explain(message):
    low = message.lower()
    if "credit balance" in low:
        return "The Claude account in use has no credit. " + SIGN_IN
    if any(w in low for w in ("not logged in", "/login", "invalid api key", "authentication", "oauth", "expired")):
        return "Claude isn't signed in on this laptop. " + SIGN_IN
    if "limit" in low and any(w in low for w in ("usage", "reached", "hit your", "rate", "session", "weekly")):
        return f"Your Claude plan's limit has been reached. {message[:200]}"
    return ""


def reset():
    with _lock:
        _down.update(until=0.0, message="")


def unavailable_message():
    with _lock:
        if _down["message"]:
            return _down["message"]
    service = Preferences.load().ai_service
    last = AICall.objects.filter(service=service).order_by("-pk").first()
    if service == "claude":
        return NOT_INSTALLED if not shutil.which("claude") else _explain(last.message) if last and not last.ok else ""
    return last.message if last and not last.ok and last.blocked else ""


# The chosen service -------------------------------------------------------
def save_key(service, url, key):
    keyring.set_password(VAULT, f"{service} {url}", key)


def saved_key(service, url):
    return keyring.get_password(VAULT, f"{service} {url}") or ""


def forget_key(service, url):
    try:
        keyring.delete_password(VAULT, f"{service} {url}")
    except keyring.errors.PasswordDeleteError:
        pass


def current(model="sonnet"):
    """The service in use. Simple work goes to the lighter model when one is chosen."""
    p = Preferences.load()
    if p.ai_service == "claude":
        return Choice("claude", "", model, "", True)
    return Choice(p.ai_service, p.ai_url, model == "haiku" and p.ai_light or p.ai_model, saved_key(p.ai_service, p.ai_url), True)


def service_name():
    p = Preferences.load()
    return services.label(p.ai_service, p.ai_url)


def can_search():
    return SERVICES[Preferences.load().ai_service].search


def ready():
    """Whether the service in use has ever answered."""
    return AICall.objects.filter(service=Preferences.load().ai_service, ok=True).exists()


def test(choice):
    """One small real request, to prove a service works before switching to it."""
    ask("Status check", "Reply as asked.", "Set ok to true.", {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False},
        choice=choice)


def _environment():
    # When started from inside a Claude session, that session's own settings must not leak in.
    keep = {"ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_OAUTH_TOKEN"}
    return {k: v for k, v in os.environ.items()
            if k in keep or not (k.startswith(("ANTHROPIC_", "CLAUDE_")) or k == "CLAUDECODE")}


def tidy(answer):
    """Claude occasionally wraps a text in stray markup, as in `">None"`. Without this it would show on the page."""
    if isinstance(answer, dict):
        return {k: tidy(v) for k, v in answer.items()}
    if isinstance(answer, list):
        return [tidy(v) for v in answer]
    if isinstance(answer, str) and answer.lstrip().startswith('">'):
        return answer.strip()[2:].removesuffix('"').strip()
    return answer


def _pause(message):
    with _lock:
        _down.update(until=time.monotonic() + PAUSE_AFTER_REFUSAL, message=message)


def ask(agent, system, prompt, schema, model="sonnet", images=(), web=False, choice=None):
    """Runs one agent and returns its answer as a dict matching `schema`. `choice` tries a service that isn't in use yet."""
    if not choice:
        with _lock:
            if time.monotonic() < _down["until"]:
                raise AIUnavailable(_down["message"])
    c = choice or current(model)
    if c.service == "claude":
        return _ask_claude(agent, system, prompt, schema, c.model, images, web, bool(choice))
    if SERVICES[c.service].key_page and not c.key:
        raise AIUnavailable(f"The {SERVICES[c.service].name} key isn't saved on this laptop any more. Connect it again in Settings, under AI service.")
    try:
        answer = services.answer(c, system, prompt, schema, images, web)
    except ServiceError as exc:
        AICall.objects.create(agent=agent, service=c.service, model=c.model[:60], ok=False, blocked=exc.blocked, message=str(exc)[:500])
        if not exc.blocked:
            raise AIError(str(exc)) from exc
        if not choice:
            _pause(str(exc))
        raise AIUnavailable(str(exc)) from exc
    AICall.objects.create(agent=agent, service=c.service, model=c.model[:60], ok=True)
    if not choice:
        reset()
    return tidy(answer)


def _ask_claude(agent, system, prompt, schema, model, images, web, trial):
    exe = shutil.which("claude")
    if not exe:
        raise AIUnavailable(NOT_INSTALLED)
    tools = "WebSearch,WebFetch" if web else "Read" if images else ""
    command = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(schema), "--model", model,
               "--system-prompt", system, "--tools", tools]
    if tools:
        command += ["--allowedTools", tools]
    command += ["--restricted", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence"]
    # A fresh empty folder is all an agent can ever see.
    with tempfile.TemporaryDirectory(prefix="job-agents-", ignore_cleanup_errors=True) as folder:
        for i, image in enumerate(images, 1):
            (Path(folder) / f"page{i}.png").write_bytes(image)
        if images:
            names = ", ".join(f"page{i}.png" for i in range(1, len(images) + 1))
            prompt = f"First read every image in the current folder: {names}. They are the document.\n\n{prompt}"
        try:
            done = subprocess.run(command, input=prompt, capture_output=True, encoding="utf-8", errors="replace", cwd=folder,
                                  env=_environment(), timeout=TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            AICall.objects.create(agent=agent, model=model, ok=False, message="Took too long")
            raise AIError("Claude took too long to answer. Try again.") from exc
    try:
        reply = json.loads(done.stdout)
    except ValueError:
        reply = {"is_error": True, "result": (done.stderr or done.stdout or "No answer")[-400:]}
    answer = reply.get("structured_output")
    if answer is None and not reply.get("is_error"):
        try:
            answer = json.loads(reply.get("result") or "")
        except ValueError:
            pass
    ok = isinstance(answer, dict) and not reply.get("is_error")
    text = "" if ok else str(reply.get("result") or reply.get("subtype") or "No usable answer")
    AICall.objects.create(agent=agent, model=model, ok=ok, cost_usd=reply.get("total_cost_usd") or 0, message=text[:500])
    if ok:
        if not trial:
            reset()
        return tidy(answer)
    reason = _explain(text)
    if reason:
        if not trial:
            _pause(reason)
        raise AIUnavailable(reason)
    raise AIError(f"Claude couldn't finish this: {text[:200]}")
