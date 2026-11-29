"""监护否决。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list
from locks import release, try_acquire
from policies import assert_proposal_status, assert_queue_status

router = APIRouter(prefix="/api/veto", tags=["veto"])

# 资源锁名钉死：否决回写时锁互斥（按 queue_id 隔离）
VETO_WRITEBACK_LOCK_PREFIX = "veto-writeback-timelock:"


class VetoIn(BaseModel):
    code: str
    proposal_id: int
    queue_id: int | None = None
    reason: str


@router.get("")
def list_vetoes(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(conn.execute("SELECT * FROM veto_records ORDER BY id DESC").fetchall())


@router.post("")
def veto(body: VetoIn, user=Depends(require_roles("admin", "guardian"))):
    # 带绑定时锁的否决走「否决回写时锁互斥」；无 queue_id 的纯提案否决不占该锁
    lock_key = f"{VETO_WRITEBACK_LOCK_PREFIX}{body.queue_id}" if body.queue_id is not None else None
    holder = user["username"]

    # 第一段：抢互斥锁并立即提交，使锁成为跨连接可见的事实（库级 UNIQUE 兜底并发）
    if lock_key is not None:
        with connect() as lock_conn:
            if not try_acquire(lock_conn, lock_key, holder, "veto-writeback"):
                held = lock_conn.execute(
                    "SELECT holder FROM resource_locks WHERE resource_key=?", (lock_key,)
                ).fetchone()
                # 后到会话：正式零增，只留争用痕
                audit(
                    lock_conn,
                    holder,
                    "veto.contention",
                    body.code,
                    f"queue={body.queue_id} holder={held['holder'] if held else 'unknown'}",
                )
                lock_conn.commit()
                raise HTTPException(409, "否决回写时锁互斥：该时锁否决争用中")
            lock_conn.commit()

    # 第二段：业务事务。甲路径——提案否决与时锁否决回写同笔，任一步失败整笔回滚
    try:
        with connect() as conn:
            prop = conn.execute(
                "SELECT * FROM proposals WHERE id=?", (body.proposal_id,)
            ).fetchone()
            assert_proposal_status(prop, "passed", "queued", "voting")
            if body.queue_id is not None:
                q = conn.execute(
                    "SELECT * FROM timelock_queue WHERE id=?", (body.queue_id,)
                ).fetchone()
                assert_queue_status(q, "queued", "ready")
                if q["proposal_id"] != body.proposal_id:
                    raise HTTPException(409, "时锁与提案不匹配")

            conn.execute(
                "UPDATE proposals SET status='vetoed' WHERE id=?", (body.proposal_id,)
            )
            if body.queue_id is not None:
                cur = conn.execute(
                    "UPDATE timelock_queue SET status='vetoed' "
                    "WHERE id=? AND status IN ('queued','ready')",
                    (body.queue_id,),
                )
                if cur.rowcount != 1:
                    # 回写未落实即抛错，with 退出不 commit，整笔回滚、否决正式零增
                    raise HTTPException(409, "时锁否决回写未落实，整笔回滚")
            conn.execute(
                "INSERT INTO veto_records(code,proposal_id,queue_id,guardian,reason,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (body.code, body.proposal_id, body.queue_id, holder, body.reason, time.time()),
            )
            audit(conn, holder, "veto.create", body.code, body.reason)
            conn.commit()
            return row_to_dict(
                conn.execute(
                    "SELECT * FROM veto_records WHERE code=?", (body.code,)
                ).fetchone()
            )
    finally:
        # 业务成败都释放互斥锁；锁是独立事务，回滚业务不影响锁释放
        if lock_key is not None:
            with connect() as rel_conn:
                release(rel_conn, lock_key, holder)
                rel_conn.commit()
