# FastMesh API 详细参考（从 API.md 拆出）

> 本文件收录协议细节与历史版本说明；接口总览、当前路由清单见
> [API.md](API.md)。接口不存在差异，只是把长文从首次阅读路径中移出。

## Operation protocol (Operation / Task / Evidence) — 0.10.38, slim responses 0.10.39

Ceremony reduction (design §15): **Operation automation, Task
on-demand explicit, completion needs evidence.** No Session, no
heartbeat: state shown is only what the host can prove.

**Admission.** Identity + detailed-settings capability. Every
controlled write auto-creates a first-class **Operation** record
(own id/status/result) persisted **before**
execution — if recording fails the write is refused (500
`OPERATION_RECORD_FAILED`), never executed unrecorded. A Task is
**optional** (subtask / long goal / owner-visible progress /
explicit completion condition) and is never auto-created; no
temp tasks. `428` no longer means missing registration; the
An explicit `X-FastMesh-Task` (or
`task_id`) is validated and **never downgraded**: nonexistent →
404 `TASK_NOT_FOUND`, another agent's → 403 `TASK_NOT_OWNED`,
terminal → 409 `TASK_TERMINAL`. Optional `X-FastMesh-Intent`
(percent-encoded statement, SDK `set_intent()`) shows on the
bubble; absent = no penalty, never affects admission.

**Results.** Write responses carry `operation_id` (+
`execution_id`, same id), `protocol_task_id` (null when
taskless), and slim `result: {status,
verification_category, operation_id}`
(0.10.39). Full dimensions `{transport, execution,
verification, verification_category, goal, task, operation}`
+ evidence stay in the Operation record and return inline
with `?detail=1` or header `X-FastMesh-Detail: full`. HTTP 200 only
proves transport; nonzero exec exit is `execution: "failed"`.
Verification splits **operation success** from **goal success**
(`goal: "not_assessed"` until an explicit Task completion):
category is `success` / `failed` / `unknown` /
`success_insufficient_verification` / `rejected`. Server default
verify templates run without agent declaration (file hash/size
readback, exec exit code, process gone, clipboard hash readback,
focus/launch state); a click with no semantic postcondition is
insufficient-verification — honest, not a confirmation.

**Unknown results (plain log).** `unknown` category
(not_confirmed/violated/unknown effect, unknown/interrupted
execution, running-at-restart) is recorded on the Operation with
its verification category and left as an ordinary timeline entry:
it does not queue for the owner, does not block task completion,
and does not block other work. Idempotency stays: a repeated
request with the same `request_id` and payload returns the
existing result without re-executing (different payload → 409).
Idle only marks `stale` — nothing is ever auto-completed.

**Activity & sessions (display only).** Bubble/panel show agent
name + derived activity （正在执行/最近执行/状态陈旧/
最近操作失败） + optional intent. Operations auto-group into
sessions (same agent+instance, 30 min idle gap) for timeline
display/search — explicitly **not Tasks**, no lifecycle or
authorization semantics.

- `GET /protocol/operations?limit=&agent_id=&status=&session_id=`
- `GET /protocol/operations/{id}`
- `GET /protocol/activity` → derived activity (current + per agent)
- `GET /protocol/sessions?limit=` → auto-grouped sessions
- `POST /protocol/tasks` `{title, requires_gui?}`
  → explicit Task (optional)
- `GET /protocol/tasks?limit=` / `GET /protocol/tasks/{id}`
- `POST /protocol/tasks/{task_id}/update` `{status?, title?}`
- `POST /protocol/tasks/{task_id}/complete` (409 if children
  open)
- `POST /protocol/tasks/{task_id}/cancel`
- `GET /timeline?limit=20` → slim summary rows (id, agent/
  display, kind/title, status, verification_category, timestamps,
  task/intent when present) + session summaries (no
  operation_ids) + activity + stats totals; `detail=1` =
  full old payload (executions + operations with evidence,
  sessions with operation_ids, full stats). Panel reads the
  store directly, always full.
