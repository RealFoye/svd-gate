"""Spec loading and the register gate."""
from __future__ import annotations

from pathlib import Path

import yaml

from .findings import FAIL, PASS, Finding, Report
from .rules import Checker, ClockInfo, mhz, pct
from .spec import TOP as KNOWN_TOP  # noqa: F401  (re-exported)
from .spec import SpecError, validate_spec
from .state import RegisterFile
from .svd import Device, bundled_svd, load_svd


def _is_file(text: str) -> bool:
    if "\n" in text or len(text) >= 4096:
        return False
    try:
        return Path(text).is_file()
    except OSError:  # e.g. ENAMETOOLONG for a long one-line YAML spec
        return False


def load_spec(path_or_text) -> dict:
    """Load and validate a spec from a path, YAML text or a dict (copied, not modified)."""
    if isinstance(path_or_text, dict):
        spec = dict(path_or_text)
        base = Path(spec.get("_base") or Path.cwd())
    else:
        text = str(path_or_text)
        if _is_file(text):
            p = Path(text)
            try:
                spec = yaml.safe_load(p.read_text())
            except yaml.YAMLError as e:
                raise SpecError([f"{p}: not valid YAML: {e}"]) from None
            base = p.parent
        elif isinstance(path_or_text, Path) or (text.endswith((".yaml", ".yml")) and "\n" not in text):
            raise FileNotFoundError(f"spec file not found: {text}")
        else:
            try:
                spec = yaml.safe_load(text)
            except yaml.YAMLError as e:
                raise SpecError([f"not valid YAML: {e}"]) from None
            base = Path.cwd()
        spec = {} if spec is None else spec
    validate_spec(spec)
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
            from .families.stm32f4 import clock_tree, limits_for
            part = spec.get("device") or self.device.name
            tree = clock_tree(rf, clocks_spec.get("hse_hz"), clock_findings, part)
            report.info["clocks"] = tree.describe()
            report.info["limits"] = f"{limits_for(part)[0]} (from device {part})"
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


class _RecordingFile(RegisterFile):
    """A register file that remembers which registers the checks looked at."""

    def __init__(self, device: Device):
        super().__init__(device)
        self.source = "snapshot"
        self.touched: dict[int, None] = {}

    def state(self, address: int):
        self.touched.setdefault(address, None)
        return super().state(address)


def registers_needed(spec: dict, device: Device | None = None) -> list[dict]:
    """The registers a spec's checks read, in check order: what to dump from a board (with a
    debugger) to check it with ``--snapshot``. Write-only registers (BSRR, EGR, ICER) are left out.

    Each item is ``{"name", "address", "size"}``; ``name`` is ``PERIPH.REG``, or the hex address
    for registers the SVD does not describe (the NVIC in most vendor SVDs).
    """
    gate = Gate(spec, device)
    rf = _RecordingFile(gate.device)
    gate.check(rf)
    out: list[dict] = []
    seen: set[int] = set()
    for addr in rf.touched:
        reg = gate.device.register_at(addr)
        if reg is not None:
            if reg.address != addr or reg.address in seen:
                continue
            fields = reg.real_fields
            if fields and all(f.access == "write-only" for f in fields):
                continue
            seen.add(reg.address)
            out.append({"name": reg.qualname(), "address": reg.address, "size": reg.size})
        elif addr not in seen:
            seen.add(addr)
            out.append({"name": f"{addr:#010x}", "address": addr, "size": 32})
    return out


def gdb_dump_script(regs: list[dict]) -> str:
    """A GDB command file that prints the registers as a JSON snapshot.

    ``arm-none-eabi-gdb -batch -ex "target extended-remote :3333" -x dump.gdb > snapshot.json``
    (OpenOCD, pyOCD, J-Link GDB server, probe-rs and Black Magic Probe all speak this).
    """
    ctype = {8: "unsigned char", 16: "unsigned short", 32: "unsigned int", 64: "unsigned long long"}
    lines = ["set pagination off", "set confirm off", 'printf "{\\n"']
    for i, r in enumerate(regs):
        comma = "," if i < len(regs) - 1 else ""
        t = ctype.get(r["size"], "unsigned int")
        lines.append(f'printf "  \\"{r["name"]}\\": \\"0x%x\\"{comma}\\n", *({t} *){r["address"]:#010x}')
    lines.append('printf "}\\n"')
    return "\n".join(lines) + "\n"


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
