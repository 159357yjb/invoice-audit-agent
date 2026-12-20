# 对接层：业务系统回写契约

真实业务系统**一行代码都不用搬进这个仓库**。这一层只定义 AI 服务与业务系统之间的两个接口形状；AI 服务侧不需要改动，只要对方按契约提供接口即可。

数据流：

```
业务系统取单据 → AI 服务审核（规则 + RAG + 工作流）→ 结论回写业务系统 → 进入后续审批
```

不配置回写地址时，工作流用内存 sink（`callback` 节点只记录轨迹，不对外发请求），离线也能跑通完整链路。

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

不要写入任何真实系统地址、账号、内网 IP、业务表字段或客户名称；这些配置只放在环境变量里，且不要提交 `.env`。
