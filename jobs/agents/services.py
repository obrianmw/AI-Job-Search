"""The AI services a user can choose. Each one answers a single request; llm.py picks the service and records the result."""
import base64
import ipaddress
import json
import logging
import re
import time
from collections import namedtuple
from urllib.parse import urlsplit

import requests

for _name in ("httpx", "httpx2"):  # Otherwise every request to Claude fills the server log.
    logging.getLogger(_name).setLevel(logging.WARNING)
TIMEOUT = 420
LOCAL_TIMEOUT = 1500  # A model running on the laptop itself can be slow.
MAX_ANSWER = 32_000

Service = namedtuple("Service", "name about url key_page search")
SERVICES = {
    "claude": Service("Claude plan", "Uses your own Claude subscription through the claude command. No key needed.", "", "", True),
    "anthropic": Service("Claude API", "Pay as you go with an Anthropic key.", "https://api.anthropic.com", "https://platform.claude.com/settings/keys", True),
    "openai": Service("OpenAI", "The company behind ChatGPT. Pay as you go with an OpenAI key. A ChatGPT subscription doesn't include this.", "https://api.openai.com/v1", "https://platform.openai.com/api-keys", True),
    "gemini": Service("Google Gemini", "Uses a Gemini key from Google AI Studio.", "https://generativelanguage.googleapis.com/v1beta", "https://aistudio.google.com/apikey", True),
    "openrouter": Service("OpenRouter", "One key for models from many companies.", "https://openrouter.ai/api/v1", "https://openrouter.ai/settings/keys", True),
    "ollama": Service("Ollama", "A model running on this laptop. Private, but needs a strong laptop and can't search the web.", "http://localhost:11434", "", False),
    "other": Service("Another service", "Any service that works like OpenAI's, such as DeepSeek, Mistral, Groq, xAI or LM Studio. Can't search the web.", "", "", False),
}
EXAMPLES = [("DeepSeek", "https://api.deepseek.com"), ("Mistral", "https://api.mistral.ai/v1"), ("Groq", "https://api.groq.com/openai/v1"),
            ("xAI", "https://api.x.ai/v1"), ("LM Studio", "http://localhost:1234/v1")]
NOT_CHAT = re.compile(r"embed|whisper|tts|dall-e|image|moderation|realtime|audio|transcribe|rerank|sora|veo|imagen|lyria|aqa|babbage|davinci", re.I)

Choice = namedtuple("Choice", "service url model key patient")


class ServiceError(Exception):
    """`blocked` means nothing will work until the user changes something."""

    def __init__(self, message, status=0, blocked=False):
        super().__init__(message)
        self.status, self.blocked = status, blocked


def label(service, url):
    return (urlsplit(url).hostname or "") if service == "other" and url else SERVICES[service].name


def clean_url(text):
    """The address of a service the user typed. Keys only ever travel encrypted, or stay on this laptop."""
    url = text.strip().rstrip("/").removesuffix("/chat/completions")
    parts = urlsplit(url if "://" in url else "https://" + url)
    host = parts.hostname or ""
    try:
        here = ipaddress.ip_address(host).is_loopback
    except ValueError:
        here = host == "localhost"
    if not host or parts.username or parts.query or parts.fragment or parts.scheme not in ("https", "http"):
        raise ServiceError("Enter the service's address, such as https://api.deepseek.com.")
    if parts.scheme == "http" and not here:
        raise ServiceError("The address must start with https://, so your key and profile are encrypted on the way.")
    return parts.geturl()


# Requests -----------------------------------------------------------------
def _reason(r):
    try:
        data = r.json()
        data = data[0] if isinstance(data, list) and data else data
        error = data.get("error", data.get("detail", data))
        return str(error.get("message") or error) if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        return r.text


