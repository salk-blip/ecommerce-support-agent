# 电商智能客服 Agent — 后端补齐功能执行方案（Codex Handoff）

> 本文档面向后端实施（可直接作为 Codex 执行手册）。前端已完成升级并与现有后端 API 保持 100% 兼容，同时为本方案预留了清晰的前向契约。请严格按 Phase 顺序实施，每个 Phase 完成后运行对应验证门禁。

---

## 0. 必须遵守的架构红线（Non-Negotiable Invariants）

1. **业务安全边界不可破坏**：LLM 只能做意图分类、检索精排和基于事实的受控回复润色；任何写操作（取消订单、改址、改规格、提交售后、转人工建单）必须继续经过 `commerce/confirmations.py` 二次确认、`commerce_service.py` 归属校验、`expected_version` 乐观锁与 `Idempotency-Key` 幂等校验。
2. **向后兼容现有契约**：现有前端与回归测试依赖的字段和路由签名不可破坏。新增响应字段必须为可选或追加字段；默认配置下离线模式（无 `LLM_API_KEY`）必须继续全部通过。
3. **双数据库兼容**：所有客服库新增表/索引必须同时兼容 SQLite 与 MySQL 8.4（使用 `database.py` 的 `UTC_TIMESTAMP` 和显式 `String(N)` 长度，确保 `Base.metadata.create_all` 幂等建表，并核对 `scripts/migrate_mysql.py`）。
4. **隐私与遥测规范**：日志与 `commerce/telemetry.py` 严禁记录用户问题正文、模型输出正文、完整地址、手机号或密钥。
5. **不修改已通过的前端构建与测试**：除另有约定外，本方案仅改后端、配置与测试文件；前端对接说明见文末第 5 节。

---

## Phase 1：对话提速、受控 LLM 回复润色与真流式 SSE

### 目标与现状问题
- **问题 A（多余分类延迟）**：`commerce/planning.py:296-298` 中 `needs_classification()` 对几乎所有无 `pending_slot` 的回合都返回 `True`，导致明确命中高置信规则的简单查询（如点击快捷 FAQ、带 `OD-` 单号的明确查物流）依然触发外部 LLM 分类（P95 ~3.4–3.8s）。
- **问题 B（回复僵硬 + 假流式）**：`commerce/dialogue.py:297-300` 直接吐出原始 `article.answer`，业务回复为硬编码模板；`commerce/dialogue.py:387-390` 在整轮执行完毕、写库后再按 14 字切片灌入 SSE，属于“假流式”。实际上项目底层 `llm/adapters/openai_compatible.py:60-62` 已有 `OpenAICompatibleProvider.stream_text()` 与 `llm/streaming.py:10` 的 `consume()` 可直接复用。
- **问题 C（SSE 轮询开销）**：`chat_stream.py:90-98` 使用阻塞 `queue.Queue` + `await asyncio.sleep(0.025)` 40Hz 轮询，且并发上限写死为 `BoundedSemaphore(8)`。

### 具体改动清单

#### 1.1 高置信规则快路径（`commerce/planning.py`）
- 在 `IntentRule` 增加布尔属性 `high_confidence: bool = False`（或由 `select_intent` 记录 `turn.matched_rule` 与 `turn.high_confidence`）。
- 明确标注高置信直通规则（不触发额外 LLM 分类）：
  - `live_business`（含明确 SKU / 实时库存指令）
  - `cancel_request`、`confirmation_help`、`handoff`
  - `progress`（当原文提取到 `AS-` 售后单号或明确命中 `PROGRESS`）
  - `tracking`（当原文同时包含 `OD-` 订单号和 `TRACKING` 词）
  - `order_lookup`（当原文包含 `OD-` 订单号且无售后/变更词）
  - `is_faq`（命中确定性 FAQ 句式且无个人订单指代）
- 更新 `needs_classification(turn, conflict=None, saved=None)`：
  - 若 `turn.high_confidence` 为 `True` 且无 `conflict`，返回 `False`，直接走对应节点。
  - 口语表达、模糊追问、`unrouted`、含多意图疑似表达仍返回 `True` 走 `interpret_turn`。
- **防回归要求**：在 `scripts/evaluate_intents.py` 对 `model_evaluation/intent_colloquial.json` 和 `model_evaluation/intent_holdout.json` 验证快路径不降低口语分类准确率。

