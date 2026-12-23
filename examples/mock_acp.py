#!/usr/bin/env python3
"""Minimal ACP v1 agent for paihuo self-test. Stdlib only."""

from __future__ import annotations

import json
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def read_msg():
    line = sys.stdin.readline()
    if not line:
        return None
    line = line.strip()
    if not line:
        return read_msg()
    return json.loads(line)


def main():
    session_id = "mock-session-1"
    pending_prompt_id = None
    while True:
        msg = read_msg()
        if msg is None:
            return
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": 1,
                        "agentCapabilities": {"loadSession": False},
                        "agentInfo": {"name": "mock-acp", "version": "1.0"},
                    },
                }
            )
            continue

        if method == "session/new":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"sessionId": session_id},
                }
            )
            continue

        if method == "session/prompt":
            pending_prompt_id = msg_id
            prompt = params.get("prompt") or []
            text = ""
            if prompt and isinstance(prompt[0], dict):
                text = prompt[0].get("text") or ""
            send(
                {
                    "jsonrpc": "2.0",
                    "id": 9001,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": session_id,
                        "toolCall": {"toolCallId": "t1", "title": "mock"},
                        "options": [
                            {
                                "optionId": "opt-allow-once",
                                "name": "Allow once",
                                "kind": "allow_once",
                            },
                            {
                                "optionId": "opt-allow-always",
                                "name": "Allow always",
                                "kind": "allow_always",
                            },
                            {
                                "optionId": "opt-reject-once",
                                "name": "Reject once",
                                "kind": "reject_once",
                            },
                            {
                                "optionId": "opt-reject-always",
                                "name": "Reject always",
                                "kind": "reject_always",
                            },
                        ],
                    },
                }
            )
            while True:
                reply = read_msg()
                if reply is None:
                    return
                if reply.get("method") == "session/cancel":
                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": pending_prompt_id,
                            "result": {"stopReason": "cancelled"},
                        }
                    )
                    pending_prompt_id = None
                    break
                if reply.get("id") == 9001:
                    send(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": session_id,
                                "update": {
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {
                                        "type": "text",
                                        "text": "mock acp received: %s\n" % text[:200],
                                    },
                                },
                            },
                        }
                    )
                    send(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": session_id,
                                "update": {
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {
                                        "type": "text",
                                        "text": "RESULT: mock acp ok\n",
                                    },
                                },
                            },
                        }
                    )
                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": pending_prompt_id,
                            "result": {"stopReason": "end_turn"},
                        }
                    )
                    pending_prompt_id = None
                    break
            continue

        if method == "session/cancel":
            continue

        if msg_id is not None and method:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": "method not found"},
                }
            )


if __name__ == "__main__":
    main()
