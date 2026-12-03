# Contributing

## Set up

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q                     # unit tests; no toolchain or simulator needed
ruff check src tests tools    # lint (CI runs both)
```

The test marked `slow` builds and simulates the example. It runs only when
`arm-none-eabi-gcc` and Renode are installed (`tools/install_renode.sh`).

## Where things live

| path | what |
|---|---|
| `src/svdgate/svd.py` | CMSIS-SVD loader (generic) |
| `src/svdgate/state.py` | replays register accesses into a register file |
| `src/svdgate/trace.py` | trace, snapshot and Renode log/`.repl` readers |
| `src/svdgate/rules.py` | USART, timer, GPIO, RCC and NVIC rules (STM32 naming) |
| `src/svdgate/families/` | per-family clock models (`stm32f4.py`) |
| `src/svdgate/spec.py` | spec.yaml validation |
| `src/svdgate/gates/` | MISRA and coverage gates |
| `tests/data/mini.svd` | a small made-up SVD for loader and rule edge cases |

## Adding a chip family

A family needs a clock model like `families/stm32f4.py`: read RCC (or its
equivalent) from the register file, compute the bus clocks, and report limit
violations as findings. The peripheral rules in `rules.py` already read register
and field names from the SVD. Add the family to `Gate.check` in `gate.py` and
add tests with register values worked out from the reference manual.

## Pull requests

Keep each change focused, add a test that fails without it, and add a line to
`CHANGELOG.md` under "Unreleased".
