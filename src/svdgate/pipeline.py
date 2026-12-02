"""Build -> simulate -> verify, as one call.

Gates:

* ``behavior``  - what a simulation-only checker sees: UART text and pin levels;
* ``registers`` - svd-gate: final register state vs the spec, field by field;
* ``misra``     - cppcheck MISRA C:2012 addon;
* ``coverage``  - host unit tests with gcov line/branch thresholds.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .build import BuildResult, build
from .findings import FAIL, PASS, Finding, Report
from .gate import Gate, load_spec
from .sim.renode import RenodeRunner, SimResult
from .state import RegisterFile

ALL_GATES = ("behavior", "registers", "misra", "coverage")


def behavior_check(spec: dict, sim: SimResult) -> Report:
    rep = Report(gate="behavior")
    beh = spec.get("behavior") or {}
    if not sim.ok:
        rep.add(Finding(FAIL, "sim", "renode", sim.error or "simulation failed"))
        return rep
    for uart, wants in (beh.get("uart") or {}).items():
        out = sim.uart.get(uart, "")
        for w in ([wants] if isinstance(wants, str) else wants):
            if isinstance(w, dict) and "regex" in w:
                ok = re.search(w["regex"], out) is not None
                label = f"/{w['regex']}/"
            else:
                ok = str(w) in out
                label = repr(str(w))
            rep.add(Finding(PASS if ok else FAIL, "behavior.uart", uart, f"output contains {label}",
                            label, repr(out[-200:]) if not ok else None))
    for pin, level in (beh.get("pins") or {}).items():
        want = 1 if str(level).lower() in ("1", "high", "true") else 0
        got = sim.pins.get(pin.upper())
        ok = got == want
        rep.add(Finding(PASS if ok else FAIL, "behavior.pin", pin.upper(), f"{pin} is {'high' if want else 'low'}",
                        "high" if want else "low", {None: "unknown", 1: "high", 0: "low"}[got]))
    if any("CPU fault" in w for w in sim.warnings):
        rep.add(Finding(FAIL, "behavior.fault", "cpu", "the CPU faulted in simulation"))
    return rep


@dataclass
class Verdict:
    build: BuildResult
    sim: SimResult | None = None
    reports: dict[str, Report] = field(default_factory=dict)

    def passed(self, gates=ALL_GATES) -> bool:
        if not self.build.ok:
            return False
        return all(self.reports[g].passed for g in gates if g in self.reports)

    def feedback(self, gates=ALL_GATES, verbose: bool = False) -> str:
        """Text an agent reads after each attempt."""
        parts = [self.build.summary()]
        if not self.build.ok:
            return parts[0]
        if self.sim is not None:
            parts.append(self.sim.summary())
        for g in gates:
            if g in self.reports:
                parts.append(self.reports[g].to_text(verbose=verbose))
        verdict = "ALL GATES PASS" if self.passed(gates) else "NOT DONE: fix the failures above"
        parts.append(verdict)
        return "\n\n".join(parts)

    def to_json(self) -> dict:
        return {"build": {"ok": self.build.ok, "output": self.build.output[-4000:], "elf": self.build.elf},
                "sim": None if self.sim is None else {"ok": self.sim.ok, "uart": self.sim.uart, "pins": self.sim.pins,
                                                      "accesses": len(self.sim.trace), "error": self.sim.error},
                "reports": {k: v.to_json() for k, v in self.reports.items()},
                "passed": self.passed(tuple(self.reports))}


def run_pipeline(project: str | Path, spec=None, gates=ALL_GATES, renode: str | None = None,
                 workdir: str | Path | None = None) -> Verdict:
    project = Path(project).resolve()
    if spec is None:
        spec = load_spec(project / "spec.yaml")
    elif not isinstance(spec, dict) or "_base" not in spec:
        spec = load_spec(spec)
    b = build(project, spec.get("build"))
    v = Verdict(build=b)
    if not b.ok:
        return v
    need_sim = "behavior" in gates or "registers" in gates
    if need_sim:
        beh = spec.get("behavior") or {}
        simcfg = spec.get("sim") or {}
        uarts = list((beh.get("uart") or {}).keys()) or simcfg.get("uarts", ["usart2"])
        pins = list((beh.get("pins") or {}).keys())
        runner = RenodeRunner(renode, simcfg.get("platform", "stm32f4_discovery"))
        v.sim = runner.run(b.elf, float(beh.get("run_seconds", simcfg.get("run_seconds", 0.5))), uarts, pins,
                           workdir or (project / "build" / "renode"))
    if "behavior" in gates:
        v.reports["behavior"] = behavior_check(spec, v.sim)
    if "registers" in gates:
        gate = Gate(spec)
        if v.sim is None or not v.sim.ok:
            rep = Report(gate="registers")
            rep.add(Finding(FAIL, "sim", "renode", (v.sim.error if v.sim else "") or "no trace"))
        else:
            rep = gate.check(RegisterFile.from_trace(gate.device, v.sim.trace))
            rep.annotate(b.elf)
        v.reports["registers"] = rep
    if "misra" in gates and spec.get("misra") is not None:
        from .gates.misra import run_misra
        v.reports["misra"] = run_misra(project, spec.get("misra"))
    if "coverage" in gates and spec.get("coverage") is not None:
        from .gates.coverage import run_coverage
        v.reports["coverage"] = run_coverage(project, spec.get("coverage"))
    return v
