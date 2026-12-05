# invoice-audit-agent

用 LLM + 规则引擎自动审核报销发票的轻量 Agent：从票据文本抽取结构化字段，校验金额、税率、时效、税号与重复报销，再结合报销制度知识库给出**可解释**的审核报告。

项目关注的是一个通用的业财痛点：财务人员需要在大量票据中反复核对字段、查重和比对制度条文。这里把它拆成一条可插拔的流水线，方便替换成自己的 OCR、视觉大模型或向量数据库。

> 本仓库所有发票样本、公司名称、税号、报销制度条文均为**虚构的合成数据**，不涉及任何真实主体或业务系统。

## 为什么值得单独做一个项目

- **不是又一个聊天机器人**：LLM 只负责「非结构化文本 → 结构化字段」，判定逻辑交给确定性规则，结果可复现、可测试、可审计。
- **制度可追溯**：每条风险都会附上命中的制度条款原文，而不是笼统地说「可能不合规」。
- **零依赖可运行**：核心链路只用 Python 标准库，克隆后不改任何配置即可跑通；接真实模型是可选增强。

## 处理链路

```
票据图片 / PDF
   ↓  (可插拔：OCR / 视觉大模型 / 直接输入文本)
原始文本 raw_text
   ↓  RegexExtractor 或 LLMExtractor
结构化 Invoice 对象
   ↓  RuleEngine：必填 / 金额 / 税率 / 时效 / 税号 / 查重 / 额度
   ↓  PolicyStore：检索命中的报销制度条款
AuditReport：pass / review / reject + 逐条依据
```

`RegexExtractor` 用于本地演示与回归测试；设置环境变量后自动切换为 `LLMExtractor`（OpenAI 兼容接口，用标准库 `urllib` 调用，不引入 SDK 依赖）。模型调用失败会自动回退到正则抽取，并在报告里标注。

## 快速开始

需要 Python 3.9+，无需安装任何第三方包。

```bash
# 单张票据
python -m invoice_audit.cli --input data/samples/normal.json

# 批量跑全部样本，输出 Markdown 报告到 reports/
python -m invoice_audit.cli --input data/samples --format md --out reports

# 输出 JSON，方便接入其他系统
python -m invoice_audit.cli --input data/samples/duplicate.json --format json

# 一键演示（依次跑 6 个样本并打印结论）
python -m invoice_audit.cli --demo

# 启动本地 Web 服务，页面可在本机或任意位置通过 Base URL 连接
python -m invoice_audit.cli --serve
```

运行测试：

```bash
python -m unittest discover -s tests -v
```

## 输出示例

```
# 票据审核报告 · REJECT

- 发票号码：02400210011100000002
- 费用类别：meal
- 价税合计：¥800.00
- 审核结论：**拒绝报销**

> 共 8 项检查，2 项拦截、0 项告警，结论：拒绝报销。

| 检查项 | 结果 | 说明 |
| --- | --- | --- |
| 必填字段 | 通过 | 关键字段齐全 |
| 金额一致性 | 通过 | 754.72 + 45.28 = 800.00 |
| 税率合理性 | 通过 | 推算税率 6.00%，落在常见税率内 |
| 开票时效 | 通过 | 开票日期 2026-11-22，未超过 90 天 |
| 纳税人识别号 | 通过 | 购销方税号格式正确 |
| 重复报销 | 拦截 | 指纹 19bb190dc2bb0f0f 已存在于历史票据库 |
| 制度额度 | 拦截 | meal 类 800.00 元超过限额 300.00 元 |
| 制度条款 | 通过 | 命中条款 P-001 餐饮报销额度 |

## 命中制度条款

- P-001 餐饮报销额度（限额 ¥300.00）：单人单餐业务招待费不得超过 300 元…
- P-005 票据合规通用要求：重复票据不予受理…
```

## Web 演示页与后端连接

`web/index.html` 是**自包含的单文件页面**：CSS、JS 和 6 个样本的真实审核结果全部内联，双击即可打开，不依赖服务、不联网。适合直接当项目展示页或截图放进 README。它有两种状态：

