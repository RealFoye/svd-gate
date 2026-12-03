"""QEMU memory_region_ops trace logs (-d trace:memory_region_ops_read,trace:memory_region_ops_write)."""
import json
from pathlib import Path

import pytest

from svdgate.cli import main
from svdgate.state import RegisterFile
from svdgate.svd import bundled_svd, load_svd
from svdgate.trace import parse_qemu_log

DEV = load_svd(bundled_svd())
DATA = Path(__file__).parent / "data"
EXAMPLE_SPEC = Path(__file__).resolve().parents[1] / "examples" / "f4-uart-timer" / "spec.yaml"


def _ops(accesses):
    return [(a.op, a.address, a.value, a.size) for a in accesses]


def test_sample_log_bytes_halfwords_words():
    acc = parse_qemu_log((DATA / "qemu_sample.log").read_text())
    assert _ops(acc) == [
        ("R", 0x40023800, 0x3030083, 4),
        ("W", 0x40023830, 0x100009, 4),
        ("W", 0x40020021, 0x7, 1),
        ("W", 0x40004408, 0x16D, 2),
        ("W", 0x4000440C, 0x200C, 2),
        ("R", 0x40004400, 0xC0, 2),
        ("W", 0x40004404, 0x41, 1),
        ("W", 0x40000028, 83, 2),
        ("W", 0x4000002C, 999, 4),
        ("W", 0xE000E41C, 0x10, 1),
        ("W", 0xE000E100, 1 << 28, 4),
        # the bit-band store itself is dropped: QEMU logs the read and write of TIM2.CR1 it turns into
        ("R", 0x40000000, 0, 4),
        ("W", 0x40000000, 1, 4),
        ("W", 0x40020C18, 0x1000, 2),       # BSRRL: set PD12
        ("R", 0x40020C10, 0, 2),
        ("W", 0x40020C1A, 0x1000, 2),       # BSRRH: reset PD12
    ]
    assert acc[3].source == "stm32f2xx-usart" and acc[0].pc is None

    rf = RegisterFile.from_trace(DEV, acc)
    assert rf.value("GPIOA.AFRL") == 0x700                     # byte lane 1
    assert rf.value("USART2.BRR") == 0x16D and rf.value("USART2.CR1") == 0x200C
    assert rf.value("TIM2.PSC") == 83 and rf.value("TIM2.ARR") == 999 and rf.value("TIM2.CR1") == 1
    assert rf.field("RCC.CR.PLLRDY") == 1 and rf.field("RCC.CR.HSERDY") == 1   # from the read
    assert rf.value("NVIC.ISER0") == 1 << 28
    assert [v for v, _ in rf.write_seqs("GPIOD.ODR")] == [0x1000, 0]
    assert [a.address for a in rf.unknown_writes] == [0xE000E41C]           # NVIC IPR: not in this SVD


@pytest.mark.parametrize("line, want", [
    # QEMU 6.1+ default (no prefix), and a region name with spaces
    ("memory_region_ops_write cpu 0 mr 0x55d0c8a3e2f0 addr 0x40002850 value 0xca size 4 name 'RTC and BKP'",
     ("W", 0x40002850, 0xCA, 4, "RTC and BKP")),
    # QEMU 6.0+ with -msg timestamp=on, CRLF line ending
    ("1234@1733212345.123456:memory_region_ops_read cpu 0 mr 0x55d0c8a3e2f0 addr 0x40004400 value 0xc0 size 2 "
     "name 'stm32f2xx-usart'\r", ("R", 0x40004400, 0xC0, 2, "stm32f2xx-usart")),
    # QEMU 2.10-6.0: no name; QEMU <= 5.2 always prints the PID@time prefix
    ("4242@1600000000.000001:memory_region_ops_write cpu 0 mr 0x55d0c8a3e2f0 addr 0x40004408 value 0x16d size 4",
     ("W", 0x40004408, 0x16D, 4, "mr 0x55d0c8a3e2f0")),
    # QEMU 2.6-2.9 print with %#: zero is "0"; an access with no current CPU logs cpu -1
    ("4242@1500000000.000001:memory_region_ops_write cpu -1 mr 0x7f2a10 addr 0x40004410 value 0 size 4",
     ("W", 0x40004410, 0, 4, "mr 0x7f2a10")),
])
def test_qemu_line_formats(line, want):
    (a,) = parse_qemu_log(line + "\n")
    assert (a.op, a.address, a.value, a.size, a.source) == want


