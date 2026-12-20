package com.example.audit.controller;

import com.example.audit.common.ApiResult;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.activiti.engine.HistoryService;
import org.activiti.engine.RepositoryService;
import org.activiti.engine.RuntimeService;
import org.activiti.engine.TaskService;
import org.activiti.engine.history.HistoricProcessInstance;
import org.activiti.engine.repository.ProcessDefinition;
import org.activiti.engine.runtime.ProcessInstance;
import org.activiti.engine.task.Task;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/approval")
public class ApprovalController {

    private final RuntimeService runtimeService;
    private final TaskService taskService;
    private final HistoryService historyService;
    private final RepositoryService repositoryService;
    private final JdbcTemplate jdbcTemplate;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public ApprovalController(RuntimeService runtimeService,
                              TaskService taskService,
                              HistoryService historyService,
                              RepositoryService repositoryService,
                              JdbcTemplate jdbcTemplate) {
        this.runtimeService = runtimeService;
        this.taskService = taskService;
        this.historyService = historyService;
        this.repositoryService = repositoryService;
        this.jdbcTemplate = jdbcTemplate;
    }

    @PostMapping("/start")
    public Map<String, Object> start(@RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : body;
        Map<String, Object> variables = new HashMap<>();
        variables.put("invoiceText", String.valueOf(payload.getOrDefault("raw_text", "")));
        variables.put("billId", String.valueOf(payload.getOrDefault("invoice_id", "")));
        variables.put("reviewer", String.valueOf(payload.getOrDefault("assignee", "reviewer")));

        // 手工录入单据：从 invoice_bill 取权威结构化字段，随流程传给 AI 审核。
        // Python RegexExtractor 会把 payload 顶层的非 raw_text 字段覆盖正则抽取结果，
        // 这样 7 位票号等"正则抽不到但结构是权威的"字段就不会被误判为缺失。
        String billId = String.valueOf(payload.getOrDefault("invoice_id", ""));
        if (billId != null && !billId.isEmpty()) {
            try {
                List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                        "SELECT invoice_code, invoice_number, issue_date, seller, seller_tax_id, " +
                                "buyer, buyer_tax_id, category, amount, tax, total FROM invoice_bill WHERE bill_id=?",
                        billId);
                if (!rows.isEmpty()) {
                    Map<String, Object> b = rows.get(0);
                    putIfPresent(variables, "code", b.get("invoice_code"));
                    putIfPresent(variables, "number", b.get("invoice_number"));
                    putIfPresent(variables, "issue_date", b.get("issue_date"));
                    putIfPresent(variables, "seller", b.get("seller"));
                    putIfPresent(variables, "seller_tax_id", b.get("seller_tax_id"));
                    putIfPresent(variables, "buyer", b.get("buyer"));
                    putIfPresent(variables, "buyer_tax_id", b.get("buyer_tax_id"));
                    putIfPresent(variables, "category", b.get("category"));
                    putIfPresent(variables, "amount", b.get("amount"));
                    putIfPresent(variables, "tax", b.get("tax"));
                    putIfPresent(variables, "total", b.get("total"));
                }
            } catch (Exception ignored) {
                // 查库失败不影响送审：AI 仍按 raw_text 正则抽取
            }
        }

