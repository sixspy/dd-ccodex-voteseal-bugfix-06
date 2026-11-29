# voteseal-bugfix-06 修说明 · 否决漏改时锁埋雷案

> 类目：其它垂类行业 / web3 治理。枪号 `voteseal-bugfix-06`。本说明本枪独用，否决回写叙事不得外借邻修。

## 一、埋雷复现

夹具起笔：**「提案 vetoed 时锁仍 queued」**。

`backend/veto_svc.py` 监护否决带 `queue_id` 时，只写 `proposals.status='vetoed'`
与 `veto_records`，跳过绑定时锁的状态回写（原代码该处为 `pass` 占位）。
后果是取消口与执行口状态分裂：提案已否决，`timelock_queue` 仍挂 `queued`，
时锁队列页把它当成仍可标 ready、仍可执行的**假绿**。

本修只消「否决漏改时锁」。执行漏改、冻会仍公示等他案口径一律不并入本修。

## 二、否决修复正确性口径（拍板钉死，只走甲路径）

二选一，当场拍板 **甲路径**，拒收并存双轨：

- **甲路径（本枪采用）**：缺时锁否决回写则**整笔回滚，否决正式零增**。
  否决与跨表时锁回写在同一事务、同一连接内同生共死；任何一步失败，
  `veto_records` 不增、`proposals` 不落 vetoed、`timelock_queue` 不改，
  统一抛错回滚。
- 乙路径（否决行进影子区、正式时锁零改待原子回写）**不采用**，
  不得与甲路径并存，本枪代码与测试均不出现影子区/双轨写法。

跨表账实：回写后以 `veto_records.queue_id` 联查 `timelock_queue` 与
`proposals`，三者状态必须同向（两张正式表均 `vetoed`）。

## 三、争用段（与甲乙取舍拆开书写）

资源锁名钉死：**「否决回写时锁互斥」**，
`resource_key = veto-writeback-timelock:{queue_id}`，按队列隔离。

- 胜方：拿到锁 → 同事务回写提案与时锁、写否决行与审计 → 提交 → 释放锁。
- 后到会话（败方）：抢锁失败即 409，**正式零增**（不增否决行、不改两表），
  只留一条争用痕：`audit_logs.action='veto.contention'`，target 记败方否决号，
  detail 记 `queue={queue_id}` 与持锁者，便于按队列点名对质。
- 锁在 finally 中释放，后到会话不被残锁阻塞；无锁双成由
  `tests/bug_veto_tl_race.py` 压测。
- 互斥双兜底：锁获取与业务写分两事务，锁先独立提交成为跨连接可见事实；
  `locks.try_acquire` 内对每个 resource_key 加进程内临界区，串行化
  「查-插」（SQLite 默认日志下不同连接可能读到提交前旧快照），
  再由 `resource_locks.resource_key` 的 UNIQUE 约束在 INSERT 处库级兜底；
  `db.connect` 统一挂 `busy_timeout=30s`，避免并发写直接抛 database is locked。

## 四、假绿跨服务安置（禁止单点补丁救齐）

假绿不是前端一页之过，跨服务落点如下，三红齐备后才准动：

| 服务/页 | 修正点 |
| --- | --- |
| 否决服务 `veto_svc.py` | 互斥锁内同事务回写时锁 `vetoed`，回写失败整笔回滚 |
| 时锁服务 `timelock_svc.py` | `mark-ready`/`cancel` 状态闸天然拒绝 `vetoed`（409） |
| 锁服务 `locks.py` | 复用既有 `try_acquire/release` 语义承载互斥锁与争用痕 |
| 审计服务 `audit_svc.py` | 争用痕 `veto.contention` 可被审计接口检索 |
| 提案服务 `proposals_svc.py` | 不另开口子，否决态以 veto 服务同事务写为准 |
| 时锁队列页 `timelock_view.js` | `vetoed` 显否决态标签，不出「标为可执行/取消」按钮 |
| 监护否决页 `veto_view.js` | 否决行含否决号与时锁号，供交班点名对质 |

页脚闪点等装饰改动不算交付，本枪不做。

## 五、红测与绿修条件

三红拆三源，测试器〈否决修锚〉逐份打红，打压脚本点名 `duel_veto_skip_tl`：

1. `tests/bug_veto_tl_red.py` — 失败测甲：否决正式在而时锁正式未 vetoed。
2. `tests/bug_veto_tl_fake.py` — 失败测乙：时锁页把未否决队列当成仍可执行假绿。
3. `tests/bug_veto_tl_race.py` — 争用失败测：两路互斥无锁双成。

**绿修条件：绑定否决后时锁必 vetoed；互斥败方仅痕。**

## 六、交班点名

交班须附：否决行（否决号 `veto_records.code`）与时锁否决态
（`timelock_queue.id/status`），并附提案号三方对质。
禁止把本修否决句粘到委托漏加目标等邻修；禁止粘贴自批拦截/解冻话术。
