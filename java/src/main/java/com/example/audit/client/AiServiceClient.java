package com.example.audit.client;

import com.example.audit.common.AiServiceException;
import com.example.audit.config.GatewayProperties;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

import java.util.Collections;

/** Forwards business API calls to the Python AI service over REST contract v1. */
@Component
public class AiServiceClient {

    private static final String REQUEST_ID_HEADER = "X-Request-Id";

    private final RestTemplate restTemplate;
    private final GatewayProperties props;
    private final ObjectMapper mapper = new ObjectMapper();

    public AiServiceClient(RestTemplate restTemplate, GatewayProperties props) {
        this.restTemplate = restTemplate;
        this.props = props;
    }

    public JsonNode get(String path, String requestId) {
        return exchange(HttpMethod.GET, path, null, requestId);
    }

    public JsonNode post(String path, Object payload, String requestId) {
        return exchange(HttpMethod.POST, path, payload, requestId);
    }

    private JsonNode exchange(HttpMethod method, String path, Object payload, String requestId) {
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        headers.setAccept(Collections.singletonList(MediaType.APPLICATION_JSON));
        if (requestId != null && !requestId.isEmpty()) {
            headers.set(REQUEST_ID_HEADER, requestId);
        }

        String body = null;
        if (payload != null) {
            try {
                body = mapper.writeValueAsString(payload);
            } catch (JsonProcessingException e) {
                throw new AiServiceException("请求序列化失败", e);
            }
        }

        String url = props.getAiBaseUrl() + path;
        try {
            ResponseEntity<String> response = restTemplate.exchange(
                    url, method, new HttpEntity<String>(body, headers), String.class);
            if (!response.getStatusCode().is2xxSuccessful()) {
                throw new AiServiceException("AI 服务返回 HTTP " + response.getStatusCodeValue());
            }
            String text = response.getBody();
            if (text == null || text.trim().isEmpty()) {
                return mapper.createObjectNode();
            }
            return mapper.readTree(text);
        } catch (AiServiceException e) {
            throw e;
        } catch (Exception e) {
            throw new AiServiceException("AI 服务不可达 (" + e.getClass().getSimpleName() + ")", e);
        }
    }
}
