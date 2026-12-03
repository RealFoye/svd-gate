"""Spec -> register checks.

A spec says what the hardware should be doing ("USART2 at 115200 8N1 on PA2",
"TIM2 updating at 1 kHz with its interrupt on"). The rules turn that into
field-level expectations, using the clock tree the firmware actually set up,
and compare them with the replayed register state.

Rule families implemented here: STM32 USART (v1: F1/F2/F4 ``SR/BRR/CR1``;
v2: F0/F3/F7/L4/G0/G4/H7 ``ISR/BRR/CR1``), STM32 general/basic timers, STM32
GPIO (``MODER`` style), peripheral clock/reset gating via RCC, NVIC enables,
reserved bits, and raw field assertions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .findings import FAIL, PASS, WARN, Finding, Report
from .state import RegisterFile
from .svd import Device, Field, Register

NVIC_ISER = 0xE000E100
STATUS_LIKE = {"SR", "ISR", "ICR", "IFCR", "LIFCR", "HIFCR", "EGR", "DR", "TDR", "RDR", "CNT", "SWIER", "PR",
               "ISER0", "ISER1", "ISER2", "ICER0", "ICER1", "ICER2"}
# STM32 timers with a 32-bit counter (TIM23/24 are H7's). Only consulted when the SVD splits ARR
# into ARR_H/ARR_L, which ST's F2/F4 SVDs do for every timer, 16-bit TIM3/TIM4 included.
TIMER_32BIT = {"TIM2", "TIM5", "TIM23", "TIM24"}


def mhz(hz: float) -> str:
    return f"{hz / 1e6:.6g} MHz"


@dataclass
class ClockInfo:
    """Minimal interface the rules need from a family clock model."""
    tree: object | None
    overrides: dict

    def bus(self, bus: str, timer: bool = False) -> float | None:
        b = _bus_name(bus)
        if timer:
            tkey = {"APB1": "tim_apb1_hz", "APB2": "tim_apb2_hz", "APB": "tim_apb1_hz"}.get(b)
            if tkey and tkey in self.overrides:
                return float(self.overrides[tkey])
        if self.tree is not None:
            try:
                return self.tree.bus_clock(b, timer)
            except ValueError:
                pass
        key = {"APB1": "pclk1_hz", "APB2": "pclk2_hz", "APB": "pclk1_hz"}.get(b, "hclk_hz")
        if key not in self.overrides:
            return None
        f = float(self.overrides[key])
        if timer and b.startswith("APB"):
            # STM32 rule: timers on an APB bus run at 2x PCLK unless the APB prescaler is 1
            hclk = self.overrides.get("hclk_hz", self.overrides.get("sysclk_hz"))
            if hclk is not None and f < float(hclk) * 0.9999:
                return 2 * f
        return f


# ------------------------------------------------------------------ helpers

def _bus_name(bus: str) -> str:
    """Normalise an RCC enable-register prefix to a bus: APB1ENR1 -> APB1, APB1LENR -> APB1,
    APBENR2 (G0) -> APB, IOPENR -> AHB, AHB2ENR -> AHB2."""
    b = (bus or "").upper()
    m = re.match(r"^(AHB|APB)(\d?)", b)
    if m:
        return m.group(1) + m.group(2)
    return "AHB"


_ENR_RE = re.compile(r"^(?P<bus>[A-Z0-9]*?)_?ENR(?P<n>\d?)$")


def rcc_gate(dev: Device, periph: str) -> tuple[str, str, str] | None:
    """Find (bus, enable 'RCC.xENR.FIELD', reset 'RCC.xRSTR.FIELD' or '') for a peripheral.

    Handles F1/F4 (``APB1ENR``), L4/G4/L5 (``APB1ENR1``), G0/C0 (``APBENR1``, ``IOPENR``)
    and H7 (``APB1LENR``) register names; low-power/sleep-mode copies are skipped.
    """
    if not dev.has_peripheral("RCC"):
        return None
    rcc = dev.peripheral("RCC")
    want = f"{periph.upper()}EN"
    alts = [want]
    m = re.match(r"^GPIO([A-Z])$", periph.upper())
    if m:
        alts += [f"IOP{m.group(1)}EN", f"GPIO{m.group(1)}EN"]  # F1/G0 style IOPAEN
    for reg in rcc.registers:
        n = reg.name.upper()
        mm = _ENR_RE.match(n)
        if not mm or "LP" in n or "SMEN" in n:
            continue
        for a in alts:
            if reg.has_field(a):
                bus = _bus_name(mm.group("bus") or "AHB")
                rst = ""
                for rreg in (f"{mm.group('bus')}RSTR{mm.group('n')}", f"{mm.group('bus')}_RSTR{mm.group('n')}"):
                    if rcc.has_register(rreg):
                        rf = _reset_bit(rcc.register(rreg), a, reg.field(a))
                        if rf:
                            rst = f"RCC.{rreg}.{rf}"
                        break
                return bus, f"RCC.{reg.name}.{a}", rst
    return None


def _reset_bit(rstr: Register, en_name: str, en: Field) -> str | None:
    """The reset bit that goes with an enable bit: ``USART2EN`` -> ``USART2RST``. ST's F4 SVDs
    spell the USART2/3 reset bits ``UART2RST``/``UART3RST``, so try both spellings, then the
    one-bit ``...RST`` field at the enable bit's position (STM32 RSTR/ENR pairs share a layout)."""
    base = en_name[:-2].upper()
    for n in dict.fromkeys((base, base.replace("USART", "UART"), base.replace("UART", "USART"))):
        if rstr.has_field(n + "RST"):
            return rstr.field(n + "RST").name
    same = [f for f in rstr.real_fields if f.lsb == en.lsb and f.width == 1 and f.name.upper().endswith("RST")]
    return same[0].name if len(same) == 1 else None


