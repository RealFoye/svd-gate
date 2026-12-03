"""Host unit-test coverage gate (``--coverage`` + gcov).

Works with GCC (gcov's JSON output, GCC 9+) and with clang / Apple clang
(``llvm-cov gcov``, which macOS installs as ``gcov``; its text ``.gcov``
output is parsed instead).
"""
from __future__ import annotations

import glob
import gzip
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..findings import FAIL, PASS, WARN, Finding, Report

_GCOV_LINE = re.compile(r"^\s*(?P<count>[^:]+):\s*(?P<line>\d+):")
_GCOV_BRANCH = re.compile(r"^branch\s+\d+\s+(?:taken\s+(?P<n>\d+)|never executed)")


def _is_clang(cc: str) -> bool:
    try:
        out = subprocess.run([cc, "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "clang" in out.lower()


def _gcov_json_supported(gcov: str) -> bool:
    try:
        out = subprocess.run([gcov, "--help"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return "--json-format" in (out.stdout + out.stderr)


def parse_gcov_text(text: str) -> tuple[str | None, dict[int, int], list[int]]:
    """Parse one ``.gcov`` file: (source path, {line: count}, [branch taken counts])."""
    source = None
    lines: dict[int, int] = {}
    branches: list[int] = []
    for raw in text.splitlines():
        b = _GCOV_BRANCH.match(raw)
        if b:
            branches.append(int(b.group("n") or 0))
            continue
        m = _GCOV_LINE.match(raw)
        if not m:
            continue
        count, ln = m.group("count").strip(), int(m.group("line"))
        if ln == 0:
            if raw.split(":", 2)[2].startswith("Source:"):
                source = raw.split(":", 2)[2][len("Source:"):].strip()
            continue
        if count == "-":
            continue
        if count.startswith(("#####", "=====", "$$$$$", "%%%%%")):
            lines[ln] = 0
            continue
        try:
            lines[ln] = int(count.rstrip("*"))
        except ValueError:
            continue
    return source, lines, branches


def parse_gcov_json(data: bytes, src_names: set[Path], cwd: Path | None = None):
    """Yield (source, {line: count}, [branch counts]) from gcov JSON output (one or more documents,
    one per line or pretty-printed, optionally gzipped) for the sources in ``src_names``."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    text = data.decode(errors="replace")
    dec = json.JSONDecoder()
    i = 0
    while True:
        j = text.find("{", i)
        if j < 0:
            return
        try:
            doc, i = dec.raw_decode(text, j)
        except json.JSONDecodeError:
            i = j + 1
            continue
        if not isinstance(doc, dict):
            continue
        base = Path(doc.get("current_working_directory") or cwd or ".")
        for f in doc.get("files", []):
            name = Path(f.get("file", ""))
            if not name.is_absolute():
                name = base / name
            if name.resolve() not in src_names:
                continue
            lines = {ln["line_number"]: ln.get("count", 0) for ln in f.get("lines", [])}
            branches = [b.get("count", 0) for ln in f.get("lines", []) for b in ln.get("branches", [])]
            yield str(name), lines, branches


def _collect_json(gcov: str, obj: Path, cwd: Path, src_names: set[Path]):
    g = subprocess.run([gcov, "--json-format", "--branch-probabilities", "--stdout", str(obj)],
                       capture_output=True, cwd=cwd, timeout=120)
    yield from parse_gcov_json(g.stdout, src_names, cwd)


def _collect_text(gcov: str, obj: Path, outdir: Path, src_names: set[Path]):
    outdir.mkdir(parents=True, exist_ok=True)
    subprocess.run([gcov, "-b", "-c", "-o", str(obj), str(obj)], capture_output=True, cwd=outdir, timeout=120)
    for gf in sorted(outdir.glob("*.gcov")):
        source, lines, branches = parse_gcov_text(gf.read_text(errors="replace"))
        if source and Path(source).resolve() in src_names:
            yield source, lines, branches


def run_coverage(project: str | Path, cfg: dict | None = None, cc: str = "gcc") -> Report:
    """Compile ``tests`` + ``sources`` for the host with coverage, run, and gate on line/branch %.

    Tests are plain C programs that return non-zero on failure (any framework
    that builds into one executable works).
    """
    cfg = dict(cfg or {})
    project = Path(project).resolve()
    rep = Report(gate="coverage")
    gcov = shutil.which("gcov")
    if shutil.which(cc) is None or gcov is None:
        rep.add(Finding(WARN, "coverage.tool", cc, "host gcc/gcov not found; coverage gate skipped"))
        return rep
    srcs, tests = [], []
    for pat in cfg.get("sources", []):
        srcs += sorted(glob.glob(str(project / pat)))
    for pat in cfg.get("tests", []):
        tests += sorted(glob.glob(str(project / pat)))
    if not srcs or not tests:
        rep.add(Finding(FAIL, "coverage.config", str(project), "coverage needs both sources and tests"))
        return rep
    clang = _is_clang(cc)
    use_json = not clang and _gcov_json_supported(gcov)
    rep.info["toolchain"] = f"{'clang' if clang else 'gcc'} + {'gcov JSON' if use_json else 'gcov text'}"
    lines_total = lines_hit = br_total = br_hit = 0
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        objs: list[tuple[Path, bool]] = []
        for i, s in enumerate(srcs + tests):
            # index prefix: src/util.c and tests/util.c must not share an object (or .gcda) file
            obj = td / f"{i:02d}_{Path(s).stem}.o"
            cmd = [cc, "-O0", "-g", "--coverage", "-c", s, "-o", str(obj)]
            if not clang:
                cmd.insert(3, "-fprofile-abs-path")
            for inc in cfg.get("include", ["src", "include"]):
                cmd += ["-I", str(project / inc)]
            cmd += [f"-D{d}" for d in cfg.get("defines", ["HOST_TEST=1"])]
            p = subprocess.run(cmd, capture_output=True, text=True, cwd=td)
            if p.returncode:
                rep.add(Finding(FAIL, "coverage.build", Path(s).name, "host build failed: " + p.stderr.strip()[:1500]))
                return rep
            objs.append((obj, i < len(srcs)))
        exe = td / "unit_tests"
        p = subprocess.run([cc, "--coverage", *(str(o) for o, _ in objs), "-o", str(exe)], capture_output=True,
                           text=True)
        if p.returncode:
            rep.add(Finding(FAIL, "coverage.build", "link", p.stderr.strip()[:1500]))
            return rep
        timeout = float(cfg.get("timeout", 120))
        try:
            run = subprocess.run([str(exe)], capture_output=True, text=True, cwd=td, timeout=timeout)
        except subprocess.TimeoutExpired:
            rep.add(Finding(FAIL, "coverage.tests", "unit tests",
                            f"host unit tests did not finish in {timeout:g}s (infinite loop?)"))
            return rep
        tail = (run.stdout + run.stderr).replace(str(project) + "/", "").strip()[-1500:]
        rep.add(Finding(PASS if run.returncode == 0 else FAIL, "coverage.tests", "unit tests",
                        "host unit tests " + ("passed" if run.returncode == 0 else f"failed (exit {run.returncode})"),
                        actual=None if run.returncode == 0 else tail))
        rep.info["test output"] = tail.splitlines()[-1] if tail else ""
        src_names = {Path(s).resolve() for s in srcs}
        seen: set[str] = set()
        for k, (obj, is_src) in enumerate(objs):
            if not is_src:
                continue
            got = list(_collect_json(gcov, obj, td, src_names)) if use_json else []
            if not got:  # no JSON support, or it gave nothing usable: the text format always works
                got = _collect_text(gcov, obj, td / f"gcov{k}", src_names)
            for fname, lines, branches in got:
                key = str(Path(fname).resolve())
                if key in seen:  # a header's lines show up once per object that includes it
                    continue
                seen.add(key)
                lines_total += len(lines)
                lines_hit += sum(1 for c in lines.values() if c > 0)
                br_total += len(branches)
                br_hit += sum(1 for c in branches if c > 0)
                uncovered = sorted(ln for ln, c in lines.items() if c == 0)
                if uncovered:
                    rep.info[f"uncovered lines in {Path(fname).name}"] = ", ".join(map(str, uncovered[:30]))
    if lines_total == 0:
        rep.add(Finding(FAIL, "coverage.data", "gcov",
                        "gcov produced no line data for the sources; check that gcov matches the compiler "
                        f"({cc}) and that the tests call into {', '.join(Path(s).name for s in srcs)}"))
        return rep
    line_pct = 100.0 * lines_hit / lines_total
    br_pct = 100.0 * br_hit / br_total if br_total else 100.0
    rep.info["line coverage"] = f"{line_pct:.1f}% ({lines_hit}/{lines_total})"
    rep.info["branch coverage"] = f"{br_pct:.1f}% ({br_hit}/{br_total})"
    for key, val, label in (("min_line_pct", line_pct, "line"), ("min_branch_pct", br_pct, "branch")):
        if key in cfg:
            want = float(cfg[key])
            ok = val + 1e-9 >= want
            rep.add(Finding(PASS if ok else FAIL, f"coverage.{label}", "unit tests",
                            f"{label} coverage {val:.1f}%", f">= {want:g}%", f"{val:.1f}%",
                            None if ok else "add host tests for the uncovered lines listed above"))
    return rep
