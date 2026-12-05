# 对接层：模拟业务系统

这个目录放的是**可以被真实系统替换掉的那一半**。目的是让 AI 服务在开发、演示和开源时，不依赖任何内网或真实数据，也能跑通完整闭环：

```
业务系统取单据 → AI 服务审核（规则 + RAG + 工作流）→ 结论回写业务系统 → 进入后续审批
```

## 本地跑通

第一个终端启动模拟业务系统：

```bash
python adapters/mock_business_system.py
# http://127.0.0.1:8100
```

第二个终端启动 AI 服务，并告诉它把结论回写到哪里：

```bash
# Linux / macOS
export INVOICE_BUSINESS_CALLBACK_URL=http://127.0.0.1:8100/api/callback
# Windows PowerShell
$env:INVOICE_BUSINESS_CALLBACK_URL="http://127.0.0.1:8100/api/callback"

python -m invoice_audit.cli --serve --port 8000
```

然后在页面点「跑工作流」，最后到 `http://127.0.0.1:8100/api/records` 就能看到回写记录。`GET /api/invoices` 返回的是 `data/samples/` 里的合成单据，全部虚构。

模拟系统提供三个接口：`GET /api/health`、`GET /api/invoices`、`POST /api/callback`、`GET /api/records`。

## 换成真实系统

AI 服务侧**一行代码都不用改**，只要真实系统提供同样形状的两个接口：

| 接口 | 返回 / 接收 | 用途 |
| --- | --- | --- |
| `GET /api/invoices` | `{"invoices": [{"id", "name", "label", "note", "raw_text", "status"}]}` | 拉取待审单据 |
| `POST /api/callback` | 接收 `{"run_id", "verdict", "invoice_number", "explanation", "chunks"}`，返回 `{"status":"accepted"}` | 接收审核结论 |

设置 `INVOICE_BUSINESS_CALLBACK_URL` 后，工作流最后 `callback` 节点会走 `HTTPBusinessSink` 发 POST；不设置时用内存 sink，方便离线演示。回写失败会记录在轨迹里，不会让整条流程崩掉。

字段名不同也没关系：在真实系统侧加一层 DTO 映射即可，不要把内部表结构或字段命名写进这个仓库。

## 与审批流的关系

真实系统里，AI 服务通常是审批流中的一个自动节点：

1. 流程发起后，`ServiceTask` 把单据文本 POST 给 AI 服务的 `POST /api/workflow/run`；
2. AI 服务返回 `verdict`、`trace`、`rag_hits` 和 `run_id`；
3. `pass` 直接放行，`reject` 退回提交人，`review` 停在人工审批节点；
4. 审批人填完意见，调用 `POST /api/workflow/resume`（或直接把结果写回流程变量）继续流转。

具体的 Java 侧写法见 [`docs/activiti-integration.md`](../docs/activiti-integration.md)。

## 合规提醒

本目录所有地址都是回环地址、所有单据都是合成数据。**提交到公开仓库前，不要写入任何真实系统地址、账号、内网 IP、业务表字段或客户名称**；这些配置只放在环境变量里，且不要提交 `.env`。
