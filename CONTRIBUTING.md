# Contributing to Dogflooded

Thanks for helping keep Dogflooded fast, honest, and zero-dependency.

## Core Constraints

- **Python 3.10+ standard library only** — zero external `pip` runtime dependencies.
- **Honest token accounting** — every token-savings claim must be reproducible via `benchmarks/run_bench.py` against matched denominators.
- **Cross-platform** — changes must pass on both Ubuntu and Windows (avoid POSIX-only symlinks in git).

## Running Tests & Benchmarks Locally

```bash
python -m unittest discover -s tests -v
python benchmarks/run_bench.py
```

## Reporting Bugs

Open an issue with the exact command or MCP tool payload, your OS + Python version, and the minimal log or file snippet needed to reproduce the bug.
