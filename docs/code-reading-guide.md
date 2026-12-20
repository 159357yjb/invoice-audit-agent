# 代码阅读手册：从一次报销审核读懂整个仓库

这份手册不按“文件夹顺序”讲，而按**一次报销单实际流过的路径**讲。建议打开 IDE 后
从浏览器入口一路跟到 Python 规则，最后再回头看 LangGraph 和配置。

## 1. 先记住一张图

```text
浏览器 :8080
   │  GET /api/invoices
   │  POST /api/audit
   ▼
Vue 3 控制台（web/vue/app.js）
   │  同源 fetch，不直连 Python
   ▼
Java 网关（java/.../GatewayController.java）
   │  统一 ApiResult + X-Request-Id
   ▼
Python AI（invoice_audit/webapp.py）
   │
   ├─ AuditAgent（单票审核）
   │    ├─ extractor.py   票据文本 → Invoice
   │    ├─ rules.py       8 条确定性规则
   │    ├─ policy.py      条款与限额
   │    └─ models.py      AuditReport
   │
   └─ WorkflowEngine（完整流程）
        ├─ local       JSON next / branches
        └─ langgraph   StateGraph + 条件边 + 中断检查点
```

审查结论始终来自 `rules.py`。LangGraph 只改变“流程怎么走”，不改变“怎么判”。

## 2. 第一遍：只看一次审核的数据形状

打开 [models.py](../invoice_audit/models.py)，只理解三个类：

| 类 | 你可以把它理解成 |
| --- | --- |
| `Invoice` | 一张已经读成字段的票 |
| `CheckResult` | 一条规则的检查结果 |
| `AuditReport` | 前端最终展示的完整审核报告 |

重点看 `Invoice.from_dict()`：它只接受白名单字段。这解释了为什么模型输出不能
偷偷增加业务字段，也不能直接把 `verdict` 塞进来。

再看 [agent.py](../invoice_audit/agent.py) 的 `AuditAgent.audit()`。它的顺序只有四步：

```text
extract → rules → policy.retrieve → verdict 映射
```

这里是最短、最容易理解的一版审核链路。先把这段读懂，再看工作流会轻松很多。

## 3. 第二遍：跟一条规则

打开 [rules.py](../invoice_audit/rules.py)，以 `check_amount_consistency` 为例：

1. 输入是 `Invoice` 和共享上下文 `RuleContext`；
2. 计算 `amount + tax` 与 `total` 的差；
3. 返回 `CheckResult`，通过就是 `INFO`，未通过按严重度给 `WARN` 或 `BLOCK`。

然后看文件末尾的 `RULES` 元组和 `RuleEngine.run()`。执行顺序就是报告展示顺序。

再记住结论映射：

```text
有未通过 BLOCK → reject
没有 BLOCK，但有未通过 WARN → review
其余 → pass
```

看到任何“AI 自动判断”的说法时，回到这里核对。真正的判定入口只有这个映射。

## 4. 第三遍：从浏览器按钮追到 Python

在 [web/vue/app.js](../web/vue/app.js) 搜索 `async function auditOne`：

1. 发出 `POST /api/audit`；
2. 收到 Java 的 `data` 信封；
3. 写入 `records[item.id]`，打开发票详情抽屉。

接着打开 [GatewayController.java](../java/src/main/java/com/example/audit/controller/GatewayController.java)，
搜索 `@PostMapping("/audit")`。它只负责：

- 取 `X-Request-Id`；
- 把请求交给 `AuditService`；
- AI 不可达时改用 `fallbackAudit()`，固定返回 `review`。

最后打开 [webapp.py](../invoice_audit/webapp.py)，搜索 `if path == "/api/audit"`。
这里会补齐 `invoice_id` 对应的票据文本，再调用 `self.server.agent.audit(payload)`。

这条路径追完，你就知道一个页面按钮如何落到 Python 规则引擎。

## 5. 第四遍：理解工作流的两种引擎

打开 [workflow.py](../invoice_audit/workflow.py)，按这个顺序读：

1. `WorkflowEngine.__init__`：选择 `local` 或 `langgraph`；
2. `run()`：创建 `RunState`，再决定交给哪个执行器；
3. `_execute()`：本地引擎按 JSON 的 `next` / `branches` 走；
4. `_build_langgraph()`：把同一份 JSON 编译成图；
5. `_lg_node()`：LangGraph 节点复用同一个 `_h_xxx()`；
6. `_run_langgraph()`：带 `thread_id` 调用，并读取检查点；
7. `_resume_langgraph()`：从 `interrupt()` 暂停处恢复人工复核。

