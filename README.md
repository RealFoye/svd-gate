# svd-gate

**English** | [简体中文](README.zh-CN.md)

Register-level verification for firmware written by AI agents.

Agents that write embedded C now close the loop in a simulator: compile, run in
QEMU or Renode, read the UART, fix, repeat. The trouble is what the simulator
does not model. Renode prints your `"boot ok"` with the baud-rate register set
for the wrong clock, with the USART's clock gate off, with the pin left on the
wrong alternate function, and at 168 MHz with zero flash wait states. All of
those pass a UART check and fail on the board.

svd-gate replays every register write the firmware made in the simulator,
decodes the final state with the chip's SVD, and checks it against a short
`spec.yaml`: clock tree, baud rate, timer rate, pin modes, interrupts. Each
failure names the register, the field, the value that is there, and the value
that should be, so an agent can fix it in one step.

```
firmware.c ──► arm-none-eabi-gcc ──► Renode ──┬─► UART text, pin levels ──► behavior gate     (what agents check today)
                                              └─► every register write ──► SVD decode ──► spec ──► registers gate
                                   cppcheck MISRA addon ──► misra gate      host unit tests + gcov ──► coverage gate
```

## What it catches that a UART check does not

Measured with the seeded-bug benchmark in [`bench/`](bench/): 35 edits to a
known-good STM32F407 firmware ([`examples/f4-uart-timer`](examples/f4-uart-timer)),
each run once in Renode and judged by both oracles from the same run.

| oracle | bugs failed (27) | bugs warned only | false alarms on 8 correct variants |
|---|---|---|---|
| UART text + pin levels (what simulation-loop agents check) | 3 (11 %) | 0 | 0 |
| UART + pins + svd-gate | 26 (96 %) | 1 | 0 |

| bug category | bugs | caught from UART/pins | caught with svd-gate |
|---|---|---|---|
| USART (baud from wrong clock, UE/TE off, parity, stop bits, OVER8) | 9 | 0 | 9 |
| clock tree (flash wait states, APB1 over 42 MHz, PLL out of range) | 6 | 0 | 6 |
| pins (clock gate, AF, mode, wrong LED pin) | 7 | 1 | 7 |
| timer and IRQ (x2 timer clock, off-by-one, clock gate, NVIC, UIE) | 5 | 2 | 4 |

The one bug that only gets a warning is an ARR off-by-one: 999 Hz instead of
1000 Hz, inside the spec's default 0.5 % tolerance. svd-gate warns that an
exact divisor exists; set `tolerance_pct: 0` to make it a failure. The three
bugs the UART check does catch are the ones that change the output itself
(LED on the wrong pin, timer interrupt never enabled).

The full table, with the finding svd-gate printed for each case, is in
[`bench/results/summary.md`](bench/results/summary.md).

How the labels were set: each mutation's effect on a real STM32F407 was worked
out from the reference manual (RM0090) and the Discovery board schematic. **The
labels have not been checked on a physical board.** The eight "ok" variants
are different-but-correct ways to meet the same spec (BSRR vs ODR, another
PSC/ARR factorisation, OVER8 with its own BRR, PLLM=4/PLLN=168, more wait
states than needed, ...); they measure false alarms.

What the simulator ignores, from our Renode 1.15.3 runs: the BRR value, RCC
clock gates, USART UE and TE, GPIO alternate-function selection, flash
latency, and the PLL configuration. Renode's timers run at a fixed 10 MHz
from the platform file, whatever RCC says. Only setting PCE or M on the USART
produced a log warning.

## How this differs from existing work

| | checks | oracle |
|---|---|---|
| EmbedGym (arXiv 2611.21845), closed-loop ESP32 + QEMU agents (arXiv 2610.11447), DS2Agent, Embedder | firmware behaviour in a simulator or on a board | UART text, test output, pin levels |
| svd-gate | the register state that behaviour came from | SVD-decoded fields vs a spec, clock-tree arithmetic, chip limits |

svd-gate is not a new simulator and not a new agent. It is a gate you add to
the loop those systems already run, so "it printed the right thing" stops
being the definition of done. It also ships a small agent and an MCP server so
the comparison can be run end to end.

## Install

```sh
pip install -e ".[all]"            # svd-gate, MCP server, agent
sudo apt install gcc-arm-none-eabi libnewlib-arm-none-eabi cppcheck
tools/install_renode.sh            # Renode 1.15.3 portable, from GitHub releases
export RENODE=~/renode/renode
```

## Use

```sh
svd-gate run examples/f4-uart-timer           # build, simulate, all four gates
svd-gate run examples/f4-uart-timer --gates behavior,registers -v
svd-gate decode RCC.CFGR --value 0x940A       # field-by-field decode
svd-gate check spec.yaml --trace trace.jsonl  # check a recorded trace or a snapshot
svd-gate bench                                # the seeded-bug benchmark
```