def _refused(name, status, reason, model=""):
    low, reason = reason.lower(), " ".join(reason.split())[:200]
    if status in (401, 403) or status == 400 and ("api key" in low or "api_key" in low):
        return ServiceError(f"{name} didn't accept the key. Enter it again in Settings, under AI service.", 401, True)
    if status == 402 or "insufficient_quota" in low or "credit balance" in low or "insufficient balance" in low:
        return ServiceError(f"Your {name} account has no credit. Add some on its website.", 402, True)
    if status == 429:
        return ServiceError(f"{name} says its limit has been reached. {reason}", 429, True)
    if status == 404 and "no endpoints" in low:  # OpenRouter: this model can't take part of the request.
        return ServiceError(f"{name} couldn't do this: {reason}", 422)
    if status == 404 and model:
        return ServiceError(f"{name} doesn't offer the model {model} to your account. Choose another in Settings, under AI service.", 404, True)
    if status >= 500:
        return ServiceError(f"{name} is having problems (code {status}). Try again later.", status)
    return ServiceError(f"{name} couldn't do this: {reason or f'code {status}'}", status)


def _send(c, method, url, headers=None, body=None):
    name = label(c.service, c.url)
    seconds = LOCAL_TIMEOUT if urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1") else TIMEOUT
    for left in ((2, 1, 0) if c.patient else (0,)):
        try:
            # A redirect is never followed, so the key can't be passed on to another site.
            r = requests.request(method, url, headers=headers, json=body, timeout=(15, seconds if c.patient else 90), allow_redirects=False)
        except requests.Timeout as exc:
            raise ServiceError(f"{name} took too long to answer. Try again.") from exc
        except requests.RequestException as exc:
            if c.service == "ollama":
                raise ServiceError("Ollama isn't running on this laptop. Open Ollama, then press Check AI.", blocked=True) from exc
            raise ServiceError(f"{name} couldn't be reached. Check your internet connection and the service's address.") from exc
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError as exc:
                raise ServiceError(f"{name} sent an answer that couldn't be read. Check the service's address.") from exc
        reason = _reason(r)
        if left and r.status_code in (429, 500, 502, 503, 529) and "insufficient_quota" not in r.text:
            wait = r.headers.get("retry-after", "")
            time.sleep(min(int(wait) if wait.isdigit() else 20, 60))
            continue
        raise _refused(name, r.status_code, reason, (body or {}).get("model", c.model))


def _bearer(c):
    return {"Authorization": f"Bearer {c.key}"} if c.key else {}


def _root(c):
    """Gemini also answers in OpenAI's format, one level down."""
    return c.url + "/openai" if c.service == "gemini" else c.url


def models(c):
    """The models this account can use, newest first where the service says."""
    if c.service == "anthropic":
        return [m.id for m in _claude_call(c, lambda client: list(client.models.list(limit=100)))]
    if c.service == "ollama":
        return [m["name"] for m in _send(c, "GET", c.url + "/api/tags").get("models", [])]
    if c.service == "gemini":
        found = _send(c, "GET", c.url + "/models?pageSize=1000", {"x-goog-api-key": c.key}).get("models", [])
        names = [m["name"].removeprefix("models/") for m in found if "generateContent" in m.get("supportedGenerationMethods", ["generateContent"])]
    else:
        reply = _send(c, "GET", c.url + "/models", _bearer(c))
        found = reply.get("data", []) if isinstance(reply, dict) else reply
        names = [m["id"] for m in sorted(found, key=lambda m: -(m.get("created") or 0))]
    return [n for n in names if not NOT_CHAT.search(n)]


# Answer format ------------------------------------------------------------
def plain(schema):
    """Without number limits, which some services refuse. `fit` applies them instead."""
    if isinstance(schema, dict):
        return {k: plain(v) for k, v in schema.items() if not (k in ("minimum", "maximum") and not isinstance(v, dict))}
    return [plain(v) for v in schema] if isinstance(schema, list) else schema