要区分两件事：

- `data/workflows/expense-review.json` 是**业务流程图**；
- LangGraph 是执行这张图的**运行时**。

这就是为什么引入 LangGraph 不需要复制规则，也不需要另一套回写逻辑。

## 6. 第五遍：RAG 只看一条检索线

打开 [rag.py](../invoice_audit/rag.py)，先忽略 `langgraph` 段落，只看：

```text
split_document → LocalEmbedder.embed → VectorStore.search → RAGEngine.answer
```

`LocalEmbedder` 是词频哈希，不是真语义模型。配置远程 embedding 后才可能看到
`openai-embeddings`；远程失败会标记 `local-fallback`。

启用 `INVOICE_RAG_BACKEND=langgraph` 时，再看 `build_rag_graph()`：它用
`retrieve → generate / no_hit` 状态图替换同一段检索生成流程，外部接口字段不变。

## 7. 环境变量怎么选

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `INVOICE_WORKFLOW_BACKEND` | `local` | `local` 或 `langgraph` |
| `INVOICE_RAG_BACKEND` | `local` | `local` 或 `langgraph` |
| `INVOICE_DEFAULT_AI_MODE` | 空 | `1` 启动即 AI 抽取 |
| `INVOICE_BUSINESS_CALLBACK_URL` | 空（内存 sink） | 配置后回写真实业务系统接收接口 |

最小启动命令：

```powershell
$env:INVOICE_WORKFLOW_BACKEND = "langgraph"
python -m invoice_audit.cli --serve --port 8000
```

打开 `http://127.0.0.1:8000/api/health`，看：

```json
{
  "workflow": {"backend": "langgraph"},
  "rag": {"embedder": "local-hash", "chunks": 21}
}
```

如果 `workflow.backend` 仍是 `local`，通常是环境变量没有在启动前设置，或进程没有重启。

## 8. 看懂一次真实运行的返回体

`POST /api/workflow/run` 的返回体里，先看四个字段：

| 字段 | 含义 |
| --- | --- |
| `status` | `completed` / `paused` / `running` |
| `verdict` | 规则算出的 `pass` / `review` / `reject` |
| `engine` | 本次实际使用的 `local` / `langgraph` |
| `checkpoint` | LangGraph 的 `thread_id` 和下一步节点 |

`trace` 是节点执行轨迹。`paused` 表示停在人工复核，必须调用
`POST /api/workflow/resume`，传 `approve` 或 `reject` 才能继续。

## 9. 排障顺序

页面报错时不要从框架开始查，按下面顺序看：

1. 浏览器 Network：请求是否到达 Java 的 `/api/*`；
2. Java 控制台：是否出现 AI 服务不可达；
3. `GET /api/health`：Python 是否启动、`workflow.backend` 是否正确；
4. 单据返回体：`extractor` 是 `llm` 还是 `regex-fallback`；
5. `trace`：失败发生在 `extract`、`rules`、`rag` 还是 `callback`；
6. 回写失败看 `receipt.status`，它不会把已完成的审核改成失败。

如果回调目标未启动，`receipt` 会是 `failed`，但审核结论仍然有效，这是刻意的降级设计。

## 10. 最推荐的两个练习

### 练习一：改一条规则的严重度

在 `rules.py` 找到 `check_issue_date` 的超期分支，把 `Severity.WARN` 临时改成
`Severity.BLOCK`，然后运行：

```powershell
python -m invoice_audit.cli --input data/samples/stale_date.json --format json
```

观察结论从 `review` 变为 `reject`，再改回来。这个练习能让你彻底分清
“规则检查结果”和“最终结论”。

### 练习二：比较两个编排引擎

依次用 `local` 和 `langgraph` 启动服务，审核同一张 `normal.json`，比较：

- `verdict` 是否相同；
- `trace` 节点顺序是否相同；
- `engine` 和 `checkpoint` 有什么不同。

两条结论相同说明业务实现只有一套；检查点不同说明编排后端确实换了。

## 11. 一句话验收

当你能回答下面三个问题，就算读懂了主链路：

1. 票据文本在哪一步变成 `Invoice`？
2. 最终 `verdict` 由哪个函数映射，模型能不能改它？
3. `langgraph` 和 `local` 换的是哪一层，为什么规则不需要改？
