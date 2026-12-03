"""Build -> simulate -> verify, as one call.

Gates:

* ``behavior``  - what a simulation-only checker sees: UART text and pin levels;
* ``registers`` - svd-gate: final register state vs the spec, field by field;
* ``misra``     - cppcheck MISRA C:2012 addon;
* ``coverage``  - host unit tests with gcov line/branch thresholds.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .build import BuildResult, build
from .findings import FAIL, PASS, Finding, Report
from .gate import Gate, load_spec
from .sim.renode import RenodeRunner, SimResult
from .state import RegisterFile

ALL_GATES = ("behavior", "registers", "misra", "coverage")
FIRMWARE_GATES = ("behavior", "registers")  # the ones that need the cross-compiled ELF


def parse_gates(text: str | None) -> tuple[str, ...]:
    """``"behavior, registers"`` -> ("behavior", "registers"). Unknown names are an error: a typo
    must not turn into "no gates ran, so everything passed"."""
    if not text or not text.strip():
        return ALL_GATES
    gates = tuple(g.strip().lower() for g in text.split(",") if g.strip())
    for g in gates:
        if g not in ALL_GATES:
            close = difflib.get_close_matches(g, ALL_GATES, n=1)
            hint = f" (did you mean {close[0]!r}?)" if close else ""
            raise ValueError(f"unknown gate {g!r}{hint}; choose from {', '.join(ALL_GATES)}")
    return tuple(dict.fromkeys(gates))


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
    build: BuildResult | None  # None when no requested gate needed firmware
    sim: SimResult | None = None
    reports: dict[str, Report] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # gate -> why it did not run

    def passed(self, gates=ALL_GATES) -> bool:
        if self.build is not None and not self.build.ok:
            return False
        return all(self.reports[g].passed for g in gates if g in self.reports)

    def feedback(self, gates=ALL_GATES, verbose: bool = False) -> str:
        """Text an agent reads after each attempt."""
        parts = [self.build.summary()] if self.build is not None else []
        if self.build is not None and not self.build.ok:
            return parts[0]
        if self.sim is not None:
            parts.append(self.sim.summary())
        for g in gates:
            if g in self.reports:
                parts.append(self.reports[g].to_text(verbose=verbose))
            elif g in self.skipped:
                parts.append(f"svd-gate[{g}]: skipped - {self.skipped[g]}")
        verdict = "ALL GATES PASS" if self.passed(gates) else "NOT DONE: fix the failures above"
        parts.append(verdict)
        return "\n\n".join(parts)

    def to_json(self) -> dict:
        return {"build": None if self.build is None else
                {"ok": self.build.ok, "output": self.build.output[-4000:], "elf": self.build.elf},
                "sim": None if self.sim is None else {"ok": self.sim.ok, "uart": self.sim.uart, "pins": self.sim.pins,
                                                      "accesses": len(self.sim.trace), "error": self.sim.error},
                "reports": {k: v.to_json() for k, v in self.reports.items()},
                "skipped": self.skipped, "passed": self.passed(tuple(self.reports))}


def run_pipeline(project: str | Path, spec=None, gates=ALL_GATES, renode: str | None = None,
                 workdir: str | Path | None = None) -> Verdict:
    project = Path(project).resolve()
    if spec is None:
        spec = load_spec(project / "spec.yaml")
    elif not isinstance(spec, dict) or "_base" not in spec:
        spec = load_spec(spec)
    for g in gates:
        if g not in ALL_GATES:
            raise ValueError(f"unknown gate {g!r}; choose from {', '.join(ALL_GATES)}")
    need_sim = any(g in FIRMWARE_GATES for g in gates)
    b = build(project, spec.get("build")) if need_sim else None
    v = Verdict(build=b)
    if b is not None and not b.ok:
        return v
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
            rep.annotate(b.elf, project)
        v.reports["registers"] = rep
    if "misra" in gates:
        if spec.get("misra") is not None:
            from .gates.misra import run_misra
            v.reports["misra"] = run_misra(project, spec.get("misra"))
        else:
            v.skipped["misra"] = "no misra: section in the spec"
    if "coverage" in gates:
        if spec.get("coverage") is not None:
            from .gates.coverage import run_coverage
            v.reports["coverage"] = run_coverage(project, spec.get("coverage"))
        else:
            v.skipped["coverage"] = "no coverage: section in the spec"
    return v
