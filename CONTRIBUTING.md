# Contributing to AvialSync

Thanks for considering a contribution. AvialSync is a scientific tool: the thing
people trust it for is that what they see on screen is *when* it actually
happened. That shapes most of the rules below.

## Before you start

Read **[AGENTS.md](AGENTS.md)** first. It is the single source of truth for
architecture rules, coding standards, and the definition of done — for humans
and for AI coding assistants alike. Then read the relevant phase in
[BLUEPRINT.md](BLUEPRINT.md) and skim [DECISIONS.md](DECISIONS.md).

`DECISIONS.md` records choices that must not be silently reversed. If your
change needs to reverse one, that is fine — propose it as a new entry in the
pull request rather than quietly diverging.

## Setting up

Every command is prefixed with the conda environment. The system Python may
differ from the environment Python, and that difference has caused real
confusion.

```bash
conda create -n avialsync python=3.12
conda run -n avialsync pip install -e .[dev]
conda run -n avialsync python tools/make_fixtures.py   # needs ffmpeg in PATH
```

Run the app:

```bash
conda run -n avialsync avialsync
conda run -n avialsync avialsync demo      # generates and opens a sample session
```

## The gate

All four must pass before a pull request is ready. Run them after each
increment, not only at the end.

```bash
conda run -n avialsync ruff check . && conda run -n avialsync ruff format .
conda run -n avialsync mypy --strict src/avialsync/core     # strict, enforced
conda run -n avialsync mypy src/avialsync                   # standard
QT_QPA_PLATFORM=offscreen conda run -n avialsync pytest -q --ignore=tests/benchmarks
```

When touching `docs/`, also build the Sphinx site with warnings treated as errors:

```bash
conda run -n avialsync sphinx-build -W --keep-going -b html docs docs/_build/html
```

Coverage gates (TESTING.md §1 — ≥ 80 % overall and 100 % line/branch coverage on
`src/avialsync/core/`) are checked with:

```bash
QT_QPA_PLATFORM=offscreen conda run -n avialsync pytest --cov=avialsync --cov-branch --cov-report=json:coverage.json --ignore=tests/benchmarks
conda run -n avialsync python tools/check_coverage.py coverage.json
```

## Rules that get a pull request rejected

These are not style preferences. Each one exists because breaking it produced a
real bug in this codebase.

1. **One master clock.** UI and sources never keep independent time state. They
   subscribe to `MasterClock` and map through `TimeMap`.
2. **`core/` never imports PySide6.** Enforced by `tests/test_headless_core.py`,
   which imports every core module individually — the package-level check missed
   a violation for several phases.
3. **The UI thread never blocks.** Anything that can take more than ~30 ms gets
   a worker and a progress signal. Widgets are only ever created on the UI
   thread; `tests/test_ui_main.py::test_drop_real_video_completes_async_open`
   asserts that thread identity and has caught a real regression.
4. **Plot only through the decimation pyramid.** Never hand raw arrays over
   100 k samples to pyqtgraph.
5. **Dependency compatibility and no OS install steps.** AvialSync is licensed
   under `AGPL-3.0-or-later` and nothing else (D-076), so GPL-compatible
   dependencies (including PyAV's bundled FFmpeg) are permitted. PyQt remains
   banned in favour of LGPL PySide6. Any new dependency must name its licence in
   the pull request, be compatible with `AGPL-3.0-or-later`, and install cleanly
   via `pip` on Windows, macOS, and Linux with no manual OS-level step.
6. **Never weaken a failing test to make it pass.** If a test looks wrong,
   explain why and propose the fix explicitly. Never add `# type: ignore` or a
   mypy `ignore_errors` override to ship code you know is broken.
7. **Tests ship with the code.** New `core/` logic gets unit tests; UI behaviour
   gets a pytest-qt test; performance-relevant code gets a benchmark.

`tests/test_sync_golden.py` is sacred. It proves decoded frames land at the
right time. Do not touch its assertions.

## Known traps

`HANDOUT.md` has a "Known Traps" section — around two dozen things that look
reasonable and are wrong (a bare `QWidget {}` QSS selector blanks video panes;
`setParent(None)` turns a widget into a popup window; a pts table built by
walking packets is in decode order, not display order). Reading it will save you
an afternoon.

## Commits and pull requests

Conventional commits: `feat(scope): …`, `fix:`, `perf:`, `test:`, `docs:`,
`chore:`. One logical change per commit.

In the pull request, say what you changed, why, and how you verified it. If you
added a dependency, name its licence. If you changed a module's public API,
added a trap, or fixed a listed bug, update `HANDOUT.md` in the same commit.

## Where help is most useful

- **Format and session plugins.** The `TimeSeriesSource`, `VideoSource`,
  `ImagingSource`, and `SessionSource` contracts let lab formats live in plugins
  rather than in core; see `docs/plugins/index.md` and `docs/plugin-guide.md`.
- **Platform verification.** Video decoding and presentation share one in-process
  PyAV → `QImage` path on Windows, macOS, and Linux (D-075). Reports from real
  desktop compositors, HiDPI displays, and 16 GB hardware remain valuable — CI
  runs `offscreen` everywhere.
- **The open items under "Open items" in `BLUEPRINT.md`**, which lists parked and
  open work alongside the decisions behind each.

## Licensing your contribution

AvialSync is released under the AGPL-3.0-or-later, and contributions are
accepted under that same licence. There is nothing to sign: open a pull request
and that is the whole process. You keep the copyright in your work.

## Reporting bugs

Include: what you did, what you expected, what happened, your OS and Python
version, and the copied output of **Help → Diagnostics…** (or use **Help → Report
a Problem…**, which copies build details to the clipboard and opens the issue
tracker). If it is a timing or synchronisation problem, say which sources were
loaded and what their offsets were — that is usually the whole answer.

Please do not attach private research data. If a bug only reproduces on your own
recordings, describe their shape (rate, duration, channel count, container) and
we will try to build a fixture that matches.
