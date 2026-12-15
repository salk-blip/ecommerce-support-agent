# 电商智能客服 Agent — 下一期三功能分阶段执行方案

> **执行纪律：严格串行，一个做完、验完，再开下一个。**  
> 每个 Sprint 内部遵循：**后端实现（Codex）→ 后端门禁验收 → 前端对接与验证 → 端到端联调确认 → 锁定后再开启下一个 Sprint**。

---

## 全局推荐实施顺序与理由

| 顺序 | Sprint | 功能模块 | 为什么排在这个位置 |
| --- | --- | --- | --- |
| **1** | **Sprint 1** | **消息点赞/点踩 + Badcase 回流** | 仅涉及客服库单表增量，无文件存储/Chroma/跨服务依赖，风险最低、最快闭环，且能直接复用已建好的「监控与队列」Trace 抽屉。 |
| **2** | **Sprint 2** | **知识库在线管理台 + 索引热重载** | 复用现有 `commerce/catalog.py`、`commerce/documents.py`、`commerce/vectors.py`，把 RAG 生命周期彻底闭环；需谨慎处理并发发布锁、离线词面模式与 Chroma 混合模式双兼容。 |
| **3** | **Sprint 3** | **售后凭证图片上传（+ 可选视觉初审）** | 跨双服务（客服网关 + 业务服务）且引入二进制文件存储、魔数校验、鉴权读图与可选多模态调用，复杂度最高，放最后稳妥推进。 |

### 贯穿三个 Sprint 的硬性红线
1. **写操作安全边界不变**：任何新功能（尤其是视觉初审、知识发布）不得绕过权限校验、确认卡或幂等机制；视觉模型结论仅供运营辅助参考，**严禁自动批准退款/换货**。
2. **双库与双引擎兼容**：所有新增表同时兼容 SQLite 与 MySQL 8.4（`UTC_TIMESTAMP`、显式 `String(N)`、`init_db()` 幂等建表，并同步核对 `scripts/migrate_mysql.py`）。
3. **离线可测**：无外部 LLM / 无 Chroma 环境下，三个 Sprint 的核心链路和单元测试必须全部可通过。
4. **隐私安全**：日志与遥测仍禁止记录用户问题正文、完整地址、手机号、图片二进制或密钥。

---

## Sprint 1：消息点赞/点踩 + Badcase 回流评测

### 1.1 目标
- 买家可在每条助手消息下点 **👍 有帮助 / 👎 没解决**（点踩时可选问题类型标签 + 简短说明，可修改或取消）。
- 每条助手消息持久化关联 `trace_id` 和 `intent`（不破坏原有 `ChatMessageResponse`）。
- 运营在「运营后台 → 监控与队列」下可直接查看 **Badcase 列表**（筛选原因、状态、点击 `trace_id` 直接跳入已有 Trace 调用链抽屉），并支持**一键导出标准 JSON** 追加到 `model_evaluation/`。

### 1.2 后端任务（交给 Codex）

#### 数据库改动（`database.py`、`chat_store.py`）
1. 在 `ChatMessageEvidence` 或新增轻量元数据字段中保存助手消息的 `trace_id`（`String(64), nullable=True`）与 `intent`（`String(64), nullable=True`）；注意对已有 SQLite/MySQL 旧库的幂等平滑迁移（`ALTER TABLE ... ADD COLUMN` 兜底，或独立关联表 `chat_message_feedback` 避免动旧表结构——**推荐单独建 `chat_message_meta` + `chat_message_feedback` 两张新表，零旧表 DDL 风险**）：
   - `chat_message_meta(message_id PK FK, trace_id String(64), intent String(64), response_type String(32))`
   - `chat_message_feedback`:
     - `id`（PK 自增）
     - `message_id`（`Integer`, `ForeignKey("chat_messages.id")`, `unique=True`）
     - `username`（`String(255)`）
     - `session_id`（`String(100)`）
     - `rating`（`String(10)`：`up` / `down`）
     - `reason_tag`（`String(40), nullable=True`：`答非所问` / `政策过时` / `查单不准` / `语气生硬` / `其他`）
     - `comment`（`String(300), nullable=True`）
     - `review_status`（`String(20), default="open"`：`open` / `resolved` / `ignored`）
     - `reviewer_note`（`String(300), nullable=True`）
     - `created_at` / `updated_at`（`UTC_TIMESTAMP`）
     - 索引：`ix_feedback_rating_status(rating, review_status, updated_at)`
