"""The agent loop, driven by a scripted fake model (no API calls)."""
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from svdgate.agent.loop import ToolInputError, Workspace, _validate, run_agent

ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT / "examples" / "f4-uart-timer-task"
SOLUTION = ROOT / "examples" / "f4-uart-timer"


@dataclass
class Block:
    type: str
    id: str = ""
    name: str = ""
    input: dict = field(default_factory=dict)
    text: str = ""


@dataclass
class Msg:
    content: list
    stop_reason: str


def scripted(turns):
    it = iter(turns)

    def call(messages):
        return next(it)
    return call


def write(path, i):
    return Block("tool_use", f"t{i}", "write_file", {"path": path, "content": (SOLUTION / path).read_text()})


def test_validate_rejects_bad_input():
    with pytest.raises(ToolInputError):
        _validate("write_file", {"path": "src/a.c"})
    with pytest.raises(ToolInputError):
        _validate("read_file", {"path": 3})
    assert _validate("list_files", {}) == {}


def test_workspace_refuses_paths_outside(tmp_path):
    shutil.copytree(TASK, tmp_path / "p")
    ws = Workspace((tmp_path / "p").resolve(), ("behavior",))
    with pytest.raises(ToolInputError):
        ws.call("read_file", {"path": "../../etc/passwd"})
    with pytest.raises(ToolInputError):
        ws.call("write_file", {"path": "spec.yaml", "content": "x"})
    assert "src/main.c" in ws.call("list_files", {})


def test_tool_errors_go_back_as_is_error(tmp_path):
    seen = []

    def call(messages):
        seen.append(messages[-1])
        if len(seen) == 1:
            return Msg([Block("tool_use", "a", "read_file", {"path": "nope.c"})], "tool_use")
        return Msg([Block("text", text="done")], "end_turn")
    r = run_agent(TASK, "behavior", workdir=tmp_path / "w", call=call, max_iters=3)
    assert seen[1]["content"][0]["is_error"] is True
    assert r.agent_claimed_done and r.turns == 2


@pytest.mark.slow
def test_scripted_agent_solves_task(tmp_path):
    from svdgate.sim.renode import find_renode
    if not find_renode() or not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("needs Renode and arm-none-eabi-gcc")
    turns = [Msg([write("src/main.c", 1), write("src/util.c", 2)], "tool_use"),
             Msg([Block("tool_use", "g", "run_gates", {})], "tool_use"),
             Msg([Block("text", text="done")], "end_turn")]
    r = run_agent(TASK, "full", workdir=tmp_path / "w", call=scripted(turns))
    assert r.oracle_passed and all(r.graded.values()), r.graded


def test_max_tokens_without_tools_is_not_done(tmp_path):
    seen = []

    def call(messages):
        seen.append(messages[-1])
        if len(seen) == 1:
            return Msg([Block("text", text="Here is the plan: first I")], "max_tokens")
        return Msg([Block("text", text="done")], "end_turn")
    r = run_agent(TASK, "behavior", workdir=tmp_path / "w", call=call, max_iters=3)
    assert "max_tokens" in seen[1]["content"]
    assert r.turns == 2 and r.agent_claimed_done


def test_cut_off_tool_calls_are_not_run(tmp_path):
    seen = []

    def call(messages):
        seen.append(messages[-1])
        if len(seen) == 1:
            return Msg([Block("tool_use", "w", "write_file", {"path": "src/main.c", "content": "int ma"})],
                       "max_tokens")
        return Msg([Block("text", text="done")], "end_turn")
    r = run_agent(TASK, "behavior", workdir=tmp_path / "w", call=call, max_iters=3)
    assert seen[1]["content"][0]["is_error"] is True
    assert (Path(r.workdir) / "src" / "main.c").read_text() == (TASK / "src" / "main.c").read_text()


def test_unexpected_tool_exceptions_go_back_to_the_model(tmp_path, monkeypatch):
    def boom(self, name, args):
        raise RuntimeError("renode crashed")
    monkeypatch.setattr(Workspace, "call", boom)
    seen = []

    def call(messages):
        seen.append(messages[-1])
        if len(seen) == 1:
            return Msg([Block("tool_use", "a", "list_files", {})], "tool_use")
        return Msg([Block("text", text="done")], "end_turn")
    run_agent(TASK, "behavior", workdir=tmp_path / "w", call=call, max_iters=3)
    res = seen[1]["content"][0]
    assert res["is_error"] is True and "RuntimeError: renode crashed" in res["content"]
