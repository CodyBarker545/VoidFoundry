"""T-DIR-5a: the "show on board" tools, as a stdio MCP server (JSON-RPC 2.0, one message per line).

Standard library only, started as `python -I -S board_mcp.py`. It writes nothing, opens no network
connection and reads no files: a call is validated and acknowledged, and the Claude adapter records
the completed call as a `board.posted` event (the platform, not this process, puts items on the board).
`validate_call` is also what the adapter uses, so both sides apply the same rules.
"""
import json
import sys

TOOLS = ("show_on_board", "show_comparison")
KINDS = ("note", "code", "document", "image", "model")
FROM = ("now", "session_start")
MAX_TITLE, MAX_TEXT, MAX_PATH = 200, 8000, 1000  # text: what events.bounded keeps, so nothing is cut silently
PROTOCOL = "2024-11-05"
MAX_LINE = 64 * 1024
WHERE = ("The item appears on the human's board after the current turn. Paths are relative to the working "
         "folder and use '/'. Files must not be git-ignored, or they cannot be shown.")


def safe_relative(value: str) -> bool:
    return (bool(value) and not value.startswith("/") and not any(c in value for c in "\x00\r\n:\\")
            and all(part.lower() not in ("", ".", "..", ".git") for part in value.split("/")))


def check_path(value, field):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    if len(value) > MAX_PATH:
        raise ValueError(f"{field} is longer than {MAX_PATH} characters")
    if not safe_relative(value):
        raise ValueError(f"{field} must be a canonical repository-relative path")
    if value.lower().endswith(".doc"):
        raise ValueError("Old .doc files can't be shown; save it as .docx")
    return value


def check_title(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("title is required")
    if len(value) > MAX_TITLE:
        raise ValueError(f"title is longer than {MAX_TITLE} characters")
    return value


def validate_call(name, args):
    """The validated fields of a call, or ValueError with a plain reason."""
    if name not in TOOLS:
        raise ValueError(f"unknown tool: {str(name)[:80]}")
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    allowed = {"title", "path", "text", "kind"} if name == "show_on_board" else {"title", "before", "after", "before_from"}
    extra = sorted(str(k)[:40] for k in args if k not in allowed)
    if extra:
        raise ValueError(f"unknown argument: {', '.join(extra)}")
    out = dict(tool=name, title=check_title(args.get("title")))
    if name == "show_comparison":
        out["before"] = check_path(args.get("before"), "before")
        out["after"] = check_path(args.get("after"), "after")
        origin = args.get("before_from", "now")
        if origin not in FROM:
            raise ValueError("before_from must be 'now' or 'session_start'")
        out["before_from"] = origin
        return out
    path, text, kind = args.get("path"), args.get("text"), args.get("kind")
    if (path is None) == (text is None):
        raise ValueError("give exactly one of path or text")
    if kind is not None and kind not in KINDS:
        raise ValueError("kind must be one of: " + ", ".join(KINDS))
    if path is not None:
        out["path"] = check_path(path, "path")
    else:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        if len(text) > MAX_TEXT:
            raise ValueError(f"text is longer than {MAX_TEXT} characters")
        if kind in ("image", "model"):
            raise ValueError("a text post can only be a note, code or document")
        out["text"] = text
    if kind is not None:
        out["kind"] = kind
    return out


def schemas():
    title = {"type": "string", "maxLength": MAX_TITLE, "description": "A short title for the card."}
    return [
        {"name": "show_on_board",
         "description": ("Post a file (a screenshot you saved, a render, a document) or a short note to the human's "
                         "board for this session. Give exactly one of path or text. " + WHERE),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["title"], "properties": {
             "title": title,
             "path": {"type": "string", "maxLength": MAX_PATH, "description": "File to show, relative to the working folder."},
             "text": {"type": "string", "maxLength": MAX_TEXT, "description": "A short note, instead of a file."},
             "kind": {"type": "string", "enum": list(KINDS), "description": "Optional; guessed from the file extension."}}}},
        {"name": "show_comparison",
         "description": ("Post a before and after pair of two files to the human's board. " + WHERE +
                         " before_from 'session_start' compares against the file as it was when the session began."),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["title", "before", "after"],
                         "properties": {
                             "title": title,
                             "before": {"type": "string", "maxLength": MAX_PATH, "description": "The earlier file, relative path."},
                             "after": {"type": "string", "maxLength": MAX_PATH, "description": "The later file, relative path."},
                             "before_from": {"type": "string", "enum": list(FROM), "default": "now",
                                             "description": "Read `before` as it is now (default) or as at session start."}}}},
    ]


def reply(id_, result=None, error=None):
    message = {"jsonrpc": "2.0", "id": id_}
    message["error" if error else "result"] = error or result
    return message


def handle(message):
    """One request or notification in, the response out (None for a notification)."""
    if not isinstance(message, dict):
        return reply(None, error={"code": -32600, "message": "Invalid request"})
    id_ = message.get("id")
    if (type(id_) not in (str, int, type(None)) or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)):
        return reply(None, error={"code": -32600, "message": "Invalid request"})
    method, params = message["method"], message.get("params", {})
    if "id" not in message:
        return None  # notifications (notifications/initialized and any other) get no answer
    if not isinstance(params, dict):
        return reply(id_, error={"code": -32602, "message": "Invalid params"})
    if method == "initialize":
        version = params.get("protocolVersion")
        return reply(id_, {"protocolVersion": version if isinstance(version, str) else PROTOCOL,
                           "capabilities": {"tools": {}}, "serverInfo": {"name": "foundry", "version": "1"}})
    if method == "ping":
        return reply(id_, {})
    if method == "tools/list":
        return reply(id_, {"tools": schemas()})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return reply(id_, error={"code": -32602, "message": "Unknown tool"})
        try:
            fields = validate_call(name, params.get("arguments", {}))
        except ValueError as exc:
            return reply(id_, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        return reply(id_, {"content": [{"type": "text", "text": f"Queued for the board: {fields['title']}"}]})
    return reply(id_, error={"code": -32601, "message": "Method not found"})


def reject_constant(value):
    raise ValueError("invalid JSON constant")


def main():
    while line := sys.stdin.buffer.readline(MAX_LINE + 1):
        try:
            if len(line) > MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = sys.stdin.buffer.readline(MAX_LINE + 1)
                raise ValueError("request too large")
            if not line.strip():
                continue
            response = handle(json.loads(line, parse_constant=reject_constant))
        except (ValueError, RecursionError):
            response = reply(None, error={"code": -32700, "message": "Parse error"})
        if response is not None:
            sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
