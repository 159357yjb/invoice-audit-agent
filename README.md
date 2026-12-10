# invoice-audit-agent

面向业财场景的**独立 AI 审核服务**：把报销票据文本变成结构化字段，用**确定性规则**校验金额、税率、时效、查重与制度额度，用 **RAG** 检索制度 / 合同 / 档案文档提供依据，用**可配置工作流**编排抽取、判定、人工复核与结果回写，最后产出可解释报告。

它被设计成一层可插拔的 AI 能力：既能通过 REST 契约接入真实业务系统（原系统只需在审批流里加一个服务节点），也能用合成数据的模拟系统独立跑通、单独发 GitHub。

仓库内另外提供一套**本地三端形态**：`java/` 是 Spring Boot 2.5.14 业务网关，`web/vue/` 是 Vue 3 控制台，Python 继续只负责 AI。三者都跑在本机、只用合成数据，不需要公司项目的任何代码。

> 完整架构、设计取舍、集成步骤、合规边界与演进路线见 [技术方案文档](docs/technical-design.md)。

> 本仓库所有票据、公司名称、税号、制度与合同条文均为**虚构合成数据**；不包含任何真实业务系统的代码、表结构、地址或账号。

## 为什么这样设计

- **判定不交给模型**：LLM 只负责抽取与写说明，结论由 8 条可测试规则产生，可复现、可审计。
- **RAG 有溯源**：制度问答与审核依据都返回原文片段和出处，不是黑盒生成。
- **工作流可配置**：流程用 JSON 定义、节点可插拔；`review` 能停在人工复核节点，审批后继续回写。
- **与真实系统解耦**：接口由契约 v1 定义，Java / Activiti 侧接法见 [activiti-integration.md](docs/activiti-integration.md)，原项目零代码搬移。
- **零依赖可运行**：核心链路只用 Python 标准库，本地哈希向量即可跑 RAG；配密钥后自动切到真 embedding 与 LLM。

## 处理链路

```
业务系统单据 / 票据文本
   ↓  REST 契约 v1
工作流引擎（JSON 流程定义）
   ├─ extract    正则或 LLM 抽取字段
   ├─ rules      8 条确定性规则
   ├─ decide     pass / review / reject
   ├─ rag        文档切片 → 向量检索 → 引用片段
   ├─ explain    模板或 LLM 生成审核说明
   ├─ condition  按结论分支（含人工复核暂停 / 恢复）
   └─ callback   回写业务系统
   ↓
AuditReport + 执行轨迹 + 制度引用
```

内置两个流程：`expense-review`（8 节点，`review` 停在人工复核）和 `quick-review`（5 节点，适合作为审批流里的一个自动节点）。

## 快速开始

需要 Python 3.9+，无需安装任何第三方包。

```bash
# 单张票据
python -m invoice_audit.cli --input data/samples/normal.json

# 批量跑全部样本，输出 Markdown 报告到 reports/
python -m invoice_audit.cli --input data/samples --format md --out reports

# 一键演示（依次跑 6 个样本并打印结论）
python -m invoice_audit.cli --demo

# 启动 Web 页面与全部 API，浏览器打开 http://127.0.0.1:8000
python -m invoice_audit.cli --serve --port 8000

# 可选：让完整审核工作流走 LangGraph（先安装可选依赖）
pip install -e ".[langgraph]"
$env:INVOICE_WORKFLOW_BACKEND = "langgraph"   # PowerShell
python -m invoice_audit.cli --serve --port 8000

# 可选：另开一个终端启动模拟业务系统，接收工作流回写
python adapters/mock_business_system.py
```

运行测试：

```bash
python -m unittest discover -s tests -v
```

## 三端运行（Java 网关 + Vue 3 + Python AI）

仓库内另带一套**本地三端形态**，演示「Java / Vue 做业务与展示、Python 只做 AI」的分工。全部使用合成数据，不依赖公司项目的任何代码；原来的单文件页面 `web/index.html` 仍然保留，可继续单独使用。

```text
浏览器 http://127.0.0.1:8080
   ↓ 同源 /api/*（Vue 3 控制台，静态资源由 Java 托管）
Java 网关 :8080     Spring Boot 2.5.14 / Java 8
   ↓ RestTemplate + X-Request-Id + 超时降级
Python AI 服务 :8000  规则 / RAG / 工作流 / LLM
   ↓（可选）
模拟业务系统 :8100  接收结论回写
```

