package com.example.audit.service;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import java.security.MessageDigest;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 登录鉴权：校验账号密码、签发/校验 token、按 token 取当前用户。
 * token 存内存（ConcurrentHashMap），服务重启即失效，需重新登录——对演示环境足够；
 * 生产应换成 Redis + JWT。密码哈希用 MD5（演示够用，生产建议 BCrypt）。
 */
@Service
public class AuthService {

    /** token -> 用户信息（username/displayName/role/department） */
    private final Map<String, Map<String, String>> sessions = new ConcurrentHashMap<String, Map<String, String>>();

    private final JdbcTemplate jdbcTemplate;

    public AuthService(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    /**
     * 登录：校验 username + password（MD5），成功后签发 token。
     * 返回 { token, username, display_name, role, department }；失败返回 null。
     */
    public Map<String, Object> login(String username, String password) {
        if (username == null || username.trim().isEmpty() || password == null || password.isEmpty()) {
            return null;
        }
        String uname = username.trim();
        String hash = md5(password);
        List<Map<String, Object>> rows;
        try {
            rows = jdbcTemplate.queryForList(
                    "SELECT user_id, username, display_name, role, department FROM sys_user " +
                            "WHERE username=? AND password=? AND enabled=1", uname, hash);
        } catch (Exception e) {
            // sys_user 表不存在或查询失败：视为账号不存在
            return null;
        }
        if (rows.isEmpty()) {
            return null;
        }
        Map<String, Object> row = rows.get(0);
        String token = UUID.randomUUID().toString().replace("-", "");
        Map<String, String> user = new LinkedHashMap<String, String>();
        user.put("username", str(row.get("username")));
        user.put("displayName", str(row.get("display_name")));
        user.put("role", str(row.get("role")));
        user.put("department", str(row.get("department")));
        sessions.put(token, user);

        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("token", token);
        out.put("username", user.get("username"));
        out.put("display_name", user.get("displayName"));
        out.put("role", user.get("role"));
        out.put("department", user.get("department"));
        return out;
    }

    /** 按 token 取当前用户；无效/过期 token 返回 null。 */
    public Map<String, String> userOf(String token) {
        if (token == null || token.trim().isEmpty()) {
            return null;
        }
        return sessions.get(token.trim());
    }

    /** 退出登录：移除 token。 */
    public void logout(String token) {
        if (token != null && !token.trim().isEmpty()) {
            sessions.remove(token.trim());
        }
    }

    private static String str(Object v) {
        return v == null ? "" : String.valueOf(v);
    }

    private static String md5(String input) {
        try {
            MessageDigest md = MessageDigest.getInstance("MD5");
            byte[] bytes = md.digest(input.getBytes("UTF-8"));
            StringBuilder sb = new StringBuilder();
            for (byte b : bytes) {
                sb.append(String.format("%02x", b));
            }
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }
}
