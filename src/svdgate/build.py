"""Cross-compile firmware and map addresses back to source lines."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CFLAGS = ["-mcpu=cortex-m4", "-mthumb", "-O1", "-g3", "-ffreestanding", "-Wall", "-Wextra",
                  "-ffunction-sections", "-fdata-sections"]
DEFAULT_LDFLAGS = ["-nostdlib", "-Wl,--gc-sections"]


@dataclass
class BuildResult:
    ok: bool
    elf: str
    output: str

    def summary(self, limit: int = 3000) -> str:
        head = "build: OK" if self.ok else "build: FAILED"
        out = self.output.strip()
        if len(out) > limit:
            out = out[:limit] + "\n... (truncated)"
        return head + (("\n" + out) if out else "")


def toolchain(prefix: str = "arm-none-eabi-") -> str | None:
    return shutil.which(prefix + "gcc")


def build(project: str | Path, cfg: dict | None = None) -> BuildResult:
    """Build per the spec's ``build`` section.

    ``build: {command: "make"}`` runs a command in the project directory and
    expects ``elf``; otherwise sources/includes/linker script are compiled
    directly with arm-none-eabi-gcc.
    """
    project = Path(project).resolve()
    cfg = dict(cfg or {})
    elf = project / cfg.get("elf", "build/firmware.elf")
    elf.parent.mkdir(parents=True, exist_ok=True)
    timeout = float(cfg.get("timeout", 300))
    if cfg.get("command"):
        try:
            p = subprocess.run(cfg["command"], shell=True, cwd=project, capture_output=True, text=True,
                               timeout=timeout)
        except subprocess.TimeoutExpired:
            return BuildResult(False, str(elf), f"build command timed out after {timeout:g}s: {cfg['command']}")
        return BuildResult(p.returncode == 0 and elf.exists(), str(elf), p.stdout + p.stderr)
    gcc = toolchain(cfg.get("prefix", "arm-none-eabi-"))
    if gcc is None:
        return BuildResult(False, str(elf), "arm-none-eabi-gcc not found (apt install gcc-arm-none-eabi)")
    srcs = []
    for pat in cfg.get("sources", ["src/*.c"]):
        srcs += sorted(project.glob(pat))
    if not srcs:
        return BuildResult(False, str(elf), f"no sources match {cfg.get('sources', ['src/*.c'])}")
    cmd = [gcc, *cfg.get("cflags", DEFAULT_CFLAGS)]
    for inc in cfg.get("include", ["include", "src"]):
        cmd += ["-I", str(project / inc)]
    for d in cfg.get("defines", []):
        cmd.append(f"-D{d}")
    cmd += [str(s) for s in srcs]
    cmd += ["-T", str(project / cfg.get("linker_script", "link.ld")), *cfg.get("ldflags", DEFAULT_LDFLAGS),
            "-o", str(elf)]
    if elf.exists():
        elf.unlink()
    try:
        p = subprocess.run(cmd, cwd=project, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return BuildResult(False, str(elf), f"compiler timed out after {timeout:g}s")
    out = (p.stdout + p.stderr).replace(str(project) + "/", "")
    return BuildResult(p.returncode == 0 and elf.exists(), str(elf), out)


def addr2line_locs(elf: str | Path, addrs: list[int], prefix: str = "arm-none-eabi-"
                   ) -> dict[int, tuple[str, str | None, int | None]]:
    """{pc: (function, source path or None, line or None)} via binutils addr2line."""
    tool = shutil.which(prefix + "addr2line")
    if not tool or not addrs or not Path(elf).exists():
        return {}
    uniq = sorted(set(a for a in addrs if a is not None))
    try:
        p = subprocess.run([tool, "-f", "-C", "-e", str(elf), *[hex(a & ~1) for a in uniq]],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = p.stdout.splitlines()
    out = {}
    for i, a in enumerate(uniq):
        try:
            fn, loc = lines[2 * i], lines[2 * i + 1]
        except IndexError:
            break
        path, _, ln = loc.split(" ")[0].rpartition(":")
        if "??" in path or not path:
            out[a] = (fn, None, None)
        else:
            out[a] = (fn, path, int(ln) if ln.isdigit() else None)
    return out


def addr2line(elf: str | Path, addrs: list[int], prefix: str = "arm-none-eabi-") -> dict[int, str]:
    """{pc: "function (file.c:line)"}."""
    out = {}
    for a, (fn, path, ln) in addr2line_locs(elf, addrs, prefix).items():
        out[a] = f"{fn} ({Path(path).name}:{ln})" if path else fn
    return out
