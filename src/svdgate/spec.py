"""spec.yaml validation.

A misspelt key must not be ignored: ``buad: 115200`` would silently drop the
baud check and the gate would pass. :func:`validate_spec` rejects unknown keys
(with a "did you mean" hint), wrong types and out-of-range choices, listing
every problem at once.
"""
from __future__ import annotations

import difflib
import re

TOP = {"device", "svd", "family", "clocks", "peripherals", "pins", "registers", "options", "behavior",
       "build", "sim", "misra", "coverage", "task"}

PIN_KEYS = {"pin", "mode", "af", "otype", "pull", "speed", "level"}
CHOICES = {
    "mode": {"input", "output", "af", "alternate", "analog"},
    "otype": {"push-pull", "pp", "open-drain", "od"},
    "pull": {"none", "up", "down"},
    "speed": {"low", "medium", "high", "very-high", "very_high"},
    "level": {"high", "low", 0, 1},
    "parity": {"none", "even", "odd"},
    "stop_bits": {"0.5", "1", "1.5", "2"},
    "direction": {"up", "down"},
    "reserved_bits": {"warn", "fail", "off"},
    "irq_usart": {True, False, "rx", "tx"},
}
KIND_KEYS = {
    "usart": {"kind", "baud", "data_bits", "parity", "stop_bits", "tx", "rx", "irq", "pins", "tolerance_pct"},
    "timer": {"kind", "update_hz", "tolerance_pct", "irq", "enabled", "one_pulse", "direction",
              "check_psc_reload"},
    "gpio": {"kind", "pins"},
}
KIND_ALIASES = {"uart": "usart", "lpuart": "usart", "tim": "timer"}
SECTION_KEYS = {
    "clocks": {"hse_hz", "sysclk_hz", "hclk_hz", "pclk1_hz", "pclk2_hz", "tim_apb1_hz", "tim_apb2_hz",
               "tolerance_pct"},
    "options": {"reserved_bits"},
    "behavior": {"run_seconds", "uart", "pins"},
    "build": {"command", "elf", "prefix", "sources", "include", "defines", "cflags", "ldflags", "linker_script",
              "timeout"},
    "sim": {"platform", "uarts", "run_seconds"},
    "misra": {"sources", "include", "suppress", "max_violations", "rule_texts", "timeout"},
    "coverage": {"sources", "tests", "include", "defines", "min_line_pct", "min_branch_pct", "timeout"},
}
ASSERT_KEYS = {"field", "register", "equals", "in", "not", "mask", "why", "message", "fix"}
_PIN_RE = re.compile(r"^P[A-K]\d{1,2}$")