#### 1.2 受控回复润色 + 真 Token 级流式输出（`commerce/dialogue.py` + 新增 `commerce/synthesis.py`）
- 新增模块 `commerce/synthesis.py`，实现 `synthesize_answer(provider, *, question, intent, grounded_facts, references, stream_delta=None) -> str | None`：
  - 受环境变量 `COMMERCE_SYNTHESIS_ENABLED` 控制（默认 `"true"`；设为 `"false"` 或无 `provider` 时直接跳过，回退到现有模板/原文）。
  - **严格适用范围**：仅对 `response_type in {"knowledge", "business"}` 的最终答复启用；`clarification`、`confirmation`、`order_form`、`notice`、`no_knowledge` **严禁**交给 LLM 重写，继续返回确定性文案。
  - **System Prompt 硬约束**：
    - 只能依据 `grounded_facts`（订单状态、运单号、金额、售后进度或召回的知识正文）组织简洁、自然的中文客服回复（支持轻量 Markdown 列表/加粗）。
    - **严禁**编造未在 `grounded_facts` 中出现的金额、单号、赔付承诺、时效数字或政策例外。
    - 输入给模型的 `question` 必须经 `IDENTIFIERS` 脱敏或仅传入非敏感必要上下文；绝不传收货完整地址或手机号。
  - **流式复用**：
    - 当 `current_stream.get()` 存在且 `hasattr(provider, "stream_text")` 时，调用 `provider.stream_text(messages=..., on_delta=stream.delta, temperature=0.2, max_tokens=512)`，让首个 token 实时推向前端！
    - 当非流式调用（`POST /chat`）时，调用 `provider.complete(operation="commerce_synthesis", messages=..., temperature=0.2, max_tokens=512)`。
    - 增加遥测 `span("synthesis", ...)` 记录耗时与 token；任意模型异常或超时立即降级返回原始 `grounded_facts`（绝不让用户看到报错）。
- 移除 `commerce/dialogue.py:387-390` 的 14 字假流式切片（仅在未经过真流式发送、例如离线模式/规则直出时，一次性发一个 delta 或直接由 `done` 事件收尾；注意兼容 `frontend/src/api/chatStream.test.ts` 的 `event: delta` + `event: done` 协议）。
- **重要时序**：流式输出期间禁止持有 SQLite/MySQL 数据库写事务（沿用 `dialogue.py:377` 已有的 `db.close()` 模式），流式结束后再执行 `save_chat_turn(...)` 并推送 `event: done`。

#### 1.3 异步事件驱动 SSE（`chat_stream.py`）
- 将 `_slots = BoundedSemaphore(8)` 改为从环境变量 `CHAT_STREAM_MAX_CONCURRENT` 读取（默认 `16`，合法范围 `1..128`）。
- 用 `asyncio.Queue(maxsize=64)` + `loop.call_soon_threadsafe(...)` 替换 `queue.Queue` + `await asyncio.sleep(0.025)` 轮询：
  - `events()` 内使用 `await asyncio.wait_for(async_queue.get(), timeout=10.0)`，超时发送 `: keep-alive\n\n`，收到事件零延迟推送。
  - 队列满或客户端断开时通过 `stream.stopped.set()` 触发 `StreamStopped`，立刻中止后台线程和模型流。

### Phase 1 验收标准
- 离线模式（无 `LLM_API_KEY`）所有测试 100% 通过。
- 新增单元测试覆盖：
  1. 高置信规则（如 `订单号在哪里？`、`查物流 OD-...`）不再调用 `interpret()`；口语问题（如 `东西走到哪了`）仍调用 `interpret()`。
  2. `synthesize_answer` 成功时实时触发 `on_delta` 并返回润色内容；模型异常时无缝降级为原始事实文本。
  3. `chat_stream.py` 事件驱动推送在客户端断开时正确释放信号量与关闭上游流，不再出现轮询延迟。

---

## Phase 2：多会话持久化与聊天历史游标分页

### 目标与前端契约对齐
新版前端已在 `frontend/src/types/api.ts` 和 `frontend/src/utils/sessions.ts` 建立了多会话模型 `ChatSessionMeta`，目前暂用 `localStorage` 持久化。本 Phase 在后端补齐持久化会话管理和历史游标分页，使跨设备/刷新页面完全一致。