| 状态 | 触发条件 | 能做什么 |
| --- | --- | --- |
| 离线预览 | 没检测到后端 | 切换内置样本，查看预生成的结论卡片、检查明细与制度条款 |
| 实时 API | 连上任意实现契约 v1 的后端 | 编辑任意票据文本提交真实审核、拉取后端待审单据、重置查重库 |

### 连内置 Python 服务

```bash
python -m invoice_audit.cli --serve --port 8000
# 正式部署收紧跨域白名单：--cors-origin https://your.example.com
```

浏览器打开 `http://127.0.0.1:8000`；也可以双击 `web/index.html`，在页面顶部「Base URL」填 `http://127.0.0.1:8000` 再点「连接」。状态灯变绿、右上角显示「实时 API」即连上，地址会记在浏览器本地，下次自动重试。

### 连你自己的后端

页面**不绑定特定后端**：顶部 Base URL 可填任意地址（末尾不要带 `/api`），只要实现 [REST 契约 v1](docs/backend-contract.md) 的两个必需接口 `GET /api/health` 与 `POST /api/audit` 即可。契约文档包含完整字段、字段别名表、curl 自测命令，以及一份 **SpringBoot Controller 示例**（Java 8 兼容、虚构包名与字段）。

关键点：页面常以 `file://` 打开且请求体是 JSON，浏览器会发 CORS 预检，所以后端必须处理 `OPTIONS` 并在所有响应带上 `Access-Control-Allow-*`。内置服务默认允许 `*`，正式部署请用 `--cors-origin` 收紧。

提供的接口：`GET /api/health`、`GET /api/samples`、`GET /api/invoices`、`POST /api/audit`、`POST /api/reset`。服务用标准库 `http.server` 实现，默认只绑定 `127.0.0.1`，没有认证，**不要暴露到公网**。改动样本或制度后运行 `python web/build_page_data.py` 即可刷新页面内置的离线数据。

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

## 接自己的模型

```bash
cp .env.example .env
# 填入 INVOICE_LLM_API_KEY 等，然后用 --llm 启用
python -m invoice_audit.cli --input data/samples/normal.json --llm
```

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `INVOICE_LLM_BASE_URL` | OpenAI 兼容端点 | `https://api.openai.com/v1` |
| `INVOICE_LLM_API_KEY` | API Key | 空 |
| `INVOICE_LLM_MODEL` | 模型名 | `gpt-4o-mini` |

**不要把 `.env` 提交到仓库**，它已在 `.gitignore` 中。想接 OCR，只需实现 `BaseExtractor.extract()` 并在 `AuditAgent` 里替换，其余链路不用改。

## 目录结构

```
invoice_audit/
  models.py      数据结构：Invoice / CheckResult / AuditReport
  extractor.py   正则抽取、LLM 抽取、回退策略
  rules.py       确定性规则引擎
  policy.py      报销制度知识库与轻量检索
  agent.py       流水线编排与结论判定
  report.py      Markdown / JSON 渲染
  cli.py         命令行入口（含 --serve / --cors-origin）
  webapp.py      标准库 HTTP 服务（REST 契约 v1 + CORS 预检）
policies/        合成制度条文（Markdown，按节解析）
data/            合成票据样本与历史票据指纹库
web/             自包含交互页（可配置后端地址）+ 离线数据生成脚本
docs/            后端对接契约与 SpringBoot 示例
tests/           规则、链路与接口测试
examples/        可编程调用示例
reports/         CLI 生成的报告（默认不入库）
```

## 路线图

- [x] 零依赖可运行的核心链路
- [x] 可解释报告与制度条款引用
- [x] Web 演示界面（单文件离线预览 + 零依赖本地服务）
- [x] 页面可配置后端地址 / REST 契约 v1 / CORS 跨域
- [ ] 真实 OCR / 视觉大模型适配器
- [ ] 向量数据库检索（替换关键词检索）
- [ ] 评测集与准确率基准

## 说明

本项目是独立编写的通用示例，用于演示「LLM 抽取 + 确定性校验 + 制度检索」的组合方式，不构成财务或税务意见。制度限额、税率集合、时效均为演示值，使用前请按实际情况调整。

## License

MIT — 见 [LICENSE](LICENSE)。