class SpecError(ValueError):
    """Every problem found in a spec, one per line."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        n = len(problems)
        super().__init__(f"spec has {n} problem{'s' if n != 1 else ''}:\n  " + "\n  ".join(problems))


def _hint(key, known) -> str:
    close = difflib.get_close_matches(str(key), [str(k) for k in known], n=1, cutoff=0.6)
    return f" (did you mean {close[0]!r}?)" if close else ""


def _is_num(v) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            int(v, 0)
            return True
        except ValueError:
            try:
                float(v)
                return True
            except ValueError:
                return False
    return False


class _V:
    def __init__(self):
        self.problems: list[str] = []

    def err(self, where: str, msg: str):
        self.problems.append(f"{where}: {msg}")

    def mapping(self, where: str, v) -> dict:
        if v is None:
            return {}
        if not isinstance(v, dict):
            self.err(where, f"expected a mapping, got {type(v).__name__}")
            return {}
        return v

    def keys(self, where: str, d: dict, known: set):
        for k in d:
            if k not in known:
                self.err(f"{where}.{k}", f"unknown key{_hint(k, known)}; known: {', '.join(sorted(known))}")

    def choice(self, where: str, v, allowed: set):
        probe = v
        if isinstance(v, float) and v.is_integer():
            probe = str(int(v))
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and "1" in allowed:
            probe = str(v)
        if probe not in allowed and v not in allowed:
            shown = ", ".join(sorted(str(a) for a in allowed))
            self.err(where, f"{v!r} is not one of {shown}{_hint(v, [a for a in allowed if isinstance(a, str)])}")

    def number(self, where: str, v):
        if not _is_num(v):
            self.err(where, f"expected a number, got {v!r}")

    def pin_name(self, where: str, pin):
        if not isinstance(pin, str) or not _PIN_RE.match(pin.strip().upper()):
            self.err(where, f"bad pin name {pin!r}; use e.g. PA2")

    def pin_spec(self, where: str, ps, allow_pin_key: bool = False):
        if isinstance(ps, str) and allow_pin_key:
            self.pin_name(where, ps)
            return
        ps = self.mapping(where, ps)
        self.keys(where, ps, PIN_KEYS if allow_pin_key else PIN_KEYS - {"pin"})
        if allow_pin_key:
            if "pin" not in ps:
                self.err(where, "needs pin: (e.g. PA2)")
            else:
                self.pin_name(f"{where}.pin", ps["pin"])
        for k in ("mode", "otype", "pull", "speed", "level"):
            if k in ps:
                v = ps[k]
                if k == "level" and isinstance(v, bool):
                    continue
                self.choice(f"{where}.{k}", v, CHOICES[k])
        if "af" in ps and not (_is_num(ps["af"]) and 0 <= int(str(ps["af"]), 0) <= 15):
            self.err(f"{where}.af", f"alternate function must be 0..15, got {ps['af']!r}")


def validate_spec(spec: dict) -> dict:
    """Check a loaded spec; normalise empty sections to ``{}``. Raises :class:`SpecError`."""
    v = _V()
    if not isinstance(spec, dict):
        raise SpecError([f"top level: expected a mapping, got {type(spec).__name__}"])
    for k in spec:
        if isinstance(k, str) and k.startswith("_"):
            continue
        if k not in TOP:
            v.err(str(k), f"unknown top-level key{_hint(k, TOP)}")
    for key in ("device", "svd", "family"):
        if key in spec and spec[key] is not None and not isinstance(spec[key], str):
            v.err(key, f"expected a string, got {spec[key]!r}")

    for sec, known in SECTION_KEYS.items():
        if sec in spec:
            d = v.mapping(sec, spec[sec])
            v.keys(sec, d, known)
    clocks = v.mapping("clocks", spec.get("clocks"))
    for k, val in clocks.items():
        if k in SECTION_KEYS["clocks"]:
            v.number(f"clocks.{k}", val)
    opts = v.mapping("options", spec.get("options"))
    if isinstance(opts.get("reserved_bits"), bool):  # YAML 1.1 reads a bare off/on as a boolean
        opts["reserved_bits"] = "warn" if opts["reserved_bits"] else "off"
    if "reserved_bits" in opts:
        v.choice("options.reserved_bits", opts["reserved_bits"], CHOICES["reserved_bits"])

    periphs = v.mapping("peripherals", spec.get("peripherals"))
    for name, ps in list(periphs.items()):
        where = f"peripherals.{name}"
        if ps is None:
            periphs[name] = ps = {}
        ps = v.mapping(where, ps)
        kind = str(ps.get("kind", "")).lower()
        kind = KIND_ALIASES.get(kind, kind)
        if not kind:
            # kind comes from the SVD group later; only check keys every kind shares
            known = set().union(*KIND_KEYS.values())
            v.keys(where, ps, known)
            continue
        if kind not in KIND_KEYS:
            if set(ps) - {"kind"}:
                v.err(where, f"kind {kind!r} only checks the clock gate; other keys are not used "
                             f"(rules exist for {', '.join(sorted(KIND_KEYS))})")
            continue
        v.keys(where, ps, KIND_KEYS[kind])
        for k in ("baud", "update_hz", "tolerance_pct"):
            if k in ps:
                v.number(f"{where}.{k}", ps[k])
        if kind == "usart":
            if "parity" in ps:
                v.choice(f"{where}.parity", str(ps["parity"]).lower(), CHOICES["parity"])
            if "stop_bits" in ps:
                v.choice(f"{where}.stop_bits", ps["stop_bits"], CHOICES["stop_bits"])
            if "data_bits" in ps and ps["data_bits"] not in (7, 8, 9):
                v.err(f"{where}.data_bits", f"must be 7, 8 or 9, got {ps['data_bits']!r}")
            if "irq" in ps:
                v.choice(f"{where}.irq", ps["irq"], CHOICES["irq_usart"])
            pins = v.mapping(f"{where}.pins", ps.get("pins"))
            for role, pspec in pins.items():
                v.pin_spec(f"{where}.pins.{role}", pspec, allow_pin_key=True)
        elif kind == "timer":
            if "direction" in ps:
                v.choice(f"{where}.direction", ps["direction"], CHOICES["direction"])
        elif kind == "gpio":
            pins = v.mapping(f"{where}.pins", ps.get("pins"))
            for pin, pspec in pins.items():
                v.pin_name(f"{where}.pins.{pin}", pin)
                v.pin_spec(f"{where}.pins.{pin}", pspec)

    pins = v.mapping("pins", spec.get("pins"))
    for pin, ps in pins.items():
        v.pin_name(f"pins.{pin}", pin)
        v.pin_spec(f"pins.{pin}", ps)

    regs = spec.get("registers")
    if regs is not None and not isinstance(regs, list):
        v.err("registers", "expected a list of {field: ..., equals: ...} items")
    for i, item in enumerate(regs or []):
        where = f"registers[{i}]"
        item = v.mapping(where, item)
        v.keys(where, item, ASSERT_KEYS)
        if not (item.get("field") or item.get("register")):
            v.err(where, "needs field: PERIPH.REG.FIELD or register: PERIPH.REG")
        tests = [k for k in ("equals", "in", "not") if k in item]
        if len(tests) != 1:
            v.err(where, "needs exactly one of equals:, in:, not:")
        for k in ("equals", "not", "mask"):
            if k in item and not _is_num(item[k]):
                v.err(f"{where}.{k}", f"expected a number, got {item[k]!r}")
        if "in" in item and not (isinstance(item["in"], list) and all(_is_num(x) for x in item["in"])):
            v.err(f"{where}.in", "expected a list of numbers")

    beh = v.mapping("behavior", spec.get("behavior"))
    for uart, wants in v.mapping("behavior.uart", beh.get("uart")).items():
        for j, w in enumerate([wants] if isinstance(wants, (str, dict)) else (wants or [])):
            if isinstance(w, dict):
                if set(w) != {"regex"}:
                    v.err(f"behavior.uart.{uart}[{j}]", "use a string or {regex: ...}")
                    continue
                try:
                    re.compile(w["regex"])
                except re.error as e:
                    v.err(f"behavior.uart.{uart}[{j}].regex", f"invalid regex: {e}")
    for pin, level in v.mapping("behavior.pins", beh.get("pins")).items():
        v.pin_name(f"behavior.pins.{pin}", pin)
        if not isinstance(level, bool):
            v.choice(f"behavior.pins.{pin}", level if isinstance(level, int) else str(level).lower(),
                     {"high", "low", "1", "0", "true", "false", 0, 1})

    if v.problems:
        raise SpecError(v.problems)
    return spec
