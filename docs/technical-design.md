# 业财场景 AI 审核中台 · 技术方案

| 项 | 内容 |
| --- | --- |
| 文档版本 | v1.0 |
| 日期 | 2026-12-05 |
| 状态 | **已实现可运行原型**（对应仓库提交 `1515dd5`） |
| 对应仓库 | `invoice-audit-agent`（Python 3.9+，MIT） |
| 适用范围 | 源业务系统接入 AI 审核能力、RAG 制度检索、可配置工作流、灰度落地与开源发布 |

> **脱敏声明**：本文对源业务系统只做**技术栈与能力层面的泛化描述**，不含任何内部地址、真实表名、字段名、公司名、账号或密钥。接入代码保留在业务系统内部，本仓库与其仅通过 REST 契约通信。所有示例票据、制度条文、主体名称均为虚构合成数据。

---

## 0. 一页摘要

把「报销票据审核」从真实业财系统里**剥成一层独立 AI 中台**：源系统只在既有审批流中加一个服务节点，AI 侧负责字段抽取、确定性规则校验、制度文档 RAG 检索、工作流编排与结论回写。这样既能真实接入生产流程，又能让 AI 层保持干净、独立可开源。

核心取舍：**LLM 只做抽取与说明，判定权始终在可测试的确定性规则里**。理由很直接——报销结论必须可复现、可审计、可写单元测试，不能由模型概率决定。

| 维度 | 当前实现 |
| --- | --- |
| 判定能力 | 8 条确定性规则，`pass` / `review` / `reject` 三级结论 |
| RAG | 4 篇合成制度 / 合同 / 档案 / 差旅文档 → 21 个可溯源片段 |
| 工作流 | 2 份 JSON 流程定义（8 节点含人工复核 / 5 节点自动），8 类可插拔节点 |
| 接口 | REST 契约 v1 共 11 个接口，最小接入只需 2 个 |
| 前端 | 单文件自包含页面，离线预览 + 可配置 Base URL 连任意后端 |
| 对接 | Activiti `ServiceTask` + 排他网关；另有模拟业务系统承担联调替身 |
| 质量 | 65 项单元测试全过，端到端闭环已跑通 |
| 依赖 | 核心链路 **0 个第三方包**；配模型密钥后自动启用 LLM / 真 embedding |

---

## 1. 背景、目标与约束

### 1.1 业务痛点

报销审核是典型「高频、规则密集、可结构化」的场景：财务需要逐张核对金额与税额是否自洽、发票是否报过、开票日期是否超期、费用类别是否超制度限额，还要能说清每一条拒绝的依据。人工做这件事耗时长、口径容易不一致、复核留痕弱；而纯靠大模型判断又不可审计。

源系统已经具备审批流、单据、电子附件与 OCR 能力，缺的是一层**把非结构化票据文本变成结构化事实、把制度文档变成可引用依据、把判断过程变成可追溯轨迹**的能力。

### 1.2 建设目标

1. **接得上**：通过稳定 REST 契约接入现有审批流，源系统改动收敛到一个服务节点。
2. **RAG 落地**：制度 / 合同 / 档案文档切片检索，每条结论都能溯源到原文片段。
3. **工作流落地**：流程用 JSON 定义而非写死代码，支持条件分支、人工复核暂停 / 恢复、结果回写。
4. **LLM 落地且可控**：模型只承担抽取与说明生成，失败自动回退，判定不受影响。
5. **可独立开源**：AI 层不含源系统任何代码、表结构或配置，clone 下来不配密钥即可完整演示。

### 1.3 非目标

- 不替代财务决策，不做付款、不做账务处理，不产出税务意见。
- 不在本仓库内复刻或迁移源系统的业务表、单据实体与审批人体系。
- 不把 AI 层做成公网服务；本方案默认内网部署，无认证、无限流的演示服务不得外曝。
- 不做发票图片识别（当前只接受文本，OCR 属后续演进项）。
- 不做模型自主工具调用（Tool Calling / Function Calling）与多智能体编排：当前阶段能力由代码硬编码调度，两项均列为 P2 待办，见 11.1。

### 1.4 关键约束

| 约束 | 落地方式 |
| --- | --- |
| 源系统含内部地址、明文密钥、个人信息与业务资产 | AI 层从零编写，零代码搬移、零 `.git` 历史继承、零真实配置拷贝 |
| 判定必须可审计 | 结论由 `if/else` 规则产生；模型输出只进入「抽取」与「说明」字段 |
| 无密钥也要能跑通 | 全链路提供 `local-hash` 向量与正则抽取两条零依赖降级路径 |
| 开源仓库必须自洽 | 合成数据 + 模拟业务系统，不依赖内网即可复现全部演示 |

---

## 2. 现状盘点与边界划分

### 2.1 源系统能力盘点（泛化）

| 能力 | 现状 | 本方案如何利用 |
| --- | --- | --- |
| 审批流 | Java / SpringBoot 多模块体系，基于 **Activiti**，已有流程设计器、条件节点、审批人节点、会签 / 加签与监听器 | AI 审核作为一个 `ServiceTask` 挂入，结论写流程变量，由排他网关分三路 |
| 报销单据 | 成体系的报销单、票据、预算与附件数据 | 只取审核所需的票据文本与单据 ID，不读表结构、不落库 |
| 文档 / 附件 | 电子档案、目录与对象存储（MinIO 类） | 作为 RAG 语料的**生产侧来源**；本仓库先用合成文档替代 |
| OCR | 已有发票识别接入 | 定位为上游能力：OCR 出文本后交给本服务抽取；当前直接用文本样本 |
| 基础设施 | MySQL / Redis / Quartz 等常规组件 | 不复用，AI 服务独立进程，避免共享数据库与配置 |

### 2.2 为什么不在源系统里直接加 AI 模块

