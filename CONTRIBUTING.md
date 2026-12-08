# Contributing to BMS Bench

Thanks for helping. BMS Bench aims to monitor **any battery pack with any BMS chip**, so the most useful
contributions are new chip support, testing on real hardware, and bug reports with logs.

## Ways to help

- **Report a bug:** open an issue with the "Bug report" form. Include your Pi model, OS, the source you use
  (I²C / UART / BLE) and the log or run folder if you can share it.
- **Ask for a BMS chip:** use the "BMS chip request" form with the chip name and a link to its datasheet.
- **Test on hardware:** tell us which chip and pack you ran it with, and what worked.
- **Code:** pick an issue labelled `good first issue` or a phase from [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Development setup

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-rpi5.txt pytest
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
.venv/bin/python tools/make_demo_log.py demo.log && .venv/bin/python -m logmon gui --replay demo.log
```

The tests run headless (no display or battery needed) and must pass before a pull request is merged; GitHub
runs them on every push.

## Rules for battery safety

- Code that **writes** to a BMS chip must be covered by tests, be off by default, be logged, and refuse to write
  when it can't confirm the chip and the register state (see `logmon/max17332.py`).
- Chip profiles (planned, see the roadmap) are **read-only**. Never add write support to a profile.
- Missing data stays missing: never turn an unread or invalid value into 0.

## Style

- Python 3.11+, standard library first; keep the Pi's CPU and memory use low.
- Small, focused pull requests with a clear description of what changed and how you tested it.

By contributing you agree that your contribution is licensed under the MIT licence of this project.
