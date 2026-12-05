# 接入 Activiti 审批流（真实系统侧说明）

这份文档描述**业务系统那一侧**怎么把 AI 审核挂进现有审批流。示例代码使用虚构包名、字段名和服务名，与任何真实项目无关。

> 本文档里的 Java 代码属于你的业务系统，**不要提交到 `invoice-audit-agent` 这个公开仓库**。AI 服务保持独立，两边只通过 HTTP 契约通信。

## 一、边界怎么划

AI 服务是一个独立进程，负责：字段抽取、8 条规则、制度文档 RAG、可配置工作流与审核说明。
业务系统负责：单据数据、审批人、流程流转、权限和最终付款。

**人工复核只放在一处**。推荐把复核留在 Activiti 的 `userTask`，AI 服务用不设人工节点的 `quick-review` 流程，一次调用直接返回结论：

| 方案 | AI 侧流程 | 人工复核在哪 | 适用 |
| --- | --- | --- | --- |
| A（推荐） | `quick-review` | Activiti `userTask` | 已有成熟审批流，只想加一个自动审核节点 |
| B | `expense-review` | AI 服务内部暂停，等业务系统调 `resume` | AI 服务自成系统、业务系统只收最终结果 |

方案 B 会在两边都产生「等待」状态，除非确实需要 AI 服务独立留痕，否则不建议。

## 二、方案 A：一个 ServiceTask 加一个网关

BPMN 片段（可直接贴进流程设计器生成的 XML）：

```xml
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"
             xmlns:activiti="http://activiti.org/bpmn"
             xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
             targetNamespace="http://example.com/demo">
  <process id="expenseApproval" name="示例报销审批" isExecutable="true">
    <startEvent id="start" />
    <sequenceFlow sourceRef="start" targetRef="aiReview" />

    <serviceTask id="aiReview" name="AI 票据审核"
                 activiti:class="com.example.demo.invoice.AiReviewDelegate" />
    <sequenceFlow sourceRef="aiReview" targetRef="verdictGateway" />

    <exclusiveGateway id="verdictGateway" name="按审核结论分支" />
    <sequenceFlow sourceRef="verdictGateway" targetRef="paymentTask">
      <conditionExpression xsi:type="tFormalExpression">${auditVerdict == 'pass'}</conditionExpression>
    </sequenceFlow>
    <sequenceFlow sourceRef="verdictGateway" targetRef="manualReview">
      <conditionExpression xsi:type="tFormalExpression">${auditVerdict == 'review'}</conditionExpression>
    </sequenceFlow>
    <sequenceFlow sourceRef="verdictGateway" targetRef="rejectEnd">
      <conditionExpression xsi:type="tFormalExpression">${auditVerdict == 'reject'}</conditionExpression>
    </sequenceFlow>

    <userTask id="manualReview" name="人工复核" activiti:assignee="${reviewer}" />
    <sequenceFlow sourceRef="manualReview" targetRef="approveEnd" />
    <serviceTask id="paymentTask" name="进入付款" activiti:class="com.example.demo.invoice.PaymentDelegate" />
    <sequenceFlow sourceRef="paymentTask" targetRef="approveEnd" />

    <endEvent id="approveEnd" />
    <endEvent id="rejectEnd" />
  </process>
</definitions>
```

## 三、JavaDelegate 示例

Java 8 / SpringBoot 2.x 兼容写法，只用 `RestTemplate`，不引入额外依赖。
地址从环境变量读，避免把部署信息写死在代码里。

