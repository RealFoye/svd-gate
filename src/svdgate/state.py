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
    def apply(self, a: Access) -> None:
        self.seq += 1
        reg_addr = a.address & ~3
        lane = (a.address & 3) * 8
        lane_mask = ((1 << (a.size * 8)) - 1) << lane if a.size < 4 else 0xFFFFFFFF
        val32 = (a.value << lane) & 0xFFFFFFFF if a.size < 4 else a.value & 0xFFFFFFFF

        if a.op == "R":
            st = self.state(reg_addr)
            st.observed = (st.observed or 0) & ~lane_mask | val32
            if st.register is not None:
                ro = 0
                for f in st.register.real_fields:
                    if f.access == "read-only":
                        ro |= f.mask
                ro &= lane_mask
                st.value = (st.value & ~ro) | (val32 & ro)
            return

        reg = self.device.register_at(reg_addr)
        if reg is None:
            self.unknown_writes.append(a)
            st = self.state(reg_addr)
            st.value = (st.value & ~lane_mask) | val32
            st.written = True
            st.writes.append((st.value, a.pc, self.seq))
            return

        # Cortex-M NVIC set/clear-enable pairs
        if NVIC_ICER <= reg_addr < NVIC_ICER + 0x20:
            target = self.state(NVIC_ISER + (reg_addr - NVIC_ICER))
            target.value &= ~val32
            target.written = True
            target.writes.append((target.value, a.pc, self.seq))
            self.state(reg_addr).writes.append((val32, a.pc, self.seq))
            return
        if NVIC_ISER <= reg_addr < NVIC_ISER + 0x20:
            st = self.state(reg_addr)
            st.value |= val32
            st.written = True
            st.writes.append((st.value, a.pc, self.seq))
            return

        # GPIO bit set/reset registers act on ODR
        if self._gpio_bsrr(reg, val32, lane_mask, a.pc):
            return

        st = self.state(reg_addr)
        new = st.value
        handled = 0
        for f in reg.real_fields:
            m = f.mask & lane_mask
            if not m:
                continue
            mw = (f.modified_write or "").lower()
            w = val32 & m
            if f.access == "read-only":
                handled |= m
                continue
            if mw == "onetoset":
                new |= w
            elif mw in ("onetoclear", "clear"):
                new &= ~w
            elif mw == "onetotoggle":
                new ^= w
            elif mw == "zerotoclear":
                new &= ~(m & ~val32)
            elif mw == "zerotoset":
                new |= (m & ~val32)
            else:
                new = (new & ~m) | w
            handled |= m
        rest = lane_mask & ~handled
        new = (new & ~rest) | (val32 & rest)
        st.value = new & 0xFFFFFFFF
        st.written = True
        st.writes.append((st.value, a.pc, self.seq))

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
    def from_trace(cls, device: Device, accesses: list[Access]) -> "RegisterFile":
        rf = cls(device)
        for a in accesses:
            rf.apply(a)
        return rf

    @classmethod
    def from_snapshot(cls, device: Device, values: dict[int, int]) -> "RegisterFile":
        rf = cls(device)
        for addr, v in values.items():
            rf.set(addr, v)
        return rf
