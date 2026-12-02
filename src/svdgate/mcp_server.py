"""MCP server (stdio). Gives any MCP-capable coding agent the gates as tools.

    svd-gate mcp --root ~/firmware

Claude Code: ``claude mcp add svd-gate -- svd-gate mcp --root .``
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(".").resolve()


def _project(path: str) -> Path:
    p = (ROOT / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    if ROOT not in p.parents and p != ROOT:
        raise ValueError(f"{p} is outside the server root {ROOT}")
    if not (p / "spec.yaml").exists():
        raise ValueError(f"{p} has no spec.yaml")
    return p


def build_server():
    try:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP

    from .build import build
    from .gate import device_for, load_spec
    from .pipeline import ALL_GATES, run_pipeline

    mcp = FastMCP("svd-gate", instructions=(
        "Tools for writing bare-metal firmware against a spec.yaml. After every change call run_gates. "
        "Passing UART output in the simulator is NOT enough: the simulator ignores baud rates, clock gating "
        "and flash wait states; the 'registers' gate checks those against the SVD. Fix failures using the "
        "'fix' lines, which name the register, field and value."))

    @mcp.tool()
    def run_gates(project: str, gates: str = "behavior,registers,misra,coverage", verbose: bool = False) -> str:
        """Build the firmware, run it in Renode, and run the gates. Returns compact feedback.

        project: directory containing spec.yaml. gates: comma list of behavior, registers, misra, coverage.
        """
        p = _project(project)
        g = tuple(x.strip() for x in gates.split(",") if x.strip()) or ALL_GATES
        return run_pipeline(p, load_spec(p / "spec.yaml"), g).feedback(g, verbose)

    @mcp.tool()
    def build_firmware(project: str) -> str:
        """Cross-compile only. Returns compiler output."""
        p = _project(project)
        return build(p, load_spec(p / "spec.yaml").get("build")).summary()

    @mcp.tool()
    def simulate(project: str) -> str:
        """Build and run in Renode; return UART output and pin levels (no register checks)."""
        p = _project(project)
        v = run_pipeline(p, load_spec(p / "spec.yaml"), ("behavior",))
        return v.feedback(("behavior",))

    @mcp.tool()
    def check_registers(project: str, verbose: bool = False) -> str:
        """Build, simulate, and compare the final register state with spec.yaml field by field."""
        p = _project(project)
        v = run_pipeline(p, load_spec(p / "spec.yaml"), ("registers",))
        return v.feedback(("registers",), verbose)

    @mcp.tool()
    def decode_register(register: str, value: str, project: str = "") -> str:
        """Decode a register value field by field, e.g. register='RCC.CFGR', value='0x9402'."""
        spec = load_spec(_project(project) / "spec.yaml") if project else {"_base": "."}
        dev = device_for(spec)
        reg = dev.register(register)
        v = int(value, 0)
        lines = [f"{reg.qualname()} @ {reg.address:#010x} = {v:#010x}"]
        for f, fv in reg.decode(v):
            lines.append(f"  [{f.msb}:{f.lsb}] {f.name} = {f.describe(fv)}")
        return "\n".join(lines)

    @mcp.tool()
    def list_registers(peripheral: str, project: str = "") -> str:
        """List a peripheral's registers and fields (offsets, bit ranges, reset values)."""
        spec = load_spec(_project(project) / "spec.yaml") if project else {"_base": "."}
        dev = device_for(spec)
        p = dev.peripheral(peripheral)
        out = [f"{p.name} @ {p.base:#010x} IRQs={p.interrupts}"]
        for r in p.registers:
            out.append(f"  {r.name} +{r.offset:#x} reset={r.reset_value:#010x}: " +
                       ", ".join(f"{f.name}[{f.msb}:{f.lsb}]" for f in sorted(r.fields, key=lambda x: -x.lsb)
                                 if not f.synthetic))
        return "\n".join(out)

    return mcp


def main(root: str = ".") -> None:
    global ROOT
    ROOT = Path(root).resolve()
    build_server().run()