### 具体改动清单

#### 2.1 数据模型与保留策略（`database.py`、`chat_store.py`）
- 在 `database.py` 新增 ORM 模型 `ChatSession(Base)`：
  ```python
  class ChatSession(Base):
      __tablename__ = "chat_sessions"
      username = Column(String(255), primary_key=True)
      session_id = Column(String(100), primary_key=True)
      title = Column(String(120), nullable=False, default="新会话")
      preview = Column(String(200), nullable=False, default="")
      created_at = Column(UTC_TIMESTAMP, default=lambda: datetime.now(timezone.utc), nullable=False)
      updated_at = Column(UTC_TIMESTAMP, default=lambda: datetime.now(timezone.utc), nullable=False)
      __table_args__ = (
          Index("ix_chat_sessions_user_updated", "username", "updated_at"),
      )
  ```
- 修改 `chat_store.py:save_chat_turn(...)`：
  - 在同一事务内 upsert `ChatSession`：若不存在则创建，默认 `title` 取首条用户消息前 20 字（去除换行空白）；每轮更新 `preview`（取助手回复前 60 字）和 `updated_at`。
  - 将硬编码的 `.offset(20)` 消息裁剪上限改为可配置环境变量 `CHAT_MAX_MESSAGES_PER_SESSION`（默认 `200`，范围 `20..2000`）。
- 检查 `scripts/migrate_mysql.py`：确保 `chat_sessions` 纳入 support 库迁移表清单（旧库无该表时平滑跳过或由 `chat_messages` 回填初始会话行）。

#### 2.2 新增与增强 API（`commerce/gateway.py` + `schemas.py`）

1. **列出会话：`GET /chat/sessions`**（需买家/登录态 `Depends(customer)`）
   - 查询参数：`limit: int = 30`（1..100）。
   - 逻辑：优先读 `chat_sessions` 按 `updated_at DESC` 排序；若历史升级库存在仅有 `chat_messages` 但无 `chat_sessions` 的旧会话，按需惰性回填或聚合返回。
   - 响应格式（严格对齐前端 `ChatSessionMeta`）：
     ```json
     {
       "items": [
         {
           "session_id": "string",
           "title": "string",
           "preview": "string",
           "created_at": "2026-12-04T08:00:00+00:00",
           "updated_at": "2026-12-04T08:05:00+00:00"
         }
       ]
     }
     ```

2. **重命名会话：`PATCH /chat/sessions/{session_id}`**（需登录态，强校验归属）
   - 请求体：`{ "title": "<1..60 字非空字符串>" }`
   - 响应：更新后的单个 `ChatSessionMeta`；会话不存在或不属于当前用户返回 `404 SESSION_NOT_FOUND`。

3. **删除会话：`DELETE /chat/sessions/{session_id}`**（需登录态，强校验归属）
   - 在 `session_lock((actor.username, session_id))` 下单事务执行：
     - 将该会话下 `pending` 状态的 `ConfirmationRow` 置为 `cancelled`（不删除 `completed/processing` 记录，保留业务对账追溯）。
     - 删除 `chat_message_evidence`（级联）与 `chat_messages`、`conversation_states`、`chat_sessions`。
   - 响应：`204 No Content` 或 `{"deleted": true}`。

4. **聊天历史游标分页：`GET /chat/history/{session_id}`**（完全向后兼容）
   - 新增可选查询参数：`before_id: int | None = None`、`limit: int = 20`（范围 `1..100`）。
   - 查询逻辑：当指定 `before_id` 时增加条件 `ChatMessage.id < before_id`；查询 `limit + 1` 条以判断 `has_more`，**禁止额外执行 `COUNT(*)`**（延续 `reports/code-review-20261127.md` 的性能约定）。
   - 响应格式（保留原有 `messages` 和 `confirmations`，追加可选字段）：
     ```json
     {
       "messages": [...],
       "confirmations": [...],
       "has_more": true,
       "next_before_id": 105
     }
     ```
   - 当客户端传 `before_id` 翻老消息时，`confirmations` 可继续返回最新列表或空数组，不破坏现有客户端。

