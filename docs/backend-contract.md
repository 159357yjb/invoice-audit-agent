# 后端对接契约 v1

`web/index.html` 是一个纯前端页面，它**不绑定任何特定后端**。页面顶部的「Base URL」可以填写任意实现了本契约的服务地址，包括本机 Python 服务、部署在服务器上的 API，或你自己的 Java / Node / Go 后端。

只要后端实现下面这几个 HTTP 接口，页面就会自动从「离线预览」切换成「实时 API」，并把审核请求发到你的服务。

> 本文档与示例代码全部使用虚构的服务名、包名和字段名。**请勿在提交到本仓库的代码或文档里写入任何真实系统的地址、账号、密钥或业务字段。**

## 一、最小可用后端

只需要两个接口：

| 接口 | 作用 | 必需 |
| --- | --- | --- |
| `GET /api/health` | 健康检查 / 服务能力声明 | ✅ 必需 |
| `POST /api/audit` | 审核一张票据，返回报告 | ✅ 必需 |
| `GET /api/samples` | 页面下拉框的样本列表 | 可选 |
| `GET /api/invoices` | 后端待审单据列表（页面显示「拉取后端票据」按钮） | 可选 |
| `POST /api/reset` | 清空查重指纹，方便反复演示 | 可选 |
| `POST /api/rag/ask` | 制度问答，返回答案与引用片段 | 可选 |
| `GET /api/workflows` | 可配置流程定义列表 | 可选 |
| `POST /api/workflow/run` | 按流程审核，返回执行轨迹 | 可选 |
| `POST /api/workflow/resume` | 恢复暂停在人工复核的流程 | 可选 |
| `GET /api/workflow/runs/{run_id}` | 查询流程状态 | 可选 |
| `GET` / `POST /api/mode` | 查看 / 切换规则与 AI 抽取模式 | 可选 |

页面在 `health` 返回的 `endpoints` 里看到 `invoices` / `reset` 才会显示对应按钮，因此可选接口可以按需逐步实现。

## 二、CORS（最容易踩的坑）

页面经常是用 `file://` 双击打开的，此时 `Origin` 为 `null`；也可能由另一个端口的静态服务器托管。因为请求体是 `application/json`，浏览器会先发 `OPTIONS` 预检。后端必须：

1. 处理 `OPTIONS`，返回 `204` 或 `200`，不要要求认证；
2. 所有响应（含错误响应）带上 `Access-Control-Allow-Origin`；
3. 带上 `Access-Control-Allow-Methods: GET, POST, OPTIONS` 与 `Access-Control-Allow-Headers: Content-Type, Authorization`。

本地演示可以直接返回 `Access-Control-Allow-Origin: *`（本项目内置服务默认如此）。正式部署请改成白名单，例如启动参数 `--cors-origin https://your.example.com`。

如果页面状态显示「网络不可达或 CORS 未放行」，八成就是这两条没配好。

## 三、接口定义

### `GET /api/health`

```json
{
  "status": "ok",
  "mode": "live",
  "service": "my-invoice-service",
  "version": "1.0.0",
  "contract": "v1",
  "cors": true,
  "capabilities": ["rules", "rag", "workflow", "llm-optional"],
  "ai_mode": "rules",
  "rag": {"embedder": "local-hash", "chunks": 21},
  "workflow": {"backend": "local"},
  "endpoints": {
    "health": "GET /api/health",
    "samples": "GET /api/samples",
    "invoices": "GET /api/invoices",
    "audit": "POST /api/audit",
    "reset": "POST /api/reset"
  }
}
```

页面判定条件：`status === "ok"` **或** `mode === "live"`。其余字段用于状态栏展示，缺失时会显示默认值。

### `POST /api/audit`

请求：

```json
{
  "raw_text": "发票代码: 011002100111\n发票号码: 02400210011100000001\n...",
  "source": "normal.json",
  "invoice_id": "DEMO-001"
}
```

`raw_text` 必填；`source` 与 `invoice_id` 可选。若只传 `invoice_id`，可由后端自行查出票据文本（内置服务已支持）。

响应（标准报告）：

```json
{
  "created_at": "2026-12-05T01:00:00+00:00",
  "verdict": "reject",
  "summary": "共 8 项检查，2 项拦截，结论：拒绝报销。",
  "invoice": {
    "number": "02400210011100000002",
    "category": "meal",
    "total": 800.0,
    "extractor": "regex",
    "fingerprint": "19bb190dc2bb0f0f"
  },
  "checks": [
    {
      "rule": "duplicate",
      "title": "重复报销",
      "passed": false,
      "severity": "block",
      "message": "指纹已存在于历史票据库",
      "evidence": {}
    }
  ],
  "policy_refs": [
    {
      "clause_id": "P-001",
      "title": "餐饮报销额度",
      "body": "单人单餐业务招待费不得超过 300 元…",
      "score": 6,
      "limit": 300.0
    }
  ]
}
```