直接在原 Java 工程里新增 AI 模块看似最快，但会带来三个不可逆问题：一是代码与公司资产强耦合，**无法开源**；二是模型调用、向量索引与业务事务混在一个进程里，发布与回滚互相牵连；三是审批流升级要整体发版，AI 能力无法独立灰度。独立成层后，源系统只需要一个 HTTP 调用点，AI 侧可单独迭代、单独降级、单独下线。

### 2.3 职责边界

| 职责 | 归属 |
| --- | --- |
| 单据数据、审批人、权限、流程流转、最终付款 | **业务系统** |
| 字段抽取、规则校验、查重、制度检索、审核说明、执行轨迹 | **AI 中台** |
| 人工复核 | **只放一处**：推荐留在 Activiti `userTask`；方案 B 才放 AI 侧 |
| 制度 / 合同语料的真实内容与更新 | 业务系统侧维护，通过文档同步进 AI 侧索引 |
| 结论的最终生效 | 业务系统，AI 只给建议与依据 |

### 2.4 合规红线（开源前必须逐条确认）

| 红线 | 处理 |
| --- | --- |
| 内网地址、明文口令、第三方 AK/SK | 一律不写入本仓库；生产侧用环境变量 / 配置中心 |
| 同事姓名、公司邮箱、`.git` 历史 | 独立 `git init`，不 clone、不拷贝原仓库任何子目录 |
| 真实表名、单据编号规则、实体类名 | 全部改用泛化命名，仓库内 zero 出现 |
| 客户 / 供应商名称、真实票据 | 一律合成虚构数据 |
| 版权 | 本仓库自带 MIT `LICENSE`；不搬运任何受版权约束的源码 |

---

## 3. 总体架构

### 3.1 三层架构

```mermaid
flowchart LR
    subgraph BIZ["业务系统层（Java / SpringBoot + Activiti）"]
        A1["报销单据 / 票据文本"]
        A2["审批流 ServiceTask"]
        A3["人工复核 userTask"]
        A4["结论落库 / 付款"]
        A1 --> A2
        A2 -->|"verdict = pass"| A4
        A2 -->|"verdict = review"| A3
        A3 --> A4
    end

    subgraph AI["AI 中台层（独立 Python 进程，本仓库）"]
        B0["REST 契约 v1 / CORS"]
        B1["工作流引擎 JSON 定义"]
        B2["抽取：正则 / LLM"]
        B3["8 条确定性规则"]
        B4["RAG 制度检索"]
        B5["可解释报告 + trace"]
        B6["callback 回写"]
        B0 --> B1 --> B2 --> B3 --> B4 --> B5 --> B6
    end

    subgraph MOCK["替身 / 演示层（合成数据）"]
        C1["模拟业务系统 :8100"]
        C2["合成票据 / 制度语料"]
        C3["自包含 Web 页面"]
    end

    A2 <-->|"HTTP / JSON"| B0
    B6 -->|"结论回写"| C1
    B6 -.->|"生产时替换"| A4
    C2 --> B1
    C3 <-->|"Base URL 可配"| B0
```

**读法**：生产环境下业务系统通过 `ServiceTask` 调用 AI 中台，同步拿结论走网关；模拟业务系统只在本地联调时代替它，用于验证 `callback` 回写链路。替换时**AI 侧代码零改动**，只需改 `INVOICE_BUSINESS_CALLBACK_URL`。

### 3.2 分层职责

| 层 | 组件 | 职责 |
| --- | --- | --- |
| 接入层 | `invoice_audit/webapp.py`、`web/index.html` | HTTP 契约、CORS 预检、模式切换、页面渲染与离线降级 |
| 编排层 | `invoice_audit/workflow.py`、`data/workflows/*.json` | 节点调度、条件分支、人工暂停 / 恢复、轨迹记录、业务回写 |
| 能力层 | `extractor.py`、`rules.py`、`policy.py`、`rag.py` | 抽取、判定、条款限额、向量检索与问答 |
| 输出层 | `models.py`、`report.py` | 统一数据结构、Markdown / JSON 报告 |
| 适配层 | `adapters/mock_business_system.py`、`docs/*` | 联调替身、契约定义、Java 侧接入示例 |

### 3.3 五条设计原则

1. **判定与生成分离**：模型输出永不直接决定 `verdict`。
2. **契约优先**：前后端、Java 与 Python 之间只认 `docs/backend-contract.md`，不认对方内部实现。
3. **降级优先**：任何外部依赖（模型、向量服务、回调目标）不可用时，链路继续走完并在报告里留痕。
4. **全程可溯源**：结论 → 检查项 → 规则 → 制度条款 → 文档片段 → 节点轨迹，逐层可查。
5. **零依赖基线**：核心链路只用 Python 标准库，保证「clone 即跑」，第三方能力全部是可选项。

### 3.4 本地三端部署形态（v1.1 新增）

3.1 描述的是**生产目标形态**（真实 Java 业务系统通过 ServiceTask 接入）。为了在仓库内就能演示这种分工，v1.1 增加了一套完全独立、只用合成数据的本地三端形态：

```mermaid
flowchart LR
    subgraph FE["展示层（Vue 3，静态资源由 Java 托管）"]
        F1["工作台 / 单据台账"]
        F2["详情抽屉 / RAG 问答"]
        F3["工作流轨迹 / 人工复核"]
    end

    subgraph GW["业务网关层（Spring Boot 2.5.14 / Java 8 :8080）"]
        G1["统一返回体 ApiResult"]
        G2["X-Request-Id 透传"]
        G3["超时与降级策略"]
        G4["静态资源托管"]
        G1 --> G2 --> G3
    end

    subgraph AI["AI 中台层（Python :8000，接口零改动）"]
        P1["REST 契约 v1"]
        P2["8 条规则 / RAG / 工作流"]
        P3["LLM 抽取与说明"]
        P1 --> P2 --> P3
    end

    F1 --> G1
    F2 --> G1
    F3 --> G1
    G3 -->|"RestTemplate / HTTP + JSON"| P1
    G4 -.->|"同源 /api/*"| FE
```

