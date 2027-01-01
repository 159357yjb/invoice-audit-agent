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
import org.springframework.jdbc.core.RowMapper;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

@RestController
@RequestMapping("/api/approval")
public class ApprovalController {

    /** 兜底规则保留优先级：不可删除、不可停用、不可由其它规则占用。 */
    private static final int FALLBACK_PRIORITY = -999;
    private static final Set<String> ASSIGNEE_ROLES = new HashSet<String>(
            Arrays.asList("manager", "finance", "cashier", "admin"));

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
        Map<String, Object> billRow = null;
        if (billId != null && !billId.isEmpty()) {
            try {
                List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                        "SELECT invoice_code, invoice_number, issue_date, seller, seller_tax_id, " +
                                "buyer, buyer_tax_id, category, amount, tax, total, department FROM invoice_bill WHERE bill_id=?",
                        billId);
                if (!rows.isEmpty()) {
                    billRow = rows.get(0);
                    putIfPresent(variables, "code", billRow.get("invoice_code"));
                    putIfPresent(variables, "number", billRow.get("invoice_number"));
                    putIfPresent(variables, "issue_date", billRow.get("issue_date"));
                    putIfPresent(variables, "seller", billRow.get("seller"));
                    putIfPresent(variables, "seller_tax_id", billRow.get("seller_tax_id"));
                    putIfPresent(variables, "buyer", billRow.get("buyer"));
                    putIfPresent(variables, "buyer_tax_id", billRow.get("buyer_tax_id"));
                    putIfPresent(variables, "category", billRow.get("category"));
                    putIfPresent(variables, "amount", billRow.get("amount"));
                    putIfPresent(variables, "tax", billRow.get("tax"));
                    putIfPresent(variables, "total", billRow.get("total"));
                    putIfPresent(variables, "department", billRow.get("department"));
                }
            } catch (Exception ignored) {
                // 查库失败不影响送审：AI 仍按 raw_text 正则抽取
            }
        }

        // 三级审批人指派：按 (category, department, amount) 匹配 approval_rule 规则表，
        // 算出 manager/finance/cashier 三级 assignee 写入流程变量；未命中走兜底规则。
        String category = str(variables.get("category"));
        String department = str(variables.get("department"));
        double amount = dbl(variables.get("amount"));
        Object matchedRuleId = assignApprovers(variables, category, department, amount);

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
        data.put("approvers", approversOf(variables));
        data.put("matched_rule_id", matchedRuleId == null ? "" : matchedRuleId);
        return ApiResult.ok(data, "approval-start").toMap();
    }

    /**
     * 三级审批人指派：从 approval_rule 匹配一条规则，把 manager/finance/cashier 三级
     * 命中语义：WHERE enabled=1 ORDER BY priority DESC，逐条判断后取第一条命中（非「金额区间优先」）。
     * category/department 空串=通配；min_amount/max_amount 为 NULL=无界且含边界；
     * 命中规则的三个 assignee 写入流程变量供 BPMN ${...Assignee} 使用，无命中时回退 manager/finance/cashier。
     */
    private Object assignApprovers(Map<String, Object> variables, String category, String department, double amount) {
        Map<String, Object> matched = null;
        try {
            List<Map<String, Object>> rules = jdbcTemplate.queryForList(
                    "SELECT rule_id, manager_assignee, finance_assignee, cashier_assignee, category, department, " +
                            "min_amount, max_amount, priority FROM approval_rule WHERE enabled=1 ORDER BY priority DESC");
            for (Map<String, Object> rule : rules) {
                String rCat = str(rule.get("category"));
                String rDept = str(rule.get("department"));
                Object minObj = rule.get("min_amount");
                Object maxObj = rule.get("max_amount");
                double min = minObj == null ? Double.NEGATIVE_INFINITY : ((Number) minObj).doubleValue();
                double max = maxObj == null ? Double.POSITIVE_INFINITY : ((Number) maxObj).doubleValue();
                // 金额区间必须命中
                if (amount < min || amount > max) continue;
                // 类别/部门为空表示通配，否则需精确匹配
                if (!rCat.isEmpty() && !rCat.equals(category)) continue;
                if (!rDept.isEmpty() && !rDept.equals(department)) continue;
                matched = rule;
                break;
            }
        } catch (Exception ignored) {
            // 规则表不存在或查询失败：走内置默认值，不阻断送审
        }
        String manager = matched != null ? str(matched.get("manager_assignee")) : "manager";
        String finance = matched != null ? str(matched.get("finance_assignee")) : "finance";
        String cashier = matched != null ? str(matched.get("cashier_assignee")) : "cashier";
        variables.put("managerAssignee", manager.isEmpty() ? "manager" : manager);
        variables.put("financeAssignee", finance.isEmpty() ? "finance" : finance);
        variables.put("cashierAssignee", cashier.isEmpty() ? "cashier" : cashier);
        return matched == null ? null : matched.get("rule_id");
    }

    private Map<String, Object> approversOf(Map<String, Object> variables) {
        Map<String, Object> approvers = new LinkedHashMap<>();
        approvers.put("manager", variables.get("managerAssignee"));
        approvers.put("finance", variables.get("financeAssignee"));
        approvers.put("cashier", variables.get("cashierAssignee"));
        return approvers;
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

    /**
     * 审批人规则列表：供前端展示「哪类单据、什么金额、哪个部门 → 三级审批人是谁」。
     * 表不存在时返回空列表，不报错。
     */
    @GetMapping("/rules")
    public Map<String, Object> rules() {
        List<Map<String, Object>> items = new ArrayList<>();
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT rule_id, rule_name, category, department, min_amount, max_amount, " +
                            "manager_assignee, finance_assignee, cashier_assignee, enabled, priority " +
                            "FROM approval_rule ORDER BY priority DESC, rule_id ASC");
            for (Map<String, Object> row : rows) {
                items.add(publicRule(row));
            }
        } catch (Exception ignored) {
            // approval_rule 表不存在：返回空列表
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("rules", items);
        data.put("departments", collectDepartments(items));
        return ApiResult.ok(data, "approval-rules").toMap();
    }

    /** 部门候选值：department 表（若存在）+ approval_rule.department 去重，过滤空值。 */
    private List<String> collectDepartments(List<Map<String, Object>> rules) {
        Set<String> names = new LinkedHashSet<String>();
        for (Map<String, Object> rule : rules) {
            String d = str(rule.get("department"));
            if (!d.isEmpty()) names.add(d);
        }
        // department 表可能未建，或列名不同；逐个尝试，任何异常都忽略，不阻断规则列表
        String[] columns = {"department", "name", "department_name"};
        for (String column : columns) {
            try {
                List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                        "SELECT " + column + " AS department FROM department");
                for (Map<String, Object> row : rows) {
                    String d = str(row.get("department"));
                    if (!d.isEmpty()) names.add(d);
                }
                break;
            } catch (Exception ignored) {
                // 表不存在或列名不匹配：尝试下一个候选列
            }
        }
        List<String> departments = new ArrayList<String>(names);
        Collections.sort(departments);
        return departments;
    }

    /** 规则统一出参（GET rules 与新增/编辑回显共用）。 */
    private static Map<String, Object> publicRule(Map<String, Object> row) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("rule_id", row.get("rule_id"));
        item.put("rule_name", nullToEmpty(row.get("rule_name")));
        item.put("category", nullToEmpty(row.get("category")));
        item.put("department", nullToEmpty(row.get("department")));
        item.put("min_amount", row.get("min_amount"));
        item.put("max_amount", row.get("max_amount"));
        item.put("manager_assignee", nullToEmpty(row.get("manager_assignee")));
        item.put("finance_assignee", nullToEmpty(row.get("finance_assignee")));
        item.put("cashier_assignee", nullToEmpty(row.get("cashier_assignee")));
        item.put("enabled", toInt(row.get("enabled")));
        item.put("priority", row.get("priority"));
        return item;
    }

    /** 仅管理员可写审批规则；校验失败直接返回 ApiResult.error 信封。 */
    private static Map<String, Object> requireAdmin(
            Map<String, String> currentUser, String requestId) {
        if (currentUser == null || !"admin".equals(str(currentUser.get("role")))) {
            return ApiResult.error("无权限：仅管理员可编辑审批规则", requestId).toMap();
        }
        return null;
    }

    /** 新增审批规则（POST 风格，避开 CORS 仅允许 GET/POST/OPTIONS 的限制）。 */
    @PostMapping("/rules")
    public Map<String, Object> createRule(
            @RequestBody(required = false) Map<String, Object> body,
            @RequestAttribute(value = "currentUser", required = false) Map<String, String> currentUser) {
        Map<String, Object> denied = requireAdmin(currentUser, "approval-rule-create");
        if (denied != null) return denied;
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : new LinkedHashMap<>(body);
        if (!payload.containsKey("priority")) payload.put("priority", 0);
        if (!payload.containsKey("enabled")) payload.put("enabled", 1);
        Map<String, Object> normalized = new LinkedHashMap<>();
        String err = normalizeRule(payload, normalized);
        if (err != null) return ApiResult.error(err, "approval-rule-create").toMap();
        if (toInt(normalized.get("priority")) == FALLBACK_PRIORITY) {
            return ApiResult.error("禁止将规则优先级设为 -999（兜底规则保留值）", "approval-rule-create").toMap();
        }
        try {
            jdbcTemplate.update(
                    "INSERT INTO approval_rule (rule_name, category, department, min_amount, max_amount, " +
                            "manager_assignee, finance_assignee, cashier_assignee, enabled, priority) " +
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    normalized.get("rule_name"), normalized.get("category"), normalized.get("department"),
                    normalized.get("min_amount"), normalized.get("max_amount"),
                    normalized.get("manager_assignee"), normalized.get("finance_assignee"),
                    normalized.get("cashier_assignee"), normalized.get("enabled"), normalized.get("priority"));
            Number id = jdbcTemplate.queryForObject("SELECT LAST_INSERT_ID()", Number.class);
            normalized.put("rule_id", id == null ? null : id.longValue());
            return ApiResult.ok(normalized, "approval-rule-create").toMap();
        } catch (Exception ex) {
            return ApiResult.error("新增审批规则失败：" + ex.getMessage(), "approval-rule-create").toMap();
        }
    }

    /** 编辑审批规则：支持部分字段更新（未传字段沿用原值）。 */
    @PostMapping("/rules/{ruleId}/update")
    public Map<String, Object> updateRule(
            @PathVariable long ruleId,
            @RequestBody(required = false) Map<String, Object> body,
            @RequestAttribute(value = "currentUser", required = false) Map<String, String> currentUser) {
        Map<String, Object> denied = requireAdmin(currentUser, "approval-rule-update");
        if (denied != null) return denied;
        Map<String, Object> existing = findRule(ruleId);
        if (existing == null) return ApiResult.error("规则不存在：" + ruleId, "approval-rule-update").toMap();
        Map<String, Object> merged = new LinkedHashMap<>(existing);
        if (body != null) merged.putAll(body);
        Map<String, Object> normalized = new LinkedHashMap<>();
        String err = normalizeRule(merged, normalized);
        if (err != null) return ApiResult.error(err, "approval-rule-update").toMap();
        int oldPriority = toInt(existing.get("priority"));
        int newPriority = toInt(normalized.get("priority"));
        if (oldPriority == FALLBACK_PRIORITY) {
            if (newPriority != FALLBACK_PRIORITY) {
                return ApiResult.error("兜底规则的 priority 不可修改", "approval-rule-update").toMap();
            }
        } else if (newPriority == FALLBACK_PRIORITY) {
            return ApiResult.error("禁止将规则 priority 改成 -999", "approval-rule-update").toMap();
        }
        int oldEnabled = toInt(existing.get("enabled"));
        int newEnabled = toInt(normalized.get("enabled"));
        if (oldEnabled == 1 && newEnabled == 0 && enabledRuleCount() <= 1) {
            return ApiResult.error("不能停用最后一条启用规则", "approval-rule-update").toMap();
        }
        try {
            jdbcTemplate.update(
                    "UPDATE approval_rule SET rule_name=?, category=?, department=?, min_amount=?, max_amount=?, " +
                            "manager_assignee=?, finance_assignee=?, cashier_assignee=?, enabled=?, priority=? " +
                            "WHERE rule_id=?",
                    normalized.get("rule_name"), normalized.get("category"), normalized.get("department"),
                    normalized.get("min_amount"), normalized.get("max_amount"),
                    normalized.get("manager_assignee"), normalized.get("finance_assignee"),
                    normalized.get("cashier_assignee"), normalized.get("enabled"),
                    normalized.get("priority"), ruleId);
            normalized.put("rule_id", ruleId);
            return ApiResult.ok(normalized, "approval-rule-update").toMap();
        } catch (Exception ex) {
            return ApiResult.error("编辑审批规则失败：" + ex.getMessage(), "approval-rule-update").toMap();
        }
    }

    /** 删除审批规则：兜底规则与最后一条启用规则不可删除。 */
    @PostMapping("/rules/{ruleId}/delete")
    public Map<String, Object> deleteRule(
            @PathVariable long ruleId,
            @RequestAttribute(value = "currentUser", required = false) Map<String, String> currentUser) {
        Map<String, Object> denied = requireAdmin(currentUser, "approval-rule-delete");
        if (denied != null) return denied;
        Map<String, Object> existing = findRule(ruleId);
        if (existing == null) return ApiResult.error("规则不存在：" + ruleId, "approval-rule-delete").toMap();
        if (toInt(existing.get("priority")) == FALLBACK_PRIORITY) {
            return ApiResult.error("兜底规则不可删除", "approval-rule-delete").toMap();
        }
        if (toInt(existing.get("enabled")) == 1 && enabledRuleCount() <= 1) {
            return ApiResult.error("不能删除最后一条启用规则", "approval-rule-delete").toMap();
        }
        try {
            jdbcTemplate.update("DELETE FROM approval_rule WHERE rule_id=?", ruleId);
            Map<String, Object> data = new LinkedHashMap<>();
            data.put("rule_id", ruleId);
            return ApiResult.ok(data, "approval-rule-delete").toMap();
        } catch (Exception ex) {
            return ApiResult.error("删除审批规则失败：" + ex.getMessage(), "approval-rule-delete").toMap();
        }
    }

    /** 启停审批规则：body 可传 enabled=0/1 指定目标状态，否则按当前状态翻转。 */
    @PostMapping("/rules/{ruleId}/toggle")
    public Map<String, Object> toggleRule(
            @PathVariable long ruleId,
            @RequestBody(required = false) Map<String, Object> body,
            @RequestAttribute(value = "currentUser", required = false) Map<String, String> currentUser) {
        Map<String, Object> denied = requireAdmin(currentUser, "approval-rule-toggle");
        if (denied != null) return denied;
        Map<String, Object> existing = findRule(ruleId);
        if (existing == null) return ApiResult.error("规则不存在：" + ruleId, "approval-rule-toggle").toMap();
        int currentEnabled = toInt(existing.get("enabled"));
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : body;
        int targetEnabled;
        if (payload.containsKey("enabled")) {
            Integer parsed = parseEnabled(payload.get("enabled"));
            if (parsed == null) return ApiResult.error("enabled 必须为 0 或 1", "approval-rule-toggle").toMap();
            targetEnabled = parsed;
        } else {
            targetEnabled = currentEnabled == 1 ? 0 : 1;
        }
        if (toInt(existing.get("priority")) == FALLBACK_PRIORITY && targetEnabled == 0) {
            return ApiResult.error("兜底规则不可停用", "approval-rule-toggle").toMap();
        }
        if (targetEnabled == 0 && currentEnabled == 1 && enabledRuleCount() <= 1) {
            return ApiResult.error("不能停用最后一条启用规则", "approval-rule-toggle").toMap();
        }
        try {
            jdbcTemplate.update("UPDATE approval_rule SET enabled=? WHERE rule_id=?", targetEnabled, ruleId);
            Map<String, Object> data = new LinkedHashMap<>();
            data.put("rule_id", ruleId);
            data.put("enabled", targetEnabled);
            return ApiResult.ok(data, "approval-rule-toggle").toMap();
        } catch (Exception ex) {
            return ApiResult.error("启停审批规则失败：" + ex.getMessage(), "approval-rule-toggle").toMap();
        }
    }

    private Map<String, Object> findRule(long ruleId) {
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT rule_id, rule_name, category, department, min_amount, max_amount, " +
                            "manager_assignee, finance_assignee, cashier_assignee, enabled, priority " +
                            "FROM approval_rule WHERE rule_id=?", ruleId);
            return rows.isEmpty() ? null : rows.get(0);
        } catch (Exception ignored) {
            return null;
        }
    }

    private int enabledRuleCount() {
        Number count = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM approval_rule WHERE enabled=1", Number.class);
        return count == null ? 0 : count.intValue();
    }

    /**
     * 规则字段校验与归一化：空串金额归一化为 null（绝不写成 0，否则上限 0 会拒绝所有正金额）；
     * category/department 空串或 null 表示通配；priority 限整数 -9999~9999；enabled 限 0/1。
     * 返回 null 表示校验通过，否则返回中文错误提示。
     */
    private static String normalizeRule(Map<String, Object> payload, Map<String, Object> out) {
        String ruleName = str(payload.get("rule_name"));
        if (ruleName.isEmpty()) return "规则名称不能为空";
        out.put("rule_name", ruleName);
        out.put("category", str(payload.get("category")));
        out.put("department", str(payload.get("department")));

        String manager = str(payload.get("manager_assignee"));
        String finance = str(payload.get("finance_assignee"));
        String cashier = str(payload.get("cashier_assignee"));
        if (manager.isEmpty() || finance.isEmpty() || cashier.isEmpty()) {
            return "部门经理、财务、出纳三级审批人均不能为空";
        }
        if (!ASSIGNEE_ROLES.contains(manager) || !ASSIGNEE_ROLES.contains(finance)
                || !ASSIGNEE_ROLES.contains(cashier)) {
            return "三级审批人必须属于 manager/finance/cashier/admin";
        }
        out.put("manager_assignee", manager);
        out.put("finance_assignee", finance);
        out.put("cashier_assignee", cashier);

        Double min;
        Double max;
        try {
            min = parseAmount(payload.get("min_amount"));
            max = parseAmount(payload.get("max_amount"));
        } catch (IllegalArgumentException ex) {
            return ex.getMessage();
        }
        if (min != null && max != null && min > max) {
            return "min_amount 不能大于 max_amount";
        }
        out.put("min_amount", min);
        out.put("max_amount", max);

        Integer priority = parsePriority(payload.get("priority"));
        if (priority == null || priority < -9999 || priority > 9999) {
            return "priority 必须为 -9999~9999 的整数";
        }
        out.put("priority", priority);

        Integer enabled = parseEnabled(payload.get("enabled"));
        if (enabled == null) return "enabled 必须为 0 或 1";
        out.put("enabled", enabled);
        return null;
    }

    /** 金额解析："" / null / 空白 → null（无界），其它非法值抛异常。 */
    private static Double parseAmount(Object value) {
        if (value == null) return null;
        String s = String.valueOf(value).trim();
        if (s.isEmpty()) return null;
        try {
            return Double.valueOf(s);
        } catch (NumberFormatException ex) {
            throw new IllegalArgumentException("金额格式非法：" + s);
        }
    }

    private static Integer parsePriority(Object value) {
        if (value == null) return null;
        if (value instanceof Number) {
            double d = ((Number) value).doubleValue();
            if (d != Math.rint(d)) return null;
            return (int) d;
        }
        String s = String.valueOf(value).trim();
        if (s.isEmpty()) return null;
        try {
            return new BigDecimal(s).intValueExact();
        } catch (Exception ignored) {
            return null;
        }
    }

    private static Integer parseEnabled(Object value) {
        if (value == null) return null;
        if (value instanceof Boolean) return ((Boolean) value) ? 1 : 0;
        String s = String.valueOf(value).trim();
        if ("0".equals(s)) return 0;
        if ("1".equals(s)) return 1;
        return null;
    }

    private static int toInt(Object value) {
        if (value instanceof Boolean) return ((Boolean) value) ? 1 : 0;
        if (value instanceof Number) return ((Number) value).intValue();
        if (value != null) {
            String s = String.valueOf(value).trim();
            if ("true".equalsIgnoreCase(s)) return 1;
            if ("false".equalsIgnoreCase(s)) return 0;
            try { return Integer.parseInt(s); }
            catch (NumberFormatException ignored) { return 0; }
        }
        return 0;
    }

    /**
     * 逐级审批记录（单据详情用）：从 approval_step 读取该单据的全部审批留痕，
     * 关联 sys_user 补全审核人显示名与角色，供详情页展示
     * 「哪一级、谁审的、通过还是驳回、意见、时间」。
     * 支持按 billId（含 business_key）或 instanceId 查询，两者都不传则返回空列表。
     */
    @GetMapping("/steps")
    public Map<String, Object> steps(
            @RequestParam(required = false, defaultValue = "") String billId,
            @RequestParam(required = false, defaultValue = "") String instanceId) {
        List<Map<String, Object>> items = new ArrayList<>();
        try {
            StringBuilder sql = new StringBuilder(
                    "SELECT s.step_id, s.instance_id, s.business_key, s.bill_id, s.step_order, s.step_name, " +
                            "s.task_def_key, s.assignee, s.decision, s.note, s.created_at, " +
                            "u.display_name AS assignee_name, u.role AS assignee_role " +
                            "FROM approval_step s LEFT JOIN sys_user u ON s.assignee = u.username WHERE 1=1");
            List<Object> args = new ArrayList<Object>();
            if (billId != null && !billId.trim().isEmpty()) {
                sql.append(" AND (s.bill_id = ? OR s.business_key = ?)");
                args.add(billId.trim());
                args.add(billId.trim());
            }
            if (instanceId != null && !instanceId.trim().isEmpty()) {
                sql.append(" AND s.instance_id = ?");
                args.add(instanceId.trim());
            }
            sql.append(" ORDER BY s.step_order ASC, s.step_id ASC");
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(sql.toString(), args.toArray());
            for (Map<String, Object> row : rows) {
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("step_id", row.get("step_id"));
                item.put("instance_id", nullToEmpty(row.get("instance_id")));
                item.put("business_key", nullToEmpty(row.get("business_key")));
                item.put("bill_id", nullToEmpty(row.get("bill_id")));
                item.put("step_order", row.get("step_order"));
                item.put("step_name", nullToEmpty(row.get("step_name")));
                item.put("task_def_key", nullToEmpty(row.get("task_def_key")));
                item.put("assignee", nullToEmpty(row.get("assignee")));
                item.put("assignee_name", nullToEmpty(row.get("assignee_name")));
                item.put("assignee_role", nullToEmpty(row.get("assignee_role")));
                item.put("decision", nullToEmpty(row.get("decision")));
                item.put("note", nullToEmpty(row.get("note")));
                item.put("created_at", row.get("created_at") == null ? "" : String.valueOf(row.get("created_at")));
                items.add(item);
            }
        } catch (Exception ignored) {
            // approval_step 表不存在或查询失败：返回空列表，不阻断详情页
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("steps", items);
        return ApiResult.ok(data, "approval-steps").toMap();
    }

    @GetMapping("/tasks")
    public Map<String, Object> tasks(@RequestAttribute(value = "currentUser", required = false) Map<String, String> currentUser) {
        List<Map<String, Object>> items = new ArrayList<>();
        // 按角色隔离待办：admin 看全部；其余角色只看 assignee == 自己角色的待办。
        // 审批人指派时 approval_rule 里的 manager/finance/cashier 存的就是角色名，
        // 与 sys_user.role 对应，故用 assignee == role 匹配。
        String role = currentUser == null ? "" : nullToEmpty(currentUser.get("role"));
        org.activiti.engine.task.TaskQuery query = taskService.createTaskQuery().orderByTaskCreateTime().desc();
        if (!"admin".equals(role) && !role.isEmpty()) {
            // assignee 存的就是角色名（manager/finance/cashier），与登录账号 username 一致，
            // 精确匹配当前角色对应的待办。
            query = query.taskAssignee(role);
        }
        for (Task task : query.list()) {
            String defKey = task.getTaskDefinitionKey() == null ? "" : task.getTaskDefinitionKey();
            Integer stepOrder = stepOrderOf(defKey);
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("task_id", task.getId());
            item.put("instance_id", task.getProcessInstanceId());
            item.put("name", task.getName());
            item.put("assignee", task.getAssignee());
            item.put("created_at", task.getCreateTime());
            // 权威审批级别字段：替代前端用任务名正则猜测审批级别
            item.put("step_order", stepOrder);
            item.put("task_def_key", defKey);
            item.put("is_final", "cashierReview".equals(defKey));
            item.put("level_label", stepOrder == null ? "" : "第 " + stepOrder + "/3 级");
            enrichTask(item, task.getProcessInstanceId());
            items.add(item);
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("tasks", items);
        data.put("viewer", currentUser == null ? null : currentUser.get("username"));
        data.put("viewer_role", role);
        return ApiResult.ok(data, "approval-tasks").toMap();
    }

    /** BPMN 任务定义键 → 审批级别；旧流程或未知定义返回 null，安全降级。 */
    private static Integer stepOrderOf(String defKey) {
        if ("managerReview".equals(defKey)) return 1;
        if ("financeReview".equals(defKey)) return 2;
        if ("cashierReview".equals(defKey)) return 3;
        return null;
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
        item.put("department", nullToEmpty(bill.get("department")));
    }

    private Map<String, Object> queryBill(String billId) {
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT bill_id, seller, category, department, amount, total FROM invoice_bill WHERE bill_id=?", billId);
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
        String note = String.valueOf(payload.getOrDefault("note", ""));

        // 记录当前级审批留痕（先于 complete，拿到 task 的 def_key 与 assignee）。
        recordApprovalStep(taskId, decision, note);

        Map<String, Object> variables = new HashMap<>();
        variables.put("decision", decision);
        variables.put("note", note);
        // 把当前级实际审批人写进流程变量，供 RecordResultDelegate 准确留痕，
        // 避免依赖 act_hi_taskinst 的 end_time 写入时序（三级审批下历史表时序可能取错）。
        try {
            Task cur = taskService.createTaskQuery().taskId(taskId).singleResult();
            if (cur != null && cur.getAssignee() != null && !cur.getAssignee().trim().isEmpty()) {
                variables.put("finalAssignee", cur.getAssignee());
            }
        } catch (Exception ignored) {
            // 拿不到 assignee 时保持原逻辑回退
        }
        taskService.complete(taskId, variables);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("task_id", taskId);
        data.put("decision", decision);
        return ApiResult.ok(data, "approval-complete").toMap();
    }

    /**
     * 逐级审批留痕：把当前任务对应的审批级别、审批人、决定、意见写入 approval_step。
     * 任务定义键 managerReview/financeReview/cashierReview 映射到第 1/2/3 级。
     * 表不存在或写入失败不阻断 complete（与 RecordResultDelegate 的容错口径一致）。
     */
    private void recordApprovalStep(String taskId, String decision, String note) {
        try {
            Task task = taskService.createTaskQuery().taskId(taskId).singleResult();
            if (task == null) return;
            String defKey = task.getTaskDefinitionKey() == null ? "" : task.getTaskDefinitionKey();
            int order;
            String stepName;
            if ("managerReview".equals(defKey)) {
                order = 1; stepName = "部门经理";
            } else if ("financeReview".equals(defKey)) {
                order = 2; stepName = "财务";
            } else if ("cashierReview".equals(defKey)) {
                order = 3; stepName = "出纳";
            } else {
                // 兼容旧版单一 manualReview 流程
                order = 1; stepName = "人工终审";
            }
            String assignee = task.getAssignee() == null ? "" : task.getAssignee();
            String instanceId = task.getProcessInstanceId() == null ? "" : task.getProcessInstanceId();
            String businessKey = businessKeyOf(instanceId);
            String billId = variableAsString(instanceId, "billId");
            jdbcTemplate.update(
                    "INSERT INTO approval_step (instance_id, business_key, bill_id, step_order, step_name, " +
                            "task_def_key, assignee, decision, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    instanceId, businessKey, billId, order, stepName, defKey, assignee, decision,
                    note == null || note.trim().isEmpty() ? "" : note);
        } catch (Exception ignored) {
            // approval_step 表未建或写入失败不影响审批完成
        }
    }

    private String businessKeyOf(String instanceId) {
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT business_key_ FROM act_ru_execution WHERE id_=? LIMIT 1", instanceId);
            if (!rows.isEmpty() && rows.get(0).get("business_key_") != null) {
                return nullToEmpty(rows.get(0).get("business_key_"));
            }
        } catch (Exception ignored) {
            // 运行时表不可用继续走历史表
        }
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT business_key_ FROM act_hi_procinst WHERE proc_inst_id_=? LIMIT 1", instanceId);
            if (!rows.isEmpty() && rows.get(0).get("business_key_") != null) {
                return nullToEmpty(rows.get(0).get("business_key_"));
            }
        } catch (Exception ignored) {
            // 历史表不可用
        }
        return "";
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
            @RequestParam(required = false, defaultValue = "") String billId,
            @RequestParam(required = false, defaultValue = "") String businessKey,
            @RequestParam(required = false, defaultValue = "") String invoiceNumber,
            @RequestParam(required = false) Double minAmount,
            @RequestParam(required = false) Double maxAmount,
            @RequestParam(required = false, defaultValue = "") String dateFrom,
            @RequestParam(required = false, defaultValue = "") String dateTo,
            @RequestParam(required = false, defaultValue = "1") int page,
            @RequestParam(required = false, defaultValue = "20") int size) {

        StringBuilder sql = new StringBuilder(
                "SELECT r.result_id, r.instance_id, r.bill_id, r.business_key, r.verdict, r.summary, r.report_json, r.created_at, "
                        + "r.human_decision, r.human_note, r.human_assignee, r.human_time, "
                        + "b.invoice_code, b.invoice_number, b.issue_date, b.seller, b.category, b.amount, b.total "
                        + "FROM ai_audit_result r LEFT JOIN invoice_bill b ON r.bill_id = b.bill_id WHERE 1=1");
        List<Object> args = new ArrayList<Object>();
        if (!verdict.isEmpty()) {
            sql.append(" AND r.verdict = ?");
            args.add(verdict);
        }
        if (!billId.isEmpty()) {
            sql.append(" AND r.bill_id = ?");
            args.add(billId);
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
        // 审批进行中时 ai_audit_result 尚未归档；仅按 billId 精确查询且无其它筛选、无归档结果时，
        // 回退读取在途流程变量中的 AI 初审结论，避免污染审核历史视图。
        boolean runtimeFallback = false;
        if (rows.isEmpty() && !billId.isEmpty()
                && verdict.isEmpty() && businessKey.isEmpty() && invoiceNumber.isEmpty()
                && minAmount == null && maxAmount == null && dateFrom.isEmpty() && dateTo.isEmpty()) {
            Map<String, Object> runtimeRow = runtimeAiRow(billId);
            if (runtimeRow != null) {
                rows.add(runtimeRow);
                runtimeFallback = true;
            }
        }
        List<Map<String, Object>> all = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> row : rows) {
            Map<String, Object> item = flatten(row);
            if (runtimeFallback) {
                item.put("source", "runtime");
                item.put("archived", false);
            }
            all.add(item);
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
        out.put("bill_id", nullToEmpty(row.get("bill_id")));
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

    /**
     * 在途 AI 初审结果行：流程尚未走到 recordPass/recordReject 时，ai_audit_result 尚无归档行，
     * 但 AiReviewDelegate 已把 auditVerdict / auditSummary / auditReportJson 写入 act_ru_variable。
     * 优先按流程变量 billId 定位实例（兼容 business_key ≠ bill_id），再按 BUSINESS_KEY_ 兜底。
     */
    private Map<String, Object> runtimeAiRow(String billId) {
        List<Map<String, Object>> insts = jdbcTemplate.queryForList(
                "SELECT v.PROC_INST_ID_ AS instance_id, p.BUSINESS_KEY_ AS business_key, p.START_TIME_ AS start_time "
                        + "FROM act_ru_variable v "
                        + "INNER JOIN act_hi_procinst p ON p.ID_ = v.PROC_INST_ID_ AND p.END_TIME_ IS NULL "
                        + "WHERE v.NAME_ = 'billId' AND v.TEXT_ = ? "
                        + "ORDER BY p.START_TIME_ DESC LIMIT 1", billId);
        if (insts.isEmpty()) {
            insts = jdbcTemplate.queryForList(
                    "SELECT p.ID_ AS instance_id, p.BUSINESS_KEY_ AS business_key, p.START_TIME_ AS start_time "
                            + "FROM act_hi_procinst p WHERE p.END_TIME_ IS NULL AND p.BUSINESS_KEY_ = ? "
                            + "ORDER BY p.START_TIME_ DESC LIMIT 1", billId);
        }
        if (insts.isEmpty()) {
            return null;
        }
        Map<String, Object> inst = insts.get(0);
        Object instanceId = inst.get("instance_id");
        List<Map<String, Object>> vars = jdbcTemplate.queryForList(
                "SELECT NAME_, TEXT_, BYTEARRAY_ID_ FROM act_ru_variable "
                        + "WHERE PROC_INST_ID_ = ? AND NAME_ IN ('auditVerdict','auditSummary','auditReportJson')",
                instanceId);
        String verdict = "";
        String summary = "";
        String reportJson = "";
        Object reportBytesId = null;
        for (Map<String, Object> v : vars) {
            String name = nullToEmpty(v.get("NAME_"));
            String text = nullToEmpty(v.get("TEXT_"));
            if ("auditVerdict".equals(name)) {
                verdict = text;
            } else if ("auditSummary".equals(name)) {
                summary = text;
            } else if ("auditReportJson".equals(name)) {
                reportJson = text;
                reportBytesId = v.get("BYTEARRAY_ID_");
            }
        }
        if (verdict.isEmpty() && reportJson.isEmpty() && reportBytesId == null) {
            return null;
        }
        if (reportJson.isEmpty() && reportBytesId instanceof Number) {
            List<byte[]> blobs = jdbcTemplate.query(
                    "SELECT BYTES_ FROM act_ge_bytearray WHERE ID_ = ?",
                    new RowMapper<byte[]>() {
                        @Override
                        public byte[] mapRow(ResultSet rs, int rowNum) throws SQLException {
                            return rs.getBytes(1);
                        }
                    }, ((Number) reportBytesId).longValue());
            if (!blobs.isEmpty() && blobs.get(0) != null) {
                reportJson = new String(blobs.get(0), StandardCharsets.UTF_8);
            }
        }
        List<Map<String, Object>> bills = jdbcTemplate.queryForList(
                "SELECT invoice_code, invoice_number, issue_date, seller, category, amount, total "
                        + "FROM invoice_bill WHERE bill_id = ?", billId);
        Map<String, Object> row = new LinkedHashMap<String, Object>();
        row.put("result_id", "");
        row.put("instance_id", instanceId);
        row.put("bill_id", billId);
        row.put("business_key", inst.get("business_key"));
        row.put("verdict", verdict.isEmpty() ? "review" : verdict);
        row.put("summary", summary);
        row.put("created_at", inst.get("start_time"));
        row.put("report_json", reportJson);
        row.put("human_decision", "");
        row.put("human_note", "");
        row.put("human_assignee", "");
        row.put("human_time", "");
        if (!bills.isEmpty()) {
            row.putAll(bills.get(0));
        }
        return row;
    }

    private static String nullToEmpty(Object value) {
        return value == null ? "" : String.valueOf(value);
    }

    private static String str(Object value) {
        return value == null ? "" : String.valueOf(value).trim();
    }

    private static double dbl(Object value) {
        if (value instanceof Number) {
            return ((Number) value).doubleValue();
        }
        if (value != null) {
            try {
                return Double.parseDouble(String.valueOf(value));
            } catch (NumberFormatException ignored) {
                return 0.0;
            }
        }
        return 0.0;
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
