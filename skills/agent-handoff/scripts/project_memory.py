#!/usr/bin/env python3
"""Командный интерфейс памяти решений Codex."""

from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    shared = Path(__file__).resolve().with_name("memory_store.py")
    main = runpy.run_path(str(shared))["main"]
    sys.exit(main(namespace="codex-harness"))
