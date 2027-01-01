package com.example.audit.delegate;

import org.activiti.engine.delegate.DelegateExecution;
import org.activiti.engine.delegate.JavaDelegate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import java.sql.Timestamp;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import com.fasterxml.jackson.databind.ObjectMapper;

public class RecordResultDelegate implements JavaDelegate {

    private static final Logger log = LoggerFactory.getLogger(RecordResultDelegate.class);

    /** 含人工终审字段的完整写入。 */
    private static final String INSERT_WITH_HUMAN =
            "INSERT INTO ai_audit_result " +
                    "(result_id, bill_id, instance_id, business_key, verdict, summary, report_json, " +
                    " human_decision, human_note, human_assignee, human_time) " +
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)";

    /** 未执行 003 增量脚本的环境回退写入：不阻断流程，人工字段留空。 */
    private static final String INSERT_LEGACY =
            "INSERT INTO ai_audit_result " +
                    "(result_id, bill_id, instance_id, business_key, verdict, summary, report_json) " +
                    "VALUES (?, ?, ?, ?, ?, ?, ?)";

    private final JdbcTemplate jdbcTemplate;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public RecordResultDelegate() {
        String url = System.getenv().getOrDefault(
                "ACTIVITY_DB_URL",
                "jdbc:mysql://127.0.0.1:3306/invoice_audit?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Shanghai&characterEncoding=utf8");
        DriverManagerDataSource dataSource = new DriverManagerDataSource(url);
        dataSource.setDriverClassName("com.mysql.cj.jdbc.Driver");
        dataSource.setUsername(System.getenv().getOrDefault("MYSQL_USER", "root"));
        dataSource.setPassword(System.getenv().getOrDefault("MYSQL_PASSWORD", ""));
        this.jdbcTemplate = new JdbcTemplate(dataSource);
    }

    @Override
    public void execute(DelegateExecution execution) {
        // 人工阶段以 decision 变量为准；老流程（AI 直接记录节点）没有该变量，继续按 auditVerdict 落库。
        String humanDecision = s(execution.getVariable("decision")).trim();
        boolean humanStage = "approve".equals(humanDecision) || "reject".equals(humanDecision);

        String verdict;
        if ("approve".equals(humanDecision)) {
            verdict = "pass";
        } else if ("reject".equals(humanDecision)) {
            verdict = "reject";
        } else {
            verdict = s(execution.getVariable("auditVerdict"));
        }

        String note = humanStage ? s(execution.getVariable("note")) : "";
        // 人工驳回的 reject_reason 必须写人工意见，不能沿用 AI summary。
        String rejectReason = humanStage
                ? (note.trim().isEmpty() ? "人工驳回（未填写意见）" : note)
                : s(execution.getVariable("auditSummary"));
        String humanAssignee = humanStage ? resolveAssignee(execution) : null;
        Timestamp humanTime = humanStage ? new Timestamp(System.currentTimeMillis()) : null;

        String resultId = UUID.randomUUID().toString();
        String billId = saveBill(execution);

        insertAuditResult(execution, resultId, billId, verdict,
                humanStage ? humanDecision : null, note, humanAssignee, humanTime);
        updateBillStatus(execution, billId, verdict, rejectReason);

        execution.setVariable("finalVerdict", verdict);
        if (humanStage) {
            execution.setVariable("humanDecision", humanDecision);
            execution.setVariable("humanNote", note);
            execution.setVariable("humanAssignee", humanAssignee);
        }
    }

    /** 落库容错：人工字段缺失或表结构未升级时回退旧写入，任何异常都不阻断流程。 */
    private void insertAuditResult(DelegateExecution execution, String resultId, String billId,
                                   String verdict, String humanDecision, String humanNote,
                                   String humanAssignee, Timestamp humanTime) {
        String instanceId = s(execution.getProcessInstanceId());
        String businessKey = s(execution.getProcessInstanceBusinessKey());
        String summary = s(execution.getVariable("auditSummary"));
        String reportJson = s(execution.getVariable("auditReportJson"));
        try {
            jdbcTemplate.update(INSERT_WITH_HUMAN,
                    resultId, billId, instanceId, businessKey, verdict, summary, reportJson,
                    humanDecision, nullIfEmpty(humanNote), nullIfEmpty(humanAssignee), humanTime);
        } catch (Exception withHuman) {
            try {
                jdbcTemplate.update(INSERT_LEGACY,
                        resultId, billId, instanceId, businessKey, verdict, summary, reportJson);
            } catch (Exception legacy) {
                log.warn("ai_audit_result 落库失败（含回退），流程继续执行: {}", legacy.getMessage());
            }
        }
    }

    /** 审核结束后同步业务单据状态：pass/rejected 为终态，review 保持待复核。 */
    private void updateBillStatus(DelegateExecution execution, String billId, String verdict, String rejectReason) {
        if (billId == null || billId.isEmpty()) return;
        try {
            if ("pass".equals(verdict)) {
                jdbcTemplate.update(
                        "UPDATE invoice_bill SET bill_status='pass', reject_reason=NULL, rejected_at=NULL, " +
                                "last_instance_id=? WHERE bill_id=?",
                        execution.getProcessInstanceId(), billId);
            } else if ("reject".equals(verdict)) {
                jdbcTemplate.update(
                        "UPDATE invoice_bill SET bill_status='rejected', reject_reason=?, rejected_at=NOW(), " +
                                "last_instance_id=? WHERE bill_id=?",
                        rejectReason, execution.getProcessInstanceId(), billId);
            } else {
                jdbcTemplate.update(
                        "UPDATE invoice_bill SET bill_status='review', last_instance_id=? WHERE bill_id=?",
                        execution.getProcessInstanceId(), billId);
            }
        } catch (Exception ex) {
            log.warn("invoice_bill 状态回写失败，流程继续执行: {}", ex.getMessage());
        }
    }

    /** 人工处理人优先取实际办理人（历史任务实例），失败则回退到送审时传入的 reviewer 变量。
     *  三级审批下，取「最后一个完成的人工 userTask」的 assignee，即最终拍板的那一级审批人。 */
    private String resolveAssignee(DelegateExecution execution) {
        // 优先读 complete() 写入的 finalAssignee（当前级实际审批人），最准确、无时序依赖。
        String finalAssignee = s(execution.getVariable("finalAssignee")).trim();
        if (!finalAssignee.isEmpty()) {
            return finalAssignee;
        }
        try {
            List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                    "SELECT assignee_ FROM act_hi_taskinst WHERE proc_inst_id_=? " +
                            "AND assignee_ IS NOT NULL AND end_time_ IS NOT NULL " +
                            "ORDER BY end_time_ DESC LIMIT 1",
                    execution.getProcessInstanceId());
            if (!rows.isEmpty() && rows.get(0).get("assignee_") != null) {
                return s(rows.get(0).get("assignee_"));
            }
        } catch (Exception ignored) {
            // 历史表不可用时回退流程变量
        }
        String reviewer = s(execution.getVariable("reviewer")).trim();
        return reviewer.isEmpty() ? "reviewer" : reviewer;
    }

    /** 从 auditReportJson 的 invoice 对象抽出结构化字段写入 invoice_bill，返回 bill_id。
     *  若流程带有已存在的 billId（手工新增的单据），则更新该行而非重复插入，形成
     *  「新增单据 → 送审 → 结果回写同一条单据」闭环。解析失败不阻断审核落库，回退为 bill_id=null。 */
    private String saveBill(DelegateExecution execution) {
        Object report = execution.getVariable("auditReportJson");
        if (report == null) {
            return null;
        }
        try {
            Map<?, ?> reportMap = objectMapper.readValue(String.valueOf(report), Map.class);
            Object invoiceObj = reportMap.get("invoice");
            if (!(invoiceObj instanceof Map)) {
                return null;
            }
            Map<?, ?> inv = (Map<?, ?>) invoiceObj;

            // 手工新增单据：流程变量 billId 已在 invoice_bill 中存在 → UPDATE，保持一条记录。
            // AI 抽取不到某字段时（如非数字票号无法匹配正则）返回空串，此时保留手工录入值，避免覆盖有效数据。
            String existingBillId = s(execution.getVariable("billId"));
            if (!existingBillId.isEmpty() && billExists(existingBillId)) {
                List<Map<String, Object>> existing = jdbcTemplate.queryForList(
                        "SELECT invoice_code, invoice_number, issue_date, seller, seller_tax_id, " +
                                " buyer, buyer_tax_id, category, department, amount, tax, total FROM invoice_bill WHERE bill_id=?",
                        existingBillId);
                Map<String, Object> cur = existing.isEmpty() ? new java.util.HashMap<String, Object>() : existing.get(0);
                String deptFromAiOrVar = nonEmpty(s(inv.get("department")), s(execution.getVariable("department")));
                jdbcTemplate.update(
                        "UPDATE invoice_bill SET invoice_code=?, invoice_number=?, issue_date=?, seller=?, " +
                                " seller_tax_id=?, buyer=?, buyer_tax_id=?, category=?, department=?, " +
                                "amount=?, tax=?, total=?, " +
                                " extractor=?, fingerprint=? WHERE bill_id=?",
                        nonEmpty(s(inv.get("code")), s(cur.get("invoice_code"))),
                        nonEmpty(s(inv.get("number")), s(cur.get("invoice_number"))),
                        nonEmpty(s(inv.get("issue_date")), s(cur.get("issue_date"))),
                        nonEmpty(s(inv.get("seller")), s(cur.get("seller"))),
                        nonEmpty(s(inv.get("seller_tax_id")), s(cur.get("seller_tax_id"))),
                        nonEmpty(s(inv.get("buyer")), s(cur.get("buyer"))),
                        nonEmpty(s(inv.get("buyer_tax_id")), s(cur.get("buyer_tax_id"))),
                        nonEmpty(s(inv.get("category")), s(cur.get("category"))),
                        nonEmpty(deptFromAiOrVar, s(cur.get("department"))),
                        positive(d(inv.get("amount")), cur.get("amount")),
                        nonNegative(d(inv.get("tax")), cur.get("tax")),
                        positive(d(inv.get("total")), cur.get("total")),
                        nonEmpty(s(inv.get("extractor")), s(cur.get("extractor"))),
                        nonEmpty(s(inv.get("fingerprint")), s(cur.get("fingerprint"))),
                        existingBillId);
                return existingBillId;
            }

            String billId = "bill-" + UUID.randomUUID().toString().replace("-", "").substring(0, 20);
            jdbcTemplate.update(
                    "INSERT INTO invoice_bill " +
                            "(bill_id, invoice_code, invoice_number, issue_date, seller, seller_tax_id, " +
                            " buyer, buyer_tax_id, category, department, amount, tax, total, source, extractor, fingerprint) " +
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    billId,
                    s(inv.get("code")), s(inv.get("number")), s(inv.get("issue_date")),
                    s(inv.get("seller")), s(inv.get("seller_tax_id")),
                    s(inv.get("buyer")), s(inv.get("buyer_tax_id")), s(inv.get("category")),
                    nonEmpty(s(inv.get("department")), s(execution.getVariable("department"))),
                    d(inv.get("amount")), d(inv.get("tax")), d(inv.get("total")),
                    s(inv.get("source")), s(inv.get("extractor")), s(inv.get("fingerprint")));
            return billId;
        } catch (Exception ignored) {
            return null;
        }
    }

    private boolean billExists(String billId) {
        Integer count = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM invoice_bill WHERE bill_id=?", Integer.class, billId);
        return count != null && count > 0;
    }

    private static String s(Object v) {
        return v == null ? "" : String.valueOf(v);
    }

    private static String nullIfEmpty(String v) {
        return v == null || v.trim().isEmpty() ? null : v;
    }

    private static Double d(Object v) {
        if (v instanceof Number) {
            return ((Number) v).doubleValue();
        }
        if (v != null) {
            try {
                return Double.valueOf(String.valueOf(v));
            } catch (NumberFormatException ignored) {
                return 0.0;
            }
        }
        return 0.0;
    }

    /** AI 抽取值为空时回退到旧值，避免覆盖手工录入的有效字段。 */
    private static String nonEmpty(String ai, String fallback) {
        return ai == null || ai.trim().isEmpty() ? (fallback == null ? "" : fallback) : ai;
    }

    private static Double positive(Double ai, Object fallback) {
        if (ai != null && ai > 0) return ai;
        return d(fallback);
    }

    private static Double nonNegative(Double ai, Object fallback) {
        double fb = d(fallback);
        // AI 抽取为 0 而旧值非 0：多半是没抽到，保留旧值；其余情况用 AI 值。
        if (ai != null && ai > 0) return ai;
        if (ai != null && ai == 0 && fb > 0) return fb;
        return ai != null ? ai : fb;
    }
}
