"""svd-gate command line."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .gate import Gate, _is_file, decode, device_for, gdb_dump_script, load_spec, registers_needed
from .state import RegisterFile
from .trace import dump_jsonl, load_jsonl, load_snapshot, parse_qemu_log, parse_renode_log, parse_repl

SOURCES = "--snapshot, --trace, --renode-log or --qemu-log"


class UsageError(Exception):
    pass


def _qemu_bases(pairs) -> dict[str, int]:
    out = {}
    for p in pairs or []:
        mr, _, addr = p.partition("=")
        try:
            if not mr.strip():
                raise ValueError
            out[mr.strip()] = int(addr.strip(), 0)
        except ValueError:
            raise UsageError(f"--qemu-base takes MR=ADDRESS (e.g. 0x55d0c8a3e2f0=0x40004400), got {p!r}") from None
    return out


def _load_state(args, device) -> RegisterFile:
    given = [o for o in ("snapshot", "trace", "renode_log", "qemu_log") if getattr(args, o)]
    if len(given) > 1:
        raise UsageError(f"give only one of {SOURCES}")
    if args.qemu_base and not args.qemu_log:
        raise UsageError("--qemu-base goes with --qemu-log")
    if args.snapshot:
        return RegisterFile.from_snapshot(device, load_snapshot(args.snapshot, device))
    if args.trace:
        return RegisterFile.from_trace(device, load_jsonl(args.trace))
    if args.renode_log:
        if not args.repl:
            raise UsageError("--renode-log needs --repl (the platform .repl, for device base addresses)")
        bases = parse_repl(args.repl, args.renode_root)
        return RegisterFile.from_trace(device, parse_renode_log(Path(args.renode_log).read_text(), bases))
    if args.qemu_log:
        accesses = parse_qemu_log(Path(args.qemu_log).read_text(errors="replace"), _qemu_bases(args.qemu_base))
        if not accesses:
            raise ValueError(f"{args.qemu_log}: no memory_region_ops_read/write lines; run QEMU with "
                             "-d trace:memory_region_ops_read,trace:memory_region_ops_write -D FILE")
        return RegisterFile.from_trace(device, accesses)
    raise UsageError(f"give one of {SOURCES}")


def _fmt(args) -> str:
    return "json" if getattr(args, "json", False) else getattr(args, "format", "text")


def _emit(args, text: str, data: dict | None, reports: list, spec_path=None, project=None) -> None:
    fmt = _fmt(args)
    if fmt == "sarif":
        from .sarif import to_sarif
        out = json.dumps(to_sarif(reports, spec_path, project=project), indent=2)
    elif fmt == "json":
        out = json.dumps(data, indent=2)
    else:
        out = text
    if getattr(args, "output", None):
        Path(args.output).write_text(out + "\n")
        if fmt != "text":  # keep a human summary on the console for CI logs
            print(text if fmt == "sarif" else f"wrote {args.output}")
    else:
        print(out)


def cmd_check(args) -> int:
    spec = load_spec(args.spec)
    dev = device_for(spec, args.svd)
    rf = _load_state(args, dev)
    rep = Gate(spec, dev).check(rf)
    if args.elf:
        rep.annotate(args.elf, spec.get("_base"))
    spec_path = args.spec if _is_file(args.spec) else None
    _emit(args, rep.to_text(verbose=args.verbose), rep.to_json(), [rep], spec_path, spec.get("_base"))
    return 0 if rep.passed else 1


def cmd_decode(args) -> int:
    spec = load_spec(args.spec) if args.spec else {"_base": "."}
    dev = device_for(spec, args.svd)
    if args.value is not None:
        if not args.register:
            raise UsageError("decode --value needs a register, e.g. svd-gate decode RCC.CFGR --value 0x940A")
        reg = dev.register(args.register)
        v = int(args.value, 0)
        print(f"{reg.qualname()} @ {reg.address:#010x} = {v:#010x}")
        for f, fv in reg.decode(v):
            mark = "" if fv == f.get(reg.reset_value) else "   (changed from reset)"
            print(f"  [{f.msb:>2}:{f.lsb:<2}] {f.name:<14} = {f.describe(fv)}{mark}")
        rmask = reg.reserved_mask
        if (v ^ reg.reset_value) & rmask:
            print(f"  reserved bits differ from reset: {(v ^ reg.reset_value) & rmask:#x}")
        return 0
    rf = _load_state(args, dev)
    print(decode(dev, rf, only_written=not args.all))
    return 0


def cmd_needs(args) -> int:
    spec = load_spec(args.spec)
    regs = registers_needed(spec, device_for(spec, args.svd))
    if args.gdb:
        out = gdb_dump_script(regs)
    elif args.json:
        out = json.dumps([{**r, "address": f"{r['address']:#010x}"} for r in regs], indent=2)
    else:
        out = "\n".join(f"{r['name']:<22} {r['address']:#010x}" for r in regs)
    if args.output:
        Path(args.output).write_text(out if out.endswith("\n") else out + "\n")
    else:
        print(out, end="" if out.endswith("\n") else "\n")
    return 0


def cmd_run(args) -> int:
    from .pipeline import parse_gates, run_pipeline
    gates = parse_gates(args.gates)
    project = Path(args.project)
    spec_path = args.spec or (project / "spec.yaml")
    spec = load_spec(spec_path)
    v = run_pipeline(project, spec, gates, args.renode)
    if args.save_trace and v.sim is not None:
        dump_jsonl(v.sim.trace, args.save_trace)
    reports = [v.reports[g] for g in gates if g in v.reports]
    _emit(args, v.feedback(gates, verbose=args.verbose), v.to_json(), reports, spec_path, project)
    return 0 if v.passed(gates) else 1


def _single_gate(args, name: str) -> int:
    project = Path(args.project)
    spec_path = args.spec or (project / "spec.yaml")
    spec = load_spec(spec_path)
    if name == "misra":
        from .gates.misra import run_misra
        rep = run_misra(project, spec.get("misra") or {})
    else:
        from .gates.coverage import run_coverage
        rep = run_coverage(project, spec.get("coverage") or {})
    _emit(args, rep.to_text(verbose=args.verbose), rep.to_json(), [rep], spec_path, project)
    return 0 if rep.passed else 1


def cmd_misra(args) -> int:
    return _single_gate(args, "misra")


def cmd_coverage(args) -> int:
    return _single_gate(args, "coverage")


def cmd_mcp(args) -> int:
    from .mcp_server import main as mcp_main
    mcp_main(args.root)
    return 0


def cmd_agent(args) -> int:
    from .agent.loop import main as agent_main
    return agent_main(args)


def cmd_bench(args) -> int:
    from .bench import main as bench_main
    return bench_main(args)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="svd-gate", description="Register-level verification for firmware agents")
    ap.add_argument("--version", action="version", version=f"svd-gate {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def state_args(p):
        p.add_argument("--svd", help="SVD file (default: spec's svd, else the bundled STM32F407 core SVD)")
        p.add_argument("--snapshot", help="JSON/YAML {address or PERIPH.REG: value}")
        p.add_argument("--trace", help="JSON Lines access trace")
        p.add_argument("--renode-log", help="Renode log with LogAllPeripheralsAccess")
        p.add_argument("--repl", help="Renode platform .repl for --renode-log")
        p.add_argument("--renode-root", help="Renode install dir, to resolve 'using' includes")
        p.add_argument("--qemu-log", help="QEMU log of -d trace:memory_region_ops_read,trace:memory_region_ops_write")
        p.add_argument("--qemu-base", action="append", metavar="MR=ADDRESS",
                       help="region base for QEMU 2.5 and older, which log offsets (repeat per region)")

    def output_args(p, formats=("text", "json", "sarif")):
        p.add_argument("--format", choices=formats, default="text",
                       help="text (default), json, or sarif (GitHub code scanning)")
        p.add_argument("--json", action="store_true", help="same as --format json")
        p.add_argument("-o", "--output", help="write the report to a file instead of stdout")
        p.add_argument("-v", "--verbose", action="store_true", help="also list passing checks")

    p = sub.add_parser("check", help="check a register state against a spec")
    p.add_argument("spec")
    state_args(p)
    p.add_argument("--elf", help="map write PCs to source lines")
    output_args(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("decode", help="decode a register value, or a whole trace, field by field")
    p.add_argument("register", nargs="?", help="PERIPH.REG, with --value")
    p.add_argument("--value")
    p.add_argument("--spec")
    p.add_argument("--all", action="store_true", help="include registers never written")
    state_args(p)
    p.set_defaults(func=cmd_decode)

    p = sub.add_parser("needs", help="list the registers a spec's checks read (what to dump from a board)")
    p.add_argument("spec")
    p.add_argument("--svd", help="SVD file (default: spec's svd, else the bundled STM32F407 core SVD)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_true", help="JSON list of {name, address, size}")
    g.add_argument("--gdb", action="store_true",
                   help="a GDB script that prints them as a --snapshot JSON (run it against any GDB server)")
    p.add_argument("-o", "--output", help="write to a file instead of stdout")
    p.set_defaults(func=cmd_needs)

    p = sub.add_parser("run", help="build, simulate in Renode, and run the gates")
    p.add_argument("project")
    p.add_argument("--spec")
    p.add_argument("--gates", help="comma list of behavior,registers,misra,coverage (default: all)")
    p.add_argument("--renode")
    p.add_argument("--save-trace")
    output_args(p)
    p.set_defaults(func=cmd_run)

    for name, fn in (("misra", cmd_misra), ("coverage", cmd_coverage)):
        p = sub.add_parser(name, help=f"run only the {name} gate")
        p.add_argument("project")
        p.add_argument("--spec")
        output_args(p)
        p.set_defaults(func=fn)

    p = sub.add_parser("mcp", help="serve the tools over MCP (stdio)")
    p.add_argument("--root", default=".", help="directory projects must live under")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("agent", help="LLM agent that writes firmware until the gates pass")
    p.add_argument("project")
    p.add_argument("--oracle", choices=["behavior", "full"], default="full",
                   help="behavior = UART/pins only; full = behavior + registers + misra + coverage")
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--max-iters", type=int, default=30, help="model turns")
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--renode")
    p.add_argument("--log", help="write the transcript as JSON Lines")
    p.set_defaults(func=cmd_agent)

    p = sub.add_parser("bench", help="seeded-bug benchmark: behavior oracle vs svd-gate")
    p.add_argument("--project", default=None)
    p.add_argument("--mutations", default=None)
    p.add_argument("--renode")
    p.add_argument("--out", default="bench/results")
    p.add_argument("--only", help="comma list of mutation ids")
    p.set_defaults(func=cmd_bench)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except UsageError as e:
        ap.exit(2, f"svd-gate {args.cmd}: {e}\n")
    except (ValueError, KeyError, FileNotFoundError, OSError) as e:
        # spec problems, unknown registers, missing files: a message, not a traceback
        msg = e.args[0] if isinstance(e, KeyError) and e.args else e
        ap.exit(2, f"svd-gate {args.cmd}: error: {msg}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
