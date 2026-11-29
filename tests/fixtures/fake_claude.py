"""Stand-in for the `claude` CLI in tests of sia/llm/claude_cli.py.

Behaviour is chosen by FAKE_CLAUDE_MODE; every print-mode call appends what it
received (argv, cwd, system prompt, stdin, the auth-relevant environment) as one
JSON line to FAKE_CLAUDE_LOG, so tests assert on what the CLI actually saw.
"""

from __future__ import annotations

import json
import os
import sys
import time


def main() -> int:
    args = sys.argv[1:]
    mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
    if args[:1] == ["--version"]:
        print("9.9.9 (fake)")
        return 0
    if args[:2] == ["auth", "status"]:
        print(json.dumps({"loggedIn": mode == "cli-logged-in", "authMethod": "none"}))
        return 0

    system = ""
    if "--system-prompt-file" in args:
        with open(args[args.index("--system-prompt-file") + 1], encoding="utf-8") as fh:
            system = fh.read()
    prompt = sys.stdin.read()
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "argv": args,
                        "cwd": os.getcwd(),
                        "system": system,
                        "prompt": prompt,
                        "token": token,
                        "anthropic_api_key": "ANTHROPIC_API_KEY" in os.environ,
                        "anthropic_auth_token": "ANTHROPIC_AUTH_TOKEN" in os.environ,
                        "session_vars": sorted(
                            k for k in os.environ if k.startswith(("CLAUDE_CODE_", "CLAUDECODE"))
                            and k != "CLAUDE_CODE_OAUTH_TOKEN"
                        ),
                    }
                )
                + "\n"
            )

    if mode == "sleep":
        time.sleep(30)
    if mode == "garbage":
        print("boom", file=sys.stderr)
        return 1
    if mode == "not-logged-in" and not token:
        result = {"type": "result", "is_error": True, "result": "Not logged in · Please run /login"}
    elif mode == "bad-token":
        result = {
            "type": "result",
            "is_error": True,
            "api_error_status": 401,
            "result": f"Invalid OAuth token {token}",
        }
    else:
        result = {
            "type": "result",
            "is_error": False,
            "result": f"reply to: {prompt[-40:]}",
            "stop_reason": "end_turn",
            "total_cost_usd": 0.0012,
            "usage": {
                "input_tokens": 10,
                "cache_creation_input_tokens": 5,
                "cache_read_input_tokens": 100,
                "output_tokens": 7,
            },
        }
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