```java
package com.example.demo.invoice;

import org.activiti.engine.delegate.DelegateExecution;
import org.activiti.engine.delegate.JavaDelegate;
import org.springframework.web.client.RestTemplate;

import java.util.HashMap;
import java.util.Map;

public class AiReviewDelegate implements JavaDelegate {

    private final RestTemplate restTemplate = new RestTemplate();

    @Override
    public void execute(DelegateExecution execution) {
        String baseUrl = System.getenv().getOrDefault(
            "AI_SERVICE_BASE_URL", "http://127.0.0.1:8000");

        Map<String, Object> request = new HashMap<>();
        request.put("workflow_id", "quick-review");
        request.put("raw_text", String.valueOf(execution.getVariable("invoiceText")));
        request.put("invoice_id", String.valueOf(execution.getVariable("billId")));
        request.put("source", "activiti");

        Map<String, Object> result;
        try {
            @SuppressWarnings("unchecked")
            Map<String, Object> response = restTemplate.postForObject(
                baseUrl + "/api/workflow/run", request, Map.class);
            result = response;
        } catch (Exception ex) {
            // AI 服务不可用时不要卡死审批流，统一转人工
            execution.setVariable("auditVerdict", "review");
            execution.setVariable("auditExplanation", "AI 服务不可用，已转人工复核");
            return;
        }

        if (result == null) {
            execution.setVariable("auditVerdict", "review");
            return;
        }
        execution.setVariable("auditVerdict", String.valueOf(result.getOrDefault("verdict", "review")));
        execution.setVariable("auditRunId", result.get("run_id"));
        execution.setVariable("auditExplanation", result.get("explanation"));
        execution.setVariable("auditTrace", result.get("trace"));
    }
}
```

要点：

- **降级**：AI 服务超时或异常时把 `auditVerdict` 设为 `review`，让流程落到人工节点，不阻断业务。
- **变量**：`trace`、`rag_hits`、`explanation` 可以存进流程变量或审批记录，供审计页面展示。
- **幂等**：给 `ServiceTask` 加重试策略时，建议带同一个 `invoice_id`，AI 侧查重规则会识别重复提交。

## 四、方案 B：使用 AI 侧的人工复核节点

若选用 `expense-review` 流程，`POST /api/workflow/run` 返回 `status: "paused"` 与 `run_id`。审批人填完意见后，业务系统调用：

```bash
curl -X POST http://127.0.0.1:8000/api/workflow/resume \
  -H "Content-Type: application/json" \
  -d '{"run_id":"<run_id>","decision":"approve","note":"已核实票据"}'
```

`decision` 只能是 `approve` 或 `reject`，恢复后流程继续走到 `callback` 节点回写结果。期间可用 `GET /api/workflow/runs/{run_id}` 查询状态。

## 五、结论回写

AI 服务最后一个 `callback` 节点会 POST 到 `INVOICE_BUSINESS_CALLBACK_URL`：

```json
{
  "run_id": "…",
  "verdict": "pass",
  "invoice_number": "…",
  "explanation": "…",
  "chunks": ["expense_policy#01", "expense_policy#04"]
}
```

业务系统侧只需提供一个接收接口，返回 `{"status":"accepted"}` 即可；形状见 [`adapters/README.md`](../adapters/README.md)。本地开发可用 `python adapters/mock_business_system.py` 起一个合成数据的替身。

也可以不启用回写，完全依赖 `ServiceTask` 的同步返回值——两种方式二选一，避免重复落库。

## 六、上线前检查

| 项 | 建议 |
| --- | --- |
| 网络 | AI 服务只放在内网，不暴露公网；给调用方加认证或网关白名单 |
| 超时 | `RestTemplate` 设置连接与读取超时，并配置降级为 `review` |
| 模型密钥 | 只放环境变量，不写进配置文件或代码仓库 |
| CORS | 服务间调用不涉及浏览器，生产可用 `--cors-origin` 收紧 |
| 数据 | 传给 AI 服务的单据字段先脱敏；不要把真实客户名称写进开源仓库 |
| 审计 | 保存 `run_id`、`trace`、命中的文档片段，便于事后追溯结论 |

## 七、合规提醒

本开源仓库**不包含**任何真实业务系统的代码、表结构、接口地址、账号或客户数据。接入代码留在业务系统内部，只依赖 [REST 契约 v1](backend-contract.md)；提交前请确认没有把内部信息带进公开仓库。