| 层 | 目录 | 关键约束 |
| --- | --- | --- |
| Vue 3 控制台 | `web/vue/` | 只调同源 `/api/*`；运行时 vendored（`Vue 3.5.13 / MIT`），无需 npm install 与构建 |
| Java 网关 | `java/`（controller / service / client / common / config） | 不做结论计算；不代理 `/api/reset` 与 `POST /api/mode`；统一 `ApiResult` 与 `X-Request-Id` |
| Python AI 服务 | `invoice_audit/` | 接口、规则、判定口径全部不变；继续只绑定回环地址 |

设计要点：

1. **收口而非直连**：Python 服务无认证、无 TLS、CORS 默认 `*`，且带管理端点；浏览器直连等于把管理接口暴露出去。所有跨域、鉴权扩展点、字段映射与审计都由 Java 承担。
2. **判定权不变**：Java 只转发与包装，不解释、不改写 `verdict`。降级时返回固定的 `review`，不伪造结论。
3. **不双写**：本地演示里结论回写仍由 Python 的 `BusinessSink` 发给可选模拟业务系统；接真实业务系统时应关闭 Python 侧回写，改由 Java / Activiti 统一落库（见 6.4）。
4. **保留原有单文件页面**：`web/index.html` 继续作为零依赖离线预览存在，可直连 8000；两套前端互不依赖。
5. **构建产物不入库**：`java/target/` 与 `*.jar` 已加入 `.gitignore`，仓库只保存源码与 vendored 的 Vue 运行时。

---

## 4. AI 中台详细设计

### 4.1 模块清单

| 文件 | 职责 |
| --- | --- |
| `models.py` | `Invoice` / `CheckResult` / `AuditReport`，统一数据契约 |
| `extractor.py` | `RegexExtractor`、`LLMExtractor`（OpenAI 兼容 `/chat/completions`，标准库 `urllib`）、失败回退 |
| `rules.py` | 8 条确定性规则，产出 `info` / `warn` / `block` 三级严重度 |
| `policy.py` | 制度 Markdown 解析、条款限额检索、关键词计分 |
| `agent.py` | 不经过工作流的轻量审核流水线（供 `/api/audit` 与 CLI 使用） |
| `rag.py` | 切片、双 embedder、内存向量库、检索与制度问答 |
| `workflow.py` | 流程定义解析、8 类节点执行器、暂停恢复、`BusinessSink` 回写 |
| `report.py` | Markdown / JSON 报告渲染 |
| `cli.py` | 单张 / 批量 / 演示 / Web 服务四种入口 |
| `webapp.py` | 标准库 `ThreadingHTTPServer`，契约 v1 + AI 扩展 + CORS |

### 4.2 抽取层

输入是票据文本（未来可由 OCR 产出），输出结构化 `Invoice`。

- **默认**：`RegexExtractor`，按 `字段: 值` 行解析，零依赖、毫秒级、完全确定。
- **可选**：设置 `INVOICE_LLM_API_KEY` 并在 CLI 加 `--llm` 或页面切换「AI 抽取」，改用 OpenAI 兼容模型抽取非标准排版文本。
- **回退**：密钥缺失、网络异常、模型返回非法 JSON 时，自动切回正则并把 `extractor` 标为 `regex-fallback`，报告里可见。

抽取结果带 `fingerprint`（发票代码 + 号码），供查重规则使用。

### 4.3 规则引擎与结论映射

| 规则 | 判定内容 | 严重度 |
| --- | --- | --- |
| `required_fields` | 代码、号码、日期、购销方、金额、税额、合计是否齐全 | `block` |
| `amount_consistency` | 不含税金额 + 税额 = 价税合计（容差 ¥0.02） | `block` |
| `tax_rate` | 推算税率是否落在常见税率集合 | `warn` |
| `issue_date` | 日期合法、非未来、不超过报销时效（默认 90 天） | `warn` |
| `tax_id` | 统一社会信用代码长度与字符集 | `block` |
| `duplicate` | 指纹命中历史票据库 | `block` |
| `category_limit` | 按费用类别比对制度限额 | `block` |
| `policy` | 检索并附加制度条款作为依据 | `info` |

结论映射：存在 `block` → `reject`；否则存在 `warn` → `review`；否则 `pass`。**这一步没有模型参与**。

### 4.4 RAG 设计

```mermaid
flowchart LR
    D["data/docs/*.md<br/>4 篇合成制度文档"] --> S["按小节切分<br/>过长段落滑窗 260 字"]
    S --> V["向量化<br/>标题重复加权"]
    V --> I["内存向量索引<br/>21 个 chunk"]
    Q["问题 / 本次风险项"] --> E2["同款 embedder 向量化"]
    E2 --> C["余弦相似度 top-k"]
    I --> C
    C --> R["chunk_id + section + text + score"]
    R --> A["制度问答 / 审核依据 / 溯源"]
```

| 环节 | 实现 |
| --- | --- |
| 切片 | `split_document()`：先按 Markdown 小节切；文档存在 `##`/`###` 小节时丢弃文档级一级标题（避免标题噪声），若文档只有一级标题或纯文本则把该标题/全文当作条款本身，避免外部语料被整篇跳过；超 260 字滑窗再切。目录无片段时启动日志告警 |
| 加权 | 索引时把小节标题重复两次再拼正文，提高条款标题词权重 |
| 向量 | `LocalEmbedder`（256 维词频哈希，中文取单字 + 二元组）或 `RemoteEmbedder`（OpenAI 兼容 `/embeddings`） |
| 检索 | 余弦相似度排序，`score > 0` 才返回；工作流检索时把未通过的规则名重复两次以聚焦风险 |
| 问答 | 默认抽取式（直接列出命中条款原文）；启用 LLM 时生成式回答，失败回落 `extractive-fallback` |
| 溯源 | 每个结果保留 `chunk_id` / `doc_id` / `title` / `section` / `text` / `score` |

