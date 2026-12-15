# 电商智能客服 Agent

电商客服工作台与运营后台。LangGraph 编排意图识别、模糊问题消歧、知识问答、业务查询和确认卡。客服账号、会话和工单存入 MySQL 客服库，订单、售后、任务和回执存入独立的 MySQL 业务库。

## 本地运行

需要 Python 3.12+、Docker Desktop 和满足 `frontend/package.json` 的 Node.js 版本。将 `.env.example` 复制为 `.env`，为 `MYSQL_ROOT_PASSWORD`、`MYSQL_PASSWORD`、`JWT_SECRET_KEY` 和 `COMMERCE_SERVICE_KEY` 填写独立随机值。默认连接串中的 MySQL 应用口令使用字母和数字。以下命令在项目根目录执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix frontend ci
docker compose up -d --wait mysql
.\.venv\Scripts\python.exe scripts/start.py --demo
```

打开 [客服工作台](http://127.0.0.1:18180) 或 [客服 API 文档](http://127.0.0.1:18181/docs)。演示买家和运营账号分别为 `demo-buyer` 和 `demo-ops`，演示密码均为 `commerce-demo-local-2026`。演示默认使用带 `_demo` 后缀的 MySQL 库，模拟供应商的本地数据放在 `data-demo/`。业务与模拟供应商在回环地址监听 18182 和 18183。用 Ctrl+C 停止应用。离线开发可运行 `scripts/start.py --demo --sqlite --data-dir data-demo/fresh`。

首次启用独立业务环境时，执行 `.\.venv\Scripts\python.exe scripts/start.py --admin my-operator`，按提示设置密码。后续运行 `.\.venv\Scripts\python.exe scripts/start.py`。工作数据默认保存在 `data/`。通过 `POST /auth/register` 创建买家，再由运营录入该买家的已付款订单。

## 演示流程

1. 买家在「我的订单」分别找到 **自动仅退款示例**、**自动退货退款示例**、**自动换货示例**，复制对应订单号。可先查物流，再问「那这单能退吗」。
2. 指定完整订单号，申请对应售后并确认。换货可输入「换成 SKU AUTO-SHIRT-L」。在「售后与人工」刷新即可查看模拟退货运单、签收、质检、退款确认和换货发运的处理记录。
3. 对「润色唇膏」的旧演示订单申请仅退款，验证缺原支付凭证的样例进入人工队列。登录运营后台，打开「售后审核」，用「人工与对账」筛选并查看原因和审计。

仅退款自动覆盖有已核验模拟支付记录、低于配置退款限额的待发货单商品订单。处理期间暂停发货，退款确认后关闭履约。完整的退货退款与换货等待模拟物流签收和验货回执。换货要求同款、同价和足够库存。处理异常的业务由运营复核。正式支付渠道、承运商和仓库接口需要后续联调。

## 配置和部署

本地启动器会为每个数据目录生成独立密钥。默认演示可离线运行。按 `.env.example` 配置 Qwen 或 OpenAI 兼容模型，可启用模糊意图识别和知识重排。演示模式下额外指定 `--demo-model`。模型只给出结构化建议，订单归属、金额、履约和售后写入由业务服务控制。

Docker Compose 默认使用 MySQL 8.4 的持久卷，部署命令为 `docker compose up -d --build --wait`。`JWT_SECRET_KEY` 和 `COMMERCE_SERVICE_KEY` 分别至少 32 个字符。本地默认 MySQL 地址为 `127.0.0.1:13306`，容器内部地址为 `mysql:3306`。可用 `APP_DATABASE_URL` 和 `COMMERCE_DATABASE_URL` 指定两个独立 MySQL 库，演示对应变量加 `DEMO_` 前缀。自建数据库使用 UTF‑8（`utf8mb4`）和区分大小写的排序规则。运营账号可从后端容器交互初始化。

```powershell
docker compose exec backend python -c "import auth, getpass; auth.create_admin_user('my-operator', getpass.getpass())"
```

## 数据与接口

### 订单变更与库存

买家可在「我的订单」发起整单取消、修改收货地址和同款同价改规格，也可在聊天中输入「取消订单 OD-…」「帮我改地址」「这单改规格」。地址和规格通过专用表单补齐，预览后点击确认。地址完整值保存在订单业务数据中，对话确认摘要隐藏手机号中间段和详细地址。

运营先在商品目录设置同款 SPU、颜色和尺码，再点「库存」录入盘点后的在库数量与原因。可售库存等于在库减预留，流水记录每次预留、释放、发货和验货入库。新建已付款订单必须有充足库存。库存请求携带调整编号与库存版本，订单变更确认携带订单版本，重复执行可回查原结果。

订单从待处理进入拣货打包后停止自助修改，运营点击「开始拣货」后依次录入已发货、运输中和已签收，签收后可标记完成。旧订单保留原有物流录入方式；其「接管历史库存」操作会从已录入的期初库存中预留订单商品，请先核实期初数量包含该旧单。

取消订单先暂停履约并发起整单原路退款，支持多商品。等待退款或供应商结果未知时保持暂停；确认退款后关闭订单并释放预留。缺少支付记录、超出自动额度或供应商明确失败进入运营复核，可填写说明后重试，或核实后撤销取消。演示模式使用模拟支付与供应商，已预置带支付凭证的未发货规格修改示例。

新接口包括 `GET /support/products`、`POST /support/orders/{id}/preview`，确认继续使用 `POST /chat/confirmations/{id}`。运营使用 `PUT /ops/products/{sku}/stock`、`GET /ops/products/{sku}/stock-events` 和 `POST /ops/orders/{id}/events`。库存调整需要 `Idempotency-Key`，期初版本为 0。运营事件支持 `pick`、`complete`、`adopt_stock`、`retry_cancel`、`abort_cancel`，携带 `expected_version`。

升级启动会幂等创建订单扩展、规格、库存、预留和操作回执表，保留旧订单及售后数据。已有普通商品不自动填充库存，运营盘点后录入。旧换货库存池及其在办预留会接入统一库存。第一版仅支持仓库处理前的整单取消、改地址及同款同价改规格；原商品已有售后历史时转运营核实。

| 区域 | 入口 |
| --- | --- |
| 会话与确认 | `POST /chat`、`POST /chat/stream`、`GET /chat/history/{session_id}`、`GET/POST /chat/confirmations/{id}` |
| 买家记录 | `GET /support/orders`、`GET /support/cases`、`GET /support/handoffs` |
| 运营接口 | `/ops/products`、`/ops/orders`、`/ops/cases`、`/ops/audit/{subject}`、`/ops/handoffs` |
| 内部业务接口 | `/internal/v1/*`，由客服 API 使用业务服务密钥和已验证身份调用 |

客服数据库记录账号、最近 20 条消息、会话状态、确认和人工工单。业务数据库保存订单、售后、执行任务、回执和审计。LangGraph 每轮根据已存会话状态路由，消息、会话状态与确认卡仍由同一个事务保存。用户确认后由业务服务校验归属、金额和幂等。MySQL 迁移保留原有短写事务的串行规则。

## 迁移已有 SQLite 数据

从旧部署取得 `support.db` 和 `commerce.db` 的一致性快照。配置两个独立的空 MySQL 目标库，迁移期间暂停对目标库写入。脚本从 SQLite 只读复制，逐表核对行数。目标已有业务数据时会停止。

```powershell
.\.venv\Scripts\python.exe scripts/migrate_mysql.py support 路径\support.db
.\.venv\Scripts\python.exe scripts/migrate_mysql.py commerce 路径\commerce.db
```

脚本从环境或 `.env` 读取 `APP_DATABASE_URL` 和 `COMMERCE_DATABASE_URL`。导入客服库时需要配置 `JWT_SECRET_KEY`。迁移演示数据时，将两个连接变量指向空的演示库，并保留对应的模拟供应商数据库，以便核对已发送的模拟操作。

## Chroma 知识库

在 Compose 中使用向量检索时，先运行 `docker compose --profile vector up -d --wait chroma`，
从宿主机使用下文的 `scripts/index_knowledge.py` 发布索引。随后为容器设置 `INSTALL_VECTOR=1`、
`COMMERCE_CHROMA_URL=http://chroma:8000` 和
`COMMERCE_KNOWLEDGE_MANIFEST=/app/data-vector/index/current.json`，运行
`docker compose --profile vector up -d --build`。`data-vector/models` 只读挂载，`data-vector/index`
可写，用于保存已发布版本和当前版本指针。

默认使用 SQLite FTS5 的倒排索引和 BM25，检索标题、关键词和正文。启用 BGE + Chroma 后，两路在相同业务范围内独立召回，通过 RRF 按名次融合。配置在线模型后，仅在候选依据较弱或两路首选不一致时，对前三条候选做精排。订单查询和售后操作无需向量服务。

导入条目可填写 `merchant`、`channel`、`sku`、`effective_from`、`effective_until` 和 `policy_version`。日期使用 `YYYY-MM-DD`，上下限当天均有效。检索上下文缺少业务字段时，只匹配在该字段上未限定的条目。带订单的政策问答经业务服务核验归属，使用订单下单日（北京时间）和已核验的 SKU。当前本地订单没有商家和渠道，只有可信订单服务提供这些字段后才会命中相应的专属条款。普通 FAQ 使用当前日期。

升级后需用原语料重新执行建索引命令，给 Chroma 集合补齐过滤字段。BM25 索引随应用启动从同一语料建立。只运行 BM25 时可通过 `COMMERCE_KNOWLEDGE_SOURCE` 指定 JSON 或 JSONL 文件。BM25 索引当前驻留在各应用进程内，大语料上线前需测量启动时间、内存和并发延迟。

在独立终端启动持久化 Chroma。首次建索引会下载公开中文 BGE 权重，之后可用 `--offline` 使用本地缓存。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-vector.txt
.\.venv\Scripts\chroma.exe run --host 127.0.0.1 --port 18184 --path data-vector/chroma
```

第二个终端建索引并启动应用。

```powershell
.\.venv\Scripts\python.exe scripts/index_knowledge.py --check
.\.venv\Scripts\python.exe scripts/index_knowledge.py
.\.venv\Scripts\python.exe scripts/start.py --demo --vector --scheduled-eval
```

可用 `--source 路径` 导入授权 JSON 或 JSONL 语料。每条包含 `id`、八类中的 `category`、`title`、`keywords`、`answer`，可选 `source`。导入会清洗、去重、分批写入新集合，校验后发布语料和索引版本。重启应用加载新版。向量服务暂时不可用时，客服沿用词面检索。当前语料 **634 条**，其中 5 条京东帮助中心摘要限定 `merchant=jd`，不会用作普通店铺政策。

## 本次对话与检索改进

确定性查询使用规则快路径，模糊问题仍可交由模型分类。设置 `COMMERCE_SYNTHESIS_ENABLED=true` 后，
模型可润色非快路径的查询或知识答复。润色默认关闭，订单号、售后单号、SKU、金额和运单号在模型请求中以占位符代替。
生成结果校验通过后才发送给浏览器。生成失败或校验失败时，整个答复使用原文，SSE 的 delta 与最终 done 内容一致。
SSE 并发上限由
`CHAT_STREAM_MAX_CONCURRENT` 设置（默认 16，范围 1–128）。
会话列表、重命名、删除和历史分页 API 按登录用户隔离。历史默认保留 200 条消息，可用
`CHAT_MAX_MESSAGES_PER_SESSION` 调整（范围 20–2000），每页默认返回 20 条。

`plan()` 现在只编排实体提取、意图选择和槽位合并。配置模型时，首轮和后续完整问题使用 few-shot 分类，规则负责兜底和结构化编号提取。低置信度及多需求会先澄清，填槽阶段继续保留已核验上下文。模型可以准备业务申请，执行仍需用户确认、业务权限检查和幂等校验。可用 `COMMERCE_INTENT_MODEL` 单独选择分类模型；桌面环境已验证 `qwen3.8-flash`，原有主模型仍用于原来的调用。

短追问通过上一轮已发布知识的标题补足查询。改写前核验商家、渠道、SKU、生效日和当前知识版本，换话题时停止继承；实时订单和库存查询走业务接口。这里采用受约束的上下文补全，不是任意自由生成的 Query 改写。

独立 ONNX BGE 精排通过 `COMMERCE_RERANKER_PATH` 选择目录。当前小样本对照出现准确率下降，默认关闭。`COMMERCE_CACHE_SIZE` 默认 0，按需设为 256 可启用有界内存缓存，TTL 默认 60 秒。缓存键包含问题摘要、语料版本、业务范围、日期和模型开关；订单、库存、写操作和在线 LLM 结果不缓存。

管理员可访问 `/ops/observability`、`/ops/observability/traces/{trace_id}` 和 `/ops/queue-metrics`。追踪记录阶段耗时、模型与提示版本、token 数、可选费用估算、检索引用和缓存命中。内存保留最近 2000 个 span，查询最多返回 200 个；完整结构化事件写入启动数据目录的 `runtime.log`，文件轮转保留。不会记录问题正文、完整地址或密钥。HTTP 请求 ID 与聊天 trace ID 对齐，异步 worker 使用独立 trace。费用单价需自行设置，未设置时不估算金额。

现有数据库持久任务队列继续承担退款与售后任务。新接口显示各状态数量、最大尝试次数和到期延误；worker 也有耗时追踪。外部 broker 尚未引入，是否增加应根据线上任务到期延误、数据库锁等待和多消费者需求决定。

## 长文档导入与版本回退

运营可通过 `/ops/knowledge` 接口预览 Markdown/TXT、合并发布和激活历史版本。预览不会生成索引。
在线发布默认按文档和业务范围合并，发布成功后新请求立即使用新版本，处理中的查询继续使用原快照。
可用 `COMMERCE_KNOWLEDGE_INDEX_DIR` 指定可写发布目录。未设置时使用配置清单所在目录，
也未配置清单时使用 `data-vector/index`。混合模式发布需要已准备好的本地 BGE 模型缓存和可用的 Chroma。

目前支持 UTF-8 Markdown、TXT，按小标题和句段切块，默认 600 字、重叠 80 字，输出标准 JSONL。保留文档 ID、标题层级、源文件名、正文行号和内容版本。PDF 请先提取并核对文本；扫描件尚未接入 OCR。跨块条件仍需人工抽查，尤其是排除条款和表格。

```powershell
.\.venv\Scripts\python.exe scripts/import_document.py 店铺售后.md --output knowledge_base/shop-policy.jsonl --category 退换货 --merchant my-shop --policy-version v1
.\.venv\Scripts\python.exe scripts/index_knowledge.py --source knowledge_base/shop-policy.jsonl --check
.\.venv\Scripts\python.exe scripts/index_knowledge.py --source knowledge_base/shop-policy.jsonl --offline
.\.venv\Scripts\python.exe scripts/index_knowledge.py --list-versions
.\.venv\Scripts\python.exe scripts/index_knowledge.py --activate 历史版本号
```

建索引命令发布整个语料快照，不会自动与旧库合并。若需合并，应先把授权条目合并成一份文件并校验，再发布。发布和回退前校验语料摘要、向量集合、模型、schema 和数量，原子切换清单；重启客服 API 后加载。引用卡片会展示源文件的行号。

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_intents.py --model --env .env
.\.venv\Scripts\python.exe scripts/evaluate_intents.py --model --env .env --cases model_evaluation/intent_holdout.json --output reports/intent-holdout-new.json
.\.venv\Scripts\python.exe scripts/evaluate_retrieval.py
.\.venv\Scripts\python.exe scripts/evaluate_queue.py
.\.venv\Scripts\python.exe scripts/start.py --demo --sqlite --demo-model
```

向量模式需先启动 Chroma，再给最后一条命令增加 `--vector`。[改进及实测说明](reports/agent-improvements.md)包含样本范围和未覆盖能力。

## 回归与评测

```powershell
.\.venv\Scripts\python.exe -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
.\.venv\Scripts\python.exe scripts/evaluate.py
.\.venv\Scripts\python.exe scripts/schedule_evaluation.py --once
```

评测包含 100 条回归和 12 条留出用例。报告给出末轮意图、场景解决、测试中的实际人工建单、轮次和处理耗时。指定 `--hybrid` 时，先设置 `COMMERCE_CHROMA_URL`、`COMMERCE_KNOWLEDGE_MANIFEST` 和 `COMMERCE_EMBED_CACHE`，再对同一留出集比较词面与混合检索。启用 `--scheduled-eval` 后，按北京时间每周一 03:00 生成隔离报告，启动时补跑最近一个未生成的周期。[离线评测报告](reports/evaluation.md)
