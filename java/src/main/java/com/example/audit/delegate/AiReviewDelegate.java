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

    public AiReviewDelegate() {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(3000);
        factory.setReadTimeout(30000);
        this.restTemplate = new RestTemplate(factory);
    }

    @Override
    public void execute(DelegateExecution execution) {
        String baseUrl = System.getenv().getOrDefault("AI_SERVICE_BASE_URL", "http://127.0.0.1:8000");
        Map<String, Object> request = new HashMap<>();
        request.put("raw_text", String.valueOf(execution.getVariable("invoiceText")));
        request.put("invoice_id", String.valueOf(execution.getVariable("billId")));
        request.put("source", "activiti");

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
