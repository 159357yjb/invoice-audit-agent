package com.example.audit.service;

import com.example.audit.client.AiServiceClient;
import com.example.audit.common.AiServiceException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Business facade between Vue and the Python AI service.
 * It never decides pass/review/reject itself; it only maps fields, aggregates
 * status and provides a deterministic fallback when the AI service is down.
 */
@Service
public class AuditService {

    private final AiServiceClient client;
    private final ObjectMapper mapper = new ObjectMapper();

    public AuditService(AiServiceClient client) {
        this.client = client;
    }

    public Map<String, Object> health(String requestId) {
        Map<String, Object> data = new LinkedHashMap<String, Object>();
        Map<String, Object> java = new LinkedHashMap<String, Object>();
        java.put("service", "invoice-audit-gateway");
        java.put("stack", "Spring Boot 2.5.14 / Java 8");
        java.put("role", "业务网关与页面托管");
        data.put("java", java);
        data.put("chain", Arrays.asList(
                "Vue 3 前端", "Java 网关 :8080", "Python AI 服务 :8000", "LLM / Embedding"));
        data.put("protected_endpoints", Arrays.asList(
                "POST /api/reset（不对浏览器开放）", "POST /api/mode（不对浏览器开放）"));

        try {
            JsonNode ai = client.get("/api/health", requestId);
            data.put("ai", mapper.convertValue(ai, Map.class));
            data.put("ai_reachable", Boolean.TRUE);
        } catch (AiServiceException e) {
            data.put("ai", new LinkedHashMap<String, Object>());
            data.put("ai_reachable", Boolean.FALSE);
            data.put("ai_error", e.getMessage());
        }
        return data;
    }

    public Map<String, Object> dashboard(String requestId) {
        Map<String, Object> data = health(requestId);
        try {
            JsonNode samples = client.get("/api/samples", requestId);
            int count = samples.path("samples").size();
            data.put("invoice_count", count);
            data.put("pending_count", count);
        } catch (AiServiceException e) {
            data.put("invoice_count", 0);
            data.put("pending_count", 0);
            data.put("dashboard_error", e.getMessage());
        }
        data.put("session_audited", 0);
        return data;
    }

    public Map<String, Object> invoices(String requestId) {
        List<Object> items = new ArrayList<Object>();
        JsonNode samples = client.get("/api/samples", requestId);
        int seq = 0;
        for (JsonNode node : samples.path("samples")) {
            Map<String, Object> item = mapper.convertValue(node, Map.class);
            normalize(item, "内置样本", String.format("SAMPLE-%02d", ++seq));
            items.add(item);
        }
        try {
            JsonNode backend = client.get("/api/invoices", requestId);
            int offset = 0;
            for (JsonNode node : backend.path("invoices")) {
                Map<String, Object> item = mapper.convertValue(node, Map.class);
                normalize(item, "业务系统", String.format("BIZ-%02d", ++offset));
                items.add(item);
            }
        } catch (AiServiceException e) {
            // Optional business-system feed; absence must not break the ledger.
        }

        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("invoices", items);
        data.put("count", items.size());
        data.put("contract", "v1");
        return data;
    }

    /** Contract normalization: every ledger row needs a stable id, label and text. */
    private void normalize(Map<String, Object> item, String source, String fallbackId) {
        Object id = item.get("id");
        if (id == null || String.valueOf(id).trim().isEmpty()) {
            item.put("id", fallbackId);
        }
        Object label = item.get("label");
        if (label == null || String.valueOf(label).trim().isEmpty()) {
            item.put("label", item.get("name") == null ? fallbackId : String.valueOf(item.get("name")));
        }
        if (item.get("raw_text") == null) {
            item.put("raw_text", "");
        }
        item.put("source", source);
    }

    public Object audit(Map<String, Object> payload, String requestId) {
        return client.post("/api/audit", payload, requestId);
    }

    public Object ask(Map<String, Object> payload, String requestId) {
        return client.post("/api/rag/ask", payload, requestId);
    }

    public Object workflows(String requestId) {
        return client.get("/api/workflows", requestId);
    }

    public Object runWorkflow(Map<String, Object> payload, String requestId) {
        return client.post("/api/workflow/run", payload, requestId);
    }

    public Object resumeWorkflow(Map<String, Object> payload, String requestId) {
        return client.post("/api/workflow/resume", payload, requestId);
    }

    public Object workflowRun(String runId, String requestId) {
        return client.get("/api/workflow/runs/" + runId, requestId);
    }

    /** 制度文档清单（RAG 语料目录）。 */
    public Object docs(String requestId) {
        return client.get("/api/docs", requestId);
    }

    /** 读取单个制度文档全文。 */
    public Object doc(String name, String requestId) {
        return client.get("/api/docs/" + name, requestId);
    }

    /** 新建或覆盖制度文档；Python 侧落盘后立即重建向量索引。 */
    public Object saveDoc(Map<String, Object> payload, String requestId) {
        return client.post("/api/docs", payload, requestId);
    }

    /** 删除制度文档；Python 侧落盘后立即重建向量索引。 */
    public Object deleteDoc(Map<String, Object> payload, String requestId) {
        return client.post("/api/docs/delete", payload, requestId);
    }

    /** 手动触发向量索引重建（文档被外部直接改盘时使用）。 */
    public Object rebuildDocs(String requestId) {
        return client.post("/api/docs/rebuild", new LinkedHashMap<String, Object>(), requestId);
    }

    /**
     * Deterministic fallback: never invent a pass/reject conclusion when the
     * AI service is unavailable. Escalate to a human instead.
     */
    public Map<String, Object> fallbackAudit(Map<String, Object> payload) {
        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("verdict", "review");
        data.put("summary", "AI 服务暂不可用，已自动降级为「转人工复核」，未执行自动判定。");
        data.put("checks", new ArrayList<Object>());
        data.put("policy_refs", new ArrayList<Object>());
        data.put("extractor", "unavailable");
        data.put("degraded_reason", "ai-service-unavailable");
        Map<String, Object> invoice = new LinkedHashMap<String, Object>();
        Object text = payload == null ? null : payload.get("raw_text");
        invoice.put("raw_text", text == null ? "" : text);
        data.put("invoice", invoice);
        return data;
    }
}