2. 在 `chat_store.py:save_chat_turn(...)` 同事务写入 `ChatMessageMeta`（记录当前 `trace_id.get()`、`decision.intent`、`response_type`）；在 `DELETE /chat/sessions/{session_id}` 时级联清理对应 `chat_message_meta` 与 `chat_message_feedback`。

#### 接口契约（`commerce/gateway.py`）
1. **买家提交/修改反馈：`PUT /chat/messages/{message_id}/feedback`**（`Depends(customer)`）
   - 校验：`message_id` 必须存在、属于当前 `actor.username`、且 `role == "assistant"`，否则 `404`。
   - 请求体：`{ "rating": "up" | "down", "reason_tag"?: string, "comment"?: string }`
   - 响应：`{ "message_id": 12, "rating": "down", "reason_tag": "答非所问", "comment": "...", "updated_at": "..." }`
2. **买家撤销反馈：`DELETE /chat/messages/{message_id}/feedback`**（`Depends(customer)`）
   - 校验归属，幂等返回 `204`。
3. **历史消息附带已有反馈：`GET /chat/history/{session_id}`**
   - 每条消息可选追加 `"feedback": { "rating": "up" | "down", "reason_tag": ..., "comment": ... } | null`（完全向后兼容）。
4. **运营查询 Badcase 列表：`GET /ops/feedback`**（`Depends(admin)`）
   - 查询参数：`rating`（默认 `down`，支持 `all` / `up` / `down`）、`review_status`（`all` / `open` / `resolved` / `ignored`）、`limit`（1..100，默认 50）。
   - 返回条目包含：`id, message_id, username, session_id, question（前一条 user 消息）, answer, intent, trace_id, references, rating, reason_tag, comment, review_status, reviewer_note, created_at, updated_at`。
5. **运营更新处理状态：`PATCH /ops/feedback/{feedback_id}`**（`Depends(admin)`）
   - 请求体：`{ "review_status": "open" | "resolved" | "ignored", "reviewer_note"?: string }`
6. **导出评测样例：`GET /ops/feedback/export`**（`Depends(admin)`）
   - 查询参数：`review_status`（默认 `open`）。
   - 返回脱敏后的 JSON 数组（对 `question` 过一遍 `IDENTIFIERS` 脱敏，不含真实单号/手机号/用户名），可直接合并到 `model_evaluation/`。

### 1.3 前端任务（前端实施）
1. `frontend/src/types/api.ts`、`frontend/src/api/commerce.ts`：新增 `MessageFeedback`、`BadcaseItem` 类型以及 `supportApi.setFeedback / clearFeedback`、`opsApi.feedback / updateFeedback / exportFeedback`。
2. `frontend/src/pages/SupportChat.tsx`：
   - 每条助手消息下方增加 👍 / 👎 轻量操作按钮（带高亮态，点已选中可取消）。
   - 点 👎 时弹出轻量 Popover（可选原因标签 + 一句话补充），提交后即时更新消息状态。
3. `frontend/src/components/ObservabilityPanel.tsx`（或运营后台新增「质量与 Badcase」子面板）：
   - 展示 Badcase 筛选表（状态筛选、点 `trace_id` 直接打开已有 Trace 调用链抽屉、修改状态为已处理/忽略、填写复盘备注）。
   - 提供「导出脱敏评测集 JSON」下载按钮。

### 1.4 Sprint 1 验收门禁（全部通过后才开 Sprint 2）
- 后端：单测覆盖归属隔离（不能给别人消息/user 消息点踩）、幂等修改与撤销、删会话清理、脱敏导出不含订单号/手机号；`ruff` + `pytest` 全部通过。
- 前端：新增反馈 API 契约测试；`oxlint` 0 warning、`vitest` 全绿、`vite build` 0 warning。
- 实测：买家点踩 → 运营在后台看到对应问答与 Trace → 导出 JSON 正常下载且已脱敏。

---

## Sprint 2：知识库在线管理台 + 索引热重载