def test_other_lines_are_skipped():
    text = ("memory_region_subpage_write cpu 0 mr 0x1 offset 0x8 value 0x16d size 4\n"
            "stm32f2xx_usart: unknown register\n"
            "GPIOA: unimplemented device write (size 4, offset 0x000, value 0xa8000020)\n")
    assert parse_qemu_log(text) == []


def test_qemu_2_5_offsets_need_region_bases():
    text = ("memory_region_ops_write mr 0x7f00aa001000 addr 0x8 value 0x16d size 4\n"
            "memory_region_ops_read mr 0x7f00aa001000 addr 0 value 0xc0 size 4\n"
            "memory_region_ops_write mr 0x7f00aa002000 addr 0x28 value 0x53 size 2\n")
    with pytest.raises(ValueError, match=r"0x7f00aa001000 \(offsets 0x0-0x8\).*0x7f00aa002000"):
        parse_qemu_log(text)
    acc = parse_qemu_log(text, {"0x7F00AA001000": 0x40004400, "0x7f00aa002000": 0x40000000})
    assert _ops(acc) == [("W", 0x40004408, 0x16D, 4), ("R", 0x40004400, 0xC0, 4), ("W", 0x40000028, 0x53, 2)]


def _check_json(capsys, *argv) -> tuple[int, dict]:
    rc = main(["check", str(EXAMPLE_SPEC), *argv, "--json"])
    return rc, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("brr", [None, 0x2D9])
def test_example_firmware_qemu_log_checks_like_jsonl(tmp_path, capsys, brr):
    log = (DATA / "qemu_example.log").read_text()
    jsonl = (DATA / "qemu_example.jsonl").read_text()
    if brr is not None:   # the same wrong baud divisor in both traces must fail the same way
        log = log.replace("addr 0x40004408 value 0x16d", f"addr 0x40004408 value {brr:#x}")
        jsonl = jsonl.replace('"addr": "0x40004408", "value": "0x16d"', f'"addr": "0x40004408", "value": "{brr:#x}"')
        assert log.count(f"{brr:#x}") == jsonl.count(f"{brr:#x}") == 1
    (tmp_path / "q.log").write_text(log)
    (tmp_path / "t.jsonl").write_text(jsonl)

    rc_q, rep_q = _check_json(capsys, "--qemu-log", str(tmp_path / "q.log"))
    rc_j, rep_j = _check_json(capsys, "--trace", str(tmp_path / "t.jsonl"))
    assert rep_q == rep_j and rc_q == rc_j
    assert rc_q == (0 if brr is None else 1)

    assert main(["decode", "--qemu-log", str(tmp_path / "q.log")]) == 0
    decoded_q = capsys.readouterr().out
    assert main(["decode", "--trace", str(tmp_path / "t.jsonl")]) == 0
    assert decoded_q == capsys.readouterr().out and "USART2.BRR" in decoded_q


def test_cli_qemu_base(tmp_path, capsys):
    log = tmp_path / "old.log"
    log.write_text("memory_region_ops_write mr 0x7f00aa001000 addr 0x8 value 0x16d size 4\n")
    assert main(["decode", "--qemu-log", str(log), "--qemu-base", "0x7f00aa001000=0x40004400"]) == 0
    assert "USART2.BRR" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["decode", "--qemu-log", str(log)])
    assert e.value.code == 2 and "--qemu-base MR=ADDRESS" in capsys.readouterr().err