- `verdict`：`pass` / `review` / `reject`
- `severity`：`info` / `warn` / `block`
- 错误响应统一为 `{"error": "原因"}`，HTTP 用 `400` / `4xx` / `5xx`

### 字段别名（页面会自动归一化）

你的后端字段命名不必与上面完全一致，页面做了宽松适配：

| 概念 | 可接受的字段名 |
| --- | --- |
| 报告对象 | 顶层对象、`report`、`data`、`result` |
| 结论 | `verdict`、`conclusion`、`status`（`PASS`、`approved`、`REJECT`、`failed` 等也能识别） |
| 摘要 | `summary`、`message` |
| 票据 | `invoice`、`invoice_data`、`fields` |
| 发票号码 | `number`、`invoice_no`、`invoiceNo` |
| 价税合计 | `total`、`total_amount` |
| 检查列表 | `checks`、`items`、`results` |
| 检查项标题 | `title`、`rule`、`name` |
| 检查项结果 | `passed` / `ok`（布尔）、`status` / `result`（字符串）、`severity` |
| 检查项说明 | `message`、`reason`、`detail` |
| 制度条款 | `policy_refs`、`policies`、`clauses`；条目内 `body` / `text` / `content` |

这样即使你现有的后端返回的是业务系统里的字段，只要语义对得上，页面也能直接显示结论卡片、检查明细和制度条款。

### `GET /api/samples`

```json
{"samples": [{"name": "normal.json", "label": "normal", "note": "期望 PASS", "raw_text": "..."}]}
```

### `GET /api/invoices`

```json
{"invoices": [{"id": "DEMO-001", "name": "backend:normal.json", "label": "[后端] normal", "note": "", "raw_text": "..."}]}
```

页面点「拉取后端票据」后会用这份列表替换下拉框内容；选中的票据提交审核时会带上 `invoice_id`。

### `POST /api/reset`

返回 `{"status": "reset"}` 即可。

## 三·补充：AI 能力接口（v1 的可选扩展）

这些接口由本仓库的 AI 服务提供，**核心 v1 接口保持不变**。页面下方的「AI 能力演示」区域会调用它们；外部系统只实现前两个必需接口也完全能用。

### `POST /api/rag/ask`

请求 `{"question": "餐饮费超额怎么办？", "use_llm": false}`，响应：

```json
{
  "answer": "检索到以下相关条款…",
  "sources": [{"chunk_id": "expense_policy#01", "title": "expense policy", "section": "P-001 餐饮招待费额度", "text": "…", "score": 0.42}],
  "mode": "extractive",
  "embedder": "local-hash"
}
```

`sources` 是可溯源的原文片段。`mode` 为 `extractive`（抽取式回答）或 `llm`（生成式回答），模型不可用会退回抽取式。默认 `local-hash` 是零依赖的词面向量；配置密钥后切到 `openai-embeddings` 才有语义检索。

### 工作流接口

| 接口 | 说明 |
| --- | --- |
| `GET /api/workflows` | 返回 `{"workflows":[{"id","name","version","nodes","entry"}]}` |
| `POST /api/workflow/run` | 请求 `{"raw_text":"…","workflow_id":"expense-review","source":"…"}` |
| `POST /api/workflow/resume` | 请求 `{"run_id":"…","decision":"approve\|reject","note":"…"}` |
| `GET /api/workflow/runs/{run_id}` | 查询某次流程状态 |

`run` 的响应含 `run_id`、`status`（`completed` / `paused`）、`verdict`、`trace`（逐节点的 label、type、status、duration_ms、summary、detail）、`rag_hits`、`explanation` 和 `receipt`。`status == "paused"` 表示停在人工复核节点，用 `resume` 继续。

流程定义放在 `data/workflows/*.json`，节点类型有 `extract`、`rules`、`decide`、`rag`、`explain`、`condition`、`human_review`、`callback`。新增节点类型只需在 `WorkflowEngine.handlers` 注册一个处理函数。

工作流返回体新增两个可观测字段：`engine` 取 `local` / `langgraph`，`checkpoint` 在 LangGraph 模式下返回 `{"thread_id": "...", "next": [...]}`。环境变量 `INVOICE_WORKFLOW_BACKEND=langgraph` 只替换编排运行时，不改变 JSON 流程、规则结论或回写契约。

### `GET` / `POST /api/mode`

`GET` 返回 `{"use_llm":false,"ai_mode":"rules","rag_embedder":"local-hash","rag_chunks":21,"business_sink":"mock-business"}`；`POST {"use_llm": true}` 切换抽取模式（会重建向量索引与流程引擎）。没配模型密钥时自动回退到正则，报告里标注 `regex-fallback`。

### 业务系统回写