### 2.1 目标
- 运营无需登录服务器跑 CLI、也无需重启 API，即可在后台完成：**检索/查看当前生效知识条目 → 上传 Markdown/TXT 预览切块 → 合并发布新版本 → 查看历史版本并一键回滚**。
- 内存里的 `LexicalIndex`、`articles`、`TTLCache` 以及可选 `VectorSearch` 指针在发布/回滚后**原子热切换**。

### 2.2 后端任务（交给 Codex）

#### 核心架构改动（`commerce/knowledge.py`、`commerce/vectors.py`、新增 `commerce/knowledge_admin.py`）
1. **热重载安全封装（`commerce/knowledge.py`）**：
   - 将 `Knowledge` 的可变运行态封装为不可变快照对象 `KnowledgeSnapshot(articles, by_id, version, lexical, article_terms, article_identifiers, vector, source_mode)`，通过 `threading.RLock` 或单引用原子替换 `self._snapshot = new_snapshot`，并在切换后清空 `self.cache`（`TTLCache`）。
   - 提供 `knowledge.reload(manifest_path=...)` 方法，确保正在进行的检索线程始终读到一致的旧快照或新快照，无撕裂读写。
2. **统一发布目录与双模式兼容（`commerce/knowledge_admin.py`）**：
   - 发布目录默认为 `COMMERCE_KNOWLEDGE_INDEX_DIR`（默认取 `COMMERCE_KNOWLEDGE_MANIFEST` 所在目录或 `data-vector/index`）。
   - **串行发布锁**：用进程内 `threading.Lock` 防止两名运营同时发布造成 `current.json` 竞态（并发请求返回 `409 KNOWLEDGE_PUBLISH_BUSY`）。
   - **合并策略（修复 CLI 易踩坑）**：支持 `mode: "merge" | "replace"`（默认 `"merge"`）：
     - `merge`：以当前生效语料为基础，按 `document_id`（同文档新切块覆盖旧切块）或 `id` 合并去重后整包校验；
     - `replace`：整库替换。
   - **无 Chroma 离线词面模式兼容**：
     - 若配置了 `COMMERCE_CHROMA_URL`，走 `vectors.build()` / `vectors.activate()` 写入 Chroma 集合并生成 `manifest-{version}.json` + `current.json`；
     - 若未配置 `COMMERCE_CHROMA_URL`（纯 BM25 模式），仍写入 `corpus-{version}.json` 与 `manifest-{version}.json`（`collection: null, mode: "lexical"`）并原子更新 `current.json`，随后立即热重载 `KnowledgeSnapshot`！
   - **容器可写性**：核对 `compose.yaml` 中 `./data-vector` 挂载策略（只读挂模型 `./data-vector/models:/app/data-vector/models:ro`，可写挂索引 `./data-vector/index:/app/data-vector/index`）。
   - **上传安全限制**：仅允许 `.md` / `.txt` UTF-8 文本，单文件上限 `1 MB`，经 `documents.chunk_document()` 与 `catalog.clean()` 清洗（含 `contains_secret` 凭据拦截）。

#### 接口契约（`commerce/gateway.py`，全部 `Depends(admin)`）
1. **浏览与搜索当前知识库：`GET /ops/knowledge/articles`**
   - 查询参数：`q`（关键词过滤标题/正文/关键词）、`category`、`merchant`、`page`（默认 1）、`page_size`（默认 20，最大 100）。
   - 返回：`{ "version": "...", "mode": "hybrid" | "lexical", "total": 634, "items": [...], "categories": [...] }`
2. **预览文档切块（不落盘）：`POST /ops/knowledge/preview-chunks`**
   - 接收 JSON 或 `multipart/form-data`：`filename`（`.md`/`.txt`）、`content`（UTF-8 文本）、`category`、`merchant`、`channel`、`policy_version`、`max_chars`（120..2000，默认 600）、`overlap`（默认 80）。
   - 返回：`{ "chunks": Article[], "count": N, "warnings": string[] }`（如检测到超长段落或含敏感字给出明确提示）。
3. **发布知识新版本并热重载：`POST /ops/knowledge/publish`**
   - 请求体：`{ "articles": ArticleDraft[], "mode": "merge" | "replace" }`
   - 校验整包语料（复用 `catalog.load` 同源校验逻辑）→ 写盘建索引 → 原子切换 `current.json` → 热重载 `app.state.knowledge` → 写入运营审计记录。
   - 返回：`{ "version": "...", "articles": 645, "duplicates_removed": 0, "mode": "lexical" | "hybrid", "reloaded": true }`
