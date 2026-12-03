"""Gate plumbing, MISRA/coverage parsing, SARIF, the CLI and the MCP tools (no cross toolchain needed)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from svdgate.findings import FAIL, PASS, WARN, Finding, Report
from svdgate.pipeline import ALL_GATES, parse_gates

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "f4-uart-timer"

SPEC = """device: STM32F407VG
family: stm32f4
clocks: {hse_hz: 8000000, sysclk_hz: 168000000, pclk1_hz: 42000000}
peripherals:
  USART2:
    kind: usart
    baud: 115200
    tx: true
  TIM2: {kind: timer, update_hz: 1000, irq: true}
"""
GOOD = {
    "RCC.CR": "0x03030083", "RCC.PLLCFGR": "0x07405408", "RCC.CFGR": "0x940a", "FLASH.ACR": "0x705",
    "RCC.AHB1ENR": "0x9", "RCC.APB1ENR": "0x20001", "USART2.BRR": "0x16d", "USART2.CR1": "0x2008",
    "TIM2.PSC": 83, "TIM2.ARR": 999, "TIM2.DIER": 1, "TIM2.CR1": 1, "NVIC.ISER0": "0x10000000",
}


@pytest.fixture
def project(tmp_path):
    (tmp_path / "spec.yaml").write_text(SPEC)
    (tmp_path / "good.json").write_text(json.dumps(GOOD))
    (tmp_path / "bad.json").write_text(json.dumps(dict(GOOD, **{"USART2.BRR": "0x2d9"})))
    return tmp_path


# ---------------------------------------------------------------- gate selection

def test_parse_gates():
    assert parse_gates(None) == ALL_GATES and parse_gates(" ") == ALL_GATES
    assert parse_gates("Misra, misra,coverage") == ("misra", "coverage")
    with pytest.raises(ValueError, match="did you mean 'registers'"):
        parse_gates("behavior,regsters")


def test_pipeline_builds_only_for_firmware_gates(tmp_path, monkeypatch):
    import svdgate.pipeline as pl

    def no_build(*a, **k):
        raise AssertionError("misra/coverage alone must not cross-compile")
    monkeypatch.setattr(pl, "build", no_build)
    (tmp_path / "spec.yaml").write_text(SPEC)
    v = pl.run_pipeline(tmp_path, None, ("misra", "coverage"))
    assert v.build is None and set(v.skipped) == {"misra", "coverage"}
    assert "skipped" in v.feedback(("misra", "coverage")) and v.passed(("misra", "coverage"))


# ---------------------------------------------------------------- coverage

GCOV_TEXT = """\
        -:    0:Source:/abs/src/util.c
        -:    0:Graph:util.gcno
        -:    1:#include "util.h"
function add called 5 returned 100% blocks executed 80%
        5:    2:int add(int a, int b) {
        5:    3:    if (a > 0)
branch  0 taken 3
branch  1 taken 2
    #####:    4:        return 0;
        3*:   5:    return a + b;
branch  0 never executed
        -:    6:}
