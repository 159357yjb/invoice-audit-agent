package com.example.audit.delegate;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.activiti.engine.delegate.DelegateExecution;
import org.activiti.engine.delegate.JavaDelegate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.web.client.RestTemplate;
import org.springframework.http.client.SimpleClientHttpRequestFactory;

import java.util.HashMap;
import java.util.Map;

public class AiReviewDelegate implements JavaDelegate {

    private static final Logger log = LoggerFactory.getLogger(AiReviewDelegate.class);
    private final ObjectMapper mapper = new ObjectMapper();
    private final RestTemplate restTemplate;

    /** Activiti 反射 new 走此无参构造，连接/读超时在此固定。 */
    public AiReviewDelegate() {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(3000);
        factory.setReadTimeout(30000);
        this.restTemplate = new RestTemplate(factory);
    }

    /** 测试可注入构造：传入 mock 的 RestTemplate，便于单测不依赖真实 8000 服务。 */
    AiReviewDelegate(RestTemplate restTemplate) {
        this.restTemplate = restTemplate;
    }

    @Override
    public void execute(DelegateExecution execution) {
        String baseUrl = System.getenv().getOrDefault("AI_SERVICE_BASE_URL", "http://127.0.0.1:8000");
        Map<String, Object> request = new HashMap<>();
        request.put("raw_text", String.valueOf(execution.getVariable("invoiceText")));
        request.put("invoice_id", String.valueOf(execution.getVariable("billId")));
        request.put("source", "activiti");

        // 手工录入单据：Controller 已从 invoice_bill 读出权威字段存入流程变量，
        // 这里转发给 Python。RegexExtractor 用顶层非 raw_text 字段覆盖正则结果，
        // 避免 7 位票号等被误判为"必填字段缺失"。粘贴文本送审的单据没有这些变量。
        String[] structuredKeys = {"code", "number", "issue_date", "seller", "seller_tax_id",
                "buyer", "buyer_tax_id", "category", "amount", "tax", "total"};
        for (String key : structuredKeys) {
            Object v = execution.getVariable(key);
            if (v != null && !"".equals(String.valueOf(v))) {
                request.put(key, v);
            }
        }

        try {
            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            Map<String, Object> report = restTemplate.postForObject(
                    baseUrl + "/api/audit", new HttpEntity<>(request, headers), Map.class);
            String verdict = String.valueOf(report == null ? "review" : report.getOrDefault("verdict", "review"));
            execution.setVariable("auditVerdict", verdict);
            execution.setVariable("auditSummary", report == null ? "" : report.get("summary"));
            execution.setVariable("auditReportJson", mapper.writeValueAsString(report));
            log.info("AI review completed verdict={}", verdict);
        } catch (Exception ex) {
            log.warn("AI service unavailable, fallback to review", ex);
            execution.setVariable("auditVerdict", "review");
            execution.setVariable("auditSummary", "AI 服务不可用，已转人工审批");
            execution.setVariable("auditReportJson", "{\"degraded\":true}");
        }
    }
}
