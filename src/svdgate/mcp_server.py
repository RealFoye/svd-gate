"""MCP server (stdio). Gives any MCP-capable coding agent the gates as tools.

    svd-gate mcp --root ~/firmware

Claude Code: ``claude mcp add svd-gate -- svd-gate mcp --root .``

Besides the simulator loop (``run_gates``), ``registers_needed`` and
``check_snapshot`` let an agent check a *real board*: it reads the listed
registers with a debug-probe MCP server (or GDB) and passes the values in.
"""
from __future__ import annotations

import functools
import json
from pathlib import Path

ROOT = Path(".").resolve()


def _project(path: str) -> Path:
    p = (ROOT / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    if ROOT not in p.parents and p != ROOT:
        raise ValueError(f"{p} is outside the server root {ROOT}")
    if not (p / "spec.yaml").exists():
        raise ValueError(f"{p} has no spec.yaml")
    return p


def _annotations(**hints):
    """ToolAnnotations for mcp 1.x (camelCase fields) and 2.x (snake_case, camelCase aliases)."""
    try:
        from mcp.types import ToolAnnotations
        return ToolAnnotations.model_validate(hints)
    except Exception:  # noqa: BLE001 - very old mcp without annotations: run without them
        return None


def _tool_error():
    try:  # mcp >= 2
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp.exceptions import ToolError
    return ToolError


def _tool(mcp, **hints):
    """Register a tool. Expected failures (bad spec, unknown register, typo'd gate name, path
    outside the root) are raised as ``ToolError`` so the agent reads the message: mcp 2.x treats
    any other exception as a crash and shows the client only "Error executing tool <name>"."""
    ann = _annotations(**hints)
    register = None
    if ann is not None:
        try:
            register = mcp.tool(annotations=ann)
        except TypeError:
            register = None
    register = register or mcp.tool()
    tool_error = _tool_error()

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (ValueError, KeyError, OSError) as e:
                msg = e.args[0] if isinstance(e, KeyError) and e.args else e
                raise tool_error(str(msg)) from e
        return register(wrapper)
    return deco


def build_server():
    try:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP

    from .build import build
    from .gate import Gate, device_for, load_spec
    from .gate import registers_needed as _needed
    from .pipeline import parse_gates, run_pipeline
    from .state import RegisterFile

    mcp = FastMCP("svd-gate", instructions=(
        "Tools for writing bare-metal firmware against a spec.yaml. After every change call run_gates. "
        "Passing UART output in the simulator is NOT enough: the simulator ignores baud rates, clock gating "
        "and flash wait states; the 'registers' gate checks those against the SVD. Fix failures using the "
        "'fix' lines, which name the register, field and value. On real hardware, call registers_needed, "
        "read those registers with a debugger, and pass them to check_snapshot."))

    # building writes build/ in the project, so these are not read-only, but they are repeatable
    run_hints = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
    ro_hints = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}

    @_tool(mcp, **run_hints)
    def run_gates(project: str, gates: str = "behavior,registers,misra,coverage", verbose: bool = False) -> str:
        """Build the firmware, run it in Renode, and run the gates. Returns compact feedback.

        project: directory containing spec.yaml. gates: comma list of behavior, registers, misra, coverage.
        """
        p = _project(project)
        g = parse_gates(gates)
        return run_pipeline(p, load_spec(p / "spec.yaml"), g).feedback(g, verbose)

    @_tool(mcp, **run_hints)
    def build_firmware(project: str) -> str:
        """Cross-compile only. Returns compiler output."""
        p = _project(project)
        return build(p, load_spec(p / "spec.yaml").get("build")).summary()

    @_tool(mcp, **run_hints)
    def simulate(project: str) -> str:
        """Build and run in Renode; return UART output and pin levels (no register checks)."""
        p = _project(project)
        v = run_pipeline(p, load_spec(p / "spec.yaml"), ("behavior",))
        return v.feedback(("behavior",))

    @_tool(mcp, **run_hints)
    def check_registers(project: str, verbose: bool = False) -> str:
        """Build, simulate, and compare the final register state with spec.yaml field by field."""
        p = _project(project)
        v = run_pipeline(p, load_spec(p / "spec.yaml"), ("registers",))
        return v.feedback(("registers",), verbose)

    @_tool(mcp, **ro_hints)
    def registers_needed(project: str) -> str:
        """The registers spec.yaml's checks read, as JSON [{name, address, size}]. Read these from the
        board (debug probe or GDB) and pass {name: value} to check_snapshot."""
        p = _project(project)
        spec = load_spec(p / "spec.yaml")
        regs = _needed(spec, device_for(spec))
        return json.dumps([{**r, "address": f"{r['address']:#010x}"} for r in regs], indent=1)


    @_tool(mcp, **ro_hints)
    def check_snapshot(project: str, registers: str, verbose: bool = False) -> str:
        """Check register values read from a real board against spec.yaml (no build, no simulator).

        registers: JSON object {"PERIPH.REG" or "0xADDRESS": value}, values as numbers or "0x..." strings,
        e.g. {"USART2.BRR": "0x16d", "RCC.CFGR": "0x940a"}. Registers left out keep their reset values.
        """
        from .trace import _snapshot_address
        p = _project(project)
        spec = load_spec(p / "spec.yaml")
        dev = device_for(spec)
        try:
            raw = json.loads(registers)
        except json.JSONDecodeError as e:
            raise ValueError(f"registers must be a JSON object: {e}") from None
        if not isinstance(raw, dict):
            raise ValueError("registers must be a JSON object of name/address -> value")
        values = {}
        for k, v in raw.items():
            addr = dev.register(k).address if "." in k else _snapshot_address(k)
            values[addr] = int(v, 0) if isinstance(v, str) else int(v)
        rep = Gate(spec, dev).check(RegisterFile.from_snapshot(dev, values))
        return rep.to_text(verbose=verbose)

    @_tool(mcp, **ro_hints)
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

    @_tool(mcp, **ro_hints)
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