"""


def test_parse_gcov_text():
    from svdgate.gates.coverage import parse_gcov_text
    src, lines, branches = parse_gcov_text(GCOV_TEXT)
    assert src == "/abs/src/util.c"
    assert lines == {2: 5, 3: 5, 4: 0, 5: 3}
    assert branches == [3, 2, 0]


def test_parse_gcov_json_forms(tmp_path):
    import gzip

    from svdgate.gates.coverage import parse_gcov_json
    src = (tmp_path / "src" / "util.c").resolve()
    doc = {"format_version": "2", "current_working_directory": str(tmp_path), "files": [
        {"file": "src/util.c", "lines": [
            {"line_number": 2, "count": 5, "branches": [{"count": 3}, {"count": 0}]},
            {"line_number": 4, "count": 0, "branches": []}]},
        {"file": "/usr/include/stdio.h", "lines": [{"line_number": 1, "count": 1}]}]}
    want = [(str(src), {2: 5, 4: 0}, [3, 0])]
    for data in (json.dumps(doc).encode(),                       # one document per line (GCC 13)
                 b"noise\n" + json.dumps(doc, indent=2).encode(),  # pretty-printed
                 gzip.compress(json.dumps(doc).encode())):       # GCC 9 writes .gcov.json.gz
        assert list(parse_gcov_json(data, {src})) == want


@pytest.mark.skipif(not (shutil.which("gcc") and shutil.which("gcov")), reason="needs a host gcc/clang and gcov")
def test_coverage_gate_on_the_example():
    import yaml

    from svdgate.gates.coverage import run_coverage
    cfg = yaml.safe_load((EXAMPLE / "spec.yaml").read_text())["coverage"]
    rep = run_coverage(EXAMPLE, cfg)
    assert rep.passed, rep.to_text(verbose=True)
    assert rep.info["line coverage"].startswith(("100", "9"))


def test_coverage_gate_fails_on_hanging_tests(tmp_path):
    if not (shutil.which("gcc") and shutil.which("gcov")):
        pytest.skip("needs a host gcc/clang and gcov")
    from svdgate.gates.coverage import run_coverage
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "f.c").write_text("int f(int x) { return x + 1; }\n")
    (tmp_path / "tests" / "t.c").write_text("int f(int);\nint main(void) { for (;;) { f(1); } }\n")
    rep = run_coverage(tmp_path, {"sources": ["src/f.c"], "tests": ["tests/t.c"], "timeout": 1})
    assert not rep.passed and any("did not finish" in f.message for f in rep.failures)


# ---------------------------------------------------------------- MISRA (cppcheck mocked)

def _fake_cppcheck(monkeypatch, output: str, code: int = 0):
    import svdgate.gates.misra as misra
    monkeypatch.setattr(misra.shutil, "which", lambda name: "/usr/bin/cppcheck")

    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, code, stdout="", stderr=output)
    monkeypatch.setattr(misra.subprocess, "run", run)
    return misra.run_misra


def _misra_project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.c").write_text("int a;\n")
    return tmp_path


def test_misra_parses_dedups_and_suppresses(tmp_path, monkeypatch):
    run_misra = _fake_cppcheck(monkeypatch, "\n".join([
        "src/a.c:3:style:misra-c2012-10.4:misra violation",
        "src/a.c:3:style:misra-c2012-10.4:misra violation",           # same header twice
        "src/a.c:5:information:misra-c2012-2.5:not a finding",
        "nofile:0:information:checkersReport:Active checkers: 100/800",
        "src/a.c:7:style:misra-c2012-15.5:misra violation",           # suppressed
        "src/a.c:9:warning:uninitvar:Uninitialized variable: x",
    ]))
    proj = _misra_project(tmp_path)
    rep = run_misra(proj, {"suppress": ["15.5"]})
    fails = rep.failures
    assert [f.check for f in fails] == ["misra.10.4", "cppcheck.uninitvar"]
    assert (fails[0].file, fails[0].line_no) == ("src/a.c", 3)
    ok = run_misra(proj, {"suppress": ["15.5"], "max_violations": 2})
    assert ok.passed and {f.status for f in ok.findings} == {WARN, PASS}


@pytest.mark.parametrize("output, code", [
    ("Failed to execute addon 'misra' (command: 'python3 misra.py'). Exitcode is nonzero.", 0),
    ("", 2),
])
def test_misra_tool_failure_is_not_a_pass(tmp_path, monkeypatch, output, code):
    run_misra = _fake_cppcheck(monkeypatch, output, code)
    rep = run_misra(_misra_project(tmp_path), {})
    assert not rep.passed and rep.failures[0].check == "misra.tool"


# ---------------------------------------------------------------- SARIF

def test_sarif_locations(tmp_path):
    from svdgate.sarif import to_sarif
    spec = tmp_path / "fw" / "spec.yaml"
    spec.parent.mkdir()
    spec.write_text("device: STM32F407VG\npins:\n  PD12: {mode: output}\nperipherals:\n  USART2:\n    baud: 1\n")
    rep = Report(gate="registers")
    rep.add(Finding(FAIL, "usart.baud", "USART2.BRR", "baud", "115200", "57600", fix="USART2_BRR = 0x16D"))
    rep.add(Finding(WARN, "gpio.mode", "GPIOD.MODER[PD12]", "mode"))
    rep.add(Finding(PASS, "clock.freq", "RCC", "ok"))
    m = Report(gate="misra")
    f = m.add(Finding(FAIL, "misra.10.4", "src/a.c:3", "rule 10.4"))
    f.file, f.line_no = "src/a.c", 3
    log = to_sarif([rep, m], spec, root=tmp_path)
    assert log["version"] == "2.1.0"
    run = log["runs"][0]
    assert {r["id"] for r in run["tool"]["driver"]["rules"]} == {"registers/usart.baud", "registers/gpio.mode",
                                                                 "misra/misra.10.4"}
    res = run["results"]
    assert [r["level"] for r in res] == ["error", "warning", "error"]
    locs = [r["locations"][0]["physicalLocation"] for r in res]
    assert locs[0]["artifactLocation"]["uri"] == "fw/spec.yaml" and locs[0]["region"]["startLine"] == 5
    assert locs[1]["region"]["startLine"] == 3                       # the PD12 line
    assert locs[2]["artifactLocation"]["uri"] == "fw/src/a.c" and locs[2]["region"]["startLine"] == 3
    assert "Fix: USART2_BRR = 0x16D" in res[0]["message"]["text"]


# ---------------------------------------------------------------- CLI

def _cli(*argv):
    from svdgate.cli import main
    return main(list(argv))


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as e:
        _cli("--version")
    assert e.value.code == 0 and capsys.readouterr().out.startswith("svd-gate ")


def test_cli_check_snapshot_pass_and_fail(project, capsys):
    assert _cli("check", str(project / "spec.yaml"), "--snapshot", str(project / "good.json")) == 0
    assert _cli("check", str(project / "spec.yaml"), "--snapshot", str(project / "bad.json")) == 1
    assert "USART2.BRR" in capsys.readouterr().out


def test_cli_sarif_to_file(project, monkeypatch, capsys):
    monkeypatch.chdir(project)
    out = project / "out.sarif"
    rc = _cli("check", "spec.yaml", "--snapshot", "bad.json", "--format", "sarif", "-o", str(out))
    assert rc == 1
    log = json.loads(out.read_text())
    assert any(r["ruleId"] == "registers/usart.baud" for r in log["runs"][0]["results"])
    assert "FAIL" in capsys.readouterr().out          # a readable summary stays on the console


def test_cli_json(project, capsys):
    _cli("check", str(project / "spec.yaml"), "--snapshot", str(project / "good.json"), "--json")
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is True


def test_cli_needs(project, capsys):
    assert _cli("needs", str(project / "spec.yaml")) == 0
    assert "USART2.BRR" in capsys.readouterr().out
    assert _cli("needs", str(project / "spec.yaml"), "--json") == 0
    names = [r["name"] for r in json.loads(capsys.readouterr().out)]
    assert "RCC.CFGR" in names and "TIM2.EGR" not in names
    assert _cli("needs", str(project / "spec.yaml"), "--gdb", "-o", str(project / "dump.gdb")) == 0
    assert "printf" in (project / "dump.gdb").read_text()


@pytest.mark.parametrize("argv, needle", [
    (["check", "missing.yaml", "--snapshot", "x.json"], "error"),
    (["decode", "--value", "0x1"], "needs a register"),
    (["check", "{spec}", "--snapshot", "{good}", "--trace", "{good}"], "only one"),
    (["check", "{spec}", "--trace", "{good}", "--qemu-log", "{good}"], "only one"),
    (["check", "{spec}", "--qemu-log", "{good}"], "no memory_region_ops"),
    (["check", "{spec}", "--qemu-log", "{good}", "--qemu-base", "0x40004400"], "MR=ADDRESS"),
    (["check", "{spec}", "--snapshot", "{good}", "--qemu-base", "0x1=0x2"], "goes with --qemu-log"),
    (["run", ".", "--gates", "regsters"], "did you mean"),
])
def test_cli_errors_exit_2(project, capsys, argv, needle):
    argv = [a.format(spec=project / "spec.yaml", good=project / "good.json") for a in argv]
    with pytest.raises(SystemExit) as e:
        _cli(*argv)
    assert e.value.code == 2
    assert needle in capsys.readouterr().err


# ---------------------------------------------------------------- MCP

def _mcp(monkeypatch, root):
    pytest.importorskip("mcp")
    from svdgate import mcp_server
    monkeypatch.setattr(mcp_server, "ROOT", Path(root).resolve())
    return mcp_server.build_server()


def _call(server, name, args) -> str:
    import asyncio
    res = asyncio.run(server.call_tool(name, args))
    if isinstance(res, tuple):          # mcp 1.x: (content, structured)
        res = res[0]
    content = getattr(res, "content", res)
    return "\n".join(getattr(c, "text", str(c)) for c in content)


def test_mcp_tools_have_safety_hints(monkeypatch, project):
    import asyncio
    srv = _mcp(monkeypatch, project.parent)
    tools = {t.name: t for t in asyncio.run(srv.list_tools())}
    assert {"run_gates", "check_snapshot", "registers_needed", "decode_register"} <= set(tools)
    ann = tools["check_snapshot"].annotations
    assert ann is not None and getattr(ann, "read_only_hint", getattr(ann, "readOnlyHint", None)) is True


def test_mcp_snapshot_flow(monkeypatch, project):
    srv = _mcp(monkeypatch, project.parent)
    needed = json.loads(_call(srv, "registers_needed", {"project": project.name}))
    assert {"name": "USART2.BRR", "address": "0x40004408", "size": 32} in needed
    out = _call(srv, "check_snapshot", {"project": project.name, "registers": json.dumps(GOOD)})
    assert "PASS" in out
    bad = dict(GOOD, **{"USART2.BRR": "0x2d9"})
    out = _call(srv, "check_snapshot", {"project": project.name, "registers": json.dumps(bad)})
    assert "FAIL" in out and "USART2.BRR" in out


def test_mcp_errors_reach_the_agent(monkeypatch, project):
    srv = _mcp(monkeypatch, project.parent)
    with pytest.raises(Exception, match="did you mean 'registers'"):
        _call(srv, "run_gates", {"project": project.name, "gates": "regsters"})
    with pytest.raises(Exception, match="outside the server root"):
        _call(srv, "check_snapshot", {"project": "/", "registers": "{}"})
    with pytest.raises(Exception, match="JSON object"):
        _call(srv, "check_snapshot", {"project": project.name, "registers": "[1]"})
