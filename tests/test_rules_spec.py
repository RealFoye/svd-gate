"""STM32 rules on unusual layouts, spec validation, and per-part clock limits."""
from pathlib import Path

import pytest

from svdgate.families.stm32f4 import limits_for
from svdgate.gate import Gate, gdb_dump_script, load_spec, registers_needed
from svdgate.rules import ClockInfo, find_irq, rcc_gate
from svdgate.spec import SpecError
from svdgate.state import RegisterFile
from svdgate.svd import bundled_svd, load_svd
from svdgate.trace import Access

DATA = Path(__file__).parent / "data"
MINI = load_svd(DATA / "mini.svd")
F407 = load_svd(bundled_svd())

F4_SPEC = """
device: STM32F407VG
family: stm32f4
clocks: {hse_hz: 8000000, sysclk_hz: 168000000, pclk1_hz: 42000000}
peripherals:
  USART2: {kind: usart, baud: 115200, tx: true}
  TIM2: {kind: timer, update_hz: 1000, irq: true}
"""
F4_GOOD = {
    "RCC.CR": 0x03030083, "RCC.PLLCFGR": 0x07405408, "RCC.CFGR": 0x0000940A, "FLASH.ACR": 0x705,
    "RCC.AHB1ENR": 0x9, "RCC.APB1ENR": 0x20001, "USART2.BRR": 0x16D, "USART2.CR1": 0x2008,
    "TIM2.PSC": 83, "TIM2.ARR": 999, "TIM2.DIER": 1, "TIM2.CR1": 1, "NVIC.ISER0": 1 << 28,
}


def _snapshot(dev, values):
    return RegisterFile.from_snapshot(dev, {dev.register(k).address: v for k, v in values.items()})


# ---------------------------------------------------------------- RCC / IRQ naming

@pytest.mark.parametrize("periph, want", [
    ("USART2", ("APB1", "RCC.APB1ENR1.USART2EN", "RCC.APB1RSTR1.USART2RST")),   # L4/G4
    ("USART1", ("APB", "RCC.APBENR2.USART1EN", "")),                              # G0
    ("GPIOA", ("AHB", "RCC.IOPENR.GPIOAEN", "")),                                 # G0 IOP port
    ("TIM3", ("APB1", "RCC.APB1LENR.TIM3EN", "")),                                # H7
    ("GPIOB", ("AHB2", "RCC.AHB2ENR.GPIOBEN", "")),
    ("SPI9", None),
])
def test_rcc_gate_across_families(periph, want):
    assert rcc_gate(MINI, periph) == want


def test_rcc_gate_f4():
    assert rcc_gate(F407, "USART2") == ("APB1", "RCC.APB1ENR.USART2EN", "RCC.APB1RSTR.USART2RST")


def test_find_irq_shared_vectors():
    assert find_irq(MINI, "TIM10") == ("TIM1_UP_TIM10", 25)            # listed under TIM1 only
    assert find_irq(MINI, "TIM1", prefer=("UP",)) == ("TIM1_UP_TIM10", 25)
    assert find_irq(MINI, "TIM9") == ("TIM1_BRK_TIM9", 24)
    assert find_irq(F407, "TIM2") == ("TIM2", 28)
    assert find_irq(MINI, "USART1") is None


def test_clock_info_without_a_tree_applies_the_timer_x2_rule():
    ci = ClockInfo(None, {"hclk_hz": 168e6, "pclk1_hz": 42e6, "pclk2_hz": 84e6})
    assert ci.bus("APB1") == 42e6 and ci.bus("APB1", timer=True) == 84e6
    assert ci.bus("APB2", timer=True) == 168e6
    assert ci.bus("AHB1") == 168e6
    assert ClockInfo(None, {"hclk_hz": 80e6, "pclk1_hz": 80e6}).bus("APB1", timer=True) == 80e6
    assert ClockInfo(None, {"tim_apb1_hz": 1e6, "pclk1_hz": 42e6}).bus("APB1", timer=True) == 1e6
    assert ClockInfo(None, {}).bus("APB1") is None


# ---------------------------------------------------------------- advanced timers

TIM1_SPEC = """
clocks: {tim_apb2_hz: 168000000}
options: {reserved_bits: off}
peripherals:
  TIM1: {kind: timer, update_hz: %s, irq: true}
"""


@pytest.mark.parametrize("rcr, cms, arr, target, ok", [
    (9, 0, 99, 1000, True),     # RCR=9: one update every 10 overflows (10 kHz / 10)
    (0, 0, 99, 1000, False),    # same PSC/ARR without RCR is 10 kHz
    (0, 1, 500, 2000, True),    # center-aligned: an update every ARR ticks, twice per period
    (0, 0, 499, 2000, True),    # edge-aligned: ARR+1 ticks
])
def test_timer_rate_with_rcr_and_center_aligned(rcr, cms, arr, target, ok):
    rf = RegisterFile(MINI)
    for k, v in {"RCC.APB2ENR": 1, "TIM1.PSC": 167, "TIM1.ARR": arr, "TIM1.RCR": rcr,
                 "TIM1.CR1": 1 | (cms << 5), "TIM1.DIER": 1}.items():
        rf.set(k, v)
    rf.set(0xE000E100, 1 << 25)
    rf.apply(Access("W", MINI.register("TIM1.EGR").address, 1))
    rep = Gate(load_spec(TIM1_SPEC % target), MINI).check(rf)
    assert rep.passed is ok, rep.to_text(verbose=True)
    rate = next(f for f in rep.findings if f.check == "timer.rate")
    if rcr:
        assert "RCR=9" in rate.message
    irq = next(f for f in rep.findings if f.check == "timer.irq" and f.target.startswith("NVIC"))
    assert "TIM1_UP_TIM10" in irq.message and irq.status == "pass"