**输入来源**：当前语料是 `data/docs/` 下 4 篇**为演示编写的合成文本**（报销制度 / 合同审查 / 档案归档 / 差旅标准），限额与时效均为演示值，不来自任何真实业务系统；代码里没有从对象存储、档案系统或数据库同步文档的逻辑，索引在进程启动时从本地 Markdown 全量重建、驻留内存。生产接入时，真实制度文档应经脱敏后放在**仓库外**目录，用 `INVOICE_DOC_DIR` 指定，避免进入公开仓库。

**密钥来源**：仓库不附带任何密钥，`.env.example` 是空模板，`.env` 被忽略。真模型需由使用方自行申请 OpenAI 兼容服务或指向本地 Ollama / vLLM；对话与向量可分别配置端点与密钥（`INVOICE_EMBEDDING_BASE_URL` / `INVOICE_EMBEDDING_API_KEY`），本地免密服务只需填端点。源系统内历史上以明文存放的第三方密钥不属于本方案输入，不得复制过来。

**必须如实说明的局限**：`local-hash` 是**词面向量，不是语义向量**，同义表述可能召回不准。它是「无密钥也能跑」的降级路径，生产使用应配置真 embedding 模型或替换为向量数据库。

### 4.5 工作流引擎

流程定义放在 `data/workflows/*.json`，引擎按 `entry` 逐节点执行，节点类型在 `WorkflowEngine.handlers` 注册，新增类型只需加一个处理函数。默认由自研 `WorkflowEngine` 执行；设置 `INVOICE_WORKFLOW_BACKEND=langgraph` 后，同一份 JSON 由 LangGraph `StateGraph` 执行，节点仍复用同一组处理函数，返回体的 `engine` / `checkpoint` 可用于核对实际运行时。

| 节点类型 | 作用 |
| --- | --- |
| `extract` | 抽取字段，记录抽取方式 |
| `rules` | 执行 8 条规则，记录未通过项 |
| `decide` | 计算 `verdict`、生成初版报告与制度条款 |
| `rag` | 按费用类别 + 风险项检索制度片段 |
| `explain` | 模板或 LLM 生成审核说明 |
| `condition` | 按 `verdict` 选择分支 |
| `human_review` | **暂停流程**，等待 `approve` / `reject` |
| `callback` | 通过 `BusinessSink` 回写业务系统并结束 |

| 流程 | 节点数 | 人工复核 | 适用场景 |
| --- | --- | --- | --- |
| `expense-review` | 8 | AI 侧暂停，`review` 分支进入 | AI 服务自成系统、需独立留痕 |
| `quick-review` | 5 | 无 | **推荐**：作为 Activiti 的一个自动节点，复核留在业务系统 |

每次运行产出 `run_id`、`status`（`completed` / `paused`）、`verdict`、`trace`（逐节点 `label` / `type` / `status` / `duration_ms` / `summary` / `detail`）、`rag_hits`、`explanation`、`receipt`。`paused` 时用 `POST /api/workflow/resume` 带 `decision` 恢复，之后继续走 `callback`。引擎有 20 步上限防止死循环。

回写目标由 `BusinessSink` 抽象：`InMemoryBusinessSink`（默认，内存留痕）与 `HTTPBusinessSink`（配 `INVOICE_BUSINESS_CALLBACK_URL`，POST 失败不阻断流程）。回写体含 `run_id`、`verdict`、`invoice_number`、`explanation`、`chunks`。

### 4.6 可解释报告

`AuditReport` 同时渲染 Markdown 与 JSON：结论卡片、8 条检查明细（通过 / 告警 / 拦截）、命中的制度条款原文、抽取方式、制度片段引用。工作流模式额外附执行轨迹与回写回执。所有依据都来自本次运行的数据，不补写、不推测。

---

## 5. 接口契约

完整定义见 [backend-contract.md](backend-contract.md)，这里只列架构要点。

### 5.1 设计要点

- **最小接入只有 2 个必需接口**：`GET /api/health` + `POST /api/audit`。页面根据 `health.endpoints` 声明按需显示其他按钮，外部后端可逐步实现。
- **CORS 是默认要求**：页面常以 `file://` 打开（`Origin: null`）且请求体为 JSON，浏览器会先发 `OPTIONS` 预检。后端必须返回 `204` 并在**所有响应**带 CORS 头，否则静态页永远落在离线模式。
- **字段别名归一化**：页面接受 `verdict` / `conclusion` / `status`、`checks` / `items` / `results`、`invoice` / `fields` 等多种命名，业务系统字段名不必与本仓库一致。
- **错误统一**：`{"error": "原因"}` + `4xx` / `5xx`。

### 5.2 接口清单（11 个）

| 接口 | 层次 | 作用 |
| --- | --- | --- |
| `GET /api/health` | 核心 v1（必需） | 存活、契约版本、能力清单、端点声明 |
| `POST /api/audit` | 核心 v1（必需） | 单张票据审核，返回标准报告 |
| `GET /api/samples` | 核心 v1 | 样本列表 |
| `GET /api/invoices` | 核心 v1 | 后端待审单据列表（支持只传 `invoice_id` 审核） |
| `POST /api/reset` | 核心 v1 | 重置查重指纹 |
| `POST /api/rag/ask` | AI 扩展 | 制度问答 + 可溯源片段 |
| `GET /api/workflows` | AI 扩展 | 流程定义列表 |
| `POST /api/workflow/run` | AI 扩展 | 按流程审核，返回轨迹 |
| `POST /api/workflow/resume` | AI 扩展 | 恢复人工复核 |
| `GET /api/workflow/runs/{run_id}` | AI 扩展 | 查询流程状态 |
| `GET` / `POST /api/mode` | AI 扩展 | 查看 / 切换规则与 AI 抽取模式 |

### 5.3 关键字段

