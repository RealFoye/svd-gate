"""CMSIS-SVD loader.

Only the parts svd-gate needs: peripherals (with ``derivedFrom``), registers
(with ``dim`` arrays and clusters flattened), fields, enumerated values, access
and ``modifiedWriteValues``. Vendor files are messy, so it also:

* accepts ``0x``/``0X``/``#``-binary/decimal numbers,
* accepts ``bitOffset/bitWidth``, ``lsb/msb`` and ``bitRange`` field forms,
* adds *merged* aliases for fields that vendors split into single bits
  (``PLLN0`` .. ``PLLN8`` -> ``PLLN``), so rules can use the reference-manual
  name whatever the SVD does.
"""
from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path


def parse_int(text: str | None, default: int | None = None) -> int | None:
    if text is None:
        return default
    t = text.strip().lower().replace("_", "")
    if not t:
        return default
    if t.startswith("#"):
        return int(t[1:].replace("x", "0"), 2)
    if t.startswith("0b"):
        return int(t[2:].replace("x", "0"), 2)
    try:
        return int(t, 0)
    except ValueError:
        return int(t, 10)  # vendor files sometimes write "00000010"


@dataclass
class Field:
    name: str
    lsb: int
    width: int
    access: str | None = None
    description: str = ""
    enums: dict[int, str] = field(default_factory=dict)
    modified_write: str | None = None
    synthetic: bool = False  # merged alias, e.g. PLLN from PLLN0..8
    parts: tuple[str, ...] = ()

    @property
    def msb(self) -> int:
        return self.lsb + self.width - 1

    @property
    def mask(self) -> int:
        return ((1 << self.width) - 1) << self.lsb

    def get(self, value: int) -> int:
        return (value >> self.lsb) & ((1 << self.width) - 1)

    def put(self, value: int, fv: int) -> int:
        return (value & ~self.mask) | ((fv << self.lsb) & self.mask)

    def describe(self, fv: int) -> str:
        e = self.enums.get(fv)
        return f"{fv:#x} ({e})" if e else (str(fv) if self.width == 1 else f"{fv:#x}")


@dataclass
class Register:
    name: str
    offset: int
    size: int = 32
    reset_value: int = 0
    reset_mask: int = 0xFFFFFFFF
    access: str | None = None
    description: str = ""
    fields: list[Field] = field(default_factory=list)
    peripheral: str = ""
    address: int = 0

    @cached_property
    def by_name(self) -> dict[str, Field]:
        return {f.name.upper(): f for f in self.fields}

    def field(self, name: str) -> Field:
        try:
            return self.by_name[name.upper()]
        except KeyError:
            raise KeyError(f"{self.peripheral}.{self.name} has no field {name!r}") from None

    def has_field(self, name: str) -> bool:
        return name.upper() in self.by_name

    @property
    def real_fields(self) -> list[Field]:
        return [f for f in self.fields if not f.synthetic]

    @property
    def defined_mask(self) -> int:
        m = 0
        for f in self.real_fields:
            m |= f.mask
        return m

    @property
    def reserved_mask(self) -> int:
        full = (1 << self.size) - 1
        return full & ~self.defined_mask if self.fields else 0

    def decode(self, value: int) -> list[tuple[Field, int]]:
        """Fields to show for a value: merged aliases replace their parts
        unless the parts are per-pin bits (16 or 32 of them)."""
        collapsed: set[str] = set()
        out: list[tuple[Field, int]] = []
        for f in self.fields:
            if f.synthetic and len(f.parts) not in (16, 32):
                collapsed.update(p.upper() for p in f.parts)
        for f in sorted(self.fields, key=lambda x: -x.lsb):
            if f.synthetic and len(f.parts) in (16, 32):
                continue
            if f.name.upper() in collapsed:
                continue
            out.append((f, f.get(value)))
        return out

    def qualname(self) -> str:
        return f"{self.peripheral}.{self.name}"


@dataclass
class Peripheral:
    name: str
    base: int
    group: str = ""
    description: str = ""
    registers: list[Register] = field(default_factory=list)
    interrupts: dict[str, int] = field(default_factory=dict)
    derived_from: str | None = None

    @cached_property
    def by_name(self) -> dict[str, Register]:
        return {r.name.upper(): r for r in self.registers}

    def register(self, name: str) -> Register:
        try:
            return self.by_name[name.upper()]
        except KeyError:
            raise KeyError(f"{self.name} has no register {name!r}") from None

    def has_register(self, name: str) -> bool:
        return name.upper() in self.by_name

    @property
    def kind(self) -> str:
        """Best-effort peripheral class: group name, else the name without digits."""
        g = (self.group or "").upper()
        return g or re.sub(r"\d+$", "", self.name.upper())


