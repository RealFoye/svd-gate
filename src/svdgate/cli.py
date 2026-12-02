"""svd-gate command line."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .gate import Gate, decode, device_for, load_spec
from .state import RegisterFile
from .trace import dump_jsonl, load_jsonl, load_snapshot, parse_renode_log, parse_repl


def _load_state(args, device) -> RegisterFile:
    if args.snapshot:
        return RegisterFile.from_snapshot(device, load_snapshot(args.snapshot, device))
    if args.trace:
        return RegisterFile.from_trace(device, load_jsonl(args.trace))
    if args.renode_log:
        if not args.repl:
            sys.exit("--renode-log needs --repl (the platform .repl, for device base addresses)")
        bases = parse_repl(args.repl, args.renode_root)
        return RegisterFile.from_trace(device, parse_renode_log(Path(args.renode_log).read_text(), bases))
    sys.exit("give one of --snapshot, --trace or --renode-log")


def cmd_check(args) -> int:
    spec = load_spec(args.spec)
    dev = device_for(spec, args.svd)
    rf = _load_state(args, dev)
    rep = Gate(spec, dev).check(rf)
    if args.elf:
        rep.annotate(args.elf)
    print(rep.dumps() if args.json else rep.to_text(verbose=args.verbose))
    return 0 if rep.passed else 1


def cmd_decode(args) -> int:
    spec = load_spec(args.spec) if args.spec else {"_base": "."}
    dev = device_for(spec, args.svd)
    if args.value is not None:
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


def cmd_run(args) -> int:
    from .pipeline import ALL_GATES, run_pipeline
    gates = tuple(args.gates.split(",")) if args.gates else ALL_GATES
    project = Path(args.project)
    spec = load_spec(args.spec or (project / "spec.yaml"))
    v = run_pipeline(project, spec, gates, args.renode)
    if args.save_trace and v.sim is not None:
        dump_jsonl(v.sim.trace, args.save_trace)
    print(json.dumps(v.to_json(), indent=2) if args.json else v.feedback(gates, verbose=args.verbose))
    return 0 if v.passed(gates) else 1


def cmd_misra(args) -> int:
    from .gates.misra import run_misra
    project = Path(args.project)
    spec = load_spec(args.spec or (project / "spec.yaml"))
    rep = run_misra(project, spec.get("misra") or {})
    print(rep.to_text(verbose=args.verbose))
    return 0 if rep.passed else 1


def cmd_coverage(args) -> int:
    from .gates.coverage import run_coverage
    project = Path(args.project)
    spec = load_spec(args.spec or (project / "spec.yaml"))
    rep = run_coverage(project, spec.get("coverage") or {})
    print(rep.to_text(verbose=args.verbose))
    return 0 if rep.passed else 1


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
    sub = ap.add_subparsers(dest="cmd", required=True)

    def state_args(p):
        p.add_argument("--svd", help="SVD file (default: spec's svd, else the bundled STM32F407 core SVD)")
        p.add_argument("--snapshot", help="JSON/YAML {address or PERIPH.REG: value}")
        p.add_argument("--trace", help="JSON Lines access trace")
        p.add_argument("--renode-log", help="Renode log with LogAllPeripheralsAccess")
        p.add_argument("--repl", help="Renode platform .repl for --renode-log")
        p.add_argument("--renode-root", help="Renode install dir, to resolve 'using' includes")

    p = sub.add_parser("check", help="check a register state against a spec")
    p.add_argument("spec")
    state_args(p)
    p.add_argument("--elf", help="map write PCs to source lines")
    p.add_argument("--json", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("decode", help="decode a register value, or a whole trace, field by field")
    p.add_argument("register", nargs="?", help="PERIPH.REG, with --value")
    p.add_argument("--value")
    p.add_argument("--spec")
    p.add_argument("--all", action="store_true", help="include registers never written")
    state_args(p)
    p.set_defaults(func=cmd_decode)

    p = sub.add_parser("run", help="build, simulate in Renode, and run the gates")
    p.add_argument("project")
    p.add_argument("--spec")
    p.add_argument("--gates", help="comma list of behavior,registers,misra,coverage")
    p.add_argument("--renode")
    p.add_argument("--save-trace")
    p.add_argument("--json", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_run)

    for name, fn in (("misra", cmd_misra), ("coverage", cmd_coverage)):
        p = sub.add_parser(name, help=f"run only the {name} gate")
        p.add_argument("project")
        p.add_argument("--spec")
        p.add_argument("-v", "--verbose", action="store_true")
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
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