def _stem(name: str) -> str:
    """``TIM1_UP_TIM10`` -> ``TIM``, ``OTG_FS_WKUP`` -> ``OTG``, ``USART2`` -> ``USART``."""
    return re.split(r"[_\d]", name.upper(), maxsplit=1)[0]


def find_irq(dev: Device, periph: str, prefer: tuple[str, ...] = ()) -> tuple[str, int] | None:
    """The interrupt line for a peripheral: any interrupt whose name has the peripheral as a
    token (``TIM2``; ``TIM1_UP_TIM10`` serves TIM10), wherever the SVD lists it, else the
    peripheral's own ``<interrupt>``s (``ADC`` for ADC1) that are not named after a different
    peripheral. ST's F401/F411 SVDs list interrupts under the wrong peripheral (TIM2's own is
    SPI3, USART1's is OTG_FS_WKUP; TIM2's sits under GPIOA): no answer beats a wrong one.
    ``prefer`` picks among several: ``("UP",)`` gives a timer's update vector."""
    pu = periph.upper()
    cands = {k: v for k, v in dev.all_interrupts().items() if pu in k.upper().split("_")}
    if not cands and dev.has_peripheral(periph):
        others = {_stem(p) for p in dev.peripherals} - {_stem(pu)}
        cands = {k: v for k, v in dev.interrupts_of(periph).items() if _stem(k) not in others}
    if not cands:
        return None
    for pref in prefer:
        for k, v in cands.items():
            if pref in k.upper().split("_"):
                return k, v
    for k, v in cands.items():
        if k.upper() == pu:
            return k, v
    k = next(iter(cands))
    return k, cands[k]


def counter_bits(dev: Device, timer: str) -> int:
    """Width of a timer's auto-reload register: the ARR field, or, when the SVD splits it into
    ARR_H/ARR_L (and so cannot tell 16- from 32-bit timers), 32 for TIMER_32BIT and 16 otherwise."""
    reg = dev.register(f"{timer}.ARR")
    if reg.has_field("ARR_H") and reg.has_field("ARR_L"):
        return 32 if timer.upper() in TIMER_32BIT else 16
    return reg.defined_mask.bit_length() or 16