4. **列出历史版本：`GET /ops/knowledge/versions`**
   - 返回：`{ "current_version": "...", "items": [{ "version": "...", "articles": 634, "mode": "...", "collection": "..." | null, "active": true }] }`
5. **一键回滚并热重载：`POST /ops/knowledge/versions/{version}/activate`**
   - 校验版本格式（16 位 hex）与语料摘要（混合模式同时校验 Chroma 集合）→ 切换 `current.json` → 热重载 `app.state.knowledge`。

### 2.3 前端任务（前端实施）
1. `frontend/src/api/commerce.ts`：新增 `opsApi.knowledgeArticles / previewChunks / publishKnowledge / knowledgeVersions / activateKnowledgeVersion`。
2. 新增 `frontend/src/components/KnowledgePanel.tsx`，接入 `Operations.tsx` 新 Tab **「知识库」**：
   - **顶部状态条**：展示当前生效版本号、总条目数、检索模式（混合向量 / 词面 BM25）。
   - **条目浏览与检索表**：支持关键词搜索、八大分类筛选、商家范围展示、展开查看正文与生效日期/行号出处。
   - **导入与预览抽屉**：支持拖拽/选择 `.md` / `.txt` 文件或直接粘贴 Markdown，设置分类、商家、渠道、版本与切块参数 → 点击「预览切块」逐块核对 → 一键「合并发布并热生效」。
   - **版本历史与回滚抽屉**：列出所有历史快照，支持二次确认一键回滚。

### 2.4 Sprint 2 验收门禁（全部通过后才开 Sprint 3）
- 后端：单测覆盖切块预览、敏感信息拦截、词面模式 merge 发布与热重载（发完不重启立刻可检索到新条目）、一键回滚后旧版本恢复、并发发布返回 409；`ruff` + `pytest` + `scripts/evaluate.py` 全部通过。
- 前端：`oxlint` 0 warning、`vitest` 全绿、`vite build` 0 warning。
- 实测：运营上传一份测试 `.md` 售后文档 → 预览切块 → 发布 → 不重启后端直接切回对话页提问命中新知识并显示行号出处 → 再一键回滚验证恢复。

---

## Sprint 3：售后凭证图片上传（+ 可选视觉初审）

### 3.1 目标
- 买家在提交售后申请（尤其是退货退款、换货）或查看已提交售后单时，可上传 **1–3 张商品实拍图**（JPG / PNG / WebP）。
- 运营在「售后审核」展开详情时，可直接安全预览买家上传的凭证原图与缩略图。
- （可选增强）配置支持视觉能力的模型后，运营可点击「生成视觉初审摘要」，辅助判断货损/错发/包装完好度——**仅作参考意见，严禁自动触发退款/审核通过**。

### 3.2 后端任务（交给 Codex）

#### 存储与安全规范（严禁直接暴露静态目录！）
1. **文件存储目录**：由环境变量 `SUPPORT_UPLOAD_DIR` 指定（默认 `data/uploads`，Compose 持久化卷挂载）。
2. **上传安全校验（新增 `commerce/attachments.py`）**：
   - 校验文件扩展名 + **文件头魔数**（仅允许 JPEG `FF D8 FF`、PNG `89 50 4E 47`、WebP `RIFF....WEBP`），严禁只信 `Content-Type`。
   - 单张上限 `5 MB`（`SUPPORT_UPLOAD_MAX_BYTES`），单张售后单最多关联 `3` 张。
   - 服务端生成随机 UUID 文件名存入分层目录（如 `uploads/YYYYMM/<uuid>.<ext>`），**绝不使用用户原始文件名拼路径**，杜绝路径穿越。
   - 记录 SHA-256 摘要，并强制响应头 `X-Content-Type-Options: nosniff` + `Content-Security-Policy: default-src 'none'`。