需要 Python 3.9+、JDK 8+、Maven 3.3+。首次构建 Maven 会下载 `spring-boot-maven-plugin` 及其依赖，之后依赖已缓存、构建很快。**重新打包前先停掉正在运行的 Java 进程**（Windows 会锁住 jar，导致 repackage 失败）。

```bash
# 终端 1：Python AI 服务（原有命令，一行未改）
python -m invoice_audit.cli --serve --port 8000

# 终端 2：构建并启动 Java 网关（同时托管 Vue 页面）
mvn -f java/pom.xml -DskipTests package
java -jar java/target/invoice-audit-gateway-0.1.0.jar

# 可选终端 3：模拟业务系统，接收工作流回写
python adapters/mock_business_system.py
```

浏览器打开 `http://127.0.0.1:8080`；`AI_SERVICE_BASE_URL` 可覆盖 Python 服务地址。

| 进程 | 技术 | 端口 | 职责 |
| --- | --- | --- | --- |
| Vue 控制台 | Vue 3.5.13（全局构建版，随仓库 vendored） | 由 Java 托管 | 台账、详情抽屉、RAG 问答、工作流轨迹，只调同源接口 |
| Java 网关 | Spring Boot 2.5.14 / Java 8 | 8080 | 统一返回体、字段透传、超时降级、请求 ID、托管静态资源 |
| Python AI 服务 | 标准库 `http.server` | 8000 | 8 条规则、RAG、工作流、LLM 抽取与说明 |
| 模拟业务系统 | 标准库 `http.server` | 8100 | 可选，接收结论回写 |

三条约束：**Vue 不直连 Python**（Python 无认证/TLS，且带管理端点）；Java 不代理 `POST /api/reset` 与 `POST /api/mode`；AI 服务不可用时审核接口统一降级为 `review`，不阻断流程。判定权仍在 Python 的 `rules.py`，Java 不做结论计算。

Vue 运行时放在 `web/vue/vendor/vue.global.prod.js`（Vue 3.5.13，MIT），因此前端**不需要 npm install、不需要打包**，clone 后有 JDK 就能起整套页面。接口清单见 [docs/backend-contract.md](docs/backend-contract.md) 第九章。

## Web 页面

`web/index.html` 是**自包含的单文件 ERP 风格控制台**，CSS、JS、SVG 图标和 6 个样本的预生成审核结果全部内联，双击即可打开，不依赖服务、不联网。左侧导航 + 顶部状态栏 + 面包屑 + 工作台/台账/抽屉的组织方式，贴近企业费用管理后台。

| 视图 | 主要能力 |
| --- | --- |
| 工作台概览 | KPI 卡片、结论分布环形图、高频命中规则、系统运行态、最近审核记录与待办提醒 |
| 费用单据审核 | 单据台账（状态/类别筛选、搜索、分页、CSV 导出）+ 下方主从联动的规则检查明细 + 右侧详情抽屉（审核概览 / 规则明细 / 制度依据 / 原始票据 / 流程轨迹） |
| 我的待办 | 汇总 REVIEW / REJECT 单据，跳转详情或送工作流处理 |
| AI 能力中心 | 规则 / LLM 抽取模式切换、制度 RAG 问答（附原文引用）、工作流执行与人工复核、审核服务调用链路 |
| 制度知识库 | 语料清单、向量索引状态、已命中制度条款、检索问答 |
| 流程中心 | 流程定义、节点链路、实例执行轨迹、暂停与恢复审批 |
| 接口与集成 | Base URL 连接、健康检查能力清单、契约端点、运维操作、安全提示 |
| 操作日志 | 当前会话内的页面动作审计与导出 |

顶部提供全局搜索、连接状态灯与环境标识；点击状态灯可直接进入「接口与集成」。连接失败时会明确区分网络不可达与 CORS 问题。

两种状态：

| 状态 | 触发条件 | 能做什么 |
| --- | --- | --- |
| 离线预览 | 没检测到后端 | 浏览 KPI、单据台账、详情抽屉、规则明细、制度依据与操作日志，查看 6 份预生成报告 |
| 实时 API | 连上任意实现契约 v1 的后端 | 上述全部功能 + 编辑任意票据文本做真实审核、拉取后端待审单据、制度问答、跑工作流、切换 AI 模式、回写业务系统 |

