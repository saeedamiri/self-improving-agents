"""Stage 1 WS2 tests: typed ToolResult records and sandbox truth."""

import sys

from sia.sandbox.local import LocalSandbox
from sia.tools import ToolExecutor


async def _executor(tmp_path):
    box = LocalSandbox(tmp_path)
    await box.setup()
    return ToolExecutor(box)


async def test_write_read_list_typed(tmp_path):
    tools = await _executor(tmp_path)
    write = await tools.execute("write_file", {"path": "src/app.py", "content": "print('hi')"})
    assert write.ok and write.tool == "write_file"
    assert "src/app.py" in write.args_echo and "print('hi')" in write.args_echo

    read = await tools.execute("read_file", {"path": "src/app.py"})
    assert read.ok and read.stdout == "print('hi')" and read.exit_code is None

    listing = await tools.execute("list_files", {})
    assert listing.ok and "src/app.py" in listing.stdout


async def test_unknown_tool_and_bad_args_are_failures_not_crashes(tmp_path):
    tools = await _executor(tmp_path)
    unknown = await tools.execute("nope", {})
    assert not unknown.ok and "unknown tool" in unknown.error

    bad = await tools.execute("write_file", {"path": 1})
    assert not bad.ok and "bad arguments" in bad.error


async def test_run_cmd_preserves_real_exit_code(tmp_path):
    tools = await _executor(tmp_path)
    py = sys.executable
    ok = await tools.execute("run_cmd", {"cmd": f'"{py}" -c "print(6*7)"'})
    assert ok.ok and ok.exit_code == 0 and "42" in ok.stdout
    assert not ok.timed_out

    fail = await tools.execute("run_cmd", {"cmd": f'"{py}" -c "raise SystemExit(3)"'})
    assert not fail.ok
    assert fail.exit_code == 3, "real exit code must survive into the ToolResult"


async def test_timeout_sets_flag_and_124(tmp_path):
    box = LocalSandbox(tmp_path)
    await box.setup()
    result = await box.exec(
        f'"{sys.executable}" -c "import time; time.sleep(5)"', timeout_seconds=1
    )
    assert result.timed_out is True
    assert result.exit_code == 124


async def test_render_for_model_shape_matches_protocol(tmp_path):
    tools = await _executor(tmp_path)
    await tools.execute("write_file", {"path": "m.py", "content": "print(7)"})
    result = await tools.execute("run_cmd", {"cmd": f'"{sys.executable}" m.py'})
    text = result.render_for_model()
    assert "exit=0" in text and "--- stdout ---" in text and "7" in text

    denied = await tools.execute("web_search", {"query": "x"})
    assert denied.denial
    assert denied.render_for_model().startswith("DENIED")


async def test_truncation_flag_on_large_output(tmp_path):
    tools = await _executor(tmp_path)
    big = "y" * 9000
    result = await tools.execute("read_file", {"path": "missing.txt"})
    assert not result.ok  # sanity: missing file errors

    from sia.tools.result import ToolResult

    tr = ToolResult(tool="probe", ok=True, stdout=big)
    view = tr.render_for_model(limit=1000)
    assert "[output truncated]" in view and len(view) < len(big)


async def test_tool_errors_returned_as_data(tmp_path):
    tools = await _executor(tmp_path)
    result = await tools.execute("read_file", {"path": "missing.txt"})
    assert not result.ok and "missing.txt" in (result.error + result.stderr + result.stdout)


async def test_web_denial_carries_reason(tmp_path):
    tools = await _executor(tmp_path)
    denied = await tools.execute("web_search", {"query": "test"})
    assert denied.ok is False
    assert denied.denial == "web access is not enabled for this agent"
