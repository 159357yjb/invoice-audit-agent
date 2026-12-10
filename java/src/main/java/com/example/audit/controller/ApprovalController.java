package com.example.audit.controller;

import com.example.audit.common.ApiResult;
import org.activiti.engine.HistoryService;
import org.activiti.engine.RepositoryService;
import org.activiti.engine.RuntimeService;
import org.activiti.engine.TaskService;
import org.activiti.engine.history.HistoricProcessInstance;
import org.activiti.engine.repository.ProcessDefinition;
import org.activiti.engine.runtime.ProcessInstance;
import org.activiti.engine.task.Task;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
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

    public ApprovalController(RuntimeService runtimeService,
                              TaskService taskService,
                              HistoryService historyService,
                              RepositoryService repositoryService) {
        this.runtimeService = runtimeService;
        this.taskService = taskService;
        this.historyService = historyService;
        this.repositoryService = repositoryService;
    }

    @PostMapping("/start")
    public Map<String, Object> start(@RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> payload = body == null ? new LinkedHashMap<>() : body;
        Map<String, Object> variables = new HashMap<>();
        variables.put("invoiceText", String.valueOf(payload.getOrDefault("raw_text", "")));
        variables.put("billId", String.valueOf(payload.getOrDefault("invoice_id", "")));
        variables.put("reviewer", String.valueOf(payload.getOrDefault("assignee", "reviewer")));

        String businessKey = String.valueOf(payload.getOrDefault("business_key", payload.getOrDefault("invoice_id", "")));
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
            item.put("instance_id", task.getProcessInstanceId());
            item.put("created_at", task.getCreateTime());
            items.add(item);
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("tasks", items);
        return ApiResult.ok(data, "approval-tasks").toMap();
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
        return ApiResult.ok(data, "approval-instance").toMap();
    }
}
