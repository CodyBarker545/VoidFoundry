"""Synthetic ACP process that sends one request to the test's loopback server."""
import json
import os
import sys
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


SESSION = "fixture-session"
MODEL = "fixture/local:1"


def send(**fields):
    print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)


def prompt(params):
    assert params["sessionId"] == SESSION
    base_url = os.environ["FIXTURE_BASE_URL"]
    assert urlsplit(base_url).hostname in {"127.0.0.1", "::1"}
    assert "OPENAI_API_KEY" not in os.environ
    body = {"model": MODEL, "messages": [{"role": "user", "content": params["prompt"][0]["text"]}]}
    request = Request(f"{base_url}/chat/completions", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
        answer = json.load(response)["choices"][0]["message"]["content"]
    send(method="session/update", params={"sessionId": SESSION, "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": answer},
    }})
    return {"stopReason": "end_turn"}


for line in sys.stdin:
    message = json.loads(line)
    method = message["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentInfo": {"name": "fixture", "version": "1.0"}}
    elif method == "session/new":
        result = {"sessionId": SESSION, "modes": {"currentModeId": "plan", "availableModes": [
            {"id": "plan", "name": "Plan", "description": "Read only"},
            {"id": "review", "name": "Ask", "description": "Ask first"},
        ]}, "configOptions": [{"id": "model", "category": "model", "currentValue": MODEL}]}
    elif method == "session/set_mode":
        assert message["params"]["modeId"] == "review"
        result = {}
    elif method == "session/prompt":
        result = prompt(message["params"])
    else:
        raise ValueError("unexpected fixture method")
    send(id=message["id"], result=result)
