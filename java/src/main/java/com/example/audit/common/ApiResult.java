package com.example.audit.common;

import java.util.LinkedHashMap;
import java.util.Map;

/** Uniform response envelope: code / msg / data / requestId / degraded. */
public final class ApiResult {

    private final Map<String, Object> body = new LinkedHashMap<String, Object>();

    private ApiResult(int code, String msg, Object data, String requestId, boolean degraded) {
        body.put("code", code);
        body.put("msg", msg);
        body.put("data", data);
        body.put("requestId", requestId);
        body.put("degraded", degraded);
    }

    public static ApiResult ok(Object data, String requestId) {
        return new ApiResult(200, "ok", data, requestId, false);
    }

    public static ApiResult degraded(Object data, String msg, String requestId) {
        return new ApiResult(200, msg, data, requestId, true);
    }

    public static ApiResult error(String msg, String requestId) {
        return new ApiResult(502, msg, null, requestId, true);
    }

    public Map<String, Object> toMap() {
        return body;
    }
}