```bash
python -m invoice_audit.cli --serve --port 8000
# 正式部署收紧跨域白名单：--cors-origin https://your.example.com
```

也可以双击 `web/index.html`，在左侧「接口与集成」的 Base URL 填 `http://127.0.0.1:8000` 再点「连接并检测」。地址会记在浏览器本地，下次自动重试。页面常以 `file://` 打开且请求体是 JSON，浏览器会发 CORS 预检，所以后端必须处理 `OPTIONS` 并在所有响应带上 CORS 头——内置服务已默认处理。

完整接口定义见 [docs/backend-contract.md](docs/backend-contract.md)。服务用标准库 `http.server` 实现，默认只绑定 `127.0.0.1`，没有认证，**不要暴露到公网**。改动样本或制度后运行 `python web/build_page_data.py` 刷新页面内置的离线数据。

## RAG

- 语料在 `data/docs/`：报销制度、合同审查要点、档案归档规范、差旅标准，全部为合成文本。
- 流程：文档切片 → 向量化 → 余弦检索 → top-k 片段，返回 `chunk_id`、`section`、`text`、`score`，结论可溯源。
- 默认 `LocalEmbedder`（词频哈希向量，词面匹配，零依赖）；切到 AI 模式且配置了 embedding 服务后改用 OpenAI 兼容 `/embeddings` 做语义检索，调用失败自动回退。
- 接口：`POST /api/rag/ask`，返回抽取式答案（`extractive`）或生成式答案（`llm`），生成失败回退抽取式。

### 密钥与知识库从哪来

**仓库里没有任何密钥。** `.env.example` 只是空模板，`.env` 不存在且已被 git 忽略。要用真模型，需自行申请 OpenAI 兼容服务（云厂商，或本机 Ollama / vLLM），把地址与 key 填进 `.env`；原业务系统里那些明文第三方密钥与本仓库无关，不要复制过来。对话模型和向量模型往往不是同一个端点或密钥，因此 `INVOICE_EMBEDDING_BASE_URL` / `INVOICE_EMBEDDING_API_KEY` 可以单独配置；只填端点、不填 key 时支持本地免密服务。某服务只提供 chat 没有 `/embeddings` 时，检索会自动回退到 `local-hash`。

**知识库目前全是合成文本。** `data/docs/` 的 4 篇 Markdown（报销制度 / 合同审查 / 档案归档 / 差旅标准）与 `policies/sample_policy.md` 都是为演示写的虚构条文，餐饮 300 元、住宿 800 元、90 天时效等数字均为演示值，不对应任何真实组织的制度。索引在进程启动时从本地目录全量重建，代码里没有任何从外部系统拉取或同步文档的逻辑。

接真实知识库：把可公开的制度文档脱敏后放在**仓库外**的目录，用 `INVOICE_DOC_DIR` 指向它（不会被 git 跟踪），重启服务即重建索引。切片按 Markdown 标题分节，兼容「`##` 小节」「一级标题 + 正文」「无标题纯文本」三种写法；目录不存在、无 `.md` 文件或解析不出片段时会在启动日志里告警，不会静默变成空知识库。文档量大或需要增量更新时，应换成向量数据库与定期同步任务。

> `local-hash` 不是语义向量，同义表述可能召回不准。这是刻意保留的「无密钥也能跑」降级路径，正式使用请配置 embedding 模型或换成向量数据库。

## 工作流

- 流程定义在 `data/workflows/*.json`，节点类型：`extract`、`rules`、`decide`、`rag`、`explain`、`condition`、`human_review`、`callback`。新增类型只需在 `WorkflowEngine.handlers` 注册一个函数。
- `POST /api/workflow/run` 返回 `run_id`、`status`、`verdict`、`trace`（逐节点状态与耗时）、`rag_hits`、`explanation`、`receipt`。
- `status == "paused"` 表示停在人工复核节点；用 `POST /api/workflow/resume` 传 `approve` / `reject` 和意见继续，之后走 `callback` 回写。
- 回写目标由 `INVOICE_BUSINESS_CALLBACK_URL` 指定；不配置时用内存 sink。`adapters/mock_business_system.py` 是一个用合成数据扮演业务系统的替身，接口形状见 [adapters/README.md](adapters/README.md)。

