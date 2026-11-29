"""voteseal-bugfix-06 端到端：五页对质否决回写（只读验证，不改登录）。"""
from __future__ import annotations

import json
import sqlite3
import time
import urllib.request

B = "http://127.0.0.1:8066"
DB = "/workspace/data/e2e_server.db"
st = int(time.time())


def call(method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(B + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def login(u: str, p: str) -> str:
    _, d = call("POST", "/api/auth/login", body={"username": u, "password": p})
    return d["token"]


ha = login("admin", "admin123")
hg = login("guardian", "guardian123")

# 造 passed→入队
_, snap = call("POST", "/api/snapshots", ha, {"code": f"SNAP-E2E-{st}", "council_id": 1, "block_label": "e2e"})
call("POST", f"/api/snapshots/{snap['id']}/freeze", ha)
_, prop = call("POST", "/api/proposals", ha, {
    "code": f"PROP-E2E-{st}", "council_id": 1, "title": "端到端否决", "body": "b", "calldata_digest": "cd_e2e"})
pid = prop["id"]
call("POST", f"/api/proposals/{pid}/publish", ha, {"snapshot_id": snap["id"], "voting_secs": 60})
with sqlite3.connect(DB) as c:
    c.execute("UPDATE proposals SET status='passed' WHERE id=?", (pid,))
    c.commit()
sc, q = call("POST", "/api/timelock/enqueue", ha, {"code": f"TL-E2E-{st}", "proposal_id": pid})
assert sc == 200, q
qid = q["id"]

# 监护否决
veto_code = f"VETO-E2E-{st}"
sc, v = call("POST", "/api/veto", hg, {"code": veto_code, "proposal_id": pid, "queue_id": qid, "reason": "端到端否决回写"})
print("否决状态码:", sc)
assert sc == 200, v

# 五页对质
_, queue = call("GET", f"/api/timelock/{qid}", ha)
_, prop2 = call("GET", f"/api/proposals/{pid}", ha)
_, vetoes = call("GET", "/api/veto", ha)
_, timeline = call("GET", "/api/history/timeline?limit=30", ha)
_, dash = call("GET", "/api/dashboard", ha)
_, audit = call("GET", "/api/audit?limit=50", ha)
_, locks = call("GET", "/api/locks", ha)

print("时锁队列页 条目状态:", queue["status"])
print("提案页 提案状态:", prop2["status"])
vrow = next(x for x in vetoes if x["code"] == veto_code)
print("监护否决页 否决号/时锁号:", vrow["code"], "/", vrow["queue_id"], "监护:", vrow["guardian"])
tl = [x for x in timeline if x.get("code") == veto_code or x.get("target") == veto_code]
print("时间线页 否决事件:", [(x["kind"], x["action"]) for x in tl])
print("总览页 否决数/排队数:", dash["vetoes"], "/", dash["timelock_queued"])
print("锁页 残留互斥锁:", [l for l in locks if l["resource_key"].startswith("veto-writeback-timelock")])
audit_veto = [a for a in audit if a["action"] == "veto.create" and a["target"] == veto_code]
print("审计 veto.create 痕:", len(audit_veto))

# 已否决时锁不得再标 ready（假绿封口）
sc_ready, _ = call("POST", f"/api/timelock/{qid}/mark-ready", ha)
print("已否决时锁 mark-ready 状态码:", sc_ready)
# 已否决时锁不得再取消
sc_cancel, _ = call("POST", f"/api/timelock/{qid}/cancel", ha)
print("已否决时锁 cancel 状态码:", sc_cancel)

ok = (
    queue["status"] == "vetoed"
    and prop2["status"] == "vetoed"
    and vrow["queue_id"] == qid
    and sc_ready == 409
    and sc_cancel == 409
    and not [l for l in locks if l["resource_key"].startswith("veto-writeback-timelock")]
)
print("\n端到端结论:", "全部对质通过" if ok else "存在裂口")
raise SystemExit(0 if ok else 1)
