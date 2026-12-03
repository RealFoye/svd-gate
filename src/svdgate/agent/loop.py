"""A small firmware-writing agent, to compare two oracles on the same task.

    svd-gate agent examples/f4-uart-timer-task --oracle behavior
    svd-gate agent examples/f4-uart-timer-task --oracle full

The agent gets file tools and one ``run_gates`` tool. With ``--oracle
behavior`` that tool only reports what a simulation-only loop sees (UART
text, pin levels), which is how existing firmware agents close the loop.
With ``--oracle full`` it also reports svd-gate's register check, MISRA and
coverage. Either way, when the agent stops, the *full* gate set is run once
more as the hidden grader, so the two runs are scored the same way.

The project is copied to a work directory first; the original is untouched.
Needs ``pip install svd-gate[agent]`` and Anthropic API credentials.
"""
from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..gate import device_for, load_spec
from ..pipeline import ALL_GATES, run_pipeline

DEFAULT_MODEL = "claude-opus-5-5"
ORACLES = {"behavior": ("behavior",), "full": ALL_GATES}
WRITABLE = ("src/", "tests/", "include/")
MAX_FILE = 200_000

SYSTEM = """You write bare-metal C firmware for an STM32F407 (Cortex-M4) with no HAL and no CMSIS.
Register definitions are in src/regs.h; do not use vendor headers. Work only through the tools.
The task and the target behaviour are in spec.yaml. Read it and the existing files first.
After each change, call run_gates and fix what it reports. Stop when run_gates reports
ALL GATES PASS, then reply with a two-line summary of what you implemented."""


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOLS = [
    {"name": "list_files", "description": "List the project's files (relative paths).",
     "input_schema": _schema({}, [])},
    {"name": "read_file", "description": "Read a project file.",
     "input_schema": _schema({"path": {"type": "string", "description": "relative path"}}, ["path"])},
    {"name": "write_file",
     "description": "Create or overwrite a file under src/, tests/ or include/ with the full new contents.",
     "input_schema": _schema({"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"])},
    {"name": "run_gates",
     "description": "Build the firmware, run it in the Renode simulator and check it. Returns the report.",
     "input_schema": _schema({}, [])},
    {"name": "list_registers",
     "description": "Reference: a peripheral's registers and bit fields from the SVD, e.g. peripheral='RCC'.",
     "input_schema": _schema({"peripheral": {"type": "string"}}, ["peripheral"])},
]


class ToolInputError(ValueError):
    pass


def _validate(name: str, args) -> dict:
    """The input of a streamed tool call is ours to check (eager_input_streaming)."""
    spec = next((t for t in TOOLS if t["name"] == name), None)
    if spec is None:
        raise ToolInputError(f"unknown tool {name}")
    if not isinstance(args, dict):
        raise ToolInputError("input must be an object")
    sch = spec["input_schema"]
    for k in sch["required"]:
        if k not in args:
            raise ToolInputError(f"missing field {k!r}")
    for k, v in args.items():
        if k not in sch["properties"]:
            raise ToolInputError(f"unexpected field {k!r}")
        if not isinstance(v, str):
            raise ToolInputError(f"field {k!r} must be a string")
    return args


