package com.example.audit.controller;

import com.example.audit.common.ApiResult;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.activiti.engine.RepositoryService;
import org.activiti.bpmn.converter.BpmnXMLConverter;
import org.activiti.bpmn.model.BpmnModel;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

@RestController
@RequestMapping("/api/process/definitions")
public class ProcessDefinitionController {

    private final JdbcTemplate jdbcTemplate;
    private final RepositoryService repositoryService;
    private final ObjectMapper mapper = new ObjectMapper();

    public ProcessDefinitionController(RepositoryService repositoryService) {
        String url = System.getenv().getOrDefault(
                "ACTIVITY_DB_URL",
                "jdbc:mysql://127.0.0.1:3306/invoice_audit?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Shanghai&characterEncoding=utf8");
        DriverManagerDataSource dataSource = new DriverManagerDataSource(url);
        dataSource.setDriverClassName("com.mysql.cj.jdbc.Driver");
        dataSource.setUsername(System.getenv().getOrDefault("MYSQL_USER", "root"));
        dataSource.setPassword(System.getenv().getOrDefault("MYSQL_PASSWORD", ""));
        this.jdbcTemplate = new JdbcTemplate(dataSource);
        this.repositoryService = repositoryService;
    }

    @GetMapping
    public Map<String, Object> list() {
        List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                "SELECT id, version, name, status, created_at, updated_at FROM workflow_definition ORDER BY id, CAST(version AS UNSIGNED) DESC");
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("definitions", rows);
        return ApiResult.ok(data, "process-def-list").toMap();
    }

    @GetMapping("/{id}/{version}")
    public Map<String, Object> get(@PathVariable String id, @PathVariable String version) {
        List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                "SELECT id, version, name, status, definition_json, created_at, updated_at FROM workflow_definition WHERE id=? AND version=?",
                id, version);
        if (rows.isEmpty()) return ApiResult.error("流程定义不存在", "process-def-get").toMap();
        return ApiResult.ok(rows.get(0), "process-def-get").toMap();
    }

    @PostMapping("/draft")
    public Map<String, Object> saveDraft(@RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : body;
        String id = String.valueOf(payload.getOrDefault("id", "expenseApproval"));
        String name = String.valueOf(payload.getOrDefault("name", "AI 报销审批流"));
        String version = String.valueOf(payload.getOrDefault("version", nextVersion(id)));
        String definitionJson = toJson(payload);

        Integer count = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM workflow_definition WHERE id=? AND version=?", Integer.class, id, version);
        if (count != null && count > 0) {
            jdbcTemplate.update(
                    "UPDATE workflow_definition SET name=?, status='draft', definition_json=?, updated_at=NOW() WHERE id=? AND version=?",
                    name, definitionJson, id, version);
        } else {
            jdbcTemplate.update(
                    "INSERT INTO workflow_definition(id, version, name, status, definition_json) VALUES (?,?,?,'draft',?)",
                    id, version, name, definitionJson);
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("id", id);
        data.put("version", version);
        data.put("status", "draft");
        return ApiResult.ok(data, "process-def-draft").toMap();
    }

    @PostMapping("/publish")
    public Map<String, Object> publish(@RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : body;
        String id = String.valueOf(payload.getOrDefault("id", "expenseApproval"));
        String name = String.valueOf(payload.getOrDefault("name", "AI 报销审批流"));
        String version = nextVersion(id);
        String processKey = id.replaceAll("[^A-Za-z0-9_]", "");
        if (processKey.isEmpty()) processKey = "expenseApproval";

        // 真设计器：用前端导出的 BPMN XML 部署；没有则回退到 classpath 模板
        String bpmnXml = payload.get("bpmnXml") == null ? null : String.valueOf(payload.get("bpmnXml"));
        BpmnModel bpmnModel;
        String source;
        if (bpmnXml != null && !bpmnXml.trim().isEmpty()) {
            bpmnModel = parseBpmnXml(bpmnXml);
            source = "designer-xml";
        } else {
            bpmnModel = parseBpmnWithoutSchemaValidation();
            source = "classpath-template";
        }
        // Activiti 6.0.0 自带 BPMN20.xsd 第 15 行引用了未声明的 extension 元素，
        // 在 JDK 1.8u321 下 createSchema() 加载 XSD 会抛 SAXParseException，
        // 与 XML 内容无关。官方 DeploymentBuilder.disableSchemaValidation() 可关闭部署阶段 XSD 校验。
        byte[] deployXml = new BpmnXMLConverter().convertToXML(bpmnModel);
        String deploymentId = repositoryService.createDeployment()
                .name(name + " v" + version)
                .disableSchemaValidation()
                .addInputStream(processKey + ".bpmn20.xml", new ByteArrayInputStream(deployXml))
                .deploy().getId();

        // 存 definition_json：带 bpmnXml 的 JSON + 拓扑摘要
        Map<String, Object> stored = new LinkedHashMap<>(payload);
        stored.put("bpmnXml", bpmnXml != null ? bpmnXml : readTemplateXml());
        stored.put("source", source);
        stored.put("version", version);
        String definitionJson = toJson(stored);

        Integer count = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM workflow_definition WHERE id=? AND version=?", Integer.class, id, version);
        if (count != null && count > 0) {
            jdbcTemplate.update(
                    "UPDATE workflow_definition SET name=?, status='published', definition_json=?, updated_at=NOW() WHERE id=? AND version=?",
                    name, definitionJson, id, version);
        } else {
            jdbcTemplate.update(
                    "INSERT INTO workflow_definition(id, version, name, status, definition_json) VALUES (?,?,?,'published',?)",
                    id, version, name, definitionJson);
        }
        jdbcTemplate.update(
                "UPDATE workflow_definition SET status='disabled' WHERE id=? AND version<>? AND status='published'",
                id, version);

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("id", id);
        data.put("version", version);
        data.put("status", "published");
        data.put("deployment_id", deploymentId);
        data.put("process_key", processKey);
        data.put("source", source);
        return ApiResult.ok(data, "process-def-publish").toMap();
    }

    private BpmnModel parseBpmnXml(String xml) {
        try {
            BpmnXMLConverter converter = new BpmnXMLConverter();
            return converter.convertToBpmnModel(
                    new org.activiti.bpmn.converter.util.InputStreamProvider() {
                        @Override
                        public java.io.InputStream getInputStream() {
                            return new ByteArrayInputStream(xml.getBytes(StandardCharsets.UTF_8));
                        }
                    }, false, false, "UTF-8");
        } catch (Exception e) {
            throw new IllegalStateException("前端 BPMN XML 解析失败：" + e.getMessage(), e);
        }
    }

    @GetMapping("/template-xml")
    public Map<String, Object> templateXml() {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("bpmnXml", readTemplateXml());
        return ApiResult.ok(data, "process-def-template-xml").toMap();
    }

    private String readTemplateXml() {
        try {
            java.io.InputStream in = Thread.currentThread().getContextClassLoader()
                    .getResourceAsStream("processes/expense-approval.bpmn20.xml");
            if (in == null) throw new IllegalStateException("BPMN 模板不存在");
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
            in.close();
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            throw new IllegalStateException("读取 BPMN 模板失败", e);
        }
    }

    private BpmnModel parseBpmnWithoutSchemaValidation() {
        try {
            java.io.InputStream in = Thread.currentThread().getContextClassLoader()
                    .getResourceAsStream("processes/expense-approval.bpmn20.xml");
            if (in == null) {
                throw new IllegalStateException("classpath resource processes/expense-approval.bpmn20.xml not found");
            }
            BpmnXMLConverter converter = new BpmnXMLConverter();
            return converter.convertToBpmnModel(
                    new org.activiti.bpmn.converter.util.InputStreamProvider() {
                        @Override
                        public java.io.InputStream getInputStream() {
                            return in;
                        }
                    }, false, false, "UTF-8");
        } catch (Exception e) {
            throw new IllegalStateException("读取 BPMN 模板失败", e);
        }
    }

    @PostMapping("/{id}/{version}/disable")
    public Map<String, Object> disable(@PathVariable String id, @PathVariable String version) {
        jdbcTemplate.update(
                "UPDATE workflow_definition SET status='disabled', updated_at=NOW() WHERE id=? AND version=?",
                id, version);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("id", id);
        data.put("version", version);
        data.put("status", "disabled");
        return ApiResult.ok(data, "process-def-disable").toMap();
    }

    private String nextVersion(String id) {
        Integer max = jdbcTemplate.queryForObject(
                "SELECT MAX(CAST(version AS UNSIGNED)) FROM workflow_definition WHERE id=?", Integer.class, id);
        return String.valueOf(max == null ? 1 : max + 1);
    }

    private String toJson(Map<String, Object> value) {
        try {
            return mapper.writeValueAsString(value);
        } catch (Exception e) {
            return "{}";
        }
    }

    private String toBpmn(String processKey, String name, Map<String, Object> payload) {
        String assignee = String.valueOf(payload.getOrDefault("assignee", "reviewer"));
        return "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n" +
                "<definitions xmlns=\"http://www.omg.org/spec/BPMN/20100524/MODEL\"\n" +
                " xmlns:activiti=\"http://activiti.org/bpmn\"\n" +
                " xmlns:xsi=\"http://www.w3.org/2001/XMLSchema-instance\"\n" +
                " targetNamespace=\"http://example.com/invoice-audit\">\n" +
                " <process id=\"" + processKey + "\" name=\"" + escapeXml(name) + "\" isExecutable=\"true\">\n" +
                "  <startEvent id=\"start\"/><sequenceFlow id=\"flowStart\" sourceRef=\"start\" targetRef=\"aiReview\"/>\n" +
                "  <serviceTask id=\"aiReview\" name=\"AI 自动审核\" activiti:class=\"com.example.audit.delegate.AiReviewDelegate\"/>\n" +
                "  <sequenceFlow id=\"flowAiToManual\" sourceRef=\"aiReview\" targetRef=\"manualReview\"/>\n" +
                "  <userTask id=\"manualReview\" name=\"人工终审\" activiti:assignee=\"" + escapeXml(assignee) + "\"/>\n" +
                "  <sequenceFlow id=\"flowManualToGateway\" sourceRef=\"manualReview\" targetRef=\"humanGateway\"/>\n" +
                "  <exclusiveGateway id=\"humanGateway\" name=\"人工结论分支\" default=\"flowHumanReject\"/>\n" +
                "  <sequenceFlow id=\"flowHumanApprove\" sourceRef=\"humanGateway\" targetRef=\"recordPass\"><conditionExpression xsi:type=\"tFormalExpression\">${decision == 'approve'}</conditionExpression></sequenceFlow>\n" +
                "  <sequenceFlow id=\"flowHumanReject\" sourceRef=\"humanGateway\" targetRef=\"recordReject\"/>\n" +
                "  <serviceTask id=\"recordPass\" name=\"记录人工通过\" activiti:class=\"com.example.audit.delegate.RecordResultDelegate\"/>\n" +
                "  <sequenceFlow id=\"flowPassEnd\" sourceRef=\"recordPass\" targetRef=\"endApproved\"/>\n" +
                "  <serviceTask id=\"recordReject\" name=\"记录人工驳回\" activiti:class=\"com.example.audit.delegate.RecordResultDelegate\"/>\n" +
                "  <sequenceFlow id=\"flowRejectEnd\" sourceRef=\"recordReject\" targetRef=\"endRejected\"/>\n" +
                "  <endEvent id=\"endApproved\"/><endEvent id=\"endRejected\"/>\n" +
                " </process>\n</definitions>\n";
    }

    private String escapeXml(String value) {
        return value.replace("&", "&amp;").replace("\"", "&quot;").replace("<", "&lt;").replace(">", "&gt;");
    }
}