工作流最后一个 `callback` 节点把结论 POST 到环境变量 `INVOICE_BUSINESS_CALLBACK_URL`。不配置时用内存 sink；换成真实系统只需实现 `POST /api/callback`，形状见 [`adapters/README.md`](../adapters/README.md)。Java / Activiti 侧的接法见 [`docs/activiti-integration.md`](activiti-integration.md)。

## 四、用 curl 自测

```bash
curl http://127.0.0.1:8000/api/health

curl -i -X OPTIONS http://127.0.0.1:8000/api/audit \
  -H "Origin: null" \
  -H "Access-Control-Request-Method: POST" \
  -H "Access-Control-Request-Headers: content-type"

curl -X POST http://127.0.0.1:8000/api/audit \
  -H "Content-Type: application/json" \
  -d '{"raw_text": "发票代码: 011002100111\n发票号码: 02400210011100000001\n开票日期: 2026-11-20\n购买方名称: 示例公司\n购买方税号: 91310000MA1FL0XY2B\n销售方名称: 示例商户\n销售方税号: 91310000MA1K8PQR7T\n费用类别: meal\n金额: 283.02\n税额: 16.98\n价税合计: 300.00"}'
```

## 五、SpringBoot 后端示例

下面是一份**独立虚构**的示例，可直接作为对接骨架。使用 Java 8 兼容写法，不依赖任何第三方库（除 Spring Web）。把 `audit()` 里的 TODO 换成你自己的抽取与规则实现即可。

```java
package com.example.demo.invoice;

import org.springframework.web.bind.annotation.CrossOrigin;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api")
@CrossOrigin(
    origins = "*",
    allowedHeaders = "*",
    methods = {RequestMethod.GET, RequestMethod.POST, RequestMethod.OPTIONS}
)
public class InvoiceAuditController {

    @GetMapping("/health")
    public Map<String, Object> health() {
        Map<String, Object> body = new HashMap<>();
        body.put("status", "ok");
        body.put("mode", "live");
        body.put("service", "my-invoice-service");
        body.put("version", "1.0.0");
        body.put("contract", "v1");
        body.put("cors", true);

        Map<String, String> endpoints = new HashMap<>();
        endpoints.put("health", "GET /api/health");
        endpoints.put("audit", "POST /api/audit");
        endpoints.put("invoices", "GET /api/invoices");
        body.put("endpoints", endpoints);
        return body;
    }

    @PostMapping("/audit")
    public Map<String, Object> audit(@RequestBody Map<String, Object> request) {
        String rawText = String.valueOf(request.getOrDefault("raw_text", ""));
        if (rawText.trim().isEmpty()) {
            Map<String, Object> error = new HashMap<>();
            error.put("error", "raw_text is required");
            return error; // 建议改用 ResponseEntity 返回 400
        }

        // TODO: 在这里接入你自己的字段抽取、规则校验、查重与制度检索
        Map<String, Object> invoice = new HashMap<>();
        invoice.put("number", "02400210011100000001");
        invoice.put("category", "meal");
        invoice.put("total", 300.00);
        invoice.put("extractor", "my-extractor");

        Map<String, Object> check = new HashMap<>();
        check.put("rule", "required_fields");
        check.put("title", "必填字段");
        check.put("passed", true);
        check.put("severity", "info");
        check.put("message", "关键字段齐全");
        List<Map<String, Object>> checks = new ArrayList<>();
        checks.add(check);

        Map<String, Object> report = new HashMap<>();
        report.put("verdict", "pass");
        report.put("summary", "演示响应：1 项检查全部通过。");
        report.put("invoice", invoice);
        report.put("checks", checks);
        report.put("policy_refs", new ArrayList<>());
        return report;
    }

    @GetMapping("/invoices")
    public Map<String, Object> invoices() {
        Map<String, Object> item = new HashMap<>();
        item.put("id", "DEMO-001");
        item.put("name", "backend:demo.json");
        item.put("label", "[后端] 示例票据");
        item.put("note", "来自业务系统的待审单据");
        item.put("raw_text", "发票代码: 011002100111\n发票号码: 02400210011100000001");
        List<Map<String, Object>> list = new ArrayList<>();
        list.add(item);
        Map<String, Object> body = new HashMap<>();
        body.put("invoices", list);
        return body;
    }
}
```

`@CrossOrigin` 处理了预检与响应头。若用 Spring Security，记得让 `OPTIONS /api/**` 免认证，否则浏览器预检会被拦截。

## 六、连接步骤

1. 启动后端（本项目内置服务：`python -m invoice_audit.cli --serve --port 8000`）。
2. 打开 `web/index.html`（双击静态文件或访问后端托管的页面都可以）。
3. 在「Base URL」填入后端根地址，例如 `http://127.0.0.1:8000` 或 `https://your.example.com/invoice-api`（末尾不要带 `/api`）。
4. 点「连接」。状态灯变绿、右上角显示「实时 API」即连上；地址会记在浏览器本地，下次自动重试。
5. 编辑票据文本 → 「开始审核」，请求会 POST 到你的后端。

