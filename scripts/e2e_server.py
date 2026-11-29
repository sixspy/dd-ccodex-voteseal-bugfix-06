"""voteseal-bugfix-06 端到端验证启动器：用可写 DB 副本起服务，不动 root 原库。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

src = ROOT / "data" / "app.db"
dst = ROOT / "data" / "e2e_server.db"
shutil.copyfile(src, dst)
dbmod.DB_PATH = dst

import uvicorn  # noqa: E402
from app import app  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8066, log_level="warning")
