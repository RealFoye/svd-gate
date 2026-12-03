"""MISRA C:2012 gate via cppcheck's misra addon.

cppcheck ships the checker but not the rule texts (they are MISRA's copyright),
so findings are reported by rule number. Point ``rule_texts`` at your licensed
rule-text file to get headlines.
"""
from __future__ import annotations

import glob
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..findings import FAIL, PASS, WARN, Finding, Report

_LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):(?P<sev>\w+):(?P<id>[^:]+):(?P<msg>.*)$")
# cppcheck status chatter, not findings (e.g. "Limiting analysis of branches" on newer versions)
_IGNORED_IDS = {"missingIncludeSystem", "unmatchedSuppression", "checkersReport", "missingInclude",
                "normalCheckLevelMaxBranches", "toomanyconfigs", "unknownMacro"}
_TOOL_FAILURE = re.compile(r"Failed to execute addon|Bailing out from analysis|addon .* failed|"
                           r"cppcheck: error|No such file or directory", re.I)


def run_misra(project: str | Path, cfg: dict | None = None) -> Report:
    cfg = dict(cfg or {})
    project = Path(project).resolve()
    rep = Report(gate="misra")
    cpp = shutil.which("cppcheck")
    if cpp is None:
        rep.add(Finding(WARN, "misra.tool", "cppcheck", "cppcheck not installed; MISRA gate skipped"))
        return rep
    files = []
    for pat in cfg.get("sources", ["src/*.c"]):
        files += sorted(glob.glob(str(project / pat)))
    if not files:
        rep.add(Finding(WARN, "misra.sources", str(project), "no sources to check"))
        return rep
    suppress = {str(s) for s in cfg.get("suppress", [])}
    with tempfile.TemporaryDirectory() as td:
        addon = {"script": "misra.py", "args": []}
        if cfg.get("rule_texts"):
            addon["args"].append(f"--rule-texts={Path(cfg['rule_texts']).resolve()}")
        addon_json = Path(td) / "misra.json"
        addon_json.write_text(json.dumps(addon))
        # unix32: 32-bit int/long/pointers, as on a Cortex-M
        cmd = [cpp, f"--addon={addon_json}", "--enable=style,warning,portability", "--inline-suppr", "--quiet",
               "--template={file}:{line}:{severity}:{id}:{message}", f"--cppcheck-build-dir={td}",
               "--std=c99", "--platform=unix32"]
        for inc in cfg.get("include", ["src", "include"]):
            if (project / inc).exists():
                cmd += ["-I", str(project / inc)]
        cmd += files
        timeout = float(cfg.get("timeout", 600))
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, cwd=project, timeout=timeout)
        except subprocess.TimeoutExpired:
            rep.add(Finding(FAIL, "misra.tool", "cppcheck", f"cppcheck did not finish in {timeout:g}s"))
            return rep
    output = p.stderr + p.stdout
    # a crashed addon (no Python, broken misra.py) reports nothing: that must not read as "0 violations"
    broken = [ln.strip() for ln in output.splitlines() if _TOOL_FAILURE.search(ln) and not _LINE.match(ln.strip())]
    if broken or p.returncode not in (0, 1):
        rep.add(Finding(FAIL, "misra.tool", "cppcheck",
                        f"cppcheck or its MISRA addon failed (exit {p.returncode}); results would be incomplete",
                        actual=" | ".join(broken)[:800] or output.strip()[-800:]))
        return rep
    counts: dict[str, int] = {}
    n = 0
    seen: set[tuple[str, str, str]] = set()
    for line in output.splitlines():
        m = _LINE.match(line.strip())
        if not m:
            continue
        rid = m.group("id")
        if m.group("sev") == "information" or rid in _IGNORED_IDS:
            continue
        rule = rid.replace("misra-c2012-", "") if rid.startswith("misra-c2012-") else None
        if rule is not None and rule in suppress:
            continue
        key = (m.group("file"), m.group("line"), rid)
        if key in seen:  # a header included from two sources is reported twice
            continue
        seen.add(key)
        n += 1
        counts[rule or rid] = counts.get(rule or rid, 0) + 1
        try:
            fname = (project / m.group("file")).resolve().relative_to(project).as_posix()
        except ValueError:
            fname = Path(m.group("file")).name
        label = f"MISRA C:2012 rule {rule}" if rule else f"cppcheck {rid}"
        msg = m.group("msg").strip()
        if rule and (msg.startswith("misra violation") or not msg):
            msg = "see the rule text"
        f = Finding(FAIL, f"misra.{rule}" if rule else f"cppcheck.{rid}", f"{fname}:{m.group('line')}",
                    f"{label}: {msg}")
        f.file, f.line_no = fname, int(m.group("line"))
        rep.add(f)
    limit = int(cfg.get("max_violations", 0))
    if n <= limit:
        for f in rep.findings:
            f.status = WARN
        rep.add(Finding(PASS, "misra.total", "sources", f"{n} violation(s), limit {limit}"))
    rep.info["violations by rule"] = ", ".join(f"{k}x{v}" for k, v in sorted(counts.items())) or "none"
    if suppress:
        rep.info["suppressed rules"] = ", ".join(sorted(suppress))
    return rep
