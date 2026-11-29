"""Stage 1 WS1 tests: versioned event envelope, sequence continuity,
redaction before persistence, artifact spilling, backward compatibility."""

import json

from sia.core.events import SCHEMA_VERSION, EventLog
from sia.core.redaction import Redactor, collect_env_secrets


def _read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_envelope_fields_and_unique_ids(tmp_path):
    log = EventLog(tmp_path / "r1" / "events.jsonl")
    e1 = log.emit("run.created", goal="build")
    e2 = log.emit("llm.response", model="m")

    assert e1["schema_version"] == SCHEMA_VERSION == 2
    assert e1["event_id"] and e2["event_id"] and e1["event_id"] != e2["event_id"]
    assert e1["actor"] == "system"
    assert e1["org_id"] == "default"
    assert e1["run_id"] == "r1"
    assert "caused_by" not in e1  # optional field omitted when unset

    with_parent = log.emit("tool.result", caused_by=e2["event_id"], tool="run_cmd")
    assert with_parent["caused_by"] == e2["event_id"]


def test_reopen_preserves_sequence(tmp_path):
    path = tmp_path / "r1" / "events.jsonl"
    first = EventLog(path)
    for i in range(3):
        first.emit("step", n=i)

    reopened = EventLog(path)  # simulates server restart
    assert reopened._seq == 3
    e = reopened.emit("after.restart")
    assert e["seq"] == 4


def test_redaction_of_registered_env_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-registered-secret-value-123456")
    secrets = collect_env_secrets()
    assert "sk-registered-secret-value-123456" in secrets

    log = EventLog(
        tmp_path / "r1" / "events.jsonl",
        redactor=Redactor(registered_values=secrets),
    )
    log.emit("agent.action", thought="using key sk-registered-secret-value-123456 now")

    raw = (tmp_path / "r1" / "events.jsonl").read_text(encoding="utf-8")
    assert "sk-registered-secret-value-123456" not in raw
    assert "[REDACTED:env-secret]" in raw


def test_redaction_patterns_without_registration(tmp_path):
    log = EventLog(
        tmp_path / "r1" / "events.jsonl",
        redactor=Redactor(registered_values=[]),
    )
    log.emit(
        "tool.result",
        stdout=(
            "Authorization: Bearer abcdef123456\n"
            "api_key = unregistered98765432\n"
            "postgres://user:secretpw@db.internal/sia\n"
        ),
    )
    raw = (tmp_path / "r1" / "events.jsonl").read_text(encoding="utf-8")
    assert "Bearer abcdef123456" not in raw
    assert "abcdef123456" not in raw
    assert "unregistered98765432" not in raw
    assert "user:secretpw@" not in raw
    assert "[REDACTED:" in raw


def test_oversized_payload_spilled_to_artifact(tmp_path):
    log = EventLog(tmp_path / "r1" / "events.jsonl", max_inline_chars=1000)
    big = "x" * 5000 + "SECRET-TAIL-9931"
    event = log.emit("tool.result", stdout=big)

    ref = event["stdout"]["$artifact"]
    assert ref["bytes"] > 5000
    artifact_file = tmp_path / "r1" / "artifacts" / ref["file"]
    assert artifact_file.exists()
    assert artifact_file.read_text(encoding="utf-8") == big

    # raw content never enters the JSONL; only the reference does
    raw = (tmp_path / "r1" / "events.jsonl").read_text(encoding="utf-8")
    assert "SECRET-TAIL" not in raw
    assert '"$artifact"' in raw


def test_oversized_payload_redacts_before_spilling_and_preview(tmp_path):
    secret = "opaque-spill-secret-887766"
    log = EventLog(
        tmp_path / "r1" / "events.jsonl",
        max_inline_chars=500,
        redactor=Redactor(registered_values=[secret]),
    )
    big = f"Authorization: Bearer tok1234567890 {secret} " + ("a" * 1000) + f" {secret}"
    event = log.emit("tool.result", stdout=big)

    ref = event["stdout"]["$artifact"]
    assert secret not in ref["preview"]
    assert "tok1234567890" not in ref["preview"]
    assert "[REDACTED:env-secret]" in ref["preview"]

    artifact_text = (tmp_path / "r1" / "artifacts" / ref["file"]).read_text(encoding="utf-8")
    assert secret not in artifact_text
    assert "tok1234567890" not in artifact_text

    raw_log = (tmp_path / "r1" / "events.jsonl").read_text(encoding="utf-8")
    assert secret not in raw_log
    assert "tok1234567890" not in raw_log


def test_backward_read_of_v1_events(tmp_path):
    path = tmp_path / "r1" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    v1_line = json.dumps({"seq": 7, "ts": "2026-08-21T10:00:00+00:00", "type": "old.event"})
    path.write_text(v1_line + "\n", encoding="utf-8")

    log = EventLog(path)
    events = log.read_all()
    assert len(events) == 1 and events[0]["type"] == "old.event"

    # new emissions continue after legacy numbering
    nxt = log.emit("new.event")
    assert nxt["seq"] == 8


def test_corrupt_line_skipped_not_fatal(tmp_path):
    path = tmp_path / "r1" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "{not json}\n" + json.dumps({"seq": 1, "ts": "t", "type": "ok"}) + "\n",
        encoding="utf-8",
    )
    events = EventLog(path).read_all()
    assert [e["type"] for e in events] == ["ok"]
