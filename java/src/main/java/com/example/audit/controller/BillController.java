package com.example.audit.controller;

import com.example.audit.common.ApiResult;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 业务单据（invoice_bill）结构化录入与台账。
 * 手工录入的单据直接落库，可被 Activiti 审批流按 bill_id 引用，审核结果回写时复用同一条记录。
 */
@RestController
@RequestMapping("/api/bills")
public class BillController {

    private final JdbcTemplate jdbc;

    public BillController(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    /** 新增结构化业务单据。fingerprint 口径与 Python Invoice.fingerprint() 一致（SHA-256 code|number 前 16 位）。 */
    @PostMapping
    public Map<String, Object> create(@RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> p = body == null ? new LinkedHashMap<String, Object>() : body;
        String number = str(p.get("invoice_number"));
        String seller = str(p.get("seller"));
        Double amount = d(p.get("amount"));
        Double total = d(p.get("total"));
        if (number.isEmpty() || seller.isEmpty() || amount == null || total == null) {
            return ApiResult.error("发票号码、销售方、金额、价税合计为必填项", "bill-create").toMap();
        }
        String code = str(p.get("invoice_code"));
        String department = str(p.get("department"));
        String billId = "bill-" + UUID.randomUUID().toString().replace("-", "").substring(0, 20);
        String fingerprint = fingerprint(code, number);
        Double tax = d0(p.get("tax"));
        jdbc.update(
                "INSERT INTO invoice_bill (bill_id, invoice_code, invoice_number, issue_date, seller, seller_tax_id, "
                        + "buyer, buyer_tax_id, category, department, amount, tax, total, source, extractor, fingerprint) "
                        + "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                billId, code, number, str(p.get("issue_date")), seller, str(p.get("seller_tax_id")),
                str(p.get("buyer")), str(p.get("buyer_tax_id")), str(p.get("category")), department,
                amount, tax, total, "manual", "form", fingerprint);

        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("bill_id", billId);
        data.put("invoice_code", code);
        data.put("invoice_number", number);
        data.put("issue_date", str(p.get("issue_date")));
        data.put("seller", seller);
        data.put("seller_tax_id", str(p.get("seller_tax_id")));
        data.put("buyer", str(p.get("buyer")));
        data.put("buyer_tax_id", str(p.get("buyer_tax_id")));
        data.put("category", str(p.get("category")));
        data.put("department", department);
        data.put("amount", amount);
        data.put("tax", tax);
        data.put("total", total);
        data.put("source", "manual");
        data.put("extractor", "form");
        data.put("fingerprint", fingerprint);
        return ApiResult.ok(data, "bill-create").toMap();
    }

    /** 更新已有业务单据（驳回后"编辑重送"用）：回写同一条 invoice_bill，重算查重指纹。 */
    @PutMapping("/{billId}")
    public Map<String, Object> update(@PathVariable String billId,
                                      @RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> p = body == null ? new LinkedHashMap<String, Object>() : body;
        String number = str(p.get("invoice_number"));
        String seller = str(p.get("seller"));
        Double amount = d(p.get("amount"));
        Double total = d(p.get("total"));
        if (number.isEmpty() || seller.isEmpty() || amount == null || total == null) {
            return ApiResult.error("发票号码、销售方、金额、价税合计为必填项", "bill-update").toMap();
        }
        Integer exists = jdbc.queryForObject("SELECT COUNT(*) FROM invoice_bill WHERE bill_id=?", Integer.class, billId);
        if (exists == null || exists == 0) {
            return ApiResult.error("单据不存在：" + billId, "bill-update").toMap();
        }
        String code = str(p.get("invoice_code"));
        String department = str(p.get("department"));
        Double tax = d0(p.get("tax"));
        String fingerprint = fingerprint(code, number);
        jdbc.update(
                "UPDATE invoice_bill SET invoice_code=?, invoice_number=?, issue_date=?, seller=?, seller_tax_id=?, "
                        + "buyer=?, buyer_tax_id=?, category=?, department=?, amount=?, tax=?, total=?, fingerprint=? WHERE bill_id=?",
                code, number, str(p.get("issue_date")), seller, str(p.get("seller_tax_id")),
                str(p.get("buyer")), str(p.get("buyer_tax_id")), str(p.get("category")), department,
                amount, tax, total, fingerprint, billId);

        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("bill_id", billId);
        data.put("invoice_code", code);
        data.put("invoice_number", number);
        data.put("issue_date", str(p.get("issue_date")));
        data.put("seller", seller);
        data.put("seller_tax_id", str(p.get("seller_tax_id")));
        data.put("buyer", str(p.get("buyer")));
        data.put("buyer_tax_id", str(p.get("buyer_tax_id")));
        data.put("category", str(p.get("category")));
        data.put("department", department);
        data.put("amount", amount);
        data.put("tax", tax);
        data.put("total", total);
        data.put("fingerprint", fingerprint);
        return ApiResult.ok(data, "bill-update").toMap();
    }

    /** 单据台账：关联 ai_audit_result 取最新审核结论。MySQL 5.6 兼容（相关子查询 + LIMIT 分页，无窗口/JSON 函数）。 */
    @GetMapping
    public Map<String, Object> list(
            @RequestParam(required = false, defaultValue = "") String keyword,
            @RequestParam(required = false, defaultValue = "") String category,
            @RequestParam(required = false, defaultValue = "") String department,
            @RequestParam(required = false, defaultValue = "") String verdict,
            @RequestParam(required = false, defaultValue = "1") int page,
            @RequestParam(required = false, defaultValue = "20") int size) {

        StringBuilder where = new StringBuilder(" WHERE 1=1");
        List<Object> args = new ArrayList<Object>();
        if (!keyword.isEmpty()) {
            where.append(" AND (b.invoice_number LIKE ? OR b.seller LIKE ? OR b.bill_id LIKE ?)");
            String kw = "%" + keyword + "%";
            args.add(kw);
            args.add(kw);
            args.add(kw);
        }
        if (!category.isEmpty()) {
            where.append(" AND b.category = ?");
            args.add(category);
        }
        if (!department.isEmpty()) {
            where.append(" AND b.department = ?");
            args.add(department);
        }
        if (!verdict.isEmpty()) {
            where.append(" AND EXISTS (SELECT 1 FROM ai_audit_result r WHERE r.bill_id=b.bill_id AND r.verdict=?)");
            args.add(verdict);
        }

        String base = "FROM invoice_bill b" + where.toString();
        Integer count = jdbc.queryForObject("SELECT COUNT(*) " + base, Integer.class, args.toArray());
        int total = count == null ? 0 : count;
        if (page < 1) page = 1;
        if (size < 1) size = 20;
        if (size > 200) size = 200;
        int from = Math.min((page - 1) * size, total);

        String sql = "SELECT b.bill_id, b.invoice_code, b.invoice_number, b.issue_date, b.seller, b.seller_tax_id, "
                + "b.buyer, b.buyer_tax_id, b.category, b.department, b.amount, b.tax, b.total, b.source, b.extractor, "
                + "b.fingerprint, b.created_at, b.bill_status, b.reject_reason, b.rejected_at, b.last_instance_id, "
                + "(SELECT r.verdict FROM ai_audit_result r WHERE r.bill_id=b.bill_id ORDER BY r.created_at DESC LIMIT 1) AS audit_verdict, "
                + "(SELECT r.business_key FROM ai_audit_result r WHERE r.bill_id=b.bill_id ORDER BY r.created_at DESC LIMIT 1) AS business_key "
                + base + " ORDER BY b.created_at DESC LIMIT " + from + "," + size;
        List<Map<String, Object>> raw = jdbc.queryForList(sql, args.toArray());
        // 归一化：Jackson 配置了 non_null，这里把可空字段补成空串，前端拿到稳定契约。
        List<Map<String, Object>> rows = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> row : raw) {
            Map<String, Object> norm = new LinkedHashMap<String, Object>(row);
            if (norm.get("audit_verdict") == null) norm.put("audit_verdict", "");
            if (norm.get("business_key") == null) norm.put("business_key", "");
            if (norm.get("reject_reason") == null) norm.put("reject_reason", "");
            if (norm.get("department") == null) norm.put("department", "");
            rows.add(norm);
        }

        Map<String, Object> stats = new LinkedHashMap<String, Object>();
        stats.put("total", total);
        Integer manual = jdbc.queryForObject("SELECT COUNT(*) FROM invoice_bill WHERE source='manual'", Integer.class);
        stats.put("manual_count", manual == null ? 0 : manual);

        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("items", rows);
        data.put("page", page);
        data.put("size", size);
        data.put("stats", stats);
        return ApiResult.ok(data, "bill-list").toMap();
    }

    private static String str(Object v) {
        return v == null ? "" : String.valueOf(v).trim();
    }

    private static Double d(Object v) {
        if (v == null || String.valueOf(v).trim().isEmpty()) return null;
        try { return Double.valueOf(String.valueOf(v).trim()); }
        catch (NumberFormatException e) { return null; }
    }

    private static Double d0(Object v) {
        Double x = d(v);
        return x == null ? 0.0 : x;
    }

    private static String fingerprint(String code, String number) {
        String basis = code + "|" + number;
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] bytes = md.digest(basis.getBytes("UTF-8"));
            StringBuilder sb = new StringBuilder();
            for (byte b : bytes) sb.append(String.format("%02x", b & 0xff));
            return sb.substring(0, 16);
        } catch (Exception e) {
            return "";
        }
    }
}