class Device:
    def __init__(self, name: str, peripherals: list[Peripheral], width: int = 32):
        self.name = name
        self.width = width
        self.peripherals = {p.name.upper(): p for p in peripherals}
        self._by_addr: dict[int, Register] = {}
        for p in peripherals:
            for r in p.registers:
                self._by_addr.setdefault(r.address, r)

    def __repr__(self) -> str:
        return f"<Device {self.name}: {len(self.peripherals)} peripherals>"

    def peripheral(self, name: str) -> Peripheral:
        try:
            return self.peripherals[name.upper()]
        except KeyError:
            raise KeyError(f"device {self.name} has no peripheral {name!r}") from None

    def has_peripheral(self, name: str) -> bool:
        return name.upper() in self.peripherals

    def register(self, path: str) -> Register:
        """``"USART2.CR1"`` -> Register."""
        p, _, r = path.partition(".")
        return self.peripheral(p).register(r)

    def resolve(self, path: str) -> tuple[Register, Field | None]:
        """``"USART2.CR1.UE"`` -> (Register, Field); ``"USART2.BRR"`` -> (Register, None)."""
        parts = path.split(".")
        if len(parts) == 2:
            return self.register(path), None
        if len(parts) == 3:
            reg = self.register(".".join(parts[:2]))
            return reg, reg.field(parts[2])
        raise ValueError(f"expected PERIPH.REG or PERIPH.REG.FIELD, got {path!r}")

    def register_at(self, address: int) -> Register | None:
        r = self._by_addr.get(address)
        if r is not None:
            return r
        aligned = address & ~3
        return self._by_addr.get(aligned)

    def interrupt(self, name: str) -> int | None:
        for p in self.peripherals.values():
            if name.upper() in {k.upper(): v for k, v in p.interrupts.items()}:
                return {k.upper(): v for k, v in p.interrupts.items()}[name.upper()]
        return None

    def interrupts_of(self, periph: str) -> dict[str, int]:
        return dict(self.peripheral(periph).interrupts)

    def all_registers(self):
        for p in self.peripherals.values():
            yield from p.registers


# ---------------------------------------------------------------- parsing

def _text(el: ET.Element | None, tag: str) -> str | None:
    if el is None:
        return None
    child = el.find(tag)
    return child.text.strip() if child is not None and child.text else None


def _field_range(fe: ET.Element) -> tuple[int, int]:
    off = parse_int(_text(fe, "bitOffset"))
    if off is not None:
        return off, parse_int(_text(fe, "bitWidth"), 1)
    lsb = parse_int(_text(fe, "lsb"))
    if lsb is not None:
        return lsb, parse_int(_text(fe, "msb")) - lsb + 1
    br = _text(fe, "bitRange")
    if br:
        m = re.match(r"\[(\d+):(\d+)\]", br)
        if m:
            msb, lsb = int(m.group(1)), int(m.group(2))
            return lsb, msb - lsb + 1
    raise ValueError(f"field {_text(fe, 'name')} has no bit range")


def _expand_dim(el: ET.Element) -> list[tuple[str, int]]:
    """Return [(name, extra_offset)] for a possibly dim'ed element."""
    name = _text(el, "name") or "?"
    dim = parse_int(_text(el, "dim"))
    if not dim:
        return [(name, 0)]
    inc = parse_int(_text(el, "dimIncrement"), 0)
    idx_txt = _text(el, "dimIndex")
    if idx_txt:
        if "-" in idx_txt and "," not in idx_txt:
            a, b = idx_txt.split("-")
            if a.isdigit():
                idx = [str(i) for i in range(int(a), int(b) + 1)]
            else:
                idx = [chr(c) for c in range(ord(a), ord(b) + 1)]
        else:
            idx = [s.strip() for s in idx_txt.split(",")]
    else:
        idx = [str(i) for i in range(dim)]
    out = []
    for i, ix in enumerate(idx[:dim]):
        n = name.replace("[%s]", ix).replace("%s", ix)
        out.append((n, i * inc))
    return out


def _parse_fields(re_el: ET.Element, reg_access: str | None) -> list[Field]:
    out: list[Field] = []
    fs = re_el.find("fields")
    if fs is None:
        return out
    for fe in fs.findall("field"):
        lsb, width = _field_range(fe)
        enums: dict[int, str] = {}
        for ev in fe.findall("enumeratedValues/enumeratedValue"):
            v = _text(ev, "value")
            n = _text(ev, "name")
            if v is None or n is None or "x" in v.lower().replace("0x", ""):
                continue
            try:
                enums[parse_int(v)] = n
            except ValueError:
                continue
        for n, extra in _expand_dim(fe):
            out.append(Field(name=n, lsb=lsb + extra, width=width,
                             access=_text(fe, "access") or reg_access,
                             description=(_text(fe, "description") or "").strip(),
                             enums=enums, modified_write=_text(fe, "modifiedWriteValues")))
    return out


