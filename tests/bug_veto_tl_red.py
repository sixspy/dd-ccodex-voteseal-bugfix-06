"""voteseal-bugfix-06 红测甲（否决修锚）。

埋雷复现夹具起笔：「提案 vetoed 时锁仍 queued」。
监护否决带 queue_id 时，提案正式态已写 vetoed，绑定的时锁正式态却漏改，
仍停在 queued —— 取消口与执行口状态分裂。

甲路径口径（本枪钉死，禁止双轨并存）：
  缺时锁否决回写则整笔回滚，否决正式零增。
即否决与跨表时锁回写必须同生共死：回写缺失时，veto_records 不得有正式新增，
proposals 也不得停在 vetoed。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

# 本枪独立测试库，与既有测试库隔离
dbmod.DB_PATH = ROOT / "data" / "test_bugfix06_red.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def auth(client, user="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _make_passed_and_queued(client, tag: str) -> tuple[int, int]:
    """造一条 passed 提案并入时锁队列，返回 (proposal_id, queue_id)。"""
    h = auth(client)
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={"code": f"SNAP-RED-{tag}-{int(time.time())}", "council_id": 1, "block_label": "red"},
    ).json()
    client.post(f"/api/snapshots/{snap['id']}/freeze", headers=h)
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-RED-{tag}-{int(time.time())}",
            "council_id": 1,
            "title": "红测甲绑定队列",
            "body": "否决须跨表回写时锁",
            "calldata_digest": f"cd_red_{tag}",
        },
    ).json()
    client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 60},
    )
    # 夹具置位：跳过投票窗等待，直接置 passed 以走通入队前置（非被测路径）
    with dbmod.connect() as conn:
        conn.execute("UPDATE proposals SET status='passed' WHERE id=?", (prop["id"],))
        conn.commit()
    q = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-RED-{tag}-{int(time.time())}", "proposal_id": prop["id"], "note": "red"},
    )
    assert q.status_code == 200, q.text
    return prop["id"], q.json()["id"]


def test_veto_with_queue_writes_timelock_vetoed_or_rolls_back(client):
    """失败测甲：否决正式在而时锁正式未 vetoed（状态分裂即见红）。"""
    hg = auth(client, "guardian", "guardian123")
    pid, qid = _make_passed_and_queued(client, "a")
    veto_code = f"VETO-RED-A-{int(time.time())}"

    r = client.post(
        "/api/veto",
        headers=hg,
        json={"code": veto_code, "proposal_id": pid, "queue_id": qid, "reason": "否决漏改时锁复现"},
    )

    prop = client.get(f"/api/proposals/{pid}", headers=hg).json()
    queue = client.get(f"/api/timelock/{qid}", headers=hg).json()
    veto_rows = [v for v in client.get("/api/veto", headers=hg).json() if v["code"] == veto_code]

    if r.status_code == 200:
        # 正式否决已落账：绑定时锁必须同笔 vetoed，跨表账实一致
        assert prop["status"] == "vetoed", "提案已否决"
        assert queue["status"] == "vetoed", (
            f"状态分裂：提案 vetoed 而时锁仍 {queue['status']}，否决漏改绑定的时锁状态"
        )
        assert len(veto_rows) == 1 and veto_rows[0]["queue_id"] == qid
    else:
        # 甲路径：时锁回写缺失则整笔回滚，否决正式零增，提案不得停在 vetoed
        assert prop["status"] != "vetoed", "回滚口径下提案不得被正式否决"
        assert queue["status"] in ("queued", "ready"), "回滚口径下时锁维持原态"
        assert veto_rows == [], "甲路径：回滚与否决正式零增，不得留下否决记录"


def test_veto_writeback_is_cross_table_verified(client):
    """校正联查：veto_records 与时锁队列按 queue_id 联查，账实必须同向。"""
    hg = auth(client, "guardian", "guardian123")
    pid, qid = _make_passed_and_queued(client, "x")
    veto_code = f"VETO-RED-X-{int(time.time())}"
    r = client.post(
        "/api/veto",
        headers=hg,
        json={"code": veto_code, "proposal_id": pid, "queue_id": qid, "reason": "联查校正"},
    )
    assert r.status_code == 200, r.text

    with dbmod.connect() as conn:
        row = conn.execute(
            "SELECT v.code vcode, v.queue_id vq, q.status qstatus, p.status pstatus "
            "FROM veto_records v "
            "JOIN timelock_queue q ON q.id = v.queue_id "
            "JOIN proposals p ON p.id = v.proposal_id "
            "WHERE v.code=?",
            (veto_code,),
        ).fetchone()
    assert row is not None, "否决记录须可与时锁、提案联查"
    assert row["qstatus"] == "vetoed", f"联查账实不符：时锁={row['qstatus']}"
    assert row["pstatus"] == "vetoed"
    assert row["vq"] == qid
