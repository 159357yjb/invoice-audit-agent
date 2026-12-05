package com.example.audit.config;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/** Downstream AI service settings, all overridable via environment variables. */
@Component
public class GatewayProperties {

    @Value("${gateway.ai.base-url}")
    private String aiBaseUrl;

    @Value("${gateway.ai.connect-timeout-ms}")
    private int connectTimeoutMs;

    @Value("${gateway.ai.read-timeout-ms}")
    private int readTimeoutMs;

    public String getAiBaseUrl() {
        return aiBaseUrl.endsWith("/") ? aiBaseUrl.substring(0, aiBaseUrl.length() - 1) : aiBaseUrl;
    }

    public int getConnectTimeoutMs() {
        return connectTimeoutMs;
    }

    public int getReadTimeoutMs() {
        return readTimeoutMs;
    }
}
