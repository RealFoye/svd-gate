# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `--qemu-log FILE` on `check` and `decode`: replay a QEMU log of the `memory_region_ops_read` /
  `memory_region_ops_write` trace events (`-d trace:... -D FILE`), with or without the
  `PID@time:` prefix, from QEMU 2.6 on (region offsets from QEMU 2.5 and older with
  `--qemu-base MR=ADDRESS`). `trace.parse_qemu_log` is the parser.
- `--format sarif` (and `-o FILE`) on `check`, `run`, `misra` and `coverage`, for GitHub code
  scanning. Results point at the source line that last wrote the register, the MISRA finding's line,
  or the `spec.yaml` line that asked for the check.
- `svd-gate needs SPEC [--json | --gdb]`: the registers a spec's checks read, and a GDB script that
  dumps them from a board as a `--snapshot` file.
- MCP tools `registers_needed` and `check_snapshot` for checking a real board, and MCP tool
  annotations (`readOnlyHint` and others) on every tool.
- spec.yaml validation: unknown keys, bad choices, pin names, assert shapes and regexes are reported
  together, with "did you mean" hints.
- Per-part STM32F4 limits (F401, F410/411/412/413, F405/407, F42x/43x/446/469/479) chosen from
  `device:`.
- Timer rate checks account for the repetition counter (RCR) and center-aligned mode.
- RCC enable-bit lookup for other STM32 naming schemes (L4/G4, G0, H7) and interrupt lookup for
  shared vectors such as `TIM1_UP_TIM10`.
- `svd-gate --version`; exit code 2 with a one-line message for bad arguments, specs or inputs.
- Coverage gate support for clang / Apple clang (`llvm-cov gcov` text output), so it runs on macOS.
- Timeouts for the build, MISRA and coverage steps (`timeout:` in each section).

### Fixed

- SVD `derivedFrom` is resolved for peripherals, clusters, registers, fields and enumerated values;
  derived peripherals keep their parent's registers and defaults.
- Trace replay of 8- and 16-bit registers: byte and halfword stores land in the right register,
  a word store across two halfword registers updates both, and padding bytes are ignored.
- `modifiedWriteValues` semantics (oneToClear, zeroToClear, oneToToggle, set, clear, ...).
- NVIC ISER/ICER are handled architecturally (all 16 registers), also when the SVD has no NVIC.
- Renode `.repl` parsing of one-line multi-registration blocks and `//` comments.
- Snapshots written with integer keys by `json.dumps` load at the right addresses.
- The PSC-reload warning no longer fires for snapshots, which have no write order.
- The ×2 timer clock rule is applied when the clocks come from `clocks:` rather than a clock tree.
- Hex strings (`"0x16d"`) are accepted in register asserts and pin `af:`.
- The MISRA gate fails when cppcheck or its addon fails, instead of reporting zero violations;
  `information` lines and duplicates are not counted.
- The coverage gate no longer merges object files of same-named sources, and fails when gcov
  produces no data.
- `run --gates` rejects unknown gate names instead of running none; firmware is only built when
  the behavior or registers gate needs it.
- The agent loop treats a `max_tokens` cut-off as unfinished, and returns any tool exception to the
  model as a tool error.
- MCP tool errors reach the client with their message under mcp 2.x (they were reported as a bare
  "Error executing tool").

## [0.1.0]

- First release: SVD loader, trace replay, STM32F4 clock tree and rules, Renode runner, MISRA and
  coverage gates, CLI, MCP server, agent loop and seeded-bug benchmark.