@dataclass
class Workspace:
    root: Path
    oracle: tuple[str, ...]
    renode: str | None = None
    gate_runs: int = 0
    history: list[dict] = field(default_factory=list)

    def _path(self, rel: str, write: bool = False) -> Path:
        p = (self.root / rel).resolve()
        if self.root not in p.parents:
            raise ToolInputError(f"{rel} is outside the project")
        if write and not any(str(p.relative_to(self.root)).startswith(w) for w in WRITABLE):
            raise ToolInputError(f"may only write under {', '.join(WRITABLE)}")
        return p

    def call(self, name: str, args: dict) -> str:
        if name == "list_files":
            return "\n".join(sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")
                                    if p.is_file() and "build" not in p.relative_to(self.root).parts))
        if name == "read_file":
            p = self._path(args["path"])
            if not p.is_file():
                raise ToolInputError(f"no such file {args['path']}")
            return p.read_text(errors="replace")[:MAX_FILE]
        if name == "write_file":
            if len(args["content"]) > MAX_FILE:
                raise ToolInputError("file too large")
            p = self._path(args["path"], write=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"])
            return f"wrote {args['path']} ({len(args['content'])} bytes)"
        if name == "run_gates":
            self.gate_runs += 1
            v = run_pipeline(self.root, load_spec(self.root / "spec.yaml"), self.oracle, self.renode)
            self.history.append({"run": self.gate_runs, "passed": v.passed(self.oracle)})
            return v.feedback(self.oracle)
        if name == "list_registers":
            dev = device_for(load_spec(self.root / "spec.yaml"))
            per = dev.peripheral(args["peripheral"])
            out = [f"{per.name} @ {per.base:#010x}"]
            for r in per.registers:
                out.append(f"  {r.name} +{r.offset:#x}: " + ", ".join(
                    f"{f.name}[{f.msb}:{f.lsb}]" for f in sorted(r.fields, key=lambda x: -x.lsb) if not f.synthetic))
            return "\n".join(out)
        raise ToolInputError(f"unknown tool {name}")


@dataclass
class AgentResult:
    oracle: str
    turns: int
    gate_runs: int
    agent_claimed_done: bool
    oracle_passed: bool
    graded: dict
    stop: str
    seconds: float
    workdir: str

    def to_json(self) -> dict:
        return self.__dict__.copy()


def _client_call(client, model: str, messages: list, effort: str):
    """One model turn. Streamed (tool inputs can be whole files) with Claude's defaults."""
    tools = [dict(t, eager_input_streaming=True) for t in TOOLS]
    with client.beta.messages.stream(
        model=model, max_tokens=64000, system=SYSTEM, tools=tools, messages=messages,
        thinking={"type": "adaptive"}, output_config={"effort": effort},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
    ) as stream:
        return stream.get_final_message()


def run_agent(project: str | Path, oracle: str = "full", model: str = DEFAULT_MODEL, max_iters: int = 30,
              renode: str | None = None, workdir: str | Path | None = None, client=None, effort: str = "high",
              log: str | None = None, call=None) -> AgentResult:
    """``call(messages) -> message`` may be injected (tests use a scripted fake)."""
    src = Path(project).resolve()
    work = Path(workdir or (src.parent / f".agent-{src.name}-{oracle}-{int(time.time())}")).resolve()
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(src, work, ignore=shutil.ignore_patterns("build", "*.gcda", "*.gcno"))
    ws = Workspace(work, ORACLES[oracle], renode)
    if call is None:
        if client is None:
            import anthropic
            client = anthropic.Anthropic()

        def call(msgs):
            return _client_call(client, model, msgs, effort)

    messages: list = [{"role": "user", "content": "Implement the firmware described in spec.yaml."}]
    logf = open(log, "w") if log else None
    t0 = time.time()
    stop, turns, claimed = "max_iters", 0, False
    try:
        while turns < max_iters:
            turns += 1
            resp = call(messages)
            messages.append({"role": "assistant", "content": resp.content})
            if logf:
                logf.write(json.dumps({"turn": turns, "stop_reason": resp.stop_reason,
                                       "content": [_dump(b) for b in resp.content]}) + "\n")
            if resp.stop_reason == "refusal":
                stop = "refusal"
                break
            if resp.stop_reason == "pause_turn":
                continue
            uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason == "max_tokens" and uses:
                # the last tool input may be cut short: re-ask rather than run it
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                     "content": "output was cut off at max_tokens; send smaller files"} for b in uses]})
                continue
            if resp.stop_reason == "max_tokens":
                # cut off mid-reply: that is not the agent saying it is done
                messages.append({"role": "user", "content": "Your reply was cut off at max_tokens. Continue."})
                continue
            if not uses:
                stop, claimed = "end_turn", True
                break
            results = []
            for b in uses:
                try:
                    out = ws.call(b.name, _validate(b.name, b.input))
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
                except Exception as e:  # noqa: BLE001 - any tool failure goes back to the model, not up the stack
                    results.append({"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                    "content": f"error: {type(e).__name__}: {e}"})
            messages.append({"role": "user", "content": results})
    finally:
        if logf:
            logf.close()
    final = run_pipeline(work, load_spec(work / "spec.yaml"), ALL_GATES, renode)
    graded = {g: final.reports[g].passed for g in final.reports}
    graded["build"] = final.build is not None and final.build.ok
    seen = final.passed(ws.oracle)  # the oracle's gates are a subset of the grader's: same run
    return AgentResult(oracle, turns, ws.gate_runs, claimed, seen, graded, stop, round(time.time() - t0, 1),
                       str(work))


def _dump(block) -> dict:
    if hasattr(block, "model_dump"):
        return block.model_dump(mode="json", exclude_none=True)
    return dict(getattr(block, "__dict__", {"repr": repr(block)}))


def main(args) -> int:
    r = run_agent(args.project, args.oracle, args.model, args.max_iters, args.renode, log=args.log,
                  effort=args.effort)
    print(json.dumps(r.to_json(), indent=2))
    print("\nhidden grader (all gates):", "PASS" if all(r.graded.values()) else "FAIL",
          {k: ("pass" if v else "FAIL") for k, v in r.graded.items()})
    return 0 if all(r.graded.values()) else 1
