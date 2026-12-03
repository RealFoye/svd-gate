"""Run firmware in Renode and collect UART output, pin states and a register trace."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..trace import Access, parse_renode_log, parse_repl

_GPIO_LINE = re.compile(r"\((\d+), GPIO: (set|unset)\)")


def find_renode(explicit: str | None = None) -> str | None:
    for c in (explicit, os.environ.get("RENODE"), shutil.which("renode"), "/opt/renode/renode",
              str(Path.home() / "renode/renode")):
        if c and Path(c).exists():
            return str(Path(c).resolve())
    return None


@dataclass
class SimResult:
    ok: bool
    uart: dict[str, str] = field(default_factory=dict)
    pins: dict[str, int] = field(default_factory=dict)
    trace: list[Access] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    log_path: str = ""
    stdout: str = ""
    error: str = ""

    def summary(self) -> str:
        parts = [f"renode: {'ran' if self.ok else 'FAILED'}"]
        if self.error:
            parts.append(self.error)
        for k, v in self.uart.items():
            shown = v if len(v) < 400 else v[:400] + f"... ({len(v)} chars)"
            parts.append(f"{k} output: {shown!r}")
        if self.pins:
            parts.append("pins: " + ", ".join(f"{k}={'high' if v else 'low'}" for k, v in sorted(self.pins.items())))
        parts.append(f"{len(self.trace)} peripheral accesses traced")
        if self.warnings:
            parts.append(f"{len(self.warnings)} simulator warnings (e.g. {self.warnings[0]})")
        return "\n".join(parts)


class RenodeRunner:
    """Thin wrapper around a headless Renode run.

    ``platform`` is a board under Renode's ``platforms/boards`` (e.g.
    ``stm32f4_discovery``) or a path to a ``.repl``. ``ApplySVD`` lines that
    point at the network are dropped from the platform (they only add register
    names to Renode's log; svd-gate decodes with its own SVD), so runs work
    offline.
    """

    def __init__(self, renode: str | None = None, platform: str = "stm32f4_discovery", timeout: float = 120):
        self.renode = find_renode(renode)
        self.platform = platform
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return self.renode is not None

    @property
    def root(self) -> Path:
        return Path(self.renode).parent

    def _platform_file(self) -> Path:
        p = Path(self.platform)
        if p.suffix == ".repl" and p.exists():
            return p.resolve()
        cand = self.root / "platforms" / "boards" / f"{self.platform}.repl"
        if cand.exists():
            return cand
        cand = self.root / "platforms" / "cpus" / f"{self.platform}.repl"
        if cand.exists():
            return cand
        raise FileNotFoundError(f"Renode platform {self.platform!r} not found under {self.root}/platforms")

    def _localize(self, src: Path, dest_dir: Path, seen: dict) -> Path:
        """Copy a repl (and its includes) with network ApplySVD lines removed."""
        src = src.resolve()
        if src in seen:
            return seen[src]
        out = dest_dir / f"{len(seen)}_{src.name}"
        seen[src] = out
        lines = []
        for line in src.read_text().splitlines():
            if re.search(r"ApplySVD\s+@https?://", line):
                continue
            m = re.match(r'^(\s*)using\s+"([^"]+)"(.*)$', line)
            if m:
                inc = Path(m.group(2))
                cands = [self.root / inc, src.parent / inc]
                target = next((c for c in cands if c.exists()), None)
                if target is not None:
                    local = self._localize(target, dest_dir, seen)
                    line = f'{m.group(1)}using "{local}"{m.group(3)}'
            lines.append(line)
        out.write_text("\n".join(lines) + "\n")
        return out

    def run(self, elf: str | Path, seconds: float = 0.5, uarts=("usart2",), pins=(), workdir=None,
            extra_commands=()) -> SimResult:
        if not self.available:
            return SimResult(ok=False, error="Renode not found (set RENODE=/path/to/renode)")
        elf = Path(elf).resolve()
        if not elf.exists():
            return SimResult(ok=False, error=f"{elf} does not exist (build first)")
        wd = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="svdgate-renode-"))
        wd.mkdir(parents=True, exist_ok=True)
        repl = self._localize(self._platform_file(), wd, {})
        bases = parse_repl(repl, self.root)
        log = wd / "access.log"
        uart_files = {u: wd / f"{u}.txt" for u in uarts}
        for f in [log, *uart_files.values()]:
            f.unlink(missing_ok=True)
        port_devs = {}
        for pin in pins:
            port = pin.strip().upper()[1]
            dev = next((n for n in bases if n.lower() in (f"gpioport{port.lower()}", f"gpio{port.lower()}",
                                                           f"gpio_{port.lower()}")), None)
            if dev:
                port_devs[port] = dev
        cmds = ["mach create", f"machine LoadPlatformDescription @{repl}", f"sysbus LoadELF @{elf}"]
        for u, f in uart_files.items():
            cmds.append(f"sysbus.{u} CreateFileBackend @{f} true")
        cmds += ["sysbus LogAllPeripheralsAccess true", f"logFile @{log}", *extra_commands,
                 f'emulation RunFor "{seconds}"']
        markers = {}
        for port, dev in sorted(port_devs.items()):
            marker = f"__PORT_{port}__"
            markers[port] = marker
            cmds += [f'echo "{marker}"', f"sysbus.{dev} GetGPIOs"]
        cmds += ['echo "__END__"', "quit"]
        script = wd / "run.resc"
        script.write_text("\n".join(cmds) + "\n")
        try:
            proc = subprocess.run([self.renode, "--disable-xwt", "--console", "--plain", "-e", f"include @{script}"],
                                  capture_output=True, text=True, timeout=self.timeout, cwd=str(self.root))
            stdout = proc.stdout + proc.stderr
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else str(e.stdout or "")
            return SimResult(ok=False, error=f"Renode timed out after {self.timeout}s", stdout=out)
        res = SimResult(ok=True, log_path=str(log), stdout=stdout)
        if "__END__" not in stdout:
            res.ok = False
            res.error = "Renode did not finish the script: " + " | ".join(
                ln for ln in stdout.splitlines() if "rror" in ln or "No such" in ln)[:500]
        for u, f in uart_files.items():
            res.uart[u] = f.read_text(errors="replace") if f.exists() else ""
        log_text = log.read_text(errors="replace") if log.exists() else ""
        res.trace = parse_renode_log(log_text, bases)
        res.warnings = [ln.split("] ", 1)[-1] for ln in log_text.splitlines()
                        if "[WARNING]" in ln or "[ERROR]" in ln]
        if "CPU abort" in log_text or "HardFault" in stdout:
            res.warnings.insert(0, "CPU fault detected")
        for port, marker in markers.items():
            seg = stdout.split(marker, 1)[-1].split("__", 1)[0] if marker in stdout else ""
            states = {int(n): s == "set" for n, s in _GPIO_LINE.findall(seg)}
            for pin in pins:
                if pin.strip().upper()[1] == port:
                    n = int(pin.strip()[2:])
                    if n in states:
                        res.pins[pin.upper()] = int(states[n])
        return res
