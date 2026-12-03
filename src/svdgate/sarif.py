"""SARIF 2.1.0 output, for GitHub code scanning and other SARIF viewers.

Each failure or warning becomes a result. Its location is the source line
that last wrote the register when an ELF was available (``--elf``, or the
pipeline's own build), the line in the source file for MISRA findings, and
otherwise the line of ``spec.yaml`` that asked for the check, so every result
has somewhere to point.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import __version__
from .findings import FAIL, PASS, Finding, Report

SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"


def _spec_line(spec_text: list[str], target: str) -> int:
    """Best line of spec.yaml for a finding target such as ``USART2.BRR`` or ``GPIOD.ODR[PD12]``."""
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", target)
    pin = re.search(r"\[(P[A-K]\d+)\]", target)
    candidates = ([pin.group(1)] if pin else []) + [t for t in tokens if t.upper() not in ("RCC", "NVIC")] + tokens
    for tok in candidates:
        pat = re.compile(rf"^\s*-?\s*{re.escape(tok)}\s*:", re.I)
        for i, line in enumerate(spec_text, 1):
            if pat.search(line):
                return i
    return 1


def _message(f: Finding) -> str:
    s = f"{f.target}: {f.message}"
    if f.expected is not None and f.actual is not None:
        s += f" (expected {f.expected}, got {f.actual})"
    if f.fix:
        s += f". Fix: {f.fix}"
    if f.where:
        s += f". Last written in {f.where}."
    return s


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.name


def to_sarif(reports: list[Report], spec_path: str | Path | None = None, root: str | Path | None = None,
             project: str | Path | None = None) -> dict:
    """Build a SARIF log from gate reports.

    URIs are relative to ``root`` (default: the current directory, i.e. the repository root in CI).
    Finding ``file`` paths are relative to ``project`` (default: the spec's directory).
    """
    root_p = Path(root).resolve() if root else Path.cwd().resolve()
    proj_p = Path(project).resolve() if project else (Path(spec_path).resolve().parent if spec_path else root_p)
    spec_uri, spec_text = None, []
    if spec_path:
        sp = Path(spec_path).resolve()
        spec_uri = _rel(sp, root_p)
        try:
            spec_text = sp.read_text().splitlines()
        except OSError:
            spec_text = []
    rules: dict[str, dict] = {}
    results = []
    for rep in reports:
        for f in rep.findings:
            if f.status == PASS:
                continue
            rule_id = f"{rep.gate}/{f.check}"
            rules.setdefault(rule_id, {
                "id": rule_id,
                "name": f.check.replace(".", "_"),
                "shortDescription": {"text": f"svd-gate {rep.gate} gate: {f.check}"},
                "properties": {"tags": ["svd-gate", rep.gate]},
            })
            loc: dict = {}
            if f.file:
                loc = {"artifactLocation": {"uri": _rel(proj_p / f.file, root_p), "uriBaseId": "SRCROOT"},
                       "region": {"startLine": max(1, f.line_no or 1)}}
            elif spec_uri:
                loc = {"artifactLocation": {"uri": spec_uri, "uriBaseId": "SRCROOT"},
                       "region": {"startLine": _spec_line(spec_text, f.target)}}
            result = {
                "ruleId": rule_id,
                "level": "error" if f.status == FAIL else "warning",
                "message": {"text": _message(f)},
                "locations": [{
                    **({"physicalLocation": loc} if loc else {}),
                    "logicalLocations": [{"fullyQualifiedName": f.target, "kind": "member"}],
                }],
                "properties": {k: v for k, v in (("expected", f.expected), ("actual", f.actual), ("fix", f.fix),
                                                  ("pc", f"{f.pc:#x}" if f.pc is not None else None))
                               if v is not None},
            }
            results.append(result)
    return {
        "$schema": SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": "svd-gate", "version": __version__, "rules": list(rules.values())}},
            "originalUriBaseIds": {"SRCROOT": {"uri": root_p.as_uri() + "/"}},
            "results": results,
        }],
    }
