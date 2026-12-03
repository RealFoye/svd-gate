"""Seeded-bug benchmark: what does a simulation-only oracle miss that svd-gate catches?

    svd-gate bench                       # examples/f4-uart-timer + bench/mutations.yaml

Every mutation is applied to a copy of the known-good project, built, run once
in Renode, and judged by two oracles from the *same* simulation run:

* ``behavior``  - UART text and pin levels (what EmbedGym-style loops check);
* ``svd-gate``  - behavior plus the register-level gate.

A ``bug`` mutation counts as caught when the oracle fails it; an ``ok``
mutation is a false positive when the oracle fails it.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml

from .gate import Gate, load_spec
from .pipeline import behavior_check, run_pipeline
from .state import RegisterFile

HERE = Path(__file__).resolve().parents[2]


def apply_edits(root: Path, edits: list[dict]) -> None:
    for e in edits:
        f = root / e.get("file", "src/main.c")
        text = f.read_text()
        if text.count(e["find"]) != 1:
            raise ValueError(f"{f.name}: find text occurs {text.count(e['find'])} times: {e['find']!r}")
        f.write_text(text.replace(e["find"], e["replace"]))


def judge(project: Path, renode: str | None) -> dict:
    spec = load_spec(project / "spec.yaml")
    v = run_pipeline(project, spec, ("behavior",), renode)
    if v.build is None or not v.build.ok:
        return {"build": False, "behavior": False, "svdgate": False,
                "detail": v.build.output[-400:] if v.build else ""}
    beh = behavior_check(spec, v.sim)
    gate = Gate(spec)
    reg = gate.check(RegisterFile.from_trace(gate.device, v.sim.trace)) if v.sim.ok else None
    reg_ok = reg is not None and reg.passed
    return {"build": True, "behavior": beh.passed, "svdgate": beh.passed and reg_ok,
            "registers": reg_ok, "uart": v.sim.uart, "pins": v.sim.pins,
            "behavior_failures": [f.line() for f in beh.failures],
            "register_failures": [f.line() for f in reg.failures] if reg else ["no trace"],
            "register_warnings": [f.line() for f in reg.warnings] if reg else []}


def _rate(n, d):
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "-"


def summarize(rows: list[dict]) -> str:
    bugs = [r for r in rows if r["label"] == "bug"]
    oks = [r for r in rows if r["label"] == "ok"]
    out = ["| oracle | bugs failed | bugs only warned | false alarms on correct variants |", "|---|---|---|---|"]
    for key, name in (("behavior", "UART + pins only"), ("svdgate", "UART + pins + svd-gate")):
        caught = sum(1 for r in bugs if not r["result"][key])
        warned = 0 if key == "behavior" else sum(1 for r in bugs if r["result"][key]
                                                 and r["result"].get("register_warnings"))
        fp = sum(1 for r in oks if not r["result"][key])
        out.append(f"| {name} | {_rate(caught, len(bugs))} | {warned} | {_rate(fp, len(oks))} |")
    out += ["", "| category | bugs | caught by behavior | caught by svd-gate |", "|---|---|---|---|"]
    for cat in sorted({r["category"] for r in bugs}):
        rs = [r for r in bugs if r["category"] == cat]
        out.append(f"| {cat} | {len(rs)} | {sum(not r['result']['behavior'] for r in rs)} | "
                   f"{sum(not r['result']['svdgate'] for r in rs)} |")
    out += ["", "| mutation | label | behavior | svd-gate | first svd-gate finding |", "|---|---|---|---|---|"]
    for r in rows:
        res = r["result"]
        first = (res.get("register_failures") or res.get("register_warnings") or [""])[0]
        out.append(f"| {r['id']} | {r['label']} | {'pass' if res['behavior'] else 'FAIL'} | "
                   f"{'pass' if res['svdgate'] else 'FAIL'} | {first[:110].replace('|', '/')} |")
    return "\n".join(out)


def run_bench(project=None, mutations=None, renode=None, out="bench/results", only=None) -> list[dict]:
    project = Path(project or HERE / "examples" / "f4-uart-timer").resolve()
    muts = yaml.safe_load(Path(mutations or HERE / "bench" / "mutations.yaml").read_text())["mutations"]
    if only:
        keep = set(only.split(","))
        muts = [m for m in muts if m["id"] in keep]
    out = Path(out)
    runs = out / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    rows = []
    for m in [{"id": "baseline", "label": "baseline", "category": "baseline", "why": "unmodified", "edits": []}] + muts:
        work = runs / m["id"]
        if work.exists():
            shutil.rmtree(work)
        shutil.copytree(project, work, ignore=shutil.ignore_patterns("build"))
        apply_edits(work, m["edits"])
        res = judge(work, renode)
        rows.append({**{k: m[k] for k in ("id", "label", "category", "why")}, "result": res})
        print(f"{m['id']:<24} {m['label']:<6} behavior={'pass' if res['behavior'] else 'FAIL'} "
              f"svd-gate={'pass' if res['svdgate'] else 'FAIL'}", flush=True)
    (out / "results.json").write_text(json.dumps(rows, indent=1))
    (out / "summary.md").write_text(summarize(rows) + "\n")
    return rows


def main(args) -> int:
    rows = run_bench(args.project, args.mutations, args.renode, args.out, args.only)
    print()
    print(summarize(rows))
    return 0