def test_snapshot_skips_the_psc_reload_check():
    spec = load_spec(F4_SPEC)
    snap = Gate(spec, F407).check(_snapshot(F407, F4_GOOD))
    assert not [f for f in snap.findings if f.check == "timer.psc_reload"]
    rf = RegisterFile(F407)        # a trace without EGR.UG after PSC
    for k, v in F4_GOOD.items():
        rf.set(k, v)
    trace = Gate(spec, F407).check(rf)
    assert [f.status for f in trace.findings if f.check == "timer.psc_reload"] == ["warn"]


def test_raw_assertions_take_hex_strings():
    spec = load_spec(F4_SPEC + 'registers:\n  - {register: USART2.BRR, equals: "0x16d"}\n'
                               '  - {field: RCC.CFGR.PPRE1, in: ["0x5", 4]}\n'
                               '  - {register: USART2.BRR, mask: "0xf", not: "0x0"}\n')
    rep = Gate(spec, F407).check(_snapshot(F407, F4_GOOD))
    asserts = [f for f in rep.findings if f.check == "assert"]
    assert len(asserts) == 3 and all(f.status == "pass" for f in asserts), rep.to_text()


# ---------------------------------------------------------------- per-part limits

def test_limits_per_part():
    assert limits_for("STM32F411CE")[1]["sysclk_max"] == 100_000_000
    assert limits_for("STM32F401RE")[1]["sysclk_max"] == 84_000_000
    assert limits_for("STM32F429ZI")[1]["sysclk_max"] == 180_000_000
    assert limits_for("STM32F407VG")[1]["sysclk_max"] == 168_000_000
    assert limits_for(None)[1]["sysclk_max"] == 168_000_000


def test_168mhz_is_too_fast_for_an_f411():
    spec = load_spec(F4_SPEC.replace("STM32F407VG", "STM32F411CE"))
    rep = Gate(spec, F407).check(_snapshot(F407, F4_GOOD))
    assert not rep.passed
    assert any("100 MHz" in f.line() for f in rep.failures), rep.to_text()
    assert "STM32F410/411" in rep.info["limits"]


# ---------------------------------------------------------------- spec validation

def _problems(text: str) -> list[str]:
    with pytest.raises(SpecError) as e:
        load_spec(text)
    return e.value.problems


def test_spec_typos_get_hints_and_all_problems_are_listed():
    probs = _problems("""
peripherals:
  USART2: {kind: usart, buad: 115200}
pins:
  PA5: {mode: outptu, af: 16}
registers:
  - {field: RCC.CR.HSEON, equals: 1, in: [1]}
behavior:
  uart: {usart2: [{regex: "boot ("}]}
""")
    text = "\n".join(probs)
    assert "did you mean 'baud'" in text
    assert "did you mean 'output'" in text
    assert "0..15" in text
    assert "exactly one of" in text
    assert "invalid regex" in text
    assert len(probs) >= 5


def test_spec_yaml_off_means_off():
    spec = load_spec("options: {reserved_bits: off}\n")
    assert spec["options"]["reserved_bits"] == "off"


def test_spec_empty_peripheral_is_allowed():
    assert load_spec("peripherals:\n  TIM6:\n")["peripherals"]["TIM6"] == {}


def test_load_spec_missing_file_and_bad_yaml(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_spec(tmp_path / "nope.yaml")
    with pytest.raises(FileNotFoundError):
        load_spec(str(tmp_path / "nope.yaml"))
    with pytest.raises(ValueError):
        load_spec("peripherals: [")


def test_load_spec_long_one_line_text_is_not_a_path():
    spec = load_spec("{device: STM32F407VG}  # " + "x" * 5000)
    assert spec["device"] == "STM32F407VG"


# ---------------------------------------------------------------- what to dump from a board

def test_registers_needed_skips_write_only_registers():
    regs = registers_needed(load_spec(F4_SPEC), F407)
    names = [r["name"] for r in regs]
    for want in ("RCC.CFGR", "RCC.PLLCFGR", "FLASH.ACR", "USART2.BRR", "TIM2.PSC", "TIM2.ARR", "NVIC.ISER0"):
        assert want in names
    assert "TIM2.EGR" not in names and len(names) == len(set(names))


def test_registers_needed_names_unknown_addresses():
    regs = registers_needed(load_spec(TIM1_SPEC % 100), MINI)
    assert {"name": "0xe000e100", "address": 0xE000E100, "size": 32} in regs


def test_gdb_dump_script_prints_valid_snapshot_json():
    import json
    import re
    regs = registers_needed(load_spec(F4_SPEC), F407)
    script = gdb_dump_script(regs)
    assert "*(unsigned int *)0x40004408" in script
    # emulate GDB's printf: every register reads as 0x1f
    out = ""
    for line in script.splitlines():
        m = re.match(r'^printf "(.*)"(?:, .*)?$', line)
        if m:
            out += m.group(1).replace('\\"', '"').replace("\\n", "\n").replace("%x", "1f")
    snap = json.loads(out)
    assert snap["USART2.BRR"] == "0x1f" and len(snap) == len(regs)
