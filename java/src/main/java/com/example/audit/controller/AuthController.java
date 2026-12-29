package com.example.audit.controller;

import com.example.audit.common.ApiResult;
import com.example.audit.service.AuthService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 登录鉴权接口。
 *   POST /api/auth/login   账号密码登录，成功签发 token
 *   GET  /api/auth/me      返回当前登录用户信息
 *   POST /api/auth/logout  退出登录，作废 token
 */
@RestController
@RequestMapping("/api/auth")
public class AuthController {

    private final AuthService authService;

    public AuthController(AuthService authService) {
        this.authService = authService;
    }

    @PostMapping("/login")
    public Map<String, Object> login(@RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> payload = body == null ? new LinkedHashMap<String, Object>() : body;
        String username = String.valueOf(payload.getOrDefault("username", ""));
        String password = String.valueOf(payload.getOrDefault("password", ""));
        Map<String, Object> result = authService.login(username, password);
        if (result == null) {
            return ApiResult.error("账号或密码不正确，或账号已停用", "auth-login").toMap();
        }
        return ApiResult.ok(result, "auth-login").toMap();
    }

    /**
     * 当前用户信息：由 AuthInterceptor 解析 token 后注入 request attribute "currentUser"。
     */
    @GetMapping("/me")
    public Map<String, Object> me(@RequestAttribute(value = "currentUser", required = false) Map<String, String> currentUser) {
        if (currentUser == null) {
            return ApiResult.error("未登录或登录已过期", "auth-me").toMap();
        }
        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("username", currentUser.get("username"));
        data.put("display_name", currentUser.get("displayName"));
        data.put("role", currentUser.get("role"));
        data.put("department", currentUser.get("department"));
        return ApiResult.ok(data, "auth-me").toMap();
    }

    @PostMapping("/logout")
    public Map<String, Object> logout(@RequestHeader(value = "Authorization", required = false) String authHeader) {
        String token = extractToken(authHeader);
        authService.logout(token);
        return ApiResult.ok(new LinkedHashMap<String, Object>(), "auth-logout").toMap();
    }

    /** 从 "Authorization: Bearer <token>" 头提取 token；兼容直接传 token 的情况。 */
    public static String extractToken(String authHeader) {
        if (authHeader == null) {
            return null;
        }
        String h = authHeader.trim();
        if (h.startsWith("Bearer ") || h.startsWith("bearer ")) {
            return h.substring(7).trim();
        }
        return h;
    }
}