`POST /api/audit` 请求：`raw_text`（必填，除非给 `invoice_id`）、`source`、`invoice_id`。
响应：`verdict`、`summary`、`invoice`（含 `extractor`、`fingerprint`）、`checks[]`（`rule` / `title` / `passed` / `severity` / `message` / `evidence`）、`policy_refs[]`（`clause_id` / `title` / `body` / `score` / `limit`）。

`POST /api/workflow/run` 请求：`raw_text`、`workflow_id`、`source`、`invoice_id`。
响应：`run_id`、`status`、`verdict`、`current_node`、`trace[]`、`rag_hits[]`、`explanation`、`report`、`receipt`。

---

## 6. 与真实业务系统集成

### 6.1 调用时序（推荐方案 A）

```mermaid
sequenceDiagram
    participant U as 报销人 / 业务系统
    participant BPM as Activiti 审批流
    participant AI as AI 审核中台
    participant RAG as 制度向量索引
    participant BIZ as 业务系统回写接口

    U->>BPM: 提交报销单据
    BPM->>AI: POST /api/workflow/run (quick-review, raw_text, invoice_id)
    AI->>AI: extract → rules → decide
    AI->>RAG: 按风险项检索制度条款
    RAG-->>AI: top-k 片段 + chunk_id
    AI->>BIZ: callback 回写（可选）
    BIZ-->>AI: receipt
    AI-->>BPM: verdict + explanation + trace + receipt
    alt verdict = pass
        BPM->>BPM: 放行至付款节点
    else verdict = review
        BPM->>BPM: 转 userTask 人工复核
    else verdict = reject
        BPM->>BPM: 退回申请人
    end
    Note over BPM,AI: AI 超时 / 异常时统一降级为 review，业务不中断
```

### 6.2 方案 A：ServiceTask + 排他网关（推荐）

在现有流程设计器里加一个 `serviceTask`，`JavaDelegate` 用 `RestTemplate` 调 `POST /api/workflow/run`（`workflow_id: quick-review`），把返回的 `verdict` 写入流程变量 `auditVerdict`，再由 `exclusiveGateway` 分成三条分支：

- `pass` → 放行至付款节点
- `review` → `userTask` 人工复核
- `reject` → 退回 / 结束

`explanation`、`trace`、`rag_hits`、`run_id` 一并写入流程变量或审批记录，供审计页展示。完整 BPMN 片段与 Java 8 兼容的 Delegate 示例见 [activiti-integration.md](activiti-integration.md)。

**为什么推荐 A**：人工复核只存在一处（业务系统 `userTask`），不出现两边同时「等待」的状态；AI 侧无状态、一次调用返回，最易于灰度与回滚。

### 6.3 方案 B：AI 侧人工复核

使用 `expense-review` 流程，`run` 返回 `status: paused` 和 `run_id`；审批人提交意见后业务系统调 `resume` 传 `approve` / `reject`，流程继续到 `callback`。适合 AI 服务需要独立留痕的场景，代价是两侧都要维护等待态，**除非有明确需求否则不建议**。

### 6.4 结论交付：二选一，不要重复落库

| 方式 | 说明 |
| --- | --- |
| 同步返回值 | `ServiceTask` 直接拿 `run` 的响应，业务系统自行落库；不启用 `callback` |
| 异步回写 | 配 `INVOICE_BUSINESS_CALLBACK_URL`，由 `callback` 节点 POST 结论到业务系统 |

两种都能工作，但同时启用会导致同一结论写两次。推荐**以同步返回为主**，回写仅用于需要跨系统通知的场景。

### 6.5 可靠性约定

| 项 | 约定 |
| --- | --- |
| 降级 | 连接超时、HTTP 异常、响应为空 → `auditVerdict = review`，流程落到人工节点，绝不阻断审批 |
| 幂等 | 重试时带同一个 `invoice_id`；AI 侧查重规则会识别重复提交 |
| 超时 | Java 侧显式设置连接 / 读取超时；AI 侧远程模型调用默认 20 秒并回退 |
| 审计 | 保存 `run_id`、`trace`、命中片段与最终结论，形成「结论 → 依据」链路 |
| 网络 | AI 服务只放内网，网关白名单或内网认证；模型密钥只存环境变量 |

### 6.6 落地步骤

1. **契约对齐**：业务系统按 [backend-contract.md](backend-contract.md) 确认字段映射，先用自己的 Controller 返回一份静态报告，让页面连上。
2. **本地联调**：起 AI 服务（`:8000`）与模拟业务系统（`:8100`），验证 `/api/workflow/run` → `/api/callback` 闭环。
3. **挂审批流**：在测试环境流程定义里加 `ServiceTask` + 网关，用 `quick-review` 跑通三条分支。
4. **语料接入**：把可公开的制度 / 合同文档清洗后同步到 AI 侧索引目录，替换合成语料；敏感文档不出内网。
5. **灰度**：先只对低风险费用类别启用，人工复核比例与误判率观察稳定后再扩大范围。
6. **观测与回滚**：记录 `verdict` 分布、人工改判率、节点耗时；关闭服务节点即可整体回退，业务流不受影响。

---

## 7. 部署与运行

### 7.1 本地开发（三进程）

```bash
# 终端 1：模拟业务系统（接收结论回写），监听 127.0.0.1:8100
python adapters/mock_business_system.py

# 终端 2：AI 服务 + Web 页面，监听 127.0.0.1:8000
INVOICE_BUSINESS_CALLBACK_URL=http://127.0.0.1:8100/api/callback \
  python -m invoice_audit.cli --serve --port 8000

# 浏览器：http://127.0.0.1:8000（或直接双击 web/index.html 后填 Base URL）
```

也可只跑单进程：不设回调变量时用内存 sink，页面、RAG、工作流仍全部可用。

### 7.2 生产化建议（当前原型尚未具备）