工作流默认由自研 `WorkflowEngine` 执行，设置 `INVOICE_WORKFLOW_BACKEND=langgraph` 后改由 LangGraph `StateGraph` 执行同一份 JSON 流程和同一组节点函数。返回体中的 `engine` 和 `checkpoint` 可以直接确认本次是否真的走了 LangGraph；`local` 与 `langgraph` 对同一票据的结论、节点顺序必须一致，由测试固定。

想按实际审核路径读代码，见 [代码阅读手册](docs/code-reading-guide.md)。

## 接真实业务系统

三件套，原系统**一行代码都不用搬进这个仓库**：

| 文件 | 内容 |
| --- | --- |
| [docs/technical-design.md](docs/technical-design.md) | 技术方案：架构全景、分层设计、集成时序、部署、合规、风险与演进路线 |
| [docs/backend-contract.md](docs/backend-contract.md) | REST 契约 v1 + AI 扩展接口、字段别名表、curl 自测、SpringBoot Controller 示例 |
| [docs/activiti-integration.md](docs/activiti-integration.md) | BPMN 片段、JavaDelegate 示例、结论网关、人工复核与降级策略 |
| [adapters/README.md](adapters/README.md) | 模拟业务系统运行方式、替换真实系统需实现的两个接口 |

典型接法：审批流里加一个 `ServiceTask` 调用 `POST /api/workflow/run`，把 `verdict` 写进流程变量，用排他网关分成放行 / 人工复核 / 退回三条分支；AI 服务不可用时统一降级为 `review`，不阻断业务。

**合规提醒**：不要把内网地址、真实表字段、客户名称、账号或密钥写进本仓库；这些只放环境变量，且不要提交 `.env`。

## 内置规则

| 规则 | 判定 |
| --- | --- |
| `required_fields` | 代码、号码、日期、购销方、金额、税额、合计不得缺失 |
| `amount_consistency` | 不含税金额 + 税额 = 价税合计（容差 ¥0.02） |
| `tax_rate` | 推算税率需落在常见税率集合内 |
| `issue_date` | 日期合法、不能是未来、不超过报销时效（默认 90 天） |
| `tax_id` | 统一社会信用代码长度与字符集校验 |
| `duplicate` | 发票代码 + 号码生成指纹，命中历史库即拦截 |
| `category_limit` | 按费用类别比对制度中的限额 |
| `policy` | 检索制度条款并附在报告中作为依据 |

`reject` = 存在拦截项，`review` = 存在告警项，`pass` = 全部通过。

## 配置

```bash
cp .env.example .env   # 按需填写，.env 已在 .gitignore 中
python -m invoice_audit.cli --input data/samples/normal.json --llm
```

CLI 启动时用标准库读取仓库根目录的 `.env`（不依赖 python-dotenv），**shell 里已存在的环境变量优先**。也可以不建 `.env`，直接在命令行前缀写变量，例如 `INVOICE_LLM_API_KEY=xxx python -m invoice_audit.cli --serve`。Web 服务同样通过 CLI 启动，因此也需要重启才会读到新配置。

配好密钥后在 `.env` 里加 `INVOICE_DEFAULT_AI_MODE=1`，服务启动即进入 AI 模式；不设则默认规则模式，也可在页面上随时切换。判断是否真的调用了模型，看单据详情或台账里的「抽取方式」：`llm` 表示模型抽取成功，`regex` / `regex-fallback` 表示未调用或已降级；`/api/health` 的 `rag.embedder` 为 `openai-embeddings` 才表示用的是真语义向量。

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `INVOICE_LLM_BASE_URL` | OpenAI 兼容端点 | `https://api.openai.com/v1` |
| `INVOICE_LLM_API_KEY` | API Key | 空 |
| `INVOICE_LLM_MODEL` | 对话模型 | `gpt-4o-mini` |
| `INVOICE_EMBEDDING_BASE_URL` | 向量服务独立端点（可与对话模型不同） | 回落 `INVOICE_LLM_BASE_URL` |
| `INVOICE_EMBEDDING_API_KEY` | 向量服务独立密钥 | 回落 `INVOICE_LLM_API_KEY` |
| `INVOICE_EMBEDDING_MODEL` | 文档向量模型 | `text-embedding-3-small` |
| `INVOICE_DOC_DIR` | 知识库语料目录（可指向仓库外） | `data/docs/` |
| `INVOICE_BUSINESS_CALLBACK_URL` | 工作流结论回写地址 | 空（内存 sink） |
| `INVOICE_DEFAULT_AI_MODE` | 设为 `1` 时服务启动即进入 AI 模式，无需在页面手动切换 | 空（规则模式） |

