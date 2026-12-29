-- 005 多角色登录 + 权限隔离（MySQL 5.6 兼容）
-- 把「前端写死的演示登录（admin/123456，无后端鉴权）」升级为「真实账号 + 密码登录 + 按角色隔离待办」。
--
-- 设计要点：
--   1) sys_user 用户表：username 唯一，password 存 MD5 哈希（演示环境够用，生产建议 BCrypt），
--      role 取值 manager(部门经理) / finance(财务) / cashier(出纳) / admin(管理员)。
--   2) 按角色指派：approval_rule 里的 manager_assignee / finance_assignee / cashier_assignee
--      存的就是「角色名」，与 sys_user.role 对应。某个角色下的账号都能看到该角色对应的待办。
--      即：assignee == 'manager' 时，所有 role='manager' 的账号都能审批这张单。
--   3) 管理员 admin 可看全部待办（用于运营/演示兜底），其余角色只能看到自己角色的待办。
--   4) 种子账号密码均为 123456（MD5 = e10adc3949ba59abbe56e057f20f883e）：
--        admin   / 123456  管理员（可看全部）
--        manager / 123456  部门经理
--        finance / 123456  财务
--        cashier / 123456  出纳
--
-- 注意：MySQL 5.6 不支持「重复执行安全」，重复执行前请先确认表是否已存在。

CREATE TABLE IF NOT EXISTS sys_user (
  user_id      BIGINT       NOT NULL AUTO_INCREMENT COMMENT '用户主键',
  username     VARCHAR(64)  NOT NULL COMMENT '登录账号（唯一）',
  password     VARCHAR(128) NOT NULL COMMENT '密码哈希（MD5）',
  display_name VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '显示名',
  role         VARCHAR(32)  NOT NULL DEFAULT '' COMMENT '角色：manager/finance/cashier/admin',
  department   VARCHAR(128) NOT NULL DEFAULT '' COMMENT '所属部门（预留，按角色指派时暂未启用）',
  enabled      TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '是否启用 1=启用 0=停用',
  created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id),
  UNIQUE KEY uk_sys_user_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8 COMMENT='系统用户（登录/角色）';

-- 种子账号：密码均为 123456，MD5 哈希 e10adc3949ba59abbe56e057f20f883e
-- 用 INSERT IGNORE 避免重复执行时报唯一键冲突（MySQL 5.6 支持 INSERT IGNORE）。
INSERT IGNORE INTO sys_user (username, password, display_name, role, department, enabled) VALUES
  ('admin',   'e10adc3949ba59abbe56e057f20f883e', '系统管理员', 'admin',   '', 1),
  ('manager', 'e10adc3949ba59abbe56e057f20f883e', '部门经理',   'manager', '财务部', 1),
  ('finance', 'e10adc3949ba59abbe56e057f20f883e', '财务审核',   'finance', '财务部', 1),
  ('cashier', 'e10adc3949ba59abbe56e057f20f883e', '出纳',       'cashier', '财务部', 1);
