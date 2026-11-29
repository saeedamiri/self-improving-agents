from sia.core.events import EventLog


def test_emit_and_read_roundtrip(tmp_path):
    log = EventLog(tmp_path / "events.jsonl")
    log.emit("run.created", run_id="r1")
    log.emit("llm.response", model="big-pickle")
    log.emit("run.finished", status="completed")

    events = log.read_all()
    assert [e["type"] for e in events] == ["run.created", "llm.response", "run.finished"]
    assert [e["seq"] for e in events] == [1, 2, 3]
    assert events[1]["model"] == "big-pickle"
    assert all("ts" in e for e in events)


def test_read_all_missing_file(tmp_path):
    assert EventLog(tmp_path / "nope.jsonl").read_all() == []