网页上也可以直接切换「AI 抽取 / 规则抽取」，无需重启服务。没配密钥时会自动回退到正则抽取，报告里标注 `regex-fallback`。

## 目录结构

```
invoice_audit/
  models.py      数据结构：Invoice / CheckResult / AuditReport
  extractor.py   正则抽取、LLM 抽取、回退策略
  rules.py       确定性规则引擎
  policy.py      制度条款解析与限额检索
  agent.py       基础审核流水线
  rag.py         文档切片、向量库、检索与制度问答
  workflow.py    流程定义解析、节点执行、人工复核、业务回写
  report.py      Markdown / JSON 渲染
  cli.py         命令行入口（含 --serve / --cors-origin / --llm）
  webapp.py      标准库 HTTP 服务（契约 v1 + AI 扩展 + CORS）
policies/        规则限额用的合成制度
data/samples/    合成票据样本与历史票据指纹库
data/docs/       RAG 语料（制度 / 合同 / 档案 / 差旅，全部虚构）
data/workflows/  JSON 流程定义
web/             自包含交互页 + 离线数据生成脚本
web/vue/         Vue 3 控制台（由 Java 网关托管静态资源）
java/            Spring Boot 业务网关（pom.xml + 8 个 Java 类）
adapters/        模拟业务系统（可替换成真实系统）
docs/            技术方案、后端契约、Activiti 接入说明
tests/           规则、RAG、工作流与接口测试
examples/        可编程调用示例
reports/         CLI 生成的报告（默认不入库）
```

## 代码怎么读（Python AI 服务）

`invoice_audit/` 里每个 `.py` 开头都有一段**模块导读**，写清它在链路中的位置、输入 / 输出、关键概念和降级路径；复杂算法（向量与切片、查重指纹、工作流状态机、结论映射）旁边另有逐段注释。`invoice_audit/__init__.py` 也内置了建议阅读顺序：

1. `models.py` —— 数据形状：`Invoice` / `CheckResult` / `AuditReport`
2. `policy.py` —— 制度条款解析与限额查询（给规则「算数」）
3. `extractor.py` —— 正则 / LLM 两条抽取路径与回退
4. `rules.py` —— 8 条规则，以及 severity → verdict 的映射依据
5. `agent.py` —— 把上面四步串成一次审核
6. `rag.py` —— 切片、向量、检索、带引用的问答
7. `workflow.py` —— JSON 节点、暂停 / 恢复、业务回写
8. `report.py` → `webapp.py` → `cli.py` —— 输出、接口、启动入口

一条主线记住就够了：**模型只生产信息，结论由 `rules.py` 的确定性规则算出**；所有降级都会写进报告的 `extractor` / `mode` / `explain_mode` 字段，不会静默发生。这些注释只解释代码、不改变行为，可用 `python -m unittest discover -s tests` 验证。

## 路线图

- [x] 零依赖可运行的核心链路与可解释报告
- [x] Web 界面（离线预览 + 可配置后端地址 + CORS）
- [x] RAG 检索与制度问答（含原文溯源）
- [x] 可配置工作流、人工复核暂停 / 恢复、业务系统回写
- [x] 真实系统对接契约与 Activiti 接入示例
- [x] Java 业务网关 + Vue 3 控制台（本地三端形态）
- [ ] 真实 OCR / 视觉大模型适配器（支持上传票据图片）
- [ ] 向量数据库持久化与增量索引
- [ ] 评测集：规则准确率与 RAG 召回基准
- [ ] 模型自主工具调用（Tool Calling）与多智能体编排 —— 现状核对与分阶段待办见 [技术方案文档](docs/technical-design.md) 第 11.1 节

## 说明

本项目独立编写，用于演示「LLM 抽取 + 确定性校验 + 制度 RAG + 工作流编排」的组合方式，不构成财务或税务意见。制度限额、税率集合、时效均为演示值，使用前请按实际情况调整。

## License

MIT — 见 [LICENSE](LICENSE)。
