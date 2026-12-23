"""A small local server that answers the way the AI services do, so they can be tested without an account."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "test-key"


def sample(schema):
    """The smallest answer that fits a JSON Schema."""
    kinds = schema.get("type")
    kind = kinds[0] if isinstance(kinds, list) else kinds
    if kind == "object":
        return {k: sample(v) for k, v in schema["properties"].items()}
    if kind == "array":
        return []
    return schema["enum"][0] if "enum" in schema else {"string": "text", "boolean": True, "integer": 70, "number": 5}[kind]


class StandIn(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.seen, self.answers, self.fail, self.formats, self.searches = [], [], None, ("json_schema", "json_object"), True
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()

    def text(self, schema):
        return self.answers.pop(0) if self.answers else json.dumps(sample(schema))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def refused(self):
        s = self.server
        given = self.headers.get("Authorization", "").removeprefix("Bearer ") or self.headers.get("x-goog-api-key") or self.headers.get("x-api-key")
        if not self.path.startswith("/api/") and given != KEY:
            self.reply({"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}}, 401)
        elif s.fail:
            self.reply({"error": {"message": s.fail[1]}}, s.fail[0])
        else:
            return False
        return True

    def do_GET(self):
        self.server.seen.append((self.path, None))
        if self.refused():
            return
        if self.path == "/api/tags":
            self.reply({"models": [{"name": "local-model:8b"}]})
        elif "pageSize" in self.path:
            self.reply({"models": [{"name": "models/gemini-a", "supportedGenerationMethods": ["generateContent"]}, {"name": "models/embedder", "supportedGenerationMethods": ["embedContent"]}]})
        elif self.headers.get("x-api-key"):
            self.reply({"data": [{"id": "claude-x", "type": "model", "display_name": "X", "created_at": "2026-01-01T00:00:00Z"}], "has_more": False, "first_id": "claude-x", "last_id": "claude-x"})
        else:
            self.reply({"data": [{"id": "small-model", "created": 1}, {"id": "big-model", "created": 2}, {"id": "text-embedding-3", "created": 3}]})

    def do_POST(self):
        s, body = self.server, json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s.seen.append((self.path, body))
        if self.refused():
            return
        found = "Acme makes signs." if s.searches else "From memory, Acme makes signs."
        if self.path.endswith("/chat/completions"):
            kind = (body.get("response_format") or {}).get("type")
            if kind and kind not in s.formats:
                return self.reply({"error": {"message": f"response_format {kind} is not supported"}}, 400)
            if body.get("plugins"):
                note = [{"type": "url_citation", "url_citation": {"url": "https://acme.test"}}] if s.searches else []
                return self.reply({"choices": [{"message": {"content": found, "annotations": note}}]})
            schema = json.loads(re.search(r"JSON Schema:\n(.*)", body["messages"][0]["content"], re.S)[1])
            self.reply({"choices": [{"message": {"content": s.text(schema)}}]})
        elif self.path.endswith("/responses"):
            text = {"type": "output_text", "text": found, "annotations": [{"type": "url_citation", "url": "https://acme.test"}]}
            self.reply({"output": ([{"type": "web_search_call"}] if s.searches else []) + [{"type": "message", "content": [text]}]})
        elif ":generateContent" in self.path:
            grounds = {"webSearchQueries": ["acme"], "groundingChunks": [{"web": {"uri": "https://acme.test"}}]} if s.searches else {}
            self.reply({"candidates": [{"content": {"parts": [{"text": found}]}, "groundingMetadata": grounds}]})
        elif self.path == "/api/chat":
            self.reply({"message": {"content": s.text(body["format"])}})
        elif self.path == "/v1/messages":
            self.claude(body, found)

    def claude(self, body, found):
        blocks = []
        if body.get("tools") and self.server.searches:
            blocks.append(({"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {}}, None))
        text = found if body.get("tools") else self.server.text(body["output_config"]["format"]["schema"])
        blocks.append(({"type": "text", "text": ""}, {"type": "text_delta", "text": text}))
        events = [{"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}]
        for i, (start, delta) in enumerate(blocks):
            events.append({"type": "content_block_start", "index": i, "content_block": start})
            events += [{"type": "content_block_delta", "index": i, "delta": delta}] if delta else []
            events.append({"type": "content_block_stop", "index": i})
        events += [{"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
        self.reply("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode(), kind="text/event-stream")