        String businessKey = String.valueOf(payload.getOrDefault("business_key", payload.getOrDefault("invoice_id", "")));
        // 重新送审：单据进入审核中，清掉上一次的驳回标记，但保留 ai_audit_result 历史。
        if (!billId.isEmpty()) {
            try {
                jdbcTemplate.update(
                        "UPDATE invoice_bill SET bill_status='approving', reject_reason=NULL, rejected_at=NULL WHERE bill_id=?",
                        billId);
            } catch (Exception ignored) {
                // 单据可能来自粘贴文本送审，没有 invoice_bill 记录
            }
        }
        ProcessInstance instance = runtimeService.startProcessInstanceByKey("expenseApproval", businessKey, variables);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("instance_id", instance.getId());
        data.put("business_key", businessKey);
        data.put("definition_id", instance.getProcessDefinitionId());
        return ApiResult.ok(data, "approval-start").toMap();
    }

    @GetMapping("/definitions")
    public Map<String, Object> definitions() {
        List<Map<String, Object>> items = new ArrayList<>();
        for (ProcessDefinition definition : repositoryService.createProcessDefinitionQuery().latestVersion().list()) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("id", definition.getKey());
            item.put("name", definition.getName());
            item.put("version", definition.getVersion());
            item.put("definition_id", definition.getId());
            items.add(item);
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("definitions", items);
        return ApiResult.ok(data, "approval-definitions").toMap();
    }

    @GetMapping("/tasks")
    public Map<String, Object> tasks() {
        List<Map<String, Object>> items = new ArrayList<>();
        for (Task task : taskService.createTaskQuery().orderByTaskCreateTime().desc().list()) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("task_id", task.getId());
            item.put("instance_id", task.getProcessInstanceId());
            item.put("name", task.getName());
            item.put("assignee", task.getAssignee());
            item.put("created_at", task.getCreateTime());
            enrichTask(item, task.getProcessInstanceId());
            items.add(item);
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("tasks", items);
        return ApiResult.ok(data, "approval-tasks").toMap();
    }

    /**
     * 待办补强业务上下文：AI 初审结论取运行时流程变量（此时记录节点尚未执行，
     * ai_audit_result 往往还没有行），ai_audit_result / invoice_bill 作为兜底与结构化字段来源。
     * 任一查询失败只留空值，绝不阻断待办列表。
     */
    private void enrichTask(Map<String, Object> item, String instanceId) {
        if (instanceId == null || instanceId.isEmpty()) return;

        String aiVerdict = variableAsString(instanceId, "auditVerdict");
        String aiSummary = variableAsString(instanceId, "auditSummary");

        // 业务键：优先运行时执行实例，回退历史实例
        String businessKey = "";
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT business_key_ FROM act_ru_execution WHERE id_=? LIMIT 1", instanceId);
            if (!rows.isEmpty() && rows.get(0).get("business_key_") != null) {
                businessKey = nullToEmpty(rows.get(0).get("business_key_"));
            }
        } catch (Exception ignored) {
            // 流程表不可用时继续走兜底
        }
        if (businessKey.isEmpty()) {
            try {
                List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                        "SELECT business_key_ FROM act_hi_procinst WHERE proc_inst_id_=? LIMIT 1", instanceId);
                if (!rows.isEmpty() && rows.get(0).get("business_key_") != null) {
                    businessKey = nullToEmpty(rows.get(0).get("business_key_"));
                }
            } catch (Exception ignored) {
                // 历史表不可用时继续走兜底
            }
        }

        String billId = "";
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT business_key, bill_id, verdict, summary FROM ai_audit_result " +
                            "WHERE instance_id=? ORDER BY created_at DESC LIMIT 1", instanceId);
            if (!rows.isEmpty()) {
                Map<String, Object> row = rows.get(0);
                if (businessKey.isEmpty()) businessKey = nullToEmpty(row.get("business_key"));
                billId = nullToEmpty(row.get("bill_id"));
                if (aiVerdict.isEmpty()) aiVerdict = nullToEmpty(row.get("verdict"));
                if (aiSummary.isEmpty()) aiSummary = nullToEmpty(row.get("summary"));
            }
        } catch (Exception ignored) {
            // 审核结果缺失不影响待办展示
        }

        if (billId.isEmpty()) billId = variableAsString(instanceId, "billId");
        if (billId.isEmpty()) billId = businessKey;

        Map<String, Object> bill = null;
        if (!billId.isEmpty()) {
            bill = queryBill(billId);
        }
        if (bill == null && !businessKey.isEmpty() && !businessKey.equals(billId)) {
            bill = queryBill(businessKey);
        }
        if (bill == null) bill = Collections.emptyMap();

        item.put("business_key", businessKey);
        item.put("bill_id", billId);
        item.put("ai_verdict", aiVerdict);
        item.put("ai_summary", aiSummary);
        item.put("amount", toDouble(bill.get("amount")));
        item.put("total", toDouble(bill.get("total")));
        item.put("seller", nullToEmpty(bill.get("seller")));
        item.put("category", nullToEmpty(bill.get("category")));
    }

    private Map<String, Object> queryBill(String billId) {
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT bill_id, seller, category, amount, total FROM invoice_bill WHERE bill_id=?", billId);
            return rows.isEmpty() ? null : rows.get(0);
        } catch (Exception ignored) {
            return null;
        }
    }

    private String variableAsString(String instanceId, String name) {
        try {
            Object value = runtimeService.getVariable(instanceId, name);
            return value == null ? "" : String.valueOf(value);
        } catch (Exception ignored) {
            return "";
        }
    }

    @PostMapping("/tasks/{taskId}/complete")
    public Map<String, Object> complete(@PathVariable String taskId,
                                        @RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : body;
        String decision = String.valueOf(payload.getOrDefault("decision", "approve"));
        if (!"approve".equals(decision) && !"reject".equals(decision)) {
            return ApiResult.error("decision 只能是 approve 或 reject", "approval-complete").toMap();
        }
        Map<String, Object> variables = new HashMap<>();
        variables.put("decision", decision);
        variables.put("note", String.valueOf(payload.getOrDefault("note", "")));
        taskService.complete(taskId, variables);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("task_id", taskId);
        data.put("decision", decision);
        return ApiResult.ok(data, "approval-complete").toMap();
    }

    @GetMapping("/instances/{instanceId}")
    public Map<String, Object> instance(@PathVariable String instanceId) {
        HistoricProcessInstance history = historyService.createHistoricProcessInstanceQuery()
                .processInstanceId(instanceId)
                .singleResult();
        if (history == null) {
            return ApiResult.error("流程实例不存在", "approval-instance").toMap();
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("instance_id", history.getId());
        data.put("business_key", history.getBusinessKey());
        data.put("definition_id", history.getProcessDefinitionId());
        data.put("start_time", history.getStartTime());
        data.put("end_time", history.getEndTime());
        data.put("finished", history.getEndTime() != null);
        List<Map<String, Object>> auditRows = jdbcTemplate.queryForList(
                "SELECT verdict, summary FROM ai_audit_result WHERE instance_id=? ORDER BY created_at DESC LIMIT 1",
                instanceId);
        if (!auditRows.isEmpty()) {
            data.put("verdict", auditRows.get(0).get("verdict"));
            data.put("summary", auditRows.get(0).get("summary"));
        }
        return ApiResult.ok(data, "approval-instance").toMap();
    }

    /**
     * 终止孤儿流程实例（运维清理）：仅允许删除业务台账与审核记录中都不存在的运行时实例，
     * 避免误删真实在途单据。用于清理测试或异常中断留下的待审任务。
     */
    @PostMapping("/instances/{instanceId}/terminate")
    public Map<String, Object> terminate(@PathVariable String instanceId,
                                         @RequestBody(required = false) Map<String, Object> body) {
        ProcessInstance instance = runtimeService.createProcessInstanceQuery()
                .processInstanceId(instanceId).singleResult();
        if (instance == null) {
            return ApiResult.error("运行中的流程实例不存在：" + instanceId, "approval-terminate").toMap();
        }
        String businessKey = instance.getBusinessKey();
        int billCount = 0;
        int resultCount = 0;
        if (businessKey != null && !businessKey.isEmpty()) {
            Number b = jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM invoice_bill WHERE bill_id=?", Number.class, businessKey);
            billCount = b == null ? 0 : b.intValue();
            Number r = jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM ai_audit_result WHERE business_key=? OR instance_id=?",
                    Number.class, businessKey, instanceId);
            resultCount = r == null ? 0 : r.intValue();
        } else {
            Number r = jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM ai_audit_result WHERE instance_id=?", Number.class, instanceId);
            resultCount = r == null ? 0 : r.intValue();
        }
        if (billCount > 0 || resultCount > 0) {
            return ApiResult.error("该实例存在业务台账或审核记录，拒绝终止", "approval-terminate").toMap();
        }
        String reason = body == null ? "" : String.valueOf(body.getOrDefault("reason", ""));
        runtimeService.deleteProcessInstance(instanceId,
                reason.isEmpty() ? "清理无台账的孤儿流程实例" : reason);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("instance_id", instanceId);
        data.put("business_key", businessKey == null ? "" : businessKey);
        return ApiResult.ok(data, "approval-terminate").toMap();
    }

    /**
     * 审核历史列表：JOIN invoice_bill 取结构化发票字段，筛选与排序下推到 SQL。
     * report_json 仅保留 checks 明细，在 Java 侧统计检查项数量（MySQL 5.6 无 JSON 函数）。
     */
    @GetMapping("/history")
    public Map<String, Object> history(
            @RequestParam(required = false, defaultValue = "") String verdict,
            @RequestParam(required = false, defaultValue = "") String businessKey,
            @RequestParam(required = false, defaultValue = "") String invoiceNumber,
            @RequestParam(required = false) Double minAmount,
            @RequestParam(required = false) Double maxAmount,
            @RequestParam(required = false, defaultValue = "") String dateFrom,
            @RequestParam(required = false, defaultValue = "") String dateTo,
            @RequestParam(required = false, defaultValue = "1") int page,
            @RequestParam(required = false, defaultValue = "20") int size) {

        StringBuilder sql = new StringBuilder(
                "SELECT r.result_id, r.instance_id, r.business_key, r.verdict, r.summary, r.report_json, r.created_at, "
                        + "r.human_decision, r.human_note, r.human_assignee, r.human_time, "
                        + "b.invoice_code, b.invoice_number, b.issue_date, b.seller, b.category, b.amount, b.total "
                        + "FROM ai_audit_result r LEFT JOIN invoice_bill b ON r.bill_id = b.bill_id WHERE 1=1");
        List<Object> args = new ArrayList<Object>();
        if (!verdict.isEmpty()) {
            sql.append(" AND r.verdict = ?");
            args.add(verdict);
        }
        if (!businessKey.isEmpty()) {
            sql.append(" AND r.business_key LIKE ?");
            args.add("%" + businessKey + "%");
        }
        if (!invoiceNumber.isEmpty()) {
            sql.append(" AND b.invoice_number LIKE ?");
            args.add("%" + invoiceNumber + "%");
        }
        if (minAmount != null) {
            sql.append(" AND b.amount >= ?");
            args.add(minAmount);
        }
        if (maxAmount != null) {
            sql.append(" AND b.amount <= ?");
            args.add(maxAmount);
        }
        if (!dateFrom.isEmpty()) {
            sql.append(" AND b.issue_date >= ?");
            args.add(dateFrom);
        }
        if (!dateTo.isEmpty()) {
            sql.append(" AND b.issue_date <= ?");
            args.add(dateTo);
        }
        sql.append(" ORDER BY r.created_at DESC");

        List<Map<String, Object>> rows = jdbcTemplate.queryForList(sql.toString(), args.toArray());
        List<Map<String, Object>> all = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> row : rows) {
            all.add(flatten(row));
        }

        Collections.sort(all, new Comparator<Map<String, Object>>() {
            @Override
            public int compare(Map<String, Object> a, Map<String, Object> b) {
                String ta = String.valueOf(a.get("created_at"));
                String tb = String.valueOf(b.get("created_at"));
                return tb.compareTo(ta);
            }
        });

        Map<String, Integer> verdictCounts = new LinkedHashMap<String, Integer>();
        double totalAmount = 0.0;
        for (Map<String, Object> item : all) {
            String v = String.valueOf(item.get("verdict"));
            verdictCounts.put(v, verdictCounts.containsKey(v) ? verdictCounts.get(v) + 1 : 1);
            Object amt = item.get("amount");
            if (amt instanceof Number) {
                totalAmount += ((Number) amt).doubleValue();
            }
        }

        if (page < 1) {
            page = 1;
        }
        if (size < 1) {
            size = 20;
        }
        if (size > 200) {
            size = 200;
        }
        int total = all.size();
        int from = Math.min((page - 1) * size, total);
        int to = Math.min(from + size, total);

        Map<String, Object> stats = new LinkedHashMap<String, Object>();
        stats.put("total", total);
        stats.put("verdict_counts", verdictCounts);
        stats.put("total_amount", Math.round(totalAmount * 100) / 100.0);

        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("items", new ArrayList<Map<String, Object>>(all.subList(from, to)));
        data.put("page", page);
        data.put("size", size);
        data.put("stats", stats);
        return ApiResult.ok(data, "approval-history").toMap();
    }

    /** 摊平一行（已 JOIN invoice_bill）：发票字段取结构化列，report_json 仅用于 checks 统计。 */
    private Map<String, Object> flatten(Map<String, Object> row) {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("result_id", row.get("result_id"));
        out.put("instance_id", row.get("instance_id"));
        out.put("business_key", row.get("business_key"));
        out.put("verdict", row.get("verdict"));
        out.put("summary", row.get("summary"));
        out.put("created_at", row.get("created_at"));
        // 人工终审结论与意见：历史记录这四个字段为 NULL，统一返回空串，不影响前端展示
        out.put("human_decision", nullToEmpty(row.get("human_decision")));
        out.put("human_note", nullToEmpty(row.get("human_note")));
        out.put("human_assignee", nullToEmpty(row.get("human_assignee")));
        out.put("human_time", row.get("human_time") == null ? "" : row.get("human_time"));
        // 发票字段来自 invoice_bill 结构化列（JOIN 未命中时为 null → 空串/0）
        out.put("invoice_number", nullToEmpty(row.get("invoice_number")));
        out.put("invoice_code", nullToEmpty(row.get("invoice_code")));
        out.put("seller", nullToEmpty(row.get("seller")));
        out.put("category", nullToEmpty(row.get("category")));
        out.put("issue_date", nullToEmpty(row.get("issue_date")));
        out.put("amount", toDouble(row.get("amount")));
        out.put("total", toDouble(row.get("total")));
        Object report = row.get("report_json");
        // 失败明细：未通过的检查项（title/severity/message），供前端展示"失败原因"
        List<Map<String, Object>> failedChecks = new ArrayList<>();
        out.put("failed_checks", failedChecks);
        if (report == null) {
            return out;
        }
        try {
            Map<?, ?> reportMap = objectMapper.readValue(String.valueOf(report), Map.class);
            Object checksObj = reportMap.get("checks");
            if (checksObj instanceof List) {
                int blocked = 0;
                int warned = 0;
                for (Object c : (List<?>) checksObj) {
                    if (!(c instanceof Map)) {
                        continue;
                    }
                    Map<?, ?> cm = (Map<?, ?>) c;
                    Object passed = cm.get("passed");
                    Object severity = cm.get("severity");
                    if (Boolean.FALSE.equals(passed)) {
                        if ("block".equals(severity)) {
                            blocked++;
                        } else {
                            warned++;
                        }
                        Map<String, Object> f = new LinkedHashMap<>();
                        f.put("title", nullToEmpty(cm.get("title")));
                        f.put("severity", nullToEmpty(severity));
                        f.put("message", nullToEmpty(cm.get("message")));
                        failedChecks.add(f);
                    }
                }
                out.put("check_count", ((List<?>) checksObj).size());
                out.put("blocked_count", blocked);
                out.put("warned_count", warned);
            }
        } catch (Exception ignored) {
            // report_json 损坏不影响列表：保留基础字段，发票字段留空
        }
        return out;
    }

    private static String nullToEmpty(Object value) {
        return value == null ? "" : String.valueOf(value);
    }

    private static void putIfPresent(Map<String, Object> target, String key, Object value) {
        if (value != null && !"".equals(String.valueOf(value))) {
            target.put(key, value);
        }
    }

    private static Double toDouble(Object value) {
        if (value instanceof Number) {
            return ((Number) value).doubleValue();
        }
        if (value != null) {
            try {
                return Double.valueOf(String.valueOf(value));
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        return null;
    }
}
