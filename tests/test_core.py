"""Unit tests that need no toolchain or simulator."""
import json

import pytest

from svdgate.gate import Gate, load_spec
from svdgate.state import RegisterFile
from svdgate.svd import bundled_svd, load_svd, parse_int
from svdgate.trace import Access, load_snapshot, parse_renode_log

DEV = load_svd(bundled_svd())
SPEC = """
device: STM32F407VG
family: stm32f4
clocks: {hse_hz: 8000000, sysclk_hz: 168000000, pclk1_hz: 42000000}
peripherals:
  USART2: {kind: usart, baud: 115200, data_bits: 8, parity: none, stop_bits: 1, tx: true,
           pins: {tx: {pin: PA2, af: 7}}}
  TIM2: {kind: timer, update_hz: 1000, irq: true}
pins:
  PD12: {mode: output, level: high}
"""

GOOD = {
    "RCC.CR": 0x03030000 | 0x83,      # HSEON/RDY, PLLON/RDY
    "RCC.PLLCFGR": 0x07405408,          # M=8 N=336 P=2 HSE Q=7
    "RCC.CFGR": 0x0000940A,             # SW=PLL SWS=PLL PPRE1=/4 PPRE2=/2
    "FLASH.ACR": 0x705,
    "RCC.AHB1ENR": 0x9,
    "RCC.APB1ENR": 0x20001,
    "GPIOA.MODER": 0xA8000020,
    "GPIOA.AFRL": 0x700,
    "USART2.BRR": 0x16D,
    "USART2.CR1": 0x2008,
    "TIM2.PSC": 83, "TIM2.ARR": 999, "TIM2.DIER": 1, "TIM2.CR1": 1,
    "NVIC.ISER0": 1 << 28,
    "GPIOD.MODER": 1 << 24, "GPIOD.ODR": 1 << 12,
}


def check(**override):
    vals = dict(GOOD, **override)
    rf = RegisterFile(DEV)
    for k, v in vals.items():
        rf.set(k, v)
    rf.apply(Access("W", DEV.register("TIM2.EGR").address, 1))  # UG after PSC
    return Gate(load_spec(SPEC), DEV).check(rf)


def test_parse_int_forms():
    assert parse_int("0x1F") == 31 and parse_int("0X1f") == 31 and parse_int("#1010") == 10
    assert parse_int("00000010") == 10


def test_bundled_svd_layout():
    assert DEV.register("USART2.BRR").address == 0x40004408
    assert DEV.register("GPIOD.BSRR").address == 0x40020C18
    _, f = DEV.resolve("RCC.PLLCFGR.PLLN")
    assert (f.lsb, f.width) == (6, 9)
    assert DEV.interrupts_of("TIM2") == {"TIM2": 28}


def test_good_config_passes():
    rep = check()
    assert rep.passed, rep.to_text(verbose=True)


@pytest.mark.parametrize("override, needle", [
    ({"USART2.BRR": 0x2D9}, "USART2.BRR"),             # computed for 84 MHz
    ({"FLASH.ACR": 0x700}, "LATENCY"),                 # 0 wait states
    ({"RCC.APB1ENR": 0x1}, "USART2EN"),                # clock gate
    ({"GPIOA.AFRL": 0x0}, "AFRL"),
    ({"USART2.CR1": 0x0008}, "UE"),
    ({"TIM2.ARR": 499}, "TIM2.PSC/ARR"),               # 2 kHz
    ({"NVIC.ISER0": 0}, "ISER0"),
    ({"RCC.CFGR": 0x0000900A}, "PPRE1"),               # APB1 /2 -> 84 MHz
])
def test_each_fault_is_named(override, needle):
    rep = check(**override)
    assert not rep.passed
    assert any(needle in f.line() for f in rep.failures), rep.to_text()


def test_equivalent_configs_pass():
    assert check(**{"TIM2.PSC": 167, "TIM2.ARR": 499}).passed           # other factorisation
    assert check(**{"RCC.PLLCFGR": 0x07402A04}).passed                  # M=4 N=168
    assert check(**{"USART2.BRR": 0x2D5, "USART2.CR1": 0xA008}).passed  # OVER8=1


def test_bsrr_updates_odr_and_byte_lanes():
    rf = RegisterFile(DEV)
    bsrr = DEV.register("GPIOD.BSRR").address
    rf.apply(Access("W", bsrr, 1 << 12))
    assert rf.field("GPIOD.ODR.ODR12") == 1
    rf.apply(Access("W", bsrr + 2, 1 << 12, size=2))  # BR12 via the upper halfword
    assert rf.field("GPIOD.ODR.ODR12") == 0
    brr = DEV.register("USART2.BRR").address
    rf.apply(Access("W", brr, 0x6D, size=1))
    rf.apply(Access("W", brr + 1, 0x01, size=1))
    assert rf.value("USART2.BRR") == 0x16D


def test_nvic_set_and_clear_registers():
    rf = RegisterFile(DEV)
    rf.apply(Access("W", 0xE000E100, 1 << 28))
    rf.apply(Access("W", 0xE000E100, 1 << 3))        # writing 0s leaves other bits
    assert rf.value(0xE000E100) & (1 << 28)
    rf.apply(Access("W", 0xE000E180, 1 << 28))       # ICER0
    assert not rf.value(0xE000E100) & (1 << 28)


def test_renode_log_parse(tmp_path):
    from pathlib import Path
    text = (Path(__file__).parent / "data" / "renode_sample.log").read_text()
    acc = parse_renode_log(text, {"rcc": 0x40023800, "usart2": 0x40004400})
    writes = [a for a in acc if a.op == "W"]
    assert writes[0].address == 0x40023830 and writes[0].value == 1
    rf = RegisterFile.from_trace(DEV, acc)
    assert rf.value("USART2.BRR") == 0x683 and rf.written("USART2.CR1")


def test_snapshot_keys(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"USART2.BRR": "0x16d", "0x4000440C": 8200}))
    snap = load_snapshot(p, DEV)
    assert snap[0x40004408] == 0x16D and snap[0x4000440C] == 8200


def test_unknown_spec_key_rejected():
    with pytest.raises(ValueError):
        load_spec("devcie: STM32F407\n")


def test_cli_decode(capsys):
    from svdgate.cli import main
    assert main(["decode", "RCC.CFGR", "--value", "0x940A"]) == 0
    out = capsys.readouterr().out
    assert "PPRE1" in out and "0x5" in out


def test_bench_mutations_apply_cleanly(tmp_path):
    import shutil
    from pathlib import Path

    import yaml

    from svdgate.bench import apply_edits
    root = Path(__file__).resolve().parents[1]
    muts = yaml.safe_load((root / "bench" / "mutations.yaml").read_text())["mutations"]
    assert len({m["id"] for m in muts}) == len(muts)
    for m in muts:
        work = tmp_path / m["id"]
        shutil.copytree(root / "examples" / "f4-uart-timer" / "src", work / "src")
        apply_edits(work, m["edits"])
        assert m["label"] in ("bug", "ok", "smell")


def test_mcp_server_lists_tools():
    pytest.importorskip("mcp")
    import asyncio

    from svdgate.mcp_server import build_server
    names = {t.name for t in asyncio.run(build_server().list_tools())}
    assert {"run_gates", "check_registers", "decode_register"} <= names