3. **数据归属与双库解耦设计**：
   - 在客服库新增表 `support_attachments(id String(32) PK, owner String(50), mime_type String(40), size_bytes Int, storage_path String(255), sha256 String(64), case_id String(32) nullable, vision_summary Text nullable, created_at UTC_TIMESTAMP)`。
   - 在业务库 `commerce/models.py` 的 `CaseDraft` 与 `Case` 中仅追加可选字符串 ID 列表：`attachment_ids: list[OperationID] = Field(default_factory=list, max_length=3)`（业务库不存二进制，保持清晰服务边界；`commerce/repository.py` 兼容旧表通过幂等建表 `case_attachments(case_id, attachment_id)` 存储关联）。
   - 提交售后确认卡前，客服网关校验所有 `attachment_ids` 均属于当前 `actor.username`；提交成功后回填 `support_attachments.case_id`。

#### 接口契约（`commerce/gateway.py`）
1. **买家上传凭证图：`POST /support/attachments`**（`Depends(customer)`，`multipart/form-data`，受限流保护）
   - 返回：`201` `{ "id": "<32位hex>", "mime_type": "image/jpeg", "size_bytes": 123456, "created_at": "..." }`
2. **鉴权读取图片：`GET /support/attachments/{attachment_id}`**（需登录态：`owner == current_user` 或 `role == "admin"` 才可读取，否则 `404`）
   - 返回图片二进制流（前端通过 `Authorization: Bearer ...` 请求 Blob URL 或短时签名展示，**不暴露裸公开 URL**）。
3. **补交售后凭证：`POST /support/cases/{case_id}/attachments`**（`Depends(customer)`，允许买家为待审核/处理中的本人售后单补充最多至 3 张凭证）
   - 请求体：`{ "attachment_ids": ["..."] }`
4. **（可选）运营触发视觉初审：`POST /ops/cases/{case_id}/vision-review`**（`Depends(admin)`）
   - 受开关 `COMMERCE_VISION_REVIEW_ENABLED`（默认 `false`）及模型视觉能力控制；未开启时返回 `501/400` 明确提示。
   - 调用视觉模型分析该售后单关联凭证图 + 售后原因，返回结构化参考意见 `{ "summary": "...", "confidence": "...", "advisory_only": true }` 并缓存入库；**绝不修改售后状态**。

### 3.3 前端任务（前端实施）
1. `frontend/src/api/commerce.ts`：新增 `supportApi.uploadAttachment(file)`、`supportApi.fetchAttachmentBlob(id)`、`supportApi.attachToCase(caseId, ids)`、`opsApi.visionReview(caseId)`。
2. 新增安全鉴权图片预览组件 `frontend/src/components/AttachmentGallery.tsx`：通过带 JWT 的 Axios 请求拉取 Blob 并管理 `URL.createObjectURL / revokeObjectURL`，支持 AntD `Image.PreviewGroup` 放大查看。
3. 买家端入口：
   - `SupportChat.tsx` 待确认售后卡片 & `Records.tsx`（「售后与人工」卡片）：支持上传/补传 1–3 张商品实拍图（前端预检格式和 5MB 大小限制，带进度与缩略图预览）。
4. 运营端入口：
   - `Operations.tsx`（「售后审核」展开详情 `CaseDetails`）：直接展示 `<AttachmentGallery />`；在配置启用时提供「AI 视觉辅助初审」按钮并清晰标注 **「仅供参考，请人工核实」**。

### 3.4 Sprint 3 验收门禁
- 后端：单测覆盖伪造扩展名/非法魔数/超大文件拦截、跨用户偷看图片返回 404、运营可看买家图片、单售后单最多 3 张限制、视觉初审异常降级且不改写售后状态；`ruff` + `pytest` 全部通过。
- 前端：`oxlint` 0 warning、`vitest` 全绿、`vite build` 0 warning。
- 实测：买家上传商品破损图 → 绑定售后单 → 运营后台展开清晰查看大图并完成审核。

---

## 协作启动建议（立刻开始 Sprint 1）

按“一个做完、验完，再开下一个”的节奏，现在只需先启动 **Sprint 1**：
1. 你把 **Sprint 1 后端任务**发给 Codex（直接引用 `docs/next-phase-roadmap.md` 的 Sprint 1 章节）；
2. Codex 跑通 Sprint 1 后端测试后告诉我；
3. 我立刻完成 Sprint 1 前端改造（消息 👍/👎 + 监控页 Badcase 列表与导出）并做联调验收；
4. Sprint 1 全部绿灯后，再同样节奏推进 Sprint 2 → Sprint 3。