def _add_merged_aliases(fields: list[Field]) -> list[Field]:
    names = {f.name.upper() for f in fields}
    groups: dict[str, list[tuple[int, Field]]] = {}
    for f in fields:
        m = re.match(r"^(.*?[A-Za-z_])(\d+)$", f.name)
        if m and f.width == 1:
            groups.setdefault(m.group(1), []).append((int(m.group(2)), f))
    extra = []
    for prefix, items in groups.items():
        if prefix.upper() in names or len(items) < 2:
            continue
        items.sort()
        idxs = [i for i, _ in items]
        if idxs != list(range(idxs[0], idxs[0] + len(idxs))) or idxs[0] != 0:
            continue
        lsb0 = items[0][1].lsb
        if any(f.lsb != lsb0 + i for i, f in items):
            continue
        extra.append(Field(name=prefix, lsb=lsb0, width=len(items), access=items[0][1].access,
                           description=f"merged from {items[0][1].name}..{items[-1][1].name}",
                           synthetic=True, parts=tuple(f.name for _, f in items)))
    return fields + extra


def _parse_registers(container: ET.Element, base_offset: int, defaults: dict, periph: str) -> list[Register]:
    regs: list[Register] = []
    for child in list(container):
        tag = child.tag
        if tag == "cluster":
            c_off = parse_int(_text(child, "addressOffset"), 0)
            for cname, extra in _expand_dim(child):
                sub = _parse_registers(child, base_offset + c_off + extra, defaults, periph)
                for r in sub:
                    r.name = f"{cname}_{r.name}" if cname else r.name
                regs.extend(sub)
        elif tag == "register":
            off = parse_int(_text(child, "addressOffset"), 0)
            size = parse_int(_text(child, "size"), defaults["size"])
            reset = parse_int(_text(child, "resetValue"), defaults["reset"])
            rmask = parse_int(_text(child, "resetMask"), defaults["mask"])
            access = _text(child, "access") or defaults["access"]
            fields = _add_merged_aliases(_parse_fields(child, access))
            for name, extra in _expand_dim(child):
                regs.append(Register(name=name, offset=base_offset + off + extra, size=size,
                                     reset_value=reset & rmask, reset_mask=rmask, access=access,
                                     description=(_text(child, "description") or "").strip(),
                                     fields=copy.deepcopy(fields), peripheral=periph))
    return regs


def load_svd(path: str | Path) -> Device:
    root = ET.parse(str(path)).getroot()
    # strip namespaces
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    dev_defaults = {
        "size": parse_int(_text(root, "size"), 32),
        "reset": parse_int(_text(root, "resetValue"), 0),
        "mask": parse_int(_text(root, "resetMask"), 0xFFFFFFFF),
        "access": _text(root, "access"),
    }
    raw = {}
    for pe in root.findall("peripherals/peripheral"):
        raw[_text(pe, "name")] = pe

    built: dict[str, Peripheral] = {}

    def build(name: str, stack=()) -> Peripheral:
        if name in built:
            return built[name]
        pe = raw[name]
        derived = pe.get("derivedFrom")
        base = parse_int(_text(pe, "baseAddress"), 0)
        defaults = dict(dev_defaults)
        defaults["size"] = parse_int(_text(pe, "size"), defaults["size"])
        defaults["reset"] = parse_int(_text(pe, "resetValue"), defaults["reset"])
        defaults["mask"] = parse_int(_text(pe, "resetMask"), defaults["mask"])
        defaults["access"] = _text(pe, "access") or defaults["access"]
        regs_el = pe.find("registers")
        if regs_el is not None and len(regs_el):
            regs = _parse_registers(regs_el, 0, defaults, name)
        elif derived and derived in raw and derived not in stack:
            parent = build(derived, stack + (name,))
            regs = copy.deepcopy(parent.registers)
            for r in regs:
                r.peripheral = name
        else:
            regs = []
        group = _text(pe, "groupName")
        if not group and derived and derived in raw:
            group = _text(raw[derived], "groupName")
        irqs = {}
        for ie in pe.findall("interrupt"):
            n, v = _text(ie, "name"), parse_int(_text(ie, "value"))
            if n is not None and v is not None:
                irqs[n] = v
        for r in regs:
            r.address = base + r.offset
        p = Peripheral(name=name, base=base, group=group or "", registers=regs, interrupts=irqs,
                       description=(_text(pe, "description") or "").strip(), derived_from=derived)
        built[name] = p
        return p

    periphs = [build(n) for n in raw]
    return Device(_text(root, "name") or Path(path).stem, periphs, dev_defaults["size"])


def bundled_svd(name: str = "STM32F407-core") -> Path:
    p = Path(__file__).parent / "data" / f"{name}.svd"
    if not p.exists():
        raise FileNotFoundError(p)
    return p
