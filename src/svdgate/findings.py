"""Findings and reports."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

FAIL, WARN, PASS = "fail", "warn", "pass"


@dataclass
class Finding:
    status: str            # fail | warn | pass
    check: str             # rule id, e.g. "usart.baud"
    target: str            # PERIPH.REG[.FIELD] or a pin
    message: str
    expected: str | None = None
    actual: str | None = None
    fix: str | None = None
    pc: int | None = None  # last instruction that wrote the register, if known
    where: str | None = None  # pc mapped to function (file:line) when an ELF is available

    def line(self) -> str:
        tag = {"fail": "FAIL", "warn": "WARN", "pass": "ok  "}[self.status]
        s = f"{tag} {self.target}: {self.message}"
        if self.status != PASS:
            if self.expected is not None or self.actual is not None:
                s += f" [expected {self.expected}, got {self.actual}]"
            if self.fix:
                s += f"\n     fix: {self.fix}"
            if self.where:
                s += f"\n     last written in {self.where}"
            elif self.pc is not None:
                s += f"\n     last written near pc={self.pc:#x}"
        return s

    def to_json(self) -> dict:
        d = asdict(self)
        if self.pc is not None:
            d["pc"] = f"{self.pc:#x}"
        return d


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    gate: str = "registers"
    info: dict = field(default_factory=dict)

    def add(self, f: Finding) -> Finding:
        self.findings.append(f)
        return f

    @property
    def failures(self) -> list[Finding]:
        return [f for f in self.findings if f.status == FAIL]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.status == WARN]

    @property
    def passed(self) -> bool:
        return not self.failures

    def summary(self) -> str:
        n_pass = sum(1 for f in self.findings if f.status == PASS)
        verdict = "PASS" if self.passed else "FAIL"
        return (f"svd-gate[{self.gate}]: {verdict} - {len(self.failures)} failed, "
                f"{len(self.warnings)} warnings, {n_pass} passed")

    def to_text(self, verbose: bool = False) -> str:
        lines = [self.summary()]
        for k, v in self.info.items():
            lines.append(f"  {k}: {v}")
        order = {FAIL: 0, WARN: 1, PASS: 2}
        for f in sorted(self.findings, key=lambda f: order[f.status]):
            if f.status == PASS and not verbose:
                continue
            lines.append("  " + f.line().replace("\n", "\n  "))
        return "\n".join(lines)

    def annotate(self, elf) -> None:
        """Map write PCs to source locations with addr2line."""
        from .build import addr2line
        locs = addr2line(elf, [f.pc for f in self.findings if f.pc is not None])
        for f in self.findings:
            if f.pc is not None and f.pc in locs:
                f.where = locs[f.pc]

    def to_json(self) -> dict:
        return {"gate": self.gate, "passed": self.passed, "summary": self.summary(), "info": self.info,
                "findings": [f.to_json() for f in self.findings]}

    def dumps(self) -> str:
        return json.dumps(self.to_json(), indent=2)