| 缺口 | 建议 |
| --- | --- |
| 无认证、无限流 | 前置内网网关 / API Gateway，做服务间认证与速率限制 |
| `http.server` 单进程 | 换 ASGI（FastAPI / Uvicorn）+ 多副本，健康检查接负载均衡 |
| 流程状态在内存 | `runs` / 查重指纹 / 回执外置到 Redis 或数据库，支持重启恢复与多实例 |
| 向量索引每次重建 | 持久化到向量库，文档变更做增量索引 |
| CORS 通配 `*` | `--cors-origin` 收紧白名单；服务间调用可关闭 CORS |
| 明文 HTTP | 内网 TLS 或网关卸载 HTTPS |
| `callback` 无重试 | 加幂等键 + 重试队列 + 失败告警 |

### 7.3 环境变量

变量只放环境变量或本地 `.env`（CLI 启动时用标准库读取，shell 变量优先，`.env` 已被 git 忽略）；仓库不附带任何密钥，需由使用方自行申请模型服务或指向本地自建服务。

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `INVOICE_LLM_BASE_URL` | OpenAI 兼容端点 | `https://api.openai.com/v1` |
| `INVOICE_LLM_API_KEY` | 模型密钥（不入库） | 空 |
| `INVOICE_LLM_MODEL` | 对话模型 | `gpt-4o-mini` |
| `INVOICE_EMBEDDING_BASE_URL` | 向量服务独立端点（chat 与 embedding 常不同源） | 回落 `INVOICE_LLM_BASE_URL` |
| `INVOICE_EMBEDDING_API_KEY` | 向量服务独立密钥 | 回落 `INVOICE_LLM_API_KEY` |
| `INVOICE_EMBEDDING_MODEL` | 文档向量模型 | `text-embedding-3-small` |
| `INVOICE_DOC_DIR` | 知识库语料目录，可指向仓库外的真实制度文档 | `data/docs/`（合成） |
| `INVOICE_BUSINESS_CALLBACK_URL` | 工作流结论回写地址 | 空（内存 sink） |
| `INVOICE_DEFAULT_AI_MODE` | 设为 `1` 时服务启动即进入 AI 模式 | 空（规则模式，无密钥开箱即跑） |
| `INVOICE_WORKFLOW_BACKEND` | 工作流编排运行时 | `local`（可选 `langgraph`） |
| `INVOICE_RAG_BACKEND` | RAG 编排运行时 | `local`（可选 `langgraph`） |

### 7.4 命令速查

```bash
python -m invoice_audit.cli --input data/samples/normal.json     # 单张审核
python -m invoice_audit.cli --demo                              # 6 个样本依次演示
python -m invoice_audit.cli --input data/samples --format md --out reports
python -m invoice_audit.cli --input data/samples/normal.json --llm   # 使用模型抽取
python -m invoice_audit.cli --serve --port 8000 --cors-origin https://your.example.com
python web/build_page_data.py                                   # 刷新页面内联离线数据（幂等）
python -m unittest discover -s tests -v                        # 全量测试
```

---

## 8. 数据安全与合规

### 8.1 隔离原则

**「只借场景，不搬实现」**：AI 仓库带走的是「票据 → 抽取 → 校验 → 制度依据 → 结论」这一业务理解，不带走一行源码、一张表、一个配置项或一段 `.git` 历史。生产侧接入代码留在业务系统内部，只依赖公开契约。

### 8.2 开源前检查清单

1. 独立目录 `git init`，**不** `git clone`、不拷贝原仓库任何子目录。
2. 全仓搜索内网地址、公司名、邮箱、真实类名前缀、单据编号规则 → 零命中。
3. 配置文件只保留 `.env.example`（无真实值），`.env` 已进 `.gitignore`。
4. 所有票据、主体、税号、制度条文均为合成数据。
5. `LICENSE`、`.gitignore`、`README` 齐备；`git log` 确认提交作者是个人身份。
6. `git remote` 为空或指向公开仓库，**绝不指回内网**。

当前仓库已按上述清单核对：扫描无内网 IP、公司名 / 邮箱、源系统类名、明文密钥；提交历史独立、remote 为空、工作区干净。

### 8.3 数据处理

传给 AI 服务的字段应最小化（票据文本 + 单据 ID），真实客户名称、账号等能脱敏则脱敏；回写体只带结论、说明与片段 ID，不回传原始票据全文。日志同样避免打印完整票据内容。

### 8.4 密钥管理

模型密钥、回调地址只通过环境变量注入，不写入代码、配置样例或文档；源系统侧历史上以明文存放的第三方密钥建议在业务侧轮换。

---

## 9. 测试与验收

### 9.1 测试体系（65 项，全过）

| 测试文件 | 覆盖 |
| --- | --- |
| `tests/test_rules.py` | 规则引擎、金额 / 税率 / 时效 / 查重 / 限额 / 报告渲染 |
| `tests/test_webapp.py` | REST 契约、CORS 预检、字段别名、`invoice_id` 审核、模式切换、页面托管 |
| `tests/test_ai_capabilities.py` | 文档切片与向量、检索质量、外部语料目录、一级标题/纯文本兼容、问答模式与回退、流程分支、暂停恢复、回写、AI 接口 |
| `tests/test_config.py` | 独立 embedding 配置、免密本地端点、仓库外语料目录、`.env` 加载与优先级、启动模式默认值 |

另有 Python 全量 `compileall`、页面 JS `node --check`、`web/build_page_data.py` 幂等校验，以及浏览器环境模拟（`file://` 与 `http://` 两种打开方式均自动进入「实时 API」）。

### 9.2 端到端验收结果