- `GET /protocol/tree?limit=` → task tree (nested children)
- `GET /protocol/stats` → trusted server-derived counts,
  slim totals + compact per-agent by default; `detail=1`
  adds per_task/instances (no self-reported metrics/scoring).
  `GET /protocol/sessions` likewise summary rows by default,
  `detail=1` adds operation_ids.

**Subagent label.** Operations under a child task
(`parent_task_id` or `claimed_actor_id` present) carry
`is_subagent: true` + `actor_label: "子代理操作中"` in derived
activity and timeline rows; the bubble, panel overview and
timeline show 子代理操作中 next to the agent name. Main-agent
operations carry no label. Display only, never authorization.

**Subtasks.** `POST /protocol/tasks` accepts
`parent_task_id`, `claimed_actor_id`, `note`.
`claimed_actor_id` is self-report traceability only;
`auth_principal` is the bound agent. Parent completion → 409
`CHILD_TASKS_OPEN` while any child is non-terminal. GUI lease binds
actor+instance (task is an optional association; finishing a
task releases nothing; explicit Task grants no renewal
privilege). 409 `GUI_BUSY` carries holder agent/instance/task
title/last activity, `do_not_retry` — wait, re-observe via
`/snapshot`, never retry-loop; after losing the lease re-observe
and re-locate, never reuse old coordinates. 423
`USER_TAKEOVER` is the owner, different from 409.

**SDK.** Writes need no ceremony: just call them; optional
`client.set_intent("...")`, per-call `intent_text=`.
`client.task_scope(title)` / `client.subtask(...)` remain for
explicit Tasks (complete only on clean exit, never fake-complete
on crash). `client.operations()/derived_activity()/sessions()`
read the above. MCP
core no longer includes `protocol_task` (advanced group).

(`/tasks/{id}` remains the exec-job route; protocol tasks live
under `/protocol/` to avoid the clash.)

## Intent lanes (0.10.32, lanes de-ceremonied 0.10.38)

Semantic capabilities with server-side risk lanes — state the
intent, the PC does the deterministic local work. Classification
is server-side; the agent cannot downgrade itself, unknown
intents are denied by default. **No lane needs a Task**; every
call auto-creates its Operation before execution. Lanes classify
risk/verification only.

- **L1** small reversible intents: `open_app_and_wait`,
  `focus_window`, `wait_for`, `observe_readonly` — auto-verify
  evidence + structured diff. Generic click/type are **never**
  L1 — a click's meaning depends on context.
- **L2** normal writes: `fill_form` (values read back verified,
  ambiguity stops before any write, **never submits**),
  `copy_reply` (clipboard sequence guard), `activate_element`.
- **L3** high-risk semantics (submit/pay/delete/send) escalate:
  owner confirmation bound to exact params hash + agent (+ task
  when one was bound), expiring, single-use, **panel approval
  only** (no HTTP approve route). `POST /intent/confirmations
  {intent, params}` needs no Task; wrong explicit task_id → 404.

- `GET /intent/capabilities` → registry (on demand only;
  snapshot compact capabilities already list lanes — not in
  the default flow)
- `POST /intent` `{intent, params, confirmation_id?,
  intent_text?}` → `{lane, operation, operation_id, result,
  evidence, result_dimensions, protocol_task_id}`
- `POST /intent/confirmations` / `GET /intent/confirmations/{id}`

Prefer intent lanes for small ops; fall back to generic ops
when no capability fits — neither needs registration.

## 历史说明：0.10.44 效率第一批

- `GET /observe?screenshot_tier=none|low|standard|high`：统一观察，
  返回 `state_envelope{snapshot_id,state_version,window,elements,status}`
  + 元素 `element_ref`；截图默认不带。`/snapshot` 同样带 envelope。