### Phase 2 验收标准
- 新增后端测试覆盖：
  1. 发送消息后自动在 `GET /chat/sessions` 出现，且按 `updated_at` 倒序。
  2. 用户 A 无法查看、重命名或删除用户 B 的会话（隔离性测试）。
  3. 同一会话超过 20 条消息时不会被截断（在 `CHAT_MAX_MESSAGES_PER_SESSION=200` 下），通过 `before_id` + `limit` 游标分页可无遗漏、无重复拉取完整历史。
  4. 删除会话会自动取消 `pending` 确认卡，不影响已提交的订单与售后。

---

## Phase 3：工程债清理与 Docker Compose 容器化补齐

### 具体改动清单

#### 3.1 清理历史遗留文件与硬编码
- `api.py:13-19`：移除硬编码的 `Path(r"D:\enterprise-support-agent")` 路径检查；如需保留隔离库保护，改为读取可选环境变量 `APP_FORBIDDEN_DB_ROOT` 或依赖已有的 `database_config.py` / `APP_ISOLATED`。
- 删除项目根目录空文件 `test.py`（0 字节残留）。

#### 3.2 补齐 `compose.yaml` 与 `.env.example`
- 在 `compose.yaml` 中：
  - 新增可选 `chroma` 服务（使用 `profiles: ["vector"]`），挂载持久化卷 `chroma_data`，暴露内部端口 `8000` 并配置健康检查，不影响默认 `docker compose up -d` 轻量启动。
  - 在 `backend` 服务的 `environment` 中透传以下已实现/新增环境变量：
    - `COMMERCE_INTENT_MODEL: ${COMMERCE_INTENT_MODEL:-}`
    - `COMMERCE_SYNTHESIS_ENABLED: ${COMMERCE_SYNTHESIS_ENABLED:-true}`
    - `COMMERCE_CACHE_SIZE: ${COMMERCE_CACHE_SIZE:-0}`
    - `COMMERCE_CACHE_TTL: ${COMMERCE_CACHE_TTL:-60}`
    - `COMMERCE_CHROMA_URL: ${COMMERCE_CHROMA_URL:-}`
    - `COMMERCE_KNOWLEDGE_MANIFEST: ${COMMERCE_KNOWLEDGE_MANIFEST:-}`
    - `COMMERCE_EMBED_CACHE: ${COMMERCE_EMBED_CACHE:-}`
    - `CHAT_MAX_MESSAGES_PER_SESSION: ${CHAT_MAX_MESSAGES_PER_SESSION:-200}`
    - `CHAT_STREAM_MAX_CONCURRENT: ${CHAT_STREAM_MAX_CONCURRENT:-16}`
- 更新 `.env.example` 与 `README.md`，补充新增环境变量说明及 `--profile vector` 启动命令。

---

## 4. 全局验收命令（Codex 提交前必须全部通过）

请在项目根目录执行以下命令，确认零报错：

```powershell
# 1. 代码静态检查（与 CI 门禁一致）
.\.venv\Scripts\python.exe -m ruff check --select F . --exclude .venv

# 2. 后端完整测试套件（含新增单测）
.\.venv\Scripts\python.exe -m pytest -q

# 3. 离线回归评测（确认意图与流程未退化）
.\.venv\Scripts\python.exe scripts/evaluate.py

# 4. Compose 配置语法校验
docker compose config -q
docker compose --profile vector config -q

# 5. 前端门禁复核（确认未破坏前端契约）
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

---

## 5. 给后续前端对接的最小切换点（Phase 2 完成后）

Phase 2 上线后，前端只需做两处极小增量即可从“本地多会话”切换为“服务端多会话 + 历史翻页”：
1. 在 `frontend/src/api/commerce.ts` 的 `supportApi` 增加 `sessions()`、`renameSession(id, title)`、`deleteSession(id)`，并在 `history(id, signal, beforeId?)` 透传 `?before_id=...`。
2. 在 `frontend/src/pages/SupportChat.tsx` 用后端 `supportApi.sessions()` 替换 `frontend/src/utils/sessions.ts` 的本地读写（字段名 `session_id / title / preview / updated_at` 已完全一致），并在消息列表顶部增加「加载更早消息」按钮调用 `before_id=next_before_id`。