| 场景 | 期望 | 实测 |
| --- | --- | --- |
| `normal` 走 `expense-review` | `completed` / `pass`，逐节点轨迹完整，回写成功 | 通过，模拟系统生成回执 |
| `stale_date` | `paused` 停在 `human`，`resume` 后继续 | 通过，审批后完成并回写 |
| `duplicate` / `over_limit` | `reject`，拦截项与制度条款可溯源 | 通过 |
| RAG 问答「餐饮费超额怎么办」 | 返回正确条款与 `chunk_id` | 通过，命中报销制度额度条款 |
| 跨域 `POST /api/audit`（`Origin: null`） | 预检 `204` + CORS 头，返回 8 条检查 | 通过 |
| 未配密钥时开 AI 模式 | 自动回退，报告标注 `regex-fallback` | 通过 |

### 9.3 建议补充的验收指标

当前用合成数据验证了**功能正确性**，尚未建立准确率基准。上线前建议补齐：规则判定准确率（人工标注集）、RAG top-3 召回率、人工改判率、`POST /api/workflow/run` P95 耗时、降级触发成功率。仓库路线图已列为待办。

---

## 10. 风险与局限（如实清单）

| 项 | 现状 | 影响与缓解 |
| --- | --- | --- |
| 向量语义 | 默认 `local-hash` 为词面匹配 | 同义问法可能召回不准；生产配真 embedding 或向量库 |
| 模型调用 | 默认不调 LLM，只有抽取与说明两处可选 | 别人 clone 后看到的是规则链路；README 已如实说明，非「全 AI」项目 |
| OCR | 只接受票据文本 | 无法识别发票图片；接上游 OCR 或加视觉模型适配器 |
| 状态存储 | 流程 `runs`、查重指纹与回执都在进程内存 | 重启即丢失、无法多实例；生产需外置 |
| 认证 / 限流 | 无 | 演示服务只绑 `127.0.0.1`，**不得暴露公网** |
| 传输 | 明文 HTTP | 内网使用或加 TLS |
| CORS | 默认 `*` | 正式部署用 `--cors-origin` 收紧 |
| 回写 | 无重试、无幂等键 | 生产加消息队列 / 幂等表 |
| 规则参数 | 90 天时效、税率集合、制度限额均为演示值 | 上线前按真实制度校准 |
| 工具调用 | 请求体仅 `model` / `temperature` / `messages`，全仓无 `tools` / `tool_calls` | 能力由代码硬编码调度，模型不参与选路、选工具、不产出调用参数；见 11.1 |
| 多智能体 | 仅 1 个 `AuditAgent`，`audit()` 为 4 步固定流水线 | 无角色分工、无消息总线、无共享黑板；`webapp` / `workflow` / `cli` / `build_page_data` 各自实例化属不同进程，彼此不通信；见 11.1 |
| 结论定位 | 辅助建议，非财务决定 | 保留人工复核与最终审批权 |

---

## 11. 演进路线

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| P0 原型 | 抽取 + 规则 + 报告 + CLI + Web 页 + 契约 v1 + CORS | 已完成 |
| P0 原型 | RAG 检索与问答、可配置工作流、人工复核、回写、Activiti 示例 | 已完成 |
| P1 生产化 | 认证与网关、状态外置、向量索引持久化、HTTPS、可观测性、回写重试与幂等 | 待办 |
| P1 生产化 | 评测集：规则准确率、RAG 召回基准、人工改判率看板 | 待办 |
| P2 能力增强 | 真实 OCR / 视觉大模型适配器，支持上传票据图片 | 待办 |
| P2 能力增强 | 真 embedding + 向量数据库、混合检索、文档增量更新与版本管理 | 待办 |
| P2 能力增强 | 多租户制度库、流程可视化编辑器、结论申诉与反馈回流 | 待办 |
| P2 能力增强 | **模型自主工具调用（Tool Calling）**，详见 11.1 | 待办（仅规划，代码未改） |
| P2 能力增强 | **多智能体编排（Coordinator + 专职 Agent）**，详见 11.1 | 待办（仅规划，代码未改） |

### 11.1 待办计划：工具调用与多智能体

> 2026-12-05 评估结论。**本次仅记录计划，代码一行未改**，现有 65 项测试与 `ai_mode=llm` 链路不受影响。

**现状核对（逐项查证，非推断）**

- 全仓 `.py` 中 `tools` / `tool_calls` / `function_call` / `tool_choice` 均为 0 命中；`extractor.py` 的 `/chat/completions` 请求体只有 `model`、`temperature`、`messages`。
- `WorkflowEngine.handlers` 是代码内写死的 8 项「节点类型 → 处理函数」分派表，**不是工具注册表**；节点顺序由 `data/workflows/*.json` 的 `entry` / `next` 决定，`condition` 节点读 `RunState.context` 中的确定性字段，模型不参与选路与选工具。
- 全项目只有 1 个 `AuditAgent` 类，`audit()` 为「抽取 → 规则 → 制度检索 → 判定」4 步固定流水线；`webapp` / `workflow` / `cli` / `build_page_data` 中的多个实例属不同进程，无通信、无分工、无共享状态。
- 暂不引入的理由：审核结论需可复现可审计；对接真实 Activiti 时流程是 BPMN 预定义且已审批的，不应由模型临场改路径；自主决策会把「业务回写」等写操作暴露给模型。当前取舍是 **AI 生产信息，代码做判定**。

**P2-0 · 前置摸底（必须先做，防止伪实现）**

- 探测 `.env` 中 `INVOICE_LLM_*` 指向的 OpenAI 兼容代理是否原生支持 `tools` / `tool_choice` / `tool_calls` 响应（本机代理曾出现 `/embeddings` 被面板关闭的情况，需单独验证）。
- 产出 `tool_mode` 结论：`native` / `emulated` / `unsupported`，写入文档；不支持时只能做「提示词模拟 + 严格 JSON 解析」兼容层，**必须在报告里标 `emulated`，不得宣称原生支持**。
- 验收：探测脚本不含密钥、结果可复现；文档明确记录所测端点能力边界。

**P2-1 · Tool Calling 最小闭环**

