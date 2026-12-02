# 电商智能客服系统

一个面向电商场景的智能客服系统。用户提供自然语言咨询或点击商品/订单卡片，系统自动判断意图，走业务流程、知识问答或闲聊，并在必要时转人工客服。

## 界面展示

![电商客服系统界面](docs/demo-ui.jpg)

界面左侧为会话列表与数字人形象，中间为对话区，右侧为可交互的业务对象（订单卡片、商品卡片）。用户可一边对话一边点击卡片发起订单查询、商品推荐等流程。

---

## 项目简介

项目解决的是电商高峰期人工客服接待不过来的问题：把高频、标准化的咨询和业务办理（查订单、查物流、查商品配置、政策问答）交给 AI 自动处理，AI 处理不了时转人工兜底。

系统后端按 DDD 分层，**接口层 → 服务层 → 引擎层 → 领域层 + 仓储层 + 基础设施层**；前端用 Vue 3 + Vite，通过 WebSocket 与后端实时通信。

本仓库包含三个可独立运行的服务：

| 目录 | 说明 |
|---|---|
| `customer-service-backend/` | 智能客服后端：对话引擎、意图路由、流程编排、RAG 检索、双模型分流、会话与并发控制 |
| `customer-service-frontend/` | Web 前端：对话界面、数字人/Live2D 形象、WebSocket 实时通信 |
| `ecommerce-service-backend/` | 电商服务后端：提供商品、订单、物流等查询 API，供智能客服调用 |

---

## 功能特性

- **意图路由**：大模型在给定流程与知识意图集合中选择，输出结构化计划，避免自由生成导致幻觉。
- **防御性校验**：对模型输出做确定性校验，多意图、非法命令、缺失对象等情况进入澄清闭环，不直接报错给用户。
- **YAML 流程引擎**：用声明式配置定义业务流程，支持收集槽位、调用动作、中断恢复、转人工。
- **RAG 知识问答**：Markdown 标题感知切分 → BGE 向量化 → Qdrant 存储 → 按知识库标识过滤检索 → 大模型基于资料生成回答。产品知识与政策知识已拆分为独立知识库，避免互相污染。
- **双模型分流**：闲聊走本地 Qwen3-0.6B，任务与知识问答走 DeepSeek；本地模型异常或超时自动降级。
- **会话与并发**：每个用户独立状态存 MySQL；同一用户请求用 Redis 分布式锁串行，不同用户并行处理；前端支持连续发送消息。
- **业务对象交互**：商品卡、订单卡消息不调用大模型，直接填槽推进流程，降低延迟与成本。
- **可观测性**：请求级性能埋点，分阶段记录意图路由、检索、生成耗时，便于定位瓶颈。

---

## 安装 / 快速开始

### 环境要求

- Python 3.11+
- Node.js 18+
- MySQL 8.0+
- Redis 6.0+
- Qdrant（RAG 功能需要）
- uv（Python 依赖管理工具，可选）

### 1. 启动电商服务后端

```bash
cd ecommerce-service-backend
cp .env.example .env
# 编辑 .env，填写数据库连接信息
uv sync                      # 或使用 pip install -r 依赖
python main.py
```

服务默认监听 `18081` 端口。

### 2. 启动智能客服后端

```bash
cd customer-service-backend
cp .env.example .env
# 编辑 .env：数据库、Redis、Qdrant、DeepSeek API Key、本地模型路径
uv sync
python -m app.api.fast_app
```

服务默认监听 `18082` 端口。首次启动会加载本地模型，可能需要等待数十秒。

构建 RAG 索引（在 `customer-service-backend/` 目录下执行）：

```bash
python -m app.knowledge.rag.cli index
python -m app.knowledge.rag.cli search "小新 Pro 16 有哪些配置"
python -m app.knowledge.rag.cli search "退款多久到账" --kb-id policy_refund
```

### 3. 启动前端

```bash
cd customer-service-frontend
npm install
npm run dev
```

浏览器打开 Vite 输出的地址即可使用。

---

## 配置说明

所有配置通过各子项目根目录的 `.env` 文件读取，仓库中只提供 `.env.example` 模板，**真实 `.env` 已被忽略，不会提交**。

### 智能客服后端主要配置

| 配置项 | 说明 |
|---|---|
| `LLM_API_KEY` | DeepSeek API Key，任务处理和知识问答使用 |
| `DATABASE_URL` | MySQL 连接串，会话状态唯一存储 |
| `REDIS_HOST` / `REDIS_PORT` | Redis 地址，用于分布式锁 |
| `DISTRIBUTED_LOCK_ENABLED` | 是否启用 Redis 分布式锁，多实例部署时必须开启 |
| `QDRANT_URL` | Qdrant 向量库地址，RAG 检索使用 |
| `EMBEDDING_MODEL_PATH` | 本地 BGE 向量模型目录 |
| `LOCAL_LLM_MODEL_PATH` | 本地 Qwen3-0.6B 模型目录，闲聊使用 |
| `LOCAL_LLM_ENABLED` | 是否启用本地闲聊模型，关闭则全部走远程模型 |
| `AGENT_ENABLED` | 是否启用多意图的 Agent 模式 |
| `RAG_TOP_K` / `RAG_SCORE_THRESHOLD` | 检索召回条数与相似度阈值 |
| `COMMERCE_API_BASE_URL` | 电商服务后端地址 |

### 电商服务后端主要配置

| 配置项 | 说明 |
|---|---|
| `DATABASE_URL` | MySQL 连接串，商品与订单数据 |
| `APP_HOST` / `APP_PORT` | 服务监听地址与端口 |

### 注意事项

- `.env`、虚拟环境、依赖目录、模型权重、构建产物均已通过 `.gitignore` 排除，仓库不包含任何真实密钥。
- 知识库文档中的政策内容为结构示例，正式使用需替换为真实有效的业务政策。
- 本地模型与 BGE 模型体积较大，未纳入仓库，请按 `.env.example` 中的路径自行准备。
