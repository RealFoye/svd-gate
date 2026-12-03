"""SVD loading (derivedFrom, odd register widths) and trace replay semantics."""
import json
from pathlib import Path

import pytest

from svdgate.state import RegisterFile
from svdgate.svd import bundled_svd, load_svd
from svdgate.trace import Access, _snapshot_address, load_jsonl, load_snapshot, parse_repl

DATA = Path(__file__).parent / "data"
MINI = load_svd(DATA / "mini.svd")
F407 = load_svd(bundled_svd())


# ---------------------------------------------------------------- derivedFrom

def test_derived_field_and_enums():
    cr = MINI.register("WS.CR")
    opm = cr.field("OPM")
    assert (opm.lsb, opm.width) == (3, 1)                    # field derivedFrom CEN, own bitOffset
    assert opm.enums == {0: "Disabled", 1: "Enabled"}         # inherited enumeratedValues
    assert cr.field("UDIS").enums == {0: "Disabled", 1: "Enabled"}  # enumeratedValues derivedFrom


def test_derived_register_inherits_fields_and_reset():
    cr2 = MINI.register("WS.CR2")
    assert cr2.address == 0x40020024 and cr2.reset_value == 0x10
    assert {f.name for f in cr2.real_fields} == {"CEN", "UDIS", "OPM"}


def test_derived_peripheral_copies_then_overrides():
    ws2 = MINI.peripheral("WS2")
    assert ws2.group == "TEST"
    assert MINI.register("WS2.FLAGS").address == 0x40020400       # inherited, rebased
    assert MINI.register("WS2.FLAGS").peripheral == "WS2"
    assert {f.name for f in MINI.register("WS2.CR2").real_fields} == {"MMS"}  # own CR2 replaces
    assert MINI.register("WS2.EXTRA").address == 0x40020430
    cr3 = MINI.register("WS2.CR3")                                # qualified derivedFrom="WS.CR"
    assert cr3.address == 0x40020428 and cr3.has_field("OPM")
    # the parent is untouched
    assert MINI.register("WS.CR2").has_field("CEN")


def test_unresolvable_derived_from_is_ignored():
    assert MINI.peripheral("ORPHAN").registers == []


def test_register_at_respects_register_width():
    assert MINI.register_at(0x40020012).name == "HI"
    assert MINI.register_at(0x40020011).name == "LO"     # inside the 16-bit LO
    assert MINI.register_at(0x40020019) is None          # padding after the 8-bit B
    assert MINI.register_at(0x40020002).name == "FLAGS"


# ---------------------------------------------------------------- replay

def test_word_store_across_two_halfword_registers():
    rf = RegisterFile(MINI)
    rf.apply(Access("W", 0x40020010, 0xBEEF1234))
    assert rf.value("WS.LO") == 0x1234 and rf.value("WS.HI") == 0xBEEF
    rf.apply(Access("W", 0x40020011, 0xAB, size=1))
    assert rf.value("WS.LO") == 0xAB34
    assert not rf.unknown_writes


def test_padding_bytes_next_to_byte_register_are_dropped():
    rf = RegisterFile(MINI)
    rf.apply(Access("W", 0x40020018, 0x11223344))
    assert rf.value("WS.B") == 0x44
    assert not rf.unknown_writes and 0x40020019 not in rf.regs


def test_modified_write_values():
    rf = RegisterFile(MINI)
    rf.set("WS.FLAGS", 0b0001111)
    rf.apply(Access("W", 0x40020000, 0b0110))
    # Z2C cleared by the 0, O2C cleared by the 1, TOG toggled, RO kept
    assert rf.value("WS.FLAGS") == 0b1000
    rf.apply(Access("W", 0x40020000, 0b10101))
    # Z2C: writing 1 leaves it; TOG toggles back; O2S set; CLR: any write clears
    assert rf.value("WS.FLAGS") == 0b11100
    rf.set("WS.FLAGS", 0b1100000)
    rf.apply(Access("W", 0x40020000, 0))
    assert rf.value("WS.FLAGS") & 0b1100000 == 0


