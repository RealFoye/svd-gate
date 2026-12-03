"""Replay a register trace into the final register state the hardware holds.

The point is that *how* firmware wrote a register should not matter, only
what the silicon ends up with. So the replayer understands the write
semantics that make different code equivalent:

* byte / half-word writes merge into their 32-bit register;
* ``modifiedWriteValues`` from the SVD (``oneToSet``, ``oneToClear``,
  ``oneToToggle``, ``zeroToClear``, ...);
* Cortex-M NVIC ``ISERn``/``ICERn`` pairs (set/clear enable);
* STM32-style GPIO ``BSRR`` (and ``BSRRL``/``BSRRH``, ``BRR``) acting on ``ODR``;
* read-only fields keep the value last observed by a read (or the reset value).

Registers that were never written hold their SVD reset value.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .svd import Device, Register
from .trace import Access

NVIC_ISER = 0xE000E100
NVIC_ICER = 0xE000E180
NVIC_SPAN = 0x40  # 16 registers: up to 496 IRQs (ARMv8-M)


@dataclass
class RegState:
    register: Register | None
    value: int
    written: bool = False
    writes: list[tuple[int, int | None, int]] = field(default_factory=list)  # (value, pc, seq)
    observed: int | None = None


class RegisterFile:
    def __init__(self, device: Device):
        self.device = device
        self.regs: dict[int, RegState] = {}
        self.unknown_writes: list[Access] = []
        self.seq = 0
        self.source = "trace"  # or "snapshot": values only, no write order

    # ------------------------------------------------------------ access
    def state(self, address: int) -> RegState:
        st = self.regs.get(address)
        if st is None:
            reg = self.device.register_at(address)
            st = RegState(register=reg, value=reg.reset_value if reg else 0)
            self.regs[address] = st
        return st

    def value(self, path_or_addr) -> int:
        addr = self._addr(path_or_addr)
        return self.state(addr).value

    def field(self, path: str) -> int:
        reg, fld = self.device.resolve(path)
        v = self.value(reg.address)
        return fld.get(v) if fld else v

    def written(self, path_or_addr) -> bool:
        return self.state(self._addr(path_or_addr)).written

    def last_writer(self, path_or_addr) -> int | None:
        w = self.state(self._addr(path_or_addr)).writes
        return w[-1][1] if w else None

    def write_seqs(self, path_or_addr) -> list[tuple[int, int]]:
        """[(value, seq)] for every write that hit the register, in order."""
        return [(v, q) for v, _, q in self.state(self._addr(path_or_addr)).writes]

    def _addr(self, path_or_addr) -> int:
        if isinstance(path_or_addr, int):
            return path_or_addr
        return self.device.register(path_or_addr).address

    def set(self, path_or_addr, value: int) -> None:
        """Force a value (snapshots)."""
        st = self.state(self._addr(path_or_addr))
        st.value = value
        st.written = True
        st.writes.append((value, None, self.seq))

    # ------------------------------------------------------------ replay
    def _chunks(self, a: Access) -> list[tuple[int, Register | None, int, int]]:
        """Split an access into per-register pieces: [(state key, register, mask, value)].

        Mask and value are relative to the register's bit 0. Most accesses hit one
        register; a word store across two 16-bit registers becomes two pieces. Bytes
        that land in padding next to a narrow register are dropped. An access that
        hits no register at all is kept against its aligned word, as before.
        """
        size = max(1, int(a.size))
        reg = self.device.register_at(a.address)
        if reg is not None:
            off = a.address - reg.address
            if off + size <= max(1, reg.size // 8):
                lane = off * 8
                mask = (((1 << (size * 8)) - 1) << lane) & ((1 << reg.size) - 1)
                return [(reg.address, reg, mask, (a.value << lane) & mask)]
        pieces: dict[int, list] = {}
        hit = False
        for i in range(size):
            addr = a.address + i
            r = self.device.register_at(addr)
            if r is None:
                continue
            hit = True
            lane = (addr - r.address) * 8
            piece = pieces.setdefault(r.address, [r, 0, 0])
            piece[1] |= 0xFF << lane
            piece[2] |= ((a.value >> (8 * i)) & 0xFF) << lane
        if hit:
            return [(addr, r, m, v) for addr, (r, m, v) in pieces.items()]
        word = a.address & ~3
        if self.device.register_at(word) is not None:
            return []  # padding bytes next to a narrow register
        lane = (a.address & 3) * 8
        mask = (((1 << (size * 8)) - 1) << lane) & 0xFFFFFFFF
        return [(word, None, mask, (a.value << lane) & mask)]

    def apply(self, a: Access) -> None:
        self.seq += 1
        if a.op == "R":
            for key, reg, mask, val in self._chunks(a):
                st = self.state(key)
                st.observed = ((st.observed or 0) & ~mask) | val
                if reg is not None:
                    ro = 0
                    for f in reg.real_fields:
                        if f.access == "read-only":
                            ro |= f.mask
                    ro &= mask
                    st.value = (st.value & ~ro) | (val & ro)
            return

        word = a.address & ~3
        lane = (a.address & 3) * 8
        size = max(1, int(a.size))
        word_mask = (((1 << (size * 8)) - 1) << lane) & 0xFFFFFFFF
        val32 = (a.value << lane) & word_mask

        # Cortex-M NVIC set/clear-enable pairs: architectural, so handled whether or not
        # the SVD describes the NVIC (most vendor SVDs do not)
        if NVIC_ICER <= word < NVIC_ICER + NVIC_SPAN:
            target = self.state(NVIC_ISER + (word - NVIC_ICER))
            target.value &= ~val32
            target.written = True
            target.writes.append((target.value, a.pc, self.seq))
            self.state(word).writes.append((val32, a.pc, self.seq))
            return
        if NVIC_ISER <= word < NVIC_ISER + NVIC_SPAN:
            st = self.state(word)
            st.value |= val32
            st.written = True
            st.writes.append((st.value, a.pc, self.seq))
            return

        # GPIO bit set/reset registers act on ODR
        wreg = self.device.register_at(word)
        if wreg is not None and wreg.address == word and self._gpio_bsrr(wreg, val32, word_mask, a.pc):
            return

        chunks = self._chunks(a)
        if len(chunks) == 1 and chunks[0][1] is None:
            self.unknown_writes.append(a)
        for key, reg, mask, val in chunks:
            st = self.state(key)
            if reg is None:
                st.value = (st.value & ~mask) | val
            else:
                st.value = self._write_fields(reg, st.value, mask, val)
            st.written = True
            st.writes.append((st.value, a.pc, self.seq))

    @staticmethod
    def _write_fields(reg: Register, old: int, lane_mask: int, val: int) -> int:
        """Apply a write of ``val`` (bits in ``lane_mask``) to a register holding ``old``."""
        new = old
        handled = 0
        for f in reg.real_fields:
            m = f.mask & lane_mask
            if not m:
                continue
            handled |= m
            if f.access == "read-only":
                continue
            mw = (f.modified_write or "").lower()
            w = val & m
            if mw == "onetoset":
                new |= w
            elif mw == "onetoclear":
                new &= ~w
            elif mw == "onetotoggle":
                new ^= w
            elif mw == "zerotoclear":
                new &= ~(m & ~val)
            elif mw == "zerotoset":
                new |= m & ~val
            elif mw == "zerototoggle":
                new ^= m & ~val
            elif mw == "clear":       # any write clears the field
                new &= ~m
            elif mw == "set":         # any write sets the field
                new |= m
            else:                     # plain write ("modify" or none)
                new = (new & ~m) | w
        rest = lane_mask & ~handled
        new = (new & ~rest) | (val & rest)
        return new & ((1 << reg.size) - 1)

    def _gpio_bsrr(self, reg: Register, val32: int, lane_mask: int, pc) -> bool:
        name = reg.name.upper()
        if name == "BSRRL" and lane_mask == 0xFFFF0000:
            name = "BSRRH"
        if name not in ("BSRR", "BSRRL", "BSRRH", "BRR"):
            return False
        periph = self.device.peripheral(reg.peripheral)
        if not periph.has_register("ODR"):
            return False
        odr = periph.register("ODR")
        st = self.state(odr.address)
        if name == "BRR":
            reset, setb = val32 & 0xFFFF, 0
        else:  # BSRR, or BSRRL/BSRRH halves of the same word (val32 is lane-shifted)
            setb, reset = val32 & 0xFFFF, (val32 >> 16) & 0xFFFF
        st.value = ((st.value & ~reset) | setb) & 0xFFFF  # set wins when both given
        st.written = True
        st.writes.append((st.value, pc, self.seq))
        bs = self.state(reg.address)
        bs.writes.append((val32, pc, self.seq))
        bs.written = True
        return True

    @classmethod
    def from_trace(cls, device: Device, accesses: list[Access]) -> RegisterFile:
        rf = cls(device)
        for a in accesses:
            rf.apply(a)
        return rf

    @classmethod
    def from_snapshot(cls, device: Device, values: dict[int, int]) -> RegisterFile:
        rf = cls(device)
        rf.source = "snapshot"
        for addr, v in values.items():
            rf.set(addr, v)
        return rf