def fit(value, schema, where="the answer"):
    """Checks an answer against the format, putting right small slips such as "80" for 80. Raises ValueError when it can't be used."""
    kinds = schema.get("type")
    if not kinds:
        return value
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if value is None and "null" in kinds:
        return None
    if "object" in kinds:
        if not isinstance(value, dict):
            raise ValueError(f"{where} must be an object")
        missing = [k for k in schema["properties"] if k not in value]
        if missing:
            raise ValueError(f"{where} is missing {', '.join(missing)}")
        return {k: fit(value[k], s, f"{where}.{k}") for k, s in schema["properties"].items()}
    if "array" in kinds:
        if not isinstance(value, list):
            raise ValueError(f"{where} must be a list")
        return [fit(v, schema["items"], f"{where}[{i}]") for i, v in enumerate(value)]
    if "string" in kinds:
        text = "" if value is None else value if isinstance(value, str) else str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        if text is None:
            raise ValueError(f"{where} must be text")
        if "enum" in schema and text not in schema["enum"]:
            same = [e for e in schema["enum"] if e.lower() == text.strip().lower()]
            if not same:
                raise ValueError(f"{where} must be one of {schema['enum']}")
            return same[0]
        return text
    if "boolean" in kinds:
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        if not isinstance(value, bool):
            raise ValueError(f"{where} must be true or false")
        return value
    try:
        if isinstance(value, bool):
            raise ValueError
        n = float(value.replace(",", "").strip(" %") if isinstance(value, str) else value)
        n = round(n) if "integer" in kinds else n
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{where} must be a number") from None
    return max(schema.get("minimum", n), min(schema.get("maximum", n), n))


def read_json(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("there was no JSON object")
    return json.loads(text[start:end + 1], strict=False)


# Asking -------------------------------------------------------------------
_format = {}  # The strictest answer format each model accepted, so refusals aren't repeated.


def _chat(c, system, prompt, schema=None, images=(), **extra):
    content = prompt if not images else [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}} for i in images]
    body = {"model": c.model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}], **extra}
    formats = [{"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": plain(schema)}}, {"type": "json_object"}, None] if schema else [None]
    known, first = (c.url, c.model), None
    for n in range(min(_format.get(known, 0), len(formats) - 1), len(formats)):
        try:
            reply = _send(c, "POST", _root(c) + "/chat/completions", _bearer(c), body | ({"response_format": formats[n]} if formats[n] else {}))
        except ServiceError as exc:
            if exc.blocked or exc.status not in (400, 422):
                raise
            first = first or exc
            continue
        if schema and not images:
            _format[known] = n
        try:
            message = reply["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ServiceError(f"{label(c.service, c.url)} sent no answer. {_short(reply)}") from exc
        links = [a["url_citation"]["url"] for a in message.get("annotations") or [] if a.get("url_citation", {}).get("url")]
        return _with_links(message.get("content") or "", links)
    if images:
        raise ServiceError(f"The model {c.model} couldn't read this picture or scan. Choose a model that reads images in Settings, or add the text instead. ({first})")
    raise first


def _short(reply):
    error = reply.get("error") if isinstance(reply, dict) else None
    return str(error.get("message", ""))[:200] if isinstance(error, dict) else ""


SOURCES = "\n\nSources:\n"


def _with_links(text, links):
    return text + (SOURCES + "\n".join(dict.fromkeys(links)) if links else "")


def _ollama(c, system, prompt, schema, images):
    # Without this, Ollama silently drops the start of a long advert.
    room = min(32_768, max(8_192, (len(system) + len(prompt)) // 3 + 1_500 * len(images) + 4_096))
    reply = _send(c, "POST", c.url + "/api/chat", body={
        "model": c.model, "stream": False, "format": plain(schema), "options": {"num_ctx": room},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt, **({"images": [base64.b64encode(i).decode() for i in images]} if images else {})}]})
    return (reply.get("message") or {}).get("content", "")


def _claude_call(c, work):
    import anthropic
    name = SERVICES["anthropic"].name
    try:
        with anthropic.Anthropic(api_key=c.key, base_url=c.url, timeout=TIMEOUT if c.patient else 90, max_retries=2 if c.patient else 0) as client:
            return work(client)
    except anthropic.APITimeoutError as exc:
        raise ServiceError(f"{name} took too long to answer. Try again.") from exc
    except anthropic.APIConnectionError as exc:
        raise ServiceError(f"{name} couldn't be reached. Check your internet connection.") from exc
    except anthropic.APIStatusError as exc:
        raise _refused(name, exc.status_code, exc.message, c.model) from exc


def _claude(c, system, prompt, schema=None, images=(), search=False):
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(i).decode()}} for i in images]
    messages = [{"role": "user", "content": content + [{"type": "text", "text": prompt}]}]
    options = {"output_config": {"format": {"type": "json_schema", "schema": plain(schema)}}} if schema else {}
    if search:
        options["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]

    def work(client):
        texts, links, looked = [], [], False
        for _ in range(5):
            with client.messages.stream(model=c.model, max_tokens=MAX_ANSWER, system=system, messages=messages, **options) as stream:
                reply = stream.get_final_message()
            for block in reply.content:
                looked = looked or block.type == "server_tool_use"
                if block.type == "text":
                    texts.append(block.text)
                    links += [x.url for x in getattr(block, "citations", None) or [] if getattr(x, "url", "")]
            if reply.stop_reason != "pause_turn":
                break
            messages.append({"role": "assistant", "content": reply.content})
        if reply.stop_reason == "refusal":
            raise ServiceError("Claude declined to answer this.")
        if reply.stop_reason == "max_tokens":
            raise ServiceError("Claude's answer was cut off because it was too long.")
        if reply.stop_reason == "schema_enforcement_failed" or search and not looked:
            return ""
        return _with_links("".join(texts), links)

    return _claude_call(c, work)


def _look_up(c, system, prompt):
    """Searches the web and returns the findings as plain text with their sources."""
    system += "\n\nSearch the web now, then write what you found as plain text, with the source of each point."
    if c.service == "anthropic":
        return _claude(c, system, prompt, search=True)
    if c.service == "openai":
        reply = _send(c, "POST", c.url + "/responses", _bearer(c), {"model": c.model, "instructions": system, "input": prompt, "tools": [{"type": "web_search"}]})
        parts = [p for item in reply.get("output", []) if item.get("type") == "message" for p in item.get("content", []) if p.get("type") == "output_text"]
        searched = any(item.get("type") == "web_search_call" for item in reply.get("output", []))
        return _with_links("".join(p["text"] for p in parts), [a["url"] for p in parts for a in p.get("annotations", []) if a.get("url")]) if searched else ""
    if c.service == "gemini":
        reply = _send(c, "POST", f"{c.url}/models/{c.model}:generateContent", {"x-goog-api-key": c.key}, {
            "systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": prompt}]}], "tools": [{"google_search": {}}]})
        best = (reply.get("candidates") or [{}])[0]
        grounds = best.get("groundingMetadata") or {}
        text = "".join(p.get("text", "") for p in (best.get("content") or {}).get("parts", []) if not p.get("thought"))
        return _with_links(text, [g["web"]["uri"] for g in grounds.get("groundingChunks", []) if g.get("web", {}).get("uri")]) if grounds.get("webSearchQueries") else ""
    text = _chat(c, system, prompt, plugins=[{"id": "web"}])
    return text if SOURCES in text else ""