def test_reads_update_read_only_fields_only():
    rf = RegisterFile(MINI)
    rf.set("WS.FLAGS", 0b1000)
    rf.apply(Access("R", 0x40020000, 0b0101))
    assert rf.value("WS.FLAGS") == 0b0000    # RO follows the read; other fields keep the written value
    assert rf.state(0x40020000).observed == 0b0101


def test_nvic_is_architectural_even_without_svd_nvic():
    assert not MINI.has_peripheral("NVIC")
    rf = RegisterFile(MINI)
    rf.apply(Access("W", 0xE000E104, 1 << 3))          # ISER1
    rf.apply(Access("W", 0xE000E104, 1 << 5))
    assert rf.value(0xE000E104) == (1 << 3) | (1 << 5)
    rf.apply(Access("W", 0xE000E184, 1 << 3))          # ICER1
    assert rf.value(0xE000E104) == 1 << 5
    rf.apply(Access("W", 0xE000E13C, 1))               # ISER15 (ARMv8-M)
    assert rf.value(0xE000E13C) == 1
    assert not rf.unknown_writes


def test_writes_outside_the_svd_are_recorded():
    rf = RegisterFile(MINI)
    rf.apply(Access("W", 0x50000000, 7))
    assert len(rf.unknown_writes) == 1 and rf.value(0x50000000) == 7


def test_bsrr_with_set_and_reset_in_one_write():
    rf = RegisterFile(F407)
    rf.set("GPIOD.ODR", 1 << 13)
    rf.apply(Access("W", F407.register("GPIOD.BSRR").address, (1 << 12) | (1 << (16 + 13))))
    assert rf.value("GPIOD.ODR") == 1 << 12


# ---------------------------------------------------------------- trace files

def test_parse_repl_one_line_block_and_comments(tmp_path):
    repl = tmp_path / "p.repl"
    repl.write_text(
        "// usart1: UART.STM32F7_USART @ sysbus 0x1\n"
        "usart2: UART.STM32_UART @ sysbus 0x40004400 // the console\n"
        "gpioPortA: GPIOPort.STM32_GPIOPort @ { sysbus <0x40020000, +0x400>; sysbus new Bus.BusMultiRegistration "
        "{ address: 0x50000000; size: 0x400 } }\n"
        "rcc: Miscellaneous.STM32F4_RCC @ {\n"
        "    sysbus 0x40023800\n"
        "}\n")
    bases = parse_repl(repl)
    assert bases == {"usart2": 0x40004400, "gpioPortA": 0x40020000, "rcc": 0x40023800}


def test_load_jsonl_reports_the_bad_line(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text('# comment\n{"op": "W", "address": "0x40004408", "value": "0x16d", "pc": "0x8000100"}\n'
                 '{"op": "X", "address": 1, "value": 2}\n')
    with pytest.raises(ValueError, match=r"t\.jsonl:3"):
        load_jsonl(p)
    p.write_text('{"op": "W", "address": "0x40004408", "value": "0x16d", "pc": "0x8000100"}\n')
    (a,) = load_jsonl(p)
    assert (a.address, a.value, a.pc) == (0x40004408, 0x16D, 0x8000100)


def test_snapshot_address_forms():
    assert _snapshot_address("0x40004408") == 0x40004408
    assert _snapshot_address("40004408") == 0x40004408
    assert _snapshot_address("1073759240") == 0x40004408     # json.dumps of an int key
    with pytest.raises(ValueError):
        _snapshot_address("zz")


def test_snapshot_written_by_json_dumps_round_trips(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({0x40004408: 0x16D}))
    assert load_snapshot(p, F407) == {0x40004408: 0x16D}
    p.write_text("[1, 2]")
    with pytest.raises(ValueError, match="mapping"):
        load_snapshot(p, F407)
