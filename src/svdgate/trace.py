"""Register access traces.

A trace is a list of :class:`Access` records. Sources:

* Renode peripheral access logs (``sysbus LogAllPeripheralsAccess true``),
  resolved to absolute addresses with the platform's ``.repl`` file;
* QEMU logs of the ``memory_region_ops_read``/``memory_region_ops_write`` trace
  events (``-d trace:memory_region_ops_read,trace:memory_region_ops_write -D FILE``);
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
    lines = [ln.split("//")[0].rstrip() for ln in path.read_text().splitlines()]
    i = 0
    while i < len(lines):
        line = lines[i]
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
            # multi-registration block: the first "sysbus 0x..." inside the braces, which may
            # open and close on this line or span the following ones
            name = line.split(":")[0].strip()
            block = line.split("{", 1)[1]
            j = i
            while "}" not in block and j + 1 < len(lines):
                j += 1
                block += "\n" + lines[j]
            mm = _REPL_MULTI_RE.search(block.split("}")[0] if "}" in block else block)
            if mm:
                out.setdefault(name, int(mm.group(1), 16))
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


# QEMU "log" trace backend lines for the MMIO dispatch events (system/trace-events):
#   memory_region_ops_write cpu 0 mr 0x55d0c8a3e2f0 addr 0x40004408 value 0x16d size 4 name 'stm32f2xx-usart'
# QEMU <= 5.2, and 6.0+ with "-msg timestamp=on", prefix each line with "PID@SEC.USEC:". "name"
# exists since 6.1. QEMU 2.6-2.9 print addr/value with %#, so zero is "0" rather than "0x0".
# QEMU <= 2.5 has no "cpu" field and logs addr as the offset inside the memory region.
_QEMU_RE = re.compile(
    r"\bmemory_region_ops_(?P<op>read|write) (?:cpu (?P<cpu>-?\d+) )?mr (?P<mr>\S+) "
    r"addr (?P<addr>(?:0x)?[0-9A-Fa-f]+) value (?P<val>(?:0x)?[0-9A-Fa-f]+) size (?P<size>\d+)"
    r"(?: name '(?P<name>.*)')?")


def parse_qemu_log(text: str, region_bases: dict[str, int] | None = None) -> list[Access]:
    """Parse QEMU ``memory_region_ops_read``/``_write`` trace lines into accesses.

    QEMU 2.6 and later log the address the access hit, so no other input is needed. QEMU
    2.5 and earlier log the offset inside the memory region instead; for those logs give
    ``region_bases``, the base address of each region keyed by its ``mr`` pointer as the log
    prints it. Other lines (``-d unimp``, ``guest_errors``, other trace events) are skipped,
    and so are accesses to the Cortex-M bit-band alias region, which QEMU forwards as a read
    and a write of the target register that the log also holds. QEMU does not log the PC.
    """
    bases = {k.lower(): v for k, v in (region_bases or {}).items()}
    out: list[Access] = []
    missing: dict[str, list[int]] = {}
    for line in text.splitlines():
        m = _QEMU_RE.search(line)
        if not m:
            continue
        name = m.group("name")
        if name == "bitband":
            continue
        mr = m.group("mr")
        addr = int(m.group("addr"), 16)
        if m.group("cpu") is None:  # QEMU <= 2.5: offset inside the region
            base = bases.get(mr.lower())
            if base is None:
                missing.setdefault(mr, []).append(addr)
                continue
            addr += base
        out.append(Access(op="R" if m.group("op") == "read" else "W", address=addr,
                          value=int(m.group("val"), 16), size=int(m.group("size")),
                          source=name if name is not None else f"mr {mr}"))
    if missing:
        seen = ", ".join(f"{mr} (offsets {min(o):#x}-{max(o):#x})" for mr, o in missing.items())
        raise ValueError("this QEMU log (QEMU 2.5 or older) has offsets inside each memory region, not "
                         f"addresses; give each region's base (--qemu-base MR=ADDRESS): {seen}")
    return out


def _num(v) -> int:
    return int(v, 0) if isinstance(v, str) else int(v)


def load_jsonl(path: str | Path) -> list[Access]:
    out = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            d = json.loads(line)
            op = str(d.get("op", "W")).upper()[:1]
            if op not in ("R", "W"):
                raise ValueError(f"op must be R or W, got {d.get('op')!r}")
            addr = d.get("addr", d.get("address"))
            if addr is None or "value" not in d:
                raise ValueError("needs address (or addr) and value")
            out.append(Access(op=op, address=_num(addr), value=_num(d["value"]), size=int(d.get("size", 4)),
                              pc=None if d.get("pc") is None else _num(d["pc"]),
                              source=str(d.get("source", ""))))
        except (ValueError, TypeError, AttributeError) as e:
            raise ValueError(f"{path}:{n}: bad trace line ({e}): {line[:120]}") from None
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
    if not isinstance(raw, dict):
        raise ValueError(f"{p}: a snapshot is a mapping of address or PERIPH.REG to value")
    out: dict[int, int] = {}
    for k, v in raw.items():
        val = _num(v)
        if isinstance(k, int):
            k_addr = k
        elif "." in str(k):
            if device is None:
                raise ValueError(f"snapshot key {k!r} needs an SVD to resolve")
            k_addr = device.register(str(k)).address
        else:
            k_addr = _snapshot_address(str(k))
        out[k_addr] = val
    return out


def _snapshot_address(key: str) -> int:
    """``0x40004408`` and bare hex (``40004408``) are hex. A bare run of 9+ decimal digits is
    an integer key as ``json.dumps`` writes it (``1073759240``): as hex it would not fit 32 bits."""
    t = key.strip().lower()
    try:
        if t.startswith("0x"):
            return int(t, 16)
        if t.isdigit() and len(t) > 8:
            return int(t, 10)
        return int(t, 16)
    except ValueError:
        raise ValueError(f"snapshot key {key!r} is neither an address nor PERIPH.REG") from None
