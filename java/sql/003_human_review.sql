-- 003 人工终审阶段字段（MySQL 5.6 兼容）
-- 两级审批链改造：所有单据 AI 初审后统一进入人工终审。
-- 人工决定/意见/处理人/时间落到 ai_audit_result，与 AI 结论共存，保证结果可追溯。
-- 均为可空列：历史记录保持 NULL，不影响原有 verdict/summary/report_json。
-- 注意：MySQL 5.6 不支持 ADD COLUMN IF NOT EXISTS，重复执行前请先确认列是否已存在。

ALTER TABLE ai_audit_result ADD COLUMN human_decision VARCHAR(16) DEFAULT NULL COMMENT '人工终审决定：approve/reject';
ALTER TABLE ai_audit_result ADD COLUMN human_note VARCHAR(1024) DEFAULT NULL COMMENT '人工终审意见';
ALTER TABLE ai_audit_result ADD COLUMN human_assignee VARCHAR(64) DEFAULT NULL COMMENT '人工终审处理人';
ALTER TABLE ai_audit_result ADD COLUMN human_time DATETIME DEFAULT NULL COMMENT '人工终审时间';