- 新增 `invoice_audit/tools.py`：`ToolRegistry`，注册 5 个工具并各带 JSON Schema 与权限标签——`extract_fields`（只读）、`run_rules`（只读）、`search_policy`（只读，复用 RAG）、`check_duplicate`（只读）、`writeback_business`（**写，需人工确认**）。
- 新增 `invoice_audit/chat_client.py`：请求体带 `tools` / `tool_choice=auto`；解析 `tool_calls` → 白名单与参数类型/范围校验 → 执行 → `role=tool` 结果回灌 → 循环上限 N 轮。
- `agent.py` 新增 `ToolCallingAgent`，**保留 `AuditAgent` 作为确定性对照**；`models.py` / `report.py` 增加 `tool_trace` 字段（工具名、参数、结果摘要、耗时、是否降级）。
- 验收：报告可见每一步工具调用；未知工具被拒且留痕；写工具未经确认不执行；循环超限安全退出并降级；新增单测覆盖以上 4 类，原有 65 项保持全过。
- 风险：所有入参必须校验，工具执行结果不得把密钥、内网地址、真实业务数据带入日志或报告；`temperature` 保持 0 以利复现。

**P2-2 · 多智能体最小闭环**

- 新增 `invoice_audit/agents/`：`Coordinator` + `ExtractorAgent` / `PolicyAgent` / `ReviewerAgent`；共享 `Blackboard`（复用 `RunState.context`），结构化 `AgentMessage(from, to, type, payload, citations)` 全量写入 trace。
- `workflow.py` 新增 `agent` 节点类型，JSON 流程可引用具体角色；Coordinator **只能在允许的节点集合内派发**，不做不受限的自主规划。
- 前端「AI 能力中心」增加「Agent 协作」视图：角色、消息流、每步产物与制度引用。
- 验收：同一票据在固定流水线与多智能体两条路径下 `verdict` 必须一致；`ReviewerAgent` 只能提出复核建议、不能改结论；trace 可完整重放一次运行。
- 风险：避免 Agent 间无限往返（消息数上限、超时）；角色数量先控制在 4 个以内，防止为「多」而「多」。

**P2-3 · 配套治理与定位同步**

- 补循环上限 / 超时 / token 预算、幂等重放、幻觉检测（每条引用必须能回溯到 `chunk_id`）、评测集（工具选择准确率、结论一致性、人工改判率）。
- 验收：评测集可一键执行并落到 `reports/`；同步更新 README、本文第 1.3 / 4.5 / 10 章与 `backend-contract.md`。
- 风险：项目定位会从「可控审核服务」变为「Agent 系统」，对外描述必须同步，避免被误认为模型自主决定报销结论。

**贯穿全程的硬约束（不可让渡）**

1. `verdict` 只由 `rules.py` 的 8 条规则按 `block` / `warn` 计算，任何模型输出或 Agent 建议都不参与判定。
2. 降级必须留痕（`regex-fallback` / `local-hash` / `extractive-fallback` / `tool_mode=emulated`），禁止静默降级。
3. 一切写操作（业务回写、状态变更）保留人工确认与幂等键。
4. 公开仓库继续不含密钥、公司内网地址、真实类名、邮箱与真实业务数据。

---

## 附录 A · 目录结构

```
invoice_audit/        核心包：models / extractor / rules / policy / agent
                      rag / workflow / report / cli / webapp
java/                 Spring Boot 2.5.14 业务网关（controller / service / client）
                      pom.xml + application.yml，构建产物 target/ 不入库
web/vue/              Vue 3 控制台（index.html / app.js / style.css）
                      vendor/vue.global.prod.js 为 vendored 运行时，MIT
web/index.html        零依赖单文件离线预览页（原有，保留）
data/docs/            RAG 语料（4 篇合成制度文档）
data/samples/         6 张合成票据 + 历史指纹库
data/workflows/       2 份 JSON 流程定义
policies/             规则限额用的合成制度
web/                  自包含页面 + 离线数据生成脚本
adapters/             模拟业务系统（生产时替换）
docs/                 backend-contract / activiti-integration / technical-design
tests/                65 项单元测试
examples/ reports/    编程示例 / 生成的报告（不入库）
```

## 附录 B · 术语

| 术语 | 含义 |
| --- | --- |
| 契约 v1 | 页面与后端之间的 REST 接口约定，见 `backend-contract.md` |
| verdict | 审核结论：`pass` / `review` / `reject` |
| severity | 检查项严重度：`info` / `warn` / `block` |
| chunk | 文档切片，检索与溯源的最小单位，带 `chunk_id` |
| trace | 工作流逐节点执行记录，含耗时、状态与分支理由 |
| sink | 结论回写适配器，可替换为真实业务系统 |
| 降级 | 外部依赖不可用时切到本地确定性实现并留痕 |

## 附录 C · 文档索引

| 文档 | 用途 |
| --- | --- |
| [README.md](../README.md) | 项目定位、快速开始、配置与路线图 |
| [backend-contract.md](backend-contract.md) | REST 契约 v1、字段别名、curl 自测、SpringBoot 示例 |
| [activiti-integration.md](activiti-integration.md) | BPMN 片段、JavaDelegate、网关、降级与上线检查 |
| [adapters/README.md](../adapters/README.md) | 模拟业务系统运行方式与替换真实系统需实现的接口 |
| 本文 | 架构全景、设计取舍、集成方案、部署、合规、风险与演进 |

## 附录 D · 版本记录

| 版本 | 日期 | 说明 |
| --- | --- | --- |
| v1.0 | 2026-12-05 | 首版，对应 RAG + 可配置工作流 + 业务系统对接层完成后的架构状态 |
| v1.0.1 | 2026-12-05 | 非目标与局限清单补充工具调用 / 多智能体现状；第 11 章新增 11.1 待办计划（仅规划，代码未改） |
| v1.1 | 2026-12-05 | 新增本地三端形态：Spring Boot 2.5.14 网关 + Vue 3 控制台 + 原 Python AI 服务；第 3.4 节、契约第九章、附录 A 同步；Python 接口零改动 |
