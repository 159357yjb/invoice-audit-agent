package com.example.audit.config;

import com.example.audit.controller.AuthController;
import com.example.audit.service.AuthService;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.Map;

/**
 * 鉴权拦截器：拦截 /api/**，从 Authorization 头解析 token，把当前用户注入 request attribute "currentUser"。
 * 白名单：/api/auth/login（登录本身无需鉴权）。
 * 未带 token 或 token 无效时，返回 401，并写 JSON 信封（与 ApiResult 同构）。
 * 注意：这里只做「识别当前用户」，不做接口级权限校验；待办按角色过滤在 ApprovalController 内完成。
 */
@Component
public class AuthInterceptor implements HandlerInterceptor {

    private final AuthService authService;

    public AuthInterceptor(AuthService authService) {
        this.authService = authService;
    }

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) throws IOException {
        String uri = request.getRequestURI();
        String method = request.getMethod();

        // 白名单：登录接口放行；健康检查放行（前端/探针登录前探测用）；预检请求放行（CORS）
        if (uri.endsWith("/api/auth/login") || uri.endsWith("/api/health") || "OPTIONS".equalsIgnoreCase(method)) {
            return true;
        }

        String token = AuthController.extractToken(request.getHeader("Authorization"));
        Map<String, String> user = authService.userOf(token);
        if (user == null) {
            response.setStatus(HttpServletResponse.SC_UNAUTHORIZED);
            response.setContentType("application/json;charset=UTF-8");
            response.getWriter().write(
                    "{\"code\":401,\"msg\":\"未登录或登录已过期，请重新登录\",\"data\":null,\"requestId\":\"auth-interceptor\",\"degraded\":true}");
            return false;
        }
        request.setAttribute("currentUser", user);
        return true;
    }
}
