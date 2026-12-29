"""Trusted gates for a data-only candidate. Only an integer can enter a proof."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def offset():
    with Path("offset.txt").open("rb") as stream:
        raw = stream.read(4)
    if not re.fullmatch(rb"[0-9]\n?", raw):
        raise ValueError("expected one decimal digit")
    return int(raw)


def valid(k):
    for n in range(17):
        pages = (n + k) // 4
        if not (4 * pages >= n and (pages == 0 or 4 * (pages - 1) < n)):
            return False
    return True


def smt(k):
    return f"""(set-logic QF_LIA)
(declare-const n Int)
(assert (>= n 0))
(define-fun pages () Int (div (+ n {k}) 4))
(assert (or (< (* 4 pages) n) (and (> pages 0) (>= (* 4 (- pages 1)) n))))
(check-sat)
"""


def lean(k):
    return f"""import Std

theorem minimal_pages (n : Nat) :
    n ≤ 4 * ((n + {k}) / 4) ∧
    ((n + {k}) / 4 = 0 ∨ 4 * ((n + {k}) / 4 - 1) < n) := by
  omega
"""


def check(mode, k, binary=None):
    if mode == "examples":
        return valid(k)
    if mode == "mutation":
        return valid(k) and all(not valid(mutant) for mutant in range(10) if mutant != k)
    if mode == "z3":
        result = subprocess.run([binary, "-in"], input=smt(k), capture_output=True, text=True, timeout=15)
        return result.returncode == 0 and result.stdout.strip() == "unsat"
    if mode == "lean":
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "Pages.lean"
            source.write_text(lean(k), encoding="utf-8")
            return subprocess.run([binary, str(source)], cwd=folder, timeout=20).returncode == 0
    raise ValueError("unknown check")


if __name__ == "__main__":
    raise SystemExit(0 if check(sys.argv[1], offset(), *sys.argv[2:]) else 1)
