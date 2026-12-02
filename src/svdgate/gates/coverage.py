"""Host unit-test coverage gate (gcc --coverage + gcov JSON)."""
from __future__ import annotations

import glob
import gzip
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..findings import FAIL, PASS, WARN, Finding, Report


def run_coverage(project: str | Path, cfg: dict | None = None, cc: str = "gcc") -> Report:
    """Compile ``tests`` + ``sources`` for the host with coverage, run, and gate on line/branch %.

    Tests are plain C programs that return non-zero on failure (any framework
    that builds into one executable works).
    """
    cfg = dict(cfg or {})
    project = Path(project).resolve()
    rep = Report(gate="coverage")
    if shutil.which(cc) is None or shutil.which("gcov") is None:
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
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        objs = []
        for s in srcs + tests:
            obj = td / (Path(s).stem + ".o")
            cmd = [cc, "-O0", "-g", "--coverage", "-fprofile-abs-path", "-c", s, "-o", str(obj)]
            for inc in cfg.get("include", ["src", "include"]):
                cmd += ["-I", str(project / inc)]
            cmd += [f"-D{d}" for d in cfg.get("defines", ["HOST_TEST=1"])]
            p = subprocess.run(cmd, capture_output=True, text=True, cwd=td)
            if p.returncode:
                rep.add(Finding(FAIL, "coverage.build", Path(s).name, "host build failed: " + p.stderr.strip()[:1500]))
                return rep
            objs.append(obj)
        exe = td / "unit_tests"
        p = subprocess.run([cc, "--coverage", *map(str, objs), "-o", str(exe)], capture_output=True, text=True)
        if p.returncode:
            rep.add(Finding(FAIL, "coverage.build", "link", p.stderr.strip()[:1500]))
            return rep
        run = subprocess.run([str(exe)], capture_output=True, text=True, cwd=td, timeout=120)
        tail = (run.stdout + run.stderr).replace(str(project) + "/", "").strip()[-1500:]
        rep.add(Finding(PASS if run.returncode == 0 else FAIL, "coverage.tests", "unit tests",
                        "host unit tests " + ("passed" if run.returncode == 0 else f"failed (exit {run.returncode})"),
                        actual=None if run.returncode == 0 else tail))
        rep.info["test output"] = tail.splitlines()[-1] if tail else ""
        lines_total = lines_hit = br_total = br_hit = 0
        src_names = {Path(s).resolve() for s in srcs}
        for obj in objs:
            if Path(str(obj)).stem not in {Path(s).stem for s in srcs}:
                continue
            g = subprocess.run(["gcov", "--json-format", "--branch-probabilities", "--stdout", str(obj)],
                               capture_output=True, cwd=td)
            data = g.stdout
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            for chunk in data.decode(errors="replace").splitlines():
                chunk = chunk.strip()
                if not chunk.startswith("{"):
                    continue
                doc = json.loads(chunk)
                for f in doc.get("files", []):
                    if Path(f["file"]).resolve() not in src_names:
                        continue
                    fl_tot = fl_hit = 0
                    for ln in f.get("lines", []):
                        fl_tot += 1
                        fl_hit += 1 if ln.get("count", 0) > 0 else 0
                        for b in ln.get("branches", []):
                            br_total += 1
                            br_hit += 1 if b.get("count", 0) > 0 else 0
                    lines_total += fl_tot
                    lines_hit += fl_hit
                    if fl_tot:
                        uncovered = [ln["line_number"] for ln in f.get("lines", []) if ln.get("count", 0) == 0]
                        if uncovered:
                            rep.info[f"uncovered lines in {Path(f['file']).name}"] = ", ".join(map(str, uncovered[:30]))
    line_pct = 100.0 * lines_hit / lines_total if lines_total else 0.0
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
