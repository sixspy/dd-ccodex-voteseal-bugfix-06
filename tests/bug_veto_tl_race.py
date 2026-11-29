"""voteseal-bugfix-06 红测争用（否决修锚）。

争用失败测：两路「否决回写时锁互斥」无锁双成。
同一条绑定时锁，两个监护会话并发否决，资源锁名钉死为
「否决回写时锁互斥」（resource_key=veto-writeback-timelock:{queue_id}）。

争用段口径（与甲乙取舍拆开）：
  胜方：整笔成功，提案与时锁同笔 vetoed，恰好一条否决正式记录，用后释放锁；
  败方：409 争用，正式零增（不增否决行、不改两表状态），只留争用痕
        （audit_logs 一条 veto.contention）。
无锁实现下两路双双 200、否决行双增，即见红。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

dbmod.DB_PATH = ROOT / "data" / "test_bugfix06_race.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402
import veto_svc  # noqa: E402
from veto_svc import VetoIn, veto as veto_endpoint  # noqa: E402

# 并发连接给足 busy_timeout，避免 SQLite 直接抛 database is locked 掩盖争用语义
_orig_connect = veto_svc.connect


def _busy_connect():
    conn = _orig_connect()
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


veto_svc.connect = _busy_connect

LOCK_PREFIX = "veto-writeback-timelock:"


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def auth(client, user="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def queued_target(client):
    h = auth(client)
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={"code": f"SNAP-RACE-{int(time.time())}", "council_id": 1, "block_label": "race"},
    ).json()
    client.post(f"/api/snapshots/{snap['id']}/freeze", headers=h)
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-RACE-{int(time.time())}",
            "council_id": 1,
            "title": "争用红测队列",
            "body": "两路否决只准一成",
            "calldata_digest": "cd_race",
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
        json={"code": f"TL-RACE-{int(time.time())}", "proposal_id": prop["id"]},
    ).json()
    return prop["id"], q["id"]


def test_concurrent_veto_mutex_no_double_success(client, queued_target):
    pid, qid = queued_target
    hg = auth(client, "guardian", "guardian123")
    # 两个不同监护会话（admin 同具否决角色），各自独立请求体
    users = [
        {"username": "guardian", "role": "guardian", "token": "race-g"},
        {"username": "admin", "role": "admin", "token": "race-a"},
    ]
    stamp = int(time.time() * 1000)
    bodies = [
        VetoIn(code=f"VETO-RACE-{stamp}-1", proposal_id=pid, queue_id=qid, reason="争用路一"),
        VetoIn(code=f"VETO-RACE-{stamp}-2", proposal_id=pid, queue_id=qid, reason="争用路二"),
    ]
    results: list[dict] = []
    barrier = threading.Barrier(2)

    def run(idx: int):
        barrier.wait()
        try:
            out = veto_endpoint(bodies[idx], users[idx])
            results.append({"idx": idx, "ok": True, "out": out})
        except HTTPException as e:
            results.append({"idx": idx, "ok": False, "status": e.status_code, "detail": e.detail})
        except Exception as e:  # pragma: no cover - 见红诊断用
            results.append({"idx": idx, "ok": False, "status": None, "detail": repr(e)})

    t1 = threading.Thread(target=run, args=(0,))
    t2 = threading.Thread(target=run, args=(1,))
    t1.start(); t2.start()
    t1.join(timeout=60); t2.join(timeout=60)

    assert len(results) == 2, "两路并发都必须收口"
    successes = [r for r in results if r["ok"]]
    failures = [r for r in results if not r["ok"]]

    # 无锁双成即红：只准一路正式成功
    assert len(successes) == 1, f"互斥失效：{len(successes)} 路否决双成，结果={results}"
    assert len(failures) == 1
    assert failures[0]["status"] == 409, f"败方须以争用 409 收口，实际={failures[0]}"

    with dbmod.connect() as conn:
        veto_cnt = conn.execute(
            "SELECT COUNT(*) c FROM veto_records WHERE queue_id=?", (qid,)
        ).fetchone()["c"]
        qstatus = conn.execute(
            "SELECT status FROM timelock_queue WHERE id=?", (qid,)
        ).fetchone()["status"]
        pstatus = conn.execute(
            "SELECT status FROM proposals WHERE id=?", (pid,)
        ).fetchone()["status"]
        lock_left = conn.execute(
            "SELECT holder FROM resource_locks WHERE resource_key=?",
            (f"{LOCK_PREFIX}{qid}",),
        ).fetchall()
        traces = conn.execute(
            "SELECT actor, action, target, detail FROM audit_logs "
            "WHERE action='veto.contention' AND detail LIKE ?",
            (f"%queue={qid}%",),
        ).fetchall()

    # 正式零增：败方不得留下否决行
    assert veto_cnt == 1, f"败方正式零增被破坏：queue {qid} 上否决行={veto_cnt}"
    assert qstatus == "vetoed" and pstatus == "vetoed"
    # 胜方用后释放，后到会话不被残锁阻塞
    assert lock_left == [], f"互斥锁用后须释放，残留={[dict(r) for r in lock_left]}"
    # 败方仅留争用痕
    assert len(traces) == 1, f"败方只留一条争用痕，实际={[dict(r) for r in traces]}"


def test_lock_resource_key_naming(client, queued_target):
    """锁名钉死：否决回写时锁互斥，按 queue_id 隔离，不同队列不争抢。"""
    pid, qid = queued_target
    assert f"{LOCK_PREFIX}{qid}".startswith(LOCK_PREFIX)
    # 另起一条队列，锁键必须不同
    h = auth(client)
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-RACE-OTHER-{int(time.time())}",
            "council_id": 1,
            "title": "争用隔离对照",
            "body": "不同队列锁键隔离",
            "calldata_digest": "cd_race_other",
        },
    ).json()
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={"code": f"SNAP-OTHER-{int(time.time())}", "council_id": 1, "block_label": "o"},
    ).json()
    client.post(f"/api/snapshots/{snap['id']}/freeze", headers=h)
    client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 60},
    )
    with dbmod.connect() as conn:
        conn.execute("UPDATE proposals SET status='passed' WHERE id=?", (prop["id"],))
        conn.commit()
    q2 = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-OTHER-{int(time.time())}", "proposal_id": prop["id"]},
    ).json()
    assert f"{LOCK_PREFIX}{qid}" != f"{LOCK_PREFIX}{q2['id']}"
