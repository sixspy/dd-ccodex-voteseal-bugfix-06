"""资源争用锁。"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import audit, connect, row_to_dict, rows_to_list

router = APIRouter(prefix="/api/locks", tags=["locks"])

# 进程内按 resource_key 串行化「查-插」临界区。SQLite 默认日志模式下不同连接
# 可能读到提交前的旧快照，单靠 check-then-insert 会让两路同时判定无锁；
# 此临界区保证后到者在持锁者提交后才查询，UNIQUE 约束再做库级兜底。
_key_locks_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}


def _key_lock(resource_key: str) -> threading.Lock:
    with _key_locks_guard:
        lk = _key_locks.get(resource_key)
        if lk is None:
            lk = threading.Lock()
            _key_locks[resource_key] = lk
        return lk


class LockBody(BaseModel):
    resource_key: str
    reason: str = ""


def try_acquire(conn, resource_key: str, holder: str, reason: str = "") -> bool:
    with _key_lock(resource_key):
        existing = conn.execute(
            "SELECT * FROM resource_locks WHERE resource_key=?", (resource_key,)
        ).fetchone()
        if existing and existing["holder"] != holder:
            return False
        if existing:
            return True
        try:
            # resource_key 有 UNIQUE 约束：并发下后到者在 INSERT 处撞键，
            # 由库级约束兜底互斥，而非仅靠 check-then-insert 的应用层判断
            conn.execute(
                "INSERT INTO resource_locks(resource_key,holder,reason,created_at) VALUES(?,?,?,?)",
                (resource_key, holder, reason, time.time()),
            )
        except sqlite3.IntegrityError:
            return False
        return True


def release(conn, resource_key: str, holder: str | None = None) -> None:
    if holder:
        conn.execute(
            "DELETE FROM resource_locks WHERE resource_key=? AND holder=?",
            (resource_key, holder),
        )
    else:
        conn.execute("DELETE FROM resource_locks WHERE resource_key=?", (resource_key,))


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(conn.execute("SELECT * FROM resource_locks ORDER BY id DESC").fetchall())


@router.post("/acquire")
def acquire_lock(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        ok = try_acquire(conn, body.resource_key, user["username"], body.reason)
        if not ok:
            row = conn.execute(
                "SELECT * FROM resource_locks WHERE resource_key=?", (body.resource_key,)
            ).fetchone()
            raise HTTPException(409, f"资源已被占用：{row['holder']}")
        audit(conn, user["username"], "lock.acquire", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True, "resource_key": body.resource_key}


@router.post("/release")
def release_lock(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release(conn, body.resource_key, user["username"])
        audit(conn, user["username"], "lock.release", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True}
