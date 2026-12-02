"""Register access traces.

A trace is a list of :class:`Access` records. Sources:

* Renode peripheral access logs (``sysbus LogAllPeripheralsAccess true``),
  resolved to absolute addresses with the platform's ``.repl`` file;
* JSON Lines (``{"op": "W", "addr": "0x40004408", "value": "0x8B", "size": 4}``),
  for QEMU plugins, instrumented host builds or anything else;
* register snapshots (``{"0x40004408": "0x8B", ...}`` or
  ``{"USART2.BRR": "0x8B"}``), e.g. dumped with GDB/OpenOCD from a real board.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

_SIZE = {"Byte": 1, "UInt16": 2, "UInt32": 4, "UInt64": 8, "DoubleWord": 4, "Word": 2,
         "QuadWord": 8}

_RENODE_RE = re.compile(
    r"(?P<dev>[\w.\-]+): \[cpu(?:[\w\-. ]*)?: (?P<pc>0x[0-9A-Fa-f]+)\] "
    r"(?P<op>Read|Write)(?P<size>UInt64|UInt32|UInt16|Byte|DoubleWord|QuadWord|Word) "
    r"(?:from|to) (?P<off>0x[0-9A-Fa-f]+)(?: \((?P<reg>[^)]*)\))?, (?:returned|value) (?P<val>0x[0-9A-Fa-f]+)")

_REPL_DEV_RE = re.compile(
    r"^(?P<name>[A-Za-z_][\w]*)\s*:\s*[\w.]+\s*@\s*(?:sysbus\s*)?(?:<\s*)?(?P<addr>0x[0-9A-Fa-f]+)")
_REPL_MULTI_RE = re.compile(r"sysbus\s+(?:<\s*)?(0x[0-9A-Fa-f]+)")
_REPL_USING_RE = re.compile(r'^using\s+"([^"]+)"')


@dataclass
class Access:
    op: str          # "R" or "W"
    address: int
    value: int
    size: int = 4
    pc: int | None = None
    source: str = ""  # device name / register label from the trace, for messages

    def to_json(self) -> dict:
        d = asdict(self)
        d["address"] = f"{self.address:#010x}"
        d["value"] = f"{self.value:#x}"
        if self.pc is not None:
            d["pc"] = f"{self.pc:#x}"
        return d


def parse_repl(path: str | Path, renode_root: str | Path | None = None, _seen=None) -> dict[str, int]:
    """Map device name -> base address from a Renode platform description.

    Follows ``using "..."`` includes (relative to the file, or to the Renode
    install for ``platforms/...`` paths). For devices registered at several
    addresses the first one wins.
    """
    path = Path(path)
    _seen = _seen or set()
    if path.resolve() in _seen:
        return {}
    _seen.add(path.resolve())
    out: dict[str, int] = {}
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].split("//")[0].rstrip()
        m = _REPL_USING_RE.match(line.strip())
        if m:
            inc = Path(m.group(1))
            cands = [path.parent / inc]
            if renode_root:
                cands.insert(0, Path(renode_root) / inc)
            for c in cands:
                if c.exists():
                    for k, v in parse_repl(c, renode_root, _seen).items():
                        out.setdefault(k, v)
                    break
            i += 1
            continue
        m = _REPL_DEV_RE.match(line)
        if m:
            out[m.group("name")] = int(m.group("addr"), 16)
        elif re.match(r"^[A-Za-z_]\w*\s*:\s*[\w.]+\s*@\s*\{", line):
            name = line.split(":")[0].strip()
            j = i + 1
            while j < len(lines) and "}" not in lines[j - 1]:
                mm = _REPL_MULTI_RE.search(lines[j])
                if mm:
                    out.setdefault(name, int(mm.group(1), 16))
                    break
                j += 1
        i += 1
    return out


def parse_renode_log(text: str, device_bases: dict[str, int]) -> list[Access]:
    """Parse Renode peripheral-access log lines into absolute accesses."""
    lower = {k.lower(): v for k, v in device_bases.items()}
    out: list[Access] = []
    unknown: set[str] = set()
    for line in text.splitlines():
        m = _RENODE_RE.search(line)
        if not m:
            continue
        dev = m.group("dev")
        key = dev.split(".")[-1].lower()
        base = lower.get(key)
        if base is None:
            unknown.add(dev)
            continue
        out.append(Access(op="R" if m.group("op") == "Read" else "W",
                          address=base + int(m.group("off"), 16),
                          value=int(m.group("val"), 16),
                          size=_SIZE.get(m.group("size"), 4),
                          pc=int(m.group("pc"), 16),
                          source=f"{dev}:{m.group('reg') or ''}"))
    return out


def load_jsonl(path: str | Path) -> list[Access]:
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        op = str(d.get("op", "W")).upper()[0]
        addr = d.get("addr", d.get("address"))
        out.append(Access(op=op, address=int(addr, 0) if isinstance(addr, str) else int(addr),
                          value=int(d["value"], 0) if isinstance(d["value"], str) else int(d["value"]),
                          size=int(d.get("size", 4)),
                          pc=(int(d["pc"], 0) if isinstance(d.get("pc"), str) else d.get("pc")),
                          source=d.get("source", "")))
    return out


def dump_jsonl(accesses: list[Access], path: str | Path) -> None:
    Path(path).write_text("".join(json.dumps(a.to_json()) + "\n" for a in accesses))


def load_snapshot(path: str | Path, device=None) -> dict[int, int]:
    """Load ``{address_or_PERIPH.REG: value}`` JSON/YAML into address -> value."""
    p = Path(path)
    if p.suffix in (".yaml", ".yml"):
        import yaml
        raw = yaml.safe_load(p.read_text())
    else:
        raw = json.loads(p.read_text())
    out: dict[int, int] = {}
    for k, v in raw.items():
        val = int(v, 0) if isinstance(v, str) else int(v)
        if isinstance(k, int) or "." not in str(k):
            out[int(str(k), 16) if not isinstance(k, int) else k] = val
        else:
            if device is None:
                raise ValueError(f"snapshot key {k!r} needs an SVD to resolve")
            out[device.register(k).address] = val
    return out