NO_SEARCH = ("\n\nYou can't search the web for this one. Judge only the advert itself for `cautions`. Set `found` to false, leave `sources` "
             "empty, and don't mention that you couldn't search.")


def answer(c, system, prompt, schema, images=(), web=False):
    """Returns the answer as a dict matching `schema`. With `web`, `searched` says whether the web was really searched."""
    searched = False
    if web:
        found = ""
        if SERVICES[c.service].search:
            try:
                found = _look_up(c, system, prompt)
            except ServiceError as exc:
                if exc.status == 401:
                    raise
        searched = bool(found.strip())
        prompt += ("\n\nThese are the web search results. Use them for your answer.\n<web>\n" + found.replace("</web>", "") + "\n</web>") if searched else NO_SEARCH
    rules = system if c.service == "anthropic" else system + "\n\nAnswer with one JSON object and nothing else. It must match this JSON Schema:\n" + json.dumps(schema)
    problem = ""
    for _ in range(2):
        again = f"\n\nYour last answer couldn't be used: {problem}. Answer again with the complete JSON object." if problem else ""
        if c.service == "anthropic":
            text = _claude(c, rules, prompt + again, schema, images)
        elif c.service == "ollama":
            text = _ollama(c, rules, prompt + again, schema, images)
        else:
            text = _chat(c, rules, prompt + again, schema, images)
        try:
            result = fit(read_json(text), schema)
        except ValueError as exc:
            problem = str(exc)[:200]
            continue
        return result | {"searched": searched} if web else result
    raise ServiceError(f"The model {c.model} didn't answer in the needed format. Try again, or choose a stronger model in Settings.")
