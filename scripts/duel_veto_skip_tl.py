#!/usr/bin/env python3
"""voteseal-bugfix-06 打压测：duel_veto_skip_tl。

点名三红夹具（测试器〈否决修锚〉），逐份打红/验绿：
  tests/bug_veto_tl_red.py   失败测甲：否决正式在而时锁正式未 vetoed
  tests/bug_veto_tl_fake.py  失败测乙：时锁页把未否决队列当成仍可执行假绿
  tests/bug_veto_tl_race.py  争用失败测：两路「否决回写时锁互斥」无锁双成

用法：
  python scripts/duel_veto_skip_tl.py            # 三份依次跑
  python scripts/duel_veto_skip_tl.py red        # 只打甲
  python scripts/duel_veto_skip_tl.py fake       # 只打乙
  python scripts/duel_veto_skip_tl.py race       # 只打争用
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MODULES = {
    "red": "tests/bug_veto_tl_red.py",
    "fake": "tests/bug_veto_tl_fake.py",
    "race": "tests/bug_veto_tl_race.py",
}


def main() -> int:
    picks = [sys.argv[1]] if len(sys.argv) > 1 and sys.argv[1] in MODULES else list(MODULES)
    rc_total = 0
    for name in picks:
        path = ROOT / MODULES[name]
        print(f"\n=== duel_veto_skip_tl :: {name} :: {path} ===", flush=True)
        rc = subprocess.call(
            [sys.executable, "-m", "pytest", str(path), "-v", "--tb=short"],
            cwd=str(ROOT),
        )
        print(f"=== {name} 收口 exit={rc} ===", flush=True)
        rc_total = rc_total or rc
    return rc_total


if __name__ == "__main__":
    raise SystemExit(main())
