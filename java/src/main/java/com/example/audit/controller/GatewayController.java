package com.example.audit.controller;

import com.example.audit.common.ApiResult;
import com.example.audit.common.AiServiceException;
import com.example.audit.service.AuditService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.servlet.http.HttpServletRequest;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;
import java.util.function.Supplier;

/**
 * Only business endpoints are exposed here. Management endpoints of the Python
 * service (reset, mode switching) are deliberately NOT proxied to the browser.
 */
@RestController
@RequestMapping("/api")
public class GatewayController {

    private final AuditService service;

    public GatewayController(AuditService service) {
        this.service = service;
    }

    @GetMapping("/health")
    public Map<String, Object> health(HttpServletRequest request) {
        String rid = requestId(request);
        return ApiResult.ok(service.health(rid), rid).toMap();
    }

    @GetMapping("/dashboard")
    public Map<String, Object> dashboard(HttpServletRequest request) {
        String rid = requestId(request);
        return ApiResult.ok(service.dashboard(rid), rid).toMap();
    }

    @GetMapping("/invoices")
    public Map<String, Object> invoices(HttpServletRequest request) {
        String rid = requestId(request);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.invoices(rid);
            }
        }, null);
    }

    @PostMapping("/audit")
    public Map<String, Object> audit(@RequestBody(required = false) Map<String, Object> payload,
                                     HttpServletRequest request) {
        final String rid = requestId(request);
        final Map<String, Object> body = bodyOrEmpty(payload);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.audit(body, rid);
            }
        }, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.fallbackAudit(body);
            }
        });
    }

    @PostMapping("/rag/ask")
    public Map<String, Object> ask(@RequestBody(required = false) Map<String, Object> payload,
                                   HttpServletRequest request) {
        final String rid = requestId(request);
        final Map<String, Object> body = bodyOrEmpty(payload);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.ask(body, rid);
            }
        }, null);
    }

    @GetMapping("/workflows")
    public Map<String, Object> workflows(HttpServletRequest request) {
        final String rid = requestId(request);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.workflows(rid);
            }
        }, null);
    }

    @PostMapping("/workflow/run")
    public Map<String, Object> runWorkflow(@RequestBody(required = false) Map<String, Object> payload,
                                           HttpServletRequest request) {
        final String rid = requestId(request);
        final Map<String, Object> body = bodyOrEmpty(payload);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.runWorkflow(body, rid);
            }
        }, null);
    }

    @PostMapping("/workflow/resume")
    public Map<String, Object> resumeWorkflow(@RequestBody(required = false) Map<String, Object> payload,
                                              HttpServletRequest request) {
        final String rid = requestId(request);
        final Map<String, Object> body = bodyOrEmpty(payload);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.resumeWorkflow(body, rid);
            }
        }, null);
    }

    @GetMapping("/workflow/runs/{runId}")
    public Map<String, Object> workflowRun(@PathVariable("runId") String runId,
                                           HttpServletRequest request) {
        final String rid = requestId(request);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.workflowRun(runId, rid);
            }
        }, null);
    }

    // ---------------------- 制度库管理（RAG 语料） ----------------------

    @GetMapping("/docs")
    public Map<String, Object> docs(HttpServletRequest request) {
        final String rid = requestId(request);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.docs(rid);
            }
        }, null);
    }

    @GetMapping("/docs/{name}")
    public Map<String, Object> docDetail(@PathVariable("name") String name,
                                         HttpServletRequest request) {
        final String rid = requestId(request);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.doc(name, rid);
            }
        }, null);
    }

    @PostMapping("/docs")
    public Map<String, Object> saveDoc(@RequestBody(required = false) Map<String, Object> payload,
                                       HttpServletRequest request) {
        final String rid = requestId(request);
        final Map<String, Object> body = bodyOrEmpty(payload);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.saveDoc(body, rid);
            }
        }, null);
    }

    @PostMapping("/docs/delete")
    public Map<String, Object> deleteDoc(@RequestBody(required = false) Map<String, Object> payload,
                                         HttpServletRequest request) {
        final String rid = requestId(request);
        final Map<String, Object> body = bodyOrEmpty(payload);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.deleteDoc(body, rid);
            }
        }, null);
    }

    @PostMapping("/docs/rebuild")
    public Map<String, Object> rebuildDocs(HttpServletRequest request) {
        final String rid = requestId(request);
        return invoke(rid, new Supplier<Object>() {
            @Override
            public Object get() {
                return service.rebuildDocs(rid);
            }
        }, null);
    }

    private Map<String, Object> invoke(String rid, Supplier<Object> action, Supplier<Object> fallback) {
        try {
            return ApiResult.ok(action.get(), rid).toMap();
        } catch (AiServiceException e) {
            if (fallback != null) {
                return ApiResult.degraded(fallback.get(),
                        "AI 服务不可用，已降级为转人工复核", rid).toMap();
            }
            return ApiResult.error("AI 服务不可用：" + e.getMessage(), rid).toMap();
        }
    }

    private String requestId(HttpServletRequest request) {
        String value = request.getHeader("X-Request-Id");
        if (value != null && !value.trim().isEmpty()) {
            return value.trim();
        }
        return UUID.randomUUID().toString().substring(0, 8);
    }

    private Map<String, Object> bodyOrEmpty(Map<String, Object> payload) {
        return payload == null ? new LinkedHashMap<String, Object>() : payload;
    }
}