def _int(v) -> int:
    """YAML gives ints for 0x10, but '0x10' (quoted) arrives as a string."""
    if isinstance(v, bool):
        return int(v)
    return int(v, 0) if isinstance(v, str) else int(v)


def _choice(value, mapping: dict, what: str):
    try:
        return mapping[value]
    except (KeyError, TypeError):
        opts = ", ".join(str(k) for k in mapping if isinstance(k, str))
        raise ValueError(f"{what}: {value!r} is not one of {opts}") from None


def parse_pin(pin: str) -> tuple[str, int]:
    m = re.match(r"^P([A-K])(\d{1,2})$", pin.strip().upper())
    if not m:
        raise ValueError(f"bad pin name {pin!r}; use e.g. PA2")
    return m.group(1), int(m.group(2))


def pct(a: float, b: float) -> float:
    return (a - b) / b * 100.0


class Checker:
    def __init__(self, dev: Device, rf: RegisterFile, clocks: ClockInfo, report: Report):
        self.dev, self.rf, self.clocks, self.r = dev, rf, clocks, report

    # generic field expectation
    def expect(self, path: str, want, check: str, why: str, fix: str | None = None, status_if_bad=FAIL):
        reg, fld = self.dev.resolve(path)
        actual = self.rf.field(path)
        ok = actual in want if isinstance(want, (set, tuple, list)) else actual == want
        if fld is not None:
            many = isinstance(want, (set, tuple, list))
            exp_s = "/".join(fld.describe(w) for w in want) if many else fld.describe(want)
            act_s = fld.describe(actual)
        else:
            exp_s, act_s = f"{want:#x}", f"{actual:#x}"
        if fix is None and fld is not None and not isinstance(want, (set, tuple, list)):
            newv = fld.put(self.rf.value(reg.address), want)
            fix = f"{reg.peripheral}_{reg.name}: set {fld.name}={fld.describe(want)} (register becomes {newv:#010x})"
        return self.r.add(Finding(PASS if ok else status_if_bad, check, path, why, exp_s, act_s,
                                  None if ok else fix, None if ok else self.rf.last_writer(reg.address)))

    def gate_clock(self, periph: str, check_prefix: str) -> str | None:
        g = rcc_gate(self.dev, periph)
        if g is None:
            self.r.add(Finding(WARN, f"{check_prefix}.clock", periph,
                               "no RCC enable bit found in the SVD; clock gating not checked"))
            return None
        bus, en, rst = g
        self.expect(en, 1, f"{check_prefix}.clock",
                    f"{periph} clock enabled in RCC (simulators run the peripheral without it; silicon does not)")
        if rst:
            self.expect(rst, 0, f"{check_prefix}.reset", f"{periph} released from reset")
        return bus

    def nvic_for(self, periph: str, check: str, what: str, prefer: tuple[str, ...] = ()):
        found = find_irq(self.dev, periph, prefer)
        if found is None:
            self.r.add(Finding(WARN, check, periph, f"no interrupt for {periph} in the SVD; NVIC enable not checked"))
            return
        self.nvic(found[1], check, f"{what} ({found[0]})")

    def _field_or(self, path: str, default: int = 0) -> int:
        try:
            return self.rf.field(path)
        except KeyError:
            return default

    def nvic(self, irq: int, check: str, what: str):
        addr = NVIC_ISER + 4 * (irq // 32)
        bit = irq % 32
        val = self.rf.value(addr)
        ok = bool(val >> bit & 1)
        self.r.add(Finding(PASS if ok else FAIL, check, f"NVIC.ISER{irq // 32}",
                           f"{what} (IRQ {irq}) enabled in NVIC", f"bit {bit}=1", f"bit {bit}={val >> bit & 1}",
                           None if ok else f"NVIC_EnableIRQ({irq}) or write 1<<{bit} to NVIC_ISER{irq // 32}"))

    # ------------------------------------------------------------ GPIO
    def pin(self, pin: str, spec: dict, check: str = "gpio"):
        port, n = parse_pin(pin)
        periph = f"GPIO{port}"
        if not self.dev.has_peripheral(periph):
            self.r.add(Finding(FAIL, check, pin, f"{periph} not in the SVD"))
            return
        p = self.dev.peripheral(periph)
        self.gate_clock(periph, check)
        modes = {"input": 0, "output": 1, "af": 2, "alternate": 2, "analog": 3}
        mode = spec.get("mode")
        if "af" in spec and mode is None:
            mode = "af"
        if mode is not None:
            self._pinfield(p, "MODER", n, 2, _choice(mode, modes, f"{pin} mode"), check, pin,
                           f"{pin} mode {mode}", ["input", "output", "af", "analog"])
        if mode in ("af", "alternate") and "af" in spec:
            reg = "AFRL" if n < 8 else "AFRH"
            if not p.has_register(reg):
                reg = "AFR" + ("L" if n < 8 else "H")
            self._pinfield(p, reg, n % 8, 4, _int(spec["af"]), check, pin, f"{pin} alternate function AF{spec['af']}")
        if "otype" in spec:
            v = _choice(spec["otype"], {"push-pull": 0, "pp": 0, "open-drain": 1, "od": 1}, f"{pin} otype")
            self._pinfield(p, "OTYPER", n, 1, v, check, pin, f"{pin} output type {spec['otype']}",
                           ["push-pull", "open-drain"])
        if "pull" in spec:
            v = _choice(spec["pull"], {"none": 0, "up": 1, "down": 2}, f"{pin} pull")
            self._pinfield(p, "PUPDR", n, 2, v, check, pin, f"{pin} pull {spec['pull']}",
                           ["none", "up", "down", "reserved"])
        if "speed" in spec:
            v = _choice(spec["speed"], {"low": 0, "medium": 1, "high": 2, "very-high": 3, "very_high": 3},
                        f"{pin} speed")
            self._pinfield(p, "OSPEEDR", n, 2, v, check, pin, f"{pin} speed {spec['speed']}",
                           ["low", "medium", "high", "very-high"])
        if "level" in spec:
            v = _choice(spec["level"], {"high": 1, "low": 0, 1: 1, 0: 0}, f"{pin} level")
            self._pinfield(p, "ODR", n, 1, v, check, pin, f"{pin} driven {'high' if v else 'low'}", ["low", "high"],
                           fix=f"write 1<<{n + (0 if v else 16)} to GPIO{port}_BSRR")

    def _pinfield(self, p, regname, idx, width, want, check, pin, why, names=None, fix=None):
        reg = p.register(regname)
        val = self.rf.value(reg.address)
        lsb = idx * width
        mask = ((1 << width) - 1) << lsb
        actual = (val & mask) >> lsb
        ok = actual == want
        show = (lambda x: names[x]) if names else (lambda x: str(x))
        if fix is None and not ok:
            newv = (val & ~mask) | (want << lsb)
            fix = f"{p.name}_{regname}: bits [{lsb + width - 1}:{lsb}] = {want:#b} (register becomes {newv:#010x})"
        self.r.add(Finding(PASS if ok else FAIL, check, f"{p.name}.{regname}[{pin}]", why, show(want), show(actual),
                           None if ok else fix, None if ok else self.rf.last_writer(reg.address)))

    # ------------------------------------------------------------ USART
    def usart(self, name: str, spec: dict):
        chk = "usart"
        p = self.dev.peripheral(name)
        v2 = p.has_register("ISR")
        bus = self.gate_clock(name, chk)
        cr1 = f"{name}.CR1"
        self.expect(f"{cr1}.UE", 1, f"{chk}.enable", f"{name} enabled (UE)")
        if spec.get("tx", True):
            self.expect(f"{cr1}.TE", 1, f"{chk}.tx", f"{name} transmitter enabled (TE)")
        if spec.get("rx", False):
            self.expect(f"{cr1}.RE", 1, f"{chk}.rx", f"{name} receiver enabled (RE)")

        parity = str(spec.get("parity", "none")).lower()
        data_bits = int(spec.get("data_bits", 8))
        frame = data_bits + (0 if parity == "none" else 1)
        if v2:
            m0, m1 = {7: (0, 1), 8: (0, 0), 9: (1, 0)}.get(frame, (None, None))
            if m0 is None:
                self.r.add(Finding(FAIL, f"{chk}.frame", name, f"{data_bits} data bits + parity is not supported"))
            else:
                self.expect(f"{cr1}.M0" if self.dev.register(cr1).has_field("M0") else f"{cr1}.M", m0,
                            f"{chk}.frame", f"word length {frame} bits ({data_bits} data + parity {parity})")
                if self.dev.register(cr1).has_field("M1"):
                    self.expect(f"{cr1}.M1", m1, f"{chk}.frame", f"word length {frame} bits")
        else:
            if frame not in (8, 9):
                self.r.add(Finding(FAIL, f"{chk}.frame", name,
                                   f"{data_bits} data bits + parity {parity} not supported"))
            else:
                self.expect(f"{cr1}.M", 1 if frame == 9 else 0, f"{chk}.frame",
                            f"word length {frame} bits ({data_bits} data + parity {parity})")
        self.expect(f"{cr1}.PCE", 0 if parity == "none" else 1, f"{chk}.parity", f"parity {parity}")
        if parity != "none":
            self.expect(f"{cr1}.PS", 1 if parity == "odd" else 0, f"{chk}.parity", f"parity {parity}")
        stop = spec.get("stop_bits", 1)
        stop = str(int(stop)) if isinstance(stop, float) and stop.is_integer() else str(stop)
        stop_enc = _choice(stop, {"1": 0, "0.5": 1, "2": 2, "1.5": 3}, f"{name} stop_bits")
        self.expect(f"{name}.CR2.STOP", stop_enc, f"{chk}.stop", f"{stop} stop bit(s)")

        if "baud" in spec:
            self._baud(name, spec, bus, v2)

        irq = spec.get("irq")
        if irq:
            want = {"rx": ["RXNEIE"], "tx": ["TXEIE", "TCIE"], True: ["RXNEIE", "TXEIE", "TCIE", "IDLEIE"]}
            # FIFO-capable USARTs (G0/G4/H7/L5/U5) name these RXNEIE_RXFNEIE / TXEIE_TXFNFIE
            alias = {"RXNEIE": ("RXNEIE", "RXNEIE_RXFNEIE", "RXFNEIE"),
                     "TXEIE": ("TXEIE", "TXEIE_TXFNFIE", "TXFNFIE")}
            reg = self.dev.register(cr1)
            fields = []
            for f in want.get(irq, want[True]):
                fields += [next((a for a in alias.get(f, (f,)) if reg.has_field(a)), f)]
            fields = [f for f in fields if reg.has_field(f)] or fields
            on = [f for f in fields if reg.has_field(f) and self.rf.field(f"{cr1}.{f}")]
            self.r.add(Finding(PASS if on else FAIL, f"{chk}.irq", cr1,
                               f"{name} {irq if irq is not True else ''} interrupt source enabled".replace("  ", " "),
                               " or ".join(fields), "none set",
                               None if on else f"set {fields[0]} in {name}_CR1"))
            self.nvic_for(name, f"{chk}.irq", f"{name} interrupt")

        for pinspec in (spec.get("pins") or {}).values():
            if isinstance(pinspec, str):
                pinspec = {"pin": pinspec}
            ps = {"mode": "af", **{k: v for k, v in pinspec.items() if k != "pin"}}
            self.pin(pinspec["pin"], ps, f"{chk}.pin")

    def _baud(self, name, spec, bus, v2):
        chk = "usart.baud"
        target = float(spec["baud"])
        tol = float(spec.get("tolerance_pct", 2.0))
        fck = self.clocks.bus(bus or "APB1") if bus else None
        brr_path = f"{name}.BRR"
        brr = self.rf.value(brr_path)
        over8 = self.rf.field(f"{name}.CR1.OVER8") if self.dev.register(f"{name}.CR1").has_field("OVER8") else 0
        if fck is None:
            self.r.add(Finding(WARN, chk, brr_path,
                               "peripheral clock unknown; give clocks.pclk1_hz/pclk2_hz in the spec"))
            return
        if v2:
            div = brr if not over8 else ((brr & 0xFFF0) | ((brr & 0x7) << 1))
            actual = (fck / div if not over8 else 2 * fck / div) if div else 0.0
        else:
            mant, frac = brr >> 4, brr & 0xF
            if over8 and frac & 0x8:
                self.r.add(Finding(FAIL, chk, f"{brr_path}.DIV_Fraction",
                                   "DIV_Fraction[3] must be 0 when OVER8=1", "0", "1",
                                   "clear BRR bit 3"))
            denom = (16 * mant + frac) if not over8 else (8 * mant + (frac & 7))
            actual = fck / denom if denom else 0.0
        # suggestion for the oversampling mode in use
        if over8:
            d8 = max(16, round(fck / target))
            sug = ((d8 >> 3) << 4) | (d8 & 7) if not v2 else ((d8 * 2) & 0xFFF0) | (((d8 * 2) & 0xF) >> 1)
            sug_baud = fck / d8
        else:
            d16 = max(16, round(fck / target))
            sug, sug_baud = d16, fck / d16
        err = pct(actual, target) if actual else float("inf")
        ok = abs(err) <= tol
        clockname = {"APB1": "PCLK1", "APB2": "PCLK2"}.get((bus or "").upper(), "fck")
        msg = (f"baud {actual:.0f} from BRR={brr:#x} at {clockname}={mhz(fck)} (OVER8={over8}), "
               f"error {err:+.2f}%" if actual else f"BRR={brr:#x} gives no baud rate")
        fix = None
        if not ok:
            fix = (f"write {name}_BRR = {sug:#x} ({sug_baud:.0f} baud, {pct(sug_baud, target):+.2f}%)"
                   f" for {clockname}={mhz(fck)}")
            # name the classic mistake if it is one
            for guess in (16e6, 8e6, 168e6, 84e6, 42e6, 48e6, 72e6, 36e6, 64e6, 32e6):
                if over8:
                    continue
                if brr and abs(pct(guess / brr, target)) <= tol and abs(guess - fck) > 1:
                    fix += f"; the current value is right for {mhz(guess)}, so the code assumed the wrong clock"
                    break
        self.r.add(Finding(PASS if ok else FAIL, chk, brr_path, msg, f"{target:.0f} ±{tol}%",
                           f"{actual:.0f}", fix, None if ok else self.rf.last_writer(brr_path)))

    # ------------------------------------------------------------ timers
    def timer(self, name: str, spec: dict):
        chk = "timer"
        bus = self.gate_clock(name, chk)
        if spec.get("enabled", True):
            self.expect(f"{name}.CR1.CEN", 1, f"{chk}.enable", f"{name} counter enabled (CEN)")
        if "one_pulse" in spec:
            self.expect(f"{name}.CR1.OPM", int(bool(spec["one_pulse"])), f"{chk}.mode", f"{name} one-pulse mode")
        if "direction" in spec and self.dev.register(f"{name}.CR1").has_field("DIR"):
            self.expect(f"{name}.CR1.DIR", _choice(spec["direction"], {"up": 0, "down": 1}, f"{name} direction"),
                        f"{chk}.mode",
                        f"{name} counts {spec['direction']}")
        if "update_hz" in spec:
            target = float(spec["update_hz"])
            tol = float(spec.get("tolerance_pct", 0.5))
            tclk = self.clocks.bus(bus, timer=True) if bus else None
            psc = self.rf.field(f"{name}.PSC.PSC")
            arr_bits = counter_bits(self.dev, name)
            arr = self.rf.value(f"{name}.ARR") & ((1 << arr_bits) - 1)
            # advanced timers (TIM1/8/15-17/20) only raise an update every RCR+1 overflows, and in
            # center-aligned mode (CMS != 0) an update comes at each over- *and* underflow,
            # i.e. every ARR ticks instead of ARR+1
            rcr = self._field_or(f"{name}.RCR.REP", 0)
            cms = self._field_or(f"{name}.CR1.CMS", 0)
            counts = arr if cms else arr + 1
            plain = not rcr and not cms
            if tclk is None:
                self.r.add(Finding(WARN, f"{chk}.rate", f"{name}.PSC", "timer clock unknown"))
            else:
                actual = tclk / ((psc + 1) * counts * (rcr + 1)) if arr else 0.0
                err = pct(actual, target) if actual else float("inf")
                ok = abs(err) <= tol
                fix = None
                if not ok and not plain:
                    fix = (f"update rate = timer clock / ((PSC+1) x {'ARR' if cms else '(ARR+1)'} x (RCR+1)); "
                           f"{name} needs {tclk / target:.6g} timer ticks per update at {mhz(tclk)}")
                elif not ok:
                    best = best_psc_arr(tclk, target, arr_bits)
                    if best:
                        bp, ba, f_ = best
                        fix = f"{name}_PSC={bp}, {name}_ARR={ba} -> {f_:.6g} Hz at timer clock {mhz(tclk)}"
                    apb = "APB1" if (bus or "").upper() == "APB1" else "APB2"
                    tree = self.clocks.tree
                    if tree is not None:
                        pclk = tree.pclk1 if apb == "APB1" else tree.pclk2
                        if pclk != tclk and abs(pct(pclk / ((psc + 1) * (arr + 1)), target)) <= tol:
                            fix = (fix or "") + (f"; current values are right for {mhz(pclk)}: the timer clock "
                                                 f"is 2x PCLK when the {apb} prescaler is not 1")
                    for guess in (16e6, 168e6, 84e6, 42e6, 8e6):
                        if (guess != tclk and abs(pct(guess / ((psc + 1) * (arr + 1)), target)) <= tol
                                and (fix is None or "current values" not in fix)):
                            fix = (fix or "") + f"; current values assume a {mhz(guess)} timer clock"
                            break
                    if (abs(pct(tclk / (psc * (arr + 1)), target)) <= tol if psc else False) or \
                       (abs(pct(tclk / ((psc + 1) * arr), target)) <= tol if arr else False):
                        fix = (fix or "") + "; looks like an off-by-one: the counter divides by PSC+1 and ARR+1"
                if ok and actual and err != 0.0 and plain:
                    best = best_psc_arr(tclk, target, arr_bits)
                    if best and best[2] == target:
                        obo = ((psc and tclk / (psc * (arr + 1)) == target) or
                               (arr and tclk / ((psc + 1) * arr) == target))
                        self.r.add(Finding(WARN, f"{chk}.rate_exact", f"{name}.PSC/ARR",
                                           f"rate is {err:+.3f}% off although {target:g} Hz divides exactly" +
                                           ("; looks like an off-by-one (the counter divides by PSC+1 and ARR+1)"
                                            if obo else ""),
                                           f"{target:g} Hz", f"{actual:.6g} Hz",
                                           f"{name}_PSC={best[0]}, {name}_ARR={best[1]}",
                                           self.rf.last_writer(f"{name}.ARR")))
                extra = (f", RCR={rcr}" if rcr else "") + (f", center-aligned CMS={cms}" if cms else "")
                self.r.add(Finding(PASS if ok else FAIL, f"{chk}.rate", f"{name}.PSC/ARR",
                                   f"update rate {actual:.6g} Hz from PSC={psc}, ARR={arr}{extra} at {mhz(tclk)} "
                                   f"(error {err:+.3f}%)" if actual else f"ARR=0 stops {name}",
                                   f"{target:g} Hz ±{tol}%", f"{actual:.6g} Hz", fix,
                                   None if ok else self.rf.last_writer(f"{name}.PSC")))
                # PSC is preloaded: it only takes effect on an update event
                psc_writes = self.rf.write_seqs(f"{name}.PSC")
                # a snapshot has values but no write order (and EGR reads back as 0): nothing to check
                if psc_writes and spec.get("check_psc_reload", True) and self.rf.source != "snapshot":
                    last_psc = psc_writes[-1][1]
                    ug = [q for v, q in self.rf.write_seqs(f"{name}.EGR") if v & 1 and q > last_psc]
                    self.r.add(Finding(PASS if ug else WARN, f"{chk}.psc_reload", f"{name}.EGR.UG",
                                       "PSC is buffered: it only loads on an update event" +
                                       ("" if ug else "; without EGR.UG the first period runs at the old prescaler"),
                                       "UG written after PSC", "yes" if ug else "no",
                                       None if ug else f"write {name}_EGR = 1 after setting PSC/ARR "
                                                       f"(and clear SR.UIF if the interrupt is on)"))
        if spec.get("irq"):
            self.expect(f"{name}.DIER.UIE", 1, f"{chk}.irq", f"{name} update interrupt enabled (UIE)")
            self.nvic_for(name, f"{chk}.irq", f"{name} update interrupt", prefer=("UP",))

    # ------------------------------------------------------------ raw asserts
    def raw(self, item: dict):
        path = item.get("field") or item.get("register")
        if not path:
            raise ValueError(f"register assertion needs field: or register: {item}")
        why = item.get("why", item.get("message", f"{path} assertion"))
        reg, fld = self.dev.resolve(path)
        val = self.rf.value(reg.address)
        actual = fld.get(val) if fld else val
        if "mask" in item:
            actual &= _int(item["mask"])
        if "equals" in item:
            ok = actual == _int(item["equals"])
            exp = f"{_int(item['equals']):#x}"
        elif "in" in item:
            ok = actual in [_int(x) for x in item["in"]]
            exp = " or ".join(f"{_int(x):#x}" for x in item["in"])
        elif "not" in item:
            ok = actual != _int(item["not"])
            exp = f"not {_int(item['not']):#x}"
        else:
            raise ValueError(f"register assertion needs equals/in/not: {item}")
        self.r.add(Finding(PASS if ok else FAIL, "assert", path, why, exp, f"{actual:#x}",
                           item.get("fix"), None if ok else self.rf.last_writer(reg.address)))

    def reserved_bits(self):
        for addr, st in sorted(self.rf.regs.items()):
            reg = st.register
            if reg is None or not st.written or not reg.fields:
                continue
            if reg.name.upper() in ("BSRR", "BSRRL", "BSRRH", "BRR") and reg.peripheral.upper().startswith("GPIO"):
                continue
            if reg.name.upper() in STATUS_LIKE or any(f.modified_write for f in reg.real_fields):
                continue  # flag/clear registers: writing 1s to reserved bits there is the usual idiom
            rmask = reg.reserved_mask
            if not rmask:
                continue
            diff = (st.value ^ reg.reset_value) & rmask
            if diff and st.observed is not None and not (st.value ^ st.observed) & diff:
                # the firmware wrote back what it read (read-modify-write); the simulator's reset
                # value differs from the SVD's, which is a model gap, not a firmware bug
                diff = 0
            if diff:
                bits = [i for i in range(32) if diff >> i & 1]
                self.r.add(Finding(WARN, "reserved", reg.qualname(),
                                   f"reserved bit(s) {bits} differ from reset; the reference manual says "
                                   "keep reserved bits at their reset value",
                                   f"{reg.reset_value & rmask:#x} in mask {rmask:#x}", f"{st.value & rmask:#x}",
                                   "use read-modify-write (clear only the fields you set) instead of a plain store",
                                   self.rf.last_writer(addr)))


def best_psc_arr(tclk: float, target: float, arr_bits: int = 16):
    """Smallest-error (PSC, ARR) pair, preferring exact and a round tick."""
    total = tclk / target
    best = None
    arr_max = (1 << arr_bits) - 1
    for psc in range(0, 65536):
        arr = round(total / (psc + 1)) - 1
        if arr < 1 or arr > arr_max:
            if arr < 1:
                break
            continue
        f = tclk / ((psc + 1) * (arr + 1))
        err = abs(f - target)
        key = (round(err, 9), 0 if (tclk / (psc + 1)).is_integer() and (tclk / (psc + 1)) % 1000 == 0 else 1, psc)
        if best is None or key < best[0]:
            best = (key, psc, arr, f)
        if err == 0 and key[1] == 0:
            break
    return best[1:] if best else None