- `GET /observe` 语义过滤（可选，无过滤时行为不变）：
  `role`（按 control_type，大小写不敏感，容忍尾缀 `Control`）、
  `name_contains`（name 子串，大小写不敏感，匹配截断前全文）、
  `visible=true|false`（true=未 offscreen 且 rect 宽高>0；false=其余）、
  `enabled=true|false`。有任一过滤时 `state_envelope.elements`
  只回候选（带 `element_ref`，可直接 act），不再回整棵树；
  envelope 带 `matched`（候选数）与 `elements_total`（过滤前总数）。
  过滤优先于 `since`：带 `since` 也回 `diff_mode=filtered`、
  `reset=true`，且过滤观察不写差量基线（后续 `since` 仍可命中
  之前的全量基线）。
- 元素载荷瘦身（observe/snapshot 一致）：省略空值
  `automation_id=""`/`value` 空/`rect=null`，省略默认值
  `enabled=true`/`offscreen=false`/`has_keyboard_focus=false`/
  `depth=0`——**客户端读不到该字段即按此默认值理解**，非默认值
  照常返回。`name`/`value` 超过 80 字符时只回前 80 字符并附
  `name_len`/`value_len` 全长；`element_ref` 注册身份仍存全文，
  act by ref 仍能命中长名元素。envelope.window 只保留
  `hwnd/title/process/pid`（完整窗口记录在顶层
  `foreground_window`），顶层 `elements` 元数据不再重复 window。
- `POST /act {action:click|type|key|element_click|element_focus,...}`：
  返回 `executed`/`effect` + 同一 envelope。带 `since=<观察基线>`
  时 envelope 带动作后元素差量（diff_mode/removed_keys/
  elements_total/新 snapshot_id，基线推进；走查失败降级
  diff_mode=unavailable 不影响已执行动作）；不带 since 不走查。
  SDK/MCP 自动带基线，`since=""` 退出。element_click/focus 可用
  name/automation_id/control_type selector 直达：唯一匹配执行、
  多匹配 409 `AMBIGUOUS_TARGET` 回候选，目标明确可跳过 observe。
  `after={kind:visible|focused|text_contains,...}` 白名单谓词 +
  `wait_ms` 本地等待（text_contains 须限定范围）。
- `element_ref` 绑定一次观察+窗口+epoch，过期 409 `STALE_ELEMENT`，
  不自动刷新、不用旧坐标；SDK 透明传 epoch。
- 截图 `detail=low` 640/q50；`roi=x,y,w,h&roi_pad=24` 区域裁剪。
- SDK/MCP `observe()` 默认自动带上次基线 `since`（差量默认开）；
  `since=""` 强制全量（基线已不在上下文时用），语义过滤观察
  不覆盖基线。
- `GET /observe?since=<snapshot_id>`：元素差量。基线连续
  （同 Agent、同窗口 hwnd+pid、同 depth/max、双方未截断）
  才回 `diff_mode=delta`（envelope.elements=upserts、
  removed_keys、base_snapshot_id）；否则全量+`reset=true`。
  元素带 element_key，upserts+removed 合并基线=全量。
- `POST /act/sequence {steps:[act...],depends_on_ui:[bool],
  request_id,since}`：顶层 since 在序列结束后回一次差量
  envelope（每步 since 忽略，不每步走查）；受限序列，≤20 步、总 wait_ms≤30s、无循环/
  分支/任意表达式；depends_on_ui 步要求前步 after 守卫；
  失败即停回 completed/stopped_at/reason/state；每步查
  能力/租约/fencing 并记 Operation；request_id 去重，
  整条永不重放；结果不明只记普通日志，不盲重试。
- MCP 工具按模块裁剪：gui=observe/act/act_sequence/intent/
  wait_for（所有人），shell=exec，fs=file。
  `FASTMESH1211_MCP_TOOLS=gui|gui+shell|gui+fs|gui+shell+fs|
  core|advanced|all`，默认 core（=gui+shell+fs，兼容）。
  有官方工具+SSH 的 Agent 用 gui，只缺 shell 加 shell，
  只缺文件加 fs；模块集绑定时由主人定，模型不自报。
  裁剪只省 token，服务端能力校验不变。
- 所有错误带 `code/retryable/reobserve_required/recovery`，
  恢复建议不绕授权。