The register gate also works without Renode: give it a JSON-lines trace
(`{"op":"W","address":"0x40004408","value":"0x16d"}`), a Renode
`LogAllPeripheralsAccess` log plus the platform `.repl`, or a register
snapshot read from a debugger (`{"USART2.BRR": "0x16d", ...}`).

### As an MCP server

```sh
claude mcp add svd-gate -- svd-gate mcp --root .
```

Tools: `run_gates`, `build_firmware`, `simulate`, `check_registers`,
`decode_register`, `list_registers`. Projects must live under `--root`.

### The agent comparison

```sh
svd-gate agent examples/f4-uart-timer-task --oracle behavior   # sees UART and pins only
svd-gate agent examples/f4-uart-timer-task --oracle full       # also sees svd-gate, MISRA, coverage
```

The task project has stub `main.c` and `util.c`. The agent (Claude through the
Anthropic API, default `claude-opus-5-5`, adaptive thinking) edits a copy of
it and calls `run_gates` until it passes. Whichever oracle it was given, the
run is graded afterwards by all four gates. **We have not run this comparison
yet**: it needs API credentials and bills the account that runs it. The loop
itself is tested with a scripted model (`tests/test_agent_loop.py`).

## spec.yaml

```yaml
device: STM32F407VG
family: stm32f4
clocks: {hse_hz: 8000000, sysclk_hz: 168000000, pclk1_hz: 42000000, pclk2_hz: 84000000}
peripherals:
  USART2: {kind: usart, baud: 115200, data_bits: 8, parity: none, stop_bits: 1, tx: true,
           pins: {tx: {pin: PA2, af: 7}}}
  TIM2:   {kind: timer, update_hz: 1000, irq: true}
pins:
  PD12: {mode: output, otype: push-pull, level: high}
registers:                       # raw asserts, for anything the rules don't cover
  - {field: FLASH.ACR.PRFTEN, equals: 1, why: prefetch on}
behavior:                        # the UART/pin oracle
  uart: {usart2: ["boot ok", "timer ok"]}
  pins: {PD12: high}
misra:    {sources: ["src/*.c"], max_violations: 0, suppress: ["11.4"]}
coverage: {sources: ["src/util.c"], tests: ["tests/test_util.c"], min_line_pct: 90}
```

What the STM32F4 rules check:

* **clock tree**: source ready, PLL input 1–2 MHz, VCO 100–432 MHz, PLL48 = 48 MHz (warning),
  SYSCLK ≤ 168, PCLK1 ≤ 42, PCLK2 ≤ 84 MHz, flash wait states for HCLK at 3.3 V;
* **USART**: RCC clock and reset, UE/TE/RE, word length vs parity, stop bits, baud from BRR and
  the bus clock for OVER8 = 0/1, interrupts and NVIC, TX/RX pin mode and AF;
* **timers**: clock, CEN, update rate from PSC/ARR and the ×2 timer clock rule, PSC reload with
  EGR.UG, an off-by-one warning when an exact divisor exists, UIE and NVIC;
* **GPIO**: mode, output type, pull, speed, AF, output level (BSRR and ODR writes both count);
* reserved bits written away from their reset value (warning; read-modify-write is not flagged).

Fixes are concrete: `USART2_BRR: write 0x16d`, `TIM2_PSC=83, TIM2_ARR=999`,
"current values assume a 84 MHz clock", "looks like an off-by-one".

## The bundled SVD

`src/svdgate/data/STM32F407-core.svd` is written from RM0090 by
`tools/gen_core_svd.py` and covers RCC, FLASH, GPIOA–I, USART1–6, TIM2–7 and
the NVIC enable registers. ST's full SVD is not redistributed here; fetch it
with `tools/fetch_vendor_svd.sh` and set `svd:` in the spec. The loader
handles vendor quirks (fields split into bits, `derivedFrom`, odd number
formats).

## MISRA deviations in the example

The example suppresses 11.4 (integer-to-pointer casts for register access),
2.5 and 8.7 (macros and functions in a single-file demo), 8.4 (the vector
table and handlers), and 21.2 (the startup file defines `Reset_Handler`).
Everything else in MISRA C:2012 that cppcheck's addon checks passes with zero
violations.

## Limits

* STM32F4 only so far. Rules are per family (`src/svdgate/families/`); the SVD layer is generic.
* The write PC in Renode's log is approximate (it is the PC of the basic block),
  so source-line hints can point a few lines early.
* The benchmark labels are analytic, not board-verified, and the benchmark is one firmware.
* The register gate checks the final state. The one ordering rule it checks is PSC before
  EGR.UG; other sequencing bugs (raising SYSCLK before the flash latency, for one) are not caught.

## License

Apache-2.0