## 七、排错

| 现象 | 原因与处理 |
| --- | --- |
| 一直显示「离线预览」 | 后端没启动，或 Base URL 填错；点「连接」看具体报错 |
| 「网络不可达或 CORS 未放行」 | 没实现 `OPTIONS` 预检、响应缺 CORS 头，或端口/协议不对 |
| 「健康检查返回 HTTP 404」 | 地址带了 `/api` 后缀，或接口路径不是 `/api/health` |
| 页面能连、点审核报错 | 后端返回不是 JSON，或字段名不在别名表内；用 curl 直接看响应 |
| 浏览器控制台提示 Mixed Content | 页面由 HTTPS 托管时请求了 HTTP 后端；给后端加 HTTPS |
| 结论一直显示「转人工复核」 | `verdict` 值无法识别，请改用 `pass` / `review` / `reject` |

## 八、安全提醒

内置演示服务只绑定回环地址、**没有认证、没有限流**，仅供本地开发。若要把自己的后端暴露到网络，请自行加上认证、访问控制、日志脱敏和速率限制；不要在返回体里带上真实客户信息或密钥。

## 九、Java 网关与 Vue 前端（本地三端形态）

仓库内的 `java/` 与 `web/vue/` 提供一套本地三端部署：Vue 页面由 Java 托管，浏览器只调同源 `/api/*`，Java 用 `RestTemplate` 转发到 Python AI 服务。Python 侧接口、字段与结论口径**完全没有改动**。

### 9.1 网关接口（在契约 v1 之上的业务收口）

| Java 接口 | 方法 | 转发到 Python | 说明 |
| --- | --- | --- | --- |
| `/api/health` | GET | `/api/health` | 聚合 Java 自身信息、AI 服务状态、调用链路与受保护端点清单 |
| `/api/dashboard` | GET | `/api/health` + `/api/samples` | 工作台 KPI，只做聚合，不预生成审核结论 |
| `/api/invoices` | GET | `/api/samples` + `/api/invoices` | 合并内置样本与业务系统待审单据 |
| `/api/audit` | POST | `/api/audit` | 单票审核；下游不可用时降级为 `review` |
| `/api/rag/ask` | POST | `/api/rag/ask` | 制度问答，返回答案与引用片段 |
| `/api/workflows` | GET | `/api/workflows` | 流程定义清单 |
| `/api/workflow/run` | POST | `/api/workflow/run` | 执行流程，返回 `run_id` / `trace` / `verdict` |
| `/api/workflow/resume` | POST | `/api/workflow/resume` | 人工复核恢复 |
| `/api/workflow/runs/{runId}` | GET | `/api/workflow/runs/{runId}` | 查询流程实例 |

**不对外暴露** `POST /api/reset`（清空内存状态）与 `POST /api/mode`（切换 AI 模式）：这两个是管理端点，只能由运维在 Python 服务侧直接调用。这是「浏览器不直连 Python」原则的具体落地。

### 9.2 统一返回体

Java 把 Python 的裸 JSON 包成企业常见的信封结构：

```json
{
  "code": 200,
  "msg": "ok",
  "data": { "...": "原始响应原样放在这里" },
  "requestId": "a1b2c3d4",
  "degraded": false
}
```

- `requestId` 由网关生成（或沿用请求头 `X-Request-Id`），并以同一值透传给 Python，便于跨语言串联日志。
- AI 服务不可用时 `code` 仍为 200，但 `degraded=true`、`msg` 说明原因；`/api/audit` 的 `data` 为固定的 `verdict=review` 降级报告，绝不伪造 `pass` / `reject`。
- 非审核类接口调用失败时 HTTP 状态仍为 200，但响应体 `code=502`、`degraded=true`，前端按信封统一解析并显示明确错误，而不是空白页。

### 9.3 超时与降级

`gateway.ai.connect-timeout-ms`（默认 3000）与 `gateway.ai.read-timeout-ms`（默认 30000）分别控制连接与读取超时；LLM 抽取可能较慢，读取超时需留足余量。连接失败、读超时、非 2xx 响应统一包装为下游不可用，审核类接口降级为人工复核，其余接口返回 502。

### 9.4 启动

```bash
python -m invoice_audit.cli --serve --port 8000
mvn -f java/pom.xml -DskipTests package
java -jar java/target/invoice-audit-gateway-0.1.0.jar
```

浏览器访问 `http://127.0.0.1:8080`。`AI_SERVICE_BASE_URL` 可覆盖下游地址。Vue 运行时已随仓库 vendored，不需要 Node 或 npm install。
