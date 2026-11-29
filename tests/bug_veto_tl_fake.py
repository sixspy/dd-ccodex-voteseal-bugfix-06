"""voteseal-bugfix-06 红测乙（否决修锚）。

失败测乙：时锁页把未否决队列当成仍可执行假绿。
提案已被监护否决后，绑定的时锁若仍挂 queued/ready，时锁队列页与执行口
会继续把它呈现为「可标为可执行 / 可执行」——假绿。
本测只核否决行与时锁否决态，不并入执行漏改、冻会仍公示等他案口径。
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

dbmod.DB_PATH = ROOT / "data" / "test_bugfix06_fake.db"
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


def _vetoed_queue_pair(client, tag: str) -> tuple[int, int, str, dict]:
    """造 passed→入队→带 queue_id 否决，返回 (pid, qid, veto_code, guardian headers)。"""
    h = auth(client)
    hg = auth(client, "guardian", "guardian123")
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={"code": f"SNAP-FAKE-{tag}-{int(time.time())}", "council_id": 1, "block_label": "fake"},
    ).json()
    client.post(f"/api/snapshots/{snap['id']}/freeze", headers=h)
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-FAKE-{tag}-{int(time.time())}",
            "council_id": 1,
            "title": "红测乙假绿队列",
            "body": "否决后不得仍显可执行",
            "calldata_digest": f"cd_fake_{tag}",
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
        json={"code": f"TL-FAKE-{tag}-{int(time.time())}", "proposal_id": prop["id"]},
    ).json()
    veto_code = f"VETO-FAKE-{tag}-{int(time.time())}"
    r = client.post(
        "/api/veto",
        headers=hg,
        json={"code": veto_code, "proposal_id": prop["id"], "queue_id": q["id"], "reason": "假绿复现"},
    )
    assert r.status_code == 200, r.text
    return prop["id"], q["id"], veto_code, hg


def test_vetoed_queue_not_listed_as_actionable(client):
    """时锁队列接口不得把已否决条目当成 queued/ready 假绿。"""
    pid, qid, veto_code, hg = _vetoed_queue_pair(client, "b")

    rows = client.get("/api/timelock", headers=hg).json()
    target = next(r for r in rows if r["id"] == qid)
    assert target["status"] == "vetoed", (
        f"假绿：否决号 {veto_code} 已落账，时锁 {qid} 却仍以 {target['status']} 挂在可执行队列"
    )
    actionable = [r for r in rows if r["status"] in ("queued", "ready") and r["proposal_id"] == pid]
    assert actionable == [], "已否决提案不得再出现可执行（queued/ready）时锁条目"


def test_vetoed_queue_rejects_ready_and_cancel_mouths(client):
    """取消口与执行口的前置态闸：vetoed 队列不得再进 mark-ready。"""
    pid, qid, veto_code, hg = _vetoed_queue_pair(client, "c")
    ha = auth(client)

    # 若回写缺失，queued 条目到期前本会被标 ready —— 否决后必须被状态闸拒绝
    r_ready = client.post(f"/api/timelock/{qid}/mark-ready", headers=ha)
    assert r_ready.status_code == 409, (
        f"假绿：已否决时锁 {qid} 仍可标为可执行（{r_ready.status_code}）"
    )

    # 队列页呈现契约：vetoed 不属于可取消/可执行操作态
    queue = client.get(f"/api/timelock/{qid}", headers=hg).json()
    assert queue["status"] not in ("queued", "ready")
    assert queue["status"] == "vetoed"


def test_veto_row_binds_queue_and_proposal_states(client):
    """交班点名：否决行的否决号与时锁号双方状态可对质。"""
    pid, qid, veto_code, hg = _vetoed_queue_pair(client, "d")
    vetoes = client.get("/api/veto", headers=hg).json()
    row = next(v for v in vetoes if v["code"] == veto_code)
    assert row["queue_id"] == qid
    assert row["proposal_id"] == pid

    with dbmod.connect() as conn:
        qstatus = conn.execute(
            "SELECT status FROM timelock_queue WHERE id=?", (qid,)
        ).fetchone()["status"]
        pstatus = conn.execute(
            "SELECT status FROM proposals WHERE id=?", (pid,)
        ).fetchone()["status"]
    assert qstatus == "vetoed" and pstatus == "vetoed", (
        f"否决行 {veto_code} 点名时锁 {qid}：提案={pstatus} 时锁={qstatus}，账实分裂"
    )
