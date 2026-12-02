"""Spec loading and the register gate."""
from __future__ import annotations

from pathlib import Path

import yaml

from .findings import FAIL, PASS, Finding, Report
from .rules import Checker, ClockInfo, mhz, pct
from .state import RegisterFile
from .svd import Device, bundled_svd, load_svd

KNOWN_TOP = {"device", "svd", "family", "clocks", "peripherals", "pins", "registers", "options", "behavior",
             "build", "sim", "misra", "coverage", "task"}


def load_spec(path_or_text) -> dict:
    if isinstance(path_or_text, dict):
        spec = path_or_text
        base = Path.cwd()
    else:
        text = str(path_or_text)
        p = Path(text)
        if "\n" not in text and len(text) < 4096 and p.exists():
            spec = yaml.safe_load(p.read_text()) or {}
            base = p.parent
        else:
            spec = yaml.safe_load(path_or_text) or {}
            base = Path.cwd()
    unknown = set(spec) - KNOWN_TOP
    if unknown:
        raise ValueError(f"unknown spec keys: {sorted(unknown)}")
    spec.setdefault("_base", str(base))
    return spec


def device_for(spec: dict, svd: str | None = None) -> Device:
    path = svd or spec.get("svd")
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = Path(spec.get("_base", ".")) / p
        return load_svd(p)
    return load_svd(bundled_svd())


def family_of(spec: dict, dev: Device) -> str | None:
    fam = spec.get("family")
    if fam:
        return fam.lower()
    if dev.name.upper().startswith("STM32F4"):
        return "stm32f4"
    return None


class Gate:
    """Check a register state against a spec."""

    def __init__(self, spec: dict, device: Device | None = None):
        self.spec = load_spec(spec) if not isinstance(spec, dict) or "_base" not in spec else spec
        self.device = device or device_for(self.spec)

    def check(self, rf: RegisterFile) -> Report:
        spec = self.spec
        report = Report(gate="registers")
        clocks_spec = spec.get("clocks") or {}
        tree = None
        fam = family_of(spec, self.device)
        clock_findings: list[Finding] = []
        if fam == "stm32f4" and self.device.has_peripheral("RCC"):
            from .families.stm32f4 import clock_tree
            tree = clock_tree(rf, clocks_spec.get("hse_hz"), clock_findings)
            report.info["clocks"] = tree.describe()
        for f in clock_findings:
            report.add(f)
        ci = ClockInfo(tree, clocks_spec)
        ck = Checker(self.device, rf, ci, report)

        if tree is not None:
            tol = float(clocks_spec.get("tolerance_pct", 0.5))
            for key, attr in (("sysclk_hz", "sysclk"), ("hclk_hz", "hclk"), ("pclk1_hz", "pclk1"),
                              ("pclk2_hz", "pclk2")):
                if key in clocks_spec:
                    want = float(clocks_spec[key])
                    got = getattr(tree, attr)
                    ok = abs(pct(got, want)) <= tol
                    report.add(Finding(PASS if ok else FAIL, "clock.freq", f"RCC ({attr.upper()})",
                                       f"{attr.upper()} {mhz(got)}", mhz(want), mhz(got),
                                       None if ok else "check PLLM/PLLN/PLLP and HPRE/PPRE1/PPRE2 in RCC"))

        for name, pspec in (spec.get("peripherals") or {}).items():
            if not self.device.has_peripheral(name):
                report.add(Finding(FAIL, "spec", name, f"{name} is not in SVD {self.device.name}"))
                continue
            kind = str(pspec.get("kind") or self.device.peripheral(name).kind).lower()
            if kind in ("usart", "uart", "lpuart"):
                ck.usart(name, pspec)
            elif kind in ("timer", "tim"):
                ck.timer(name, pspec)
            elif kind in ("gpio",):
                for pin, ps in (pspec.get("pins") or {}).items():
                    ck.pin(pin, ps)
            else:
                ck.gate_clock(name, kind)
        for pin, ps in (spec.get("pins") or {}).items():
            ck.pin(pin, ps)
        for item in spec.get("registers") or []:
            ck.raw(item)
        opts = spec.get("options") or {}
        if opts.get("reserved_bits", "warn") != "off":
            n = len(report.findings)
            ck.reserved_bits()
            if opts.get("reserved_bits") == "fail":
                for f in report.findings[n:]:
                    f.status = FAIL
        if rf.unknown_writes:
            report.info["writes outside the SVD"] = len(rf.unknown_writes)
        return report


def decode(device: Device, rf: RegisterFile, only_written: bool = True) -> str:
    """Human-readable dump of the replayed state, field by field."""
    lines = []
    for addr, st in sorted(rf.regs.items()):
        if only_written and not st.written:
            continue
        reg = st.register
        if reg is None:
            lines.append(f"{addr:#010x} = {st.value:#010x}  (not in SVD)")
            continue
        lines.append(f"{reg.qualname():<22} {addr:#010x} = {st.value:#010x}")
        if reg.name.upper() in ("BSRR",) and reg.peripheral.upper().startswith("GPIO"):
            continue
        parts = [f"{f.name}={f.describe(v)}" for f, v in reg.decode(st.value)
                 if v or f.get(reg.reset_value) != v]
        if parts:
            lines.append("    " + " ".join(parts))
    return "\n".join(lines)
