-- 004 多级审批 + 审批人指派（MySQL 5.6 兼容）
-- 把「AI 初审 → 单一人工终审」升级为「AI 初审 → 三级人工审批」：
--   部门经理(managerReview) → 财务(financeReview) → 出纳(cashierReview)
-- 每一级审批人都由「审批人规则表 approval_rule」按 类别(category) + 金额(amount) + 部门(department)
-- 在送审时计算得出，写入流程变量，不再写死 reviewer。
--
-- 三张变更：
--   1) invoice_bill 增加 department 列（部门维度，规则路由用）
--   2) approval_rule   审批人规则表（配置每一级审批人怎么匹配）
--   3) approval_step   审批留痕表（记录每一级谁审的、通过还是驳回、意见、时间）
--
-- 注意：MySQL 5.6 不支持 ADD COLUMN IF NOT EXISTS，重复执行前请先确认列是否已存在。

-- ============ 1. 单据表增加部门维度 ============
ALTER TABLE invoice_bill ADD COLUMN department VARCHAR(128) NOT NULL DEFAULT '' COMMENT '申请部门' AFTER category;

-- ============ 2. 审批人规则表 ============
-- 规则语义：一条规则定义「某类别 + 某部门 + 金额区间」下，三级审批人各是谁。
-- 金额区间用 min_amount / max_amount（NULL 表示无上限/无下限），先按区间命中、再按类别/部门精确匹配。
-- 送审时 ApprovalController 按 (category, department, amount) 匹配一条规则，
-- 取出 manager_assignee / finance_assignee / cashier_assignee 作为三级 assignee。
CREATE TABLE IF NOT EXISTS approval_rule (
  rule_id           BIGINT        NOT NULL AUTO_INCREMENT COMMENT '规则主键',
  rule_name         VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '规则名称',
  category          VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '商品服务类别（空=全部）',
  department        VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '申请部门（空=全部）',
  min_amount        DECIMAL(18,2) DEFAULT NULL COMMENT '金额下限（含，NULL=无下限）',
  max_amount        DECIMAL(18,2) DEFAULT NULL COMMENT '金额上限（含，NULL=无上限）',
  manager_assignee  VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '第1级 部门经理审批人',
  finance_assignee  VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '第2级 财务审批人',
  cashier_assignee  VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '第3级 出纳审批人',
  enabled           TINYINT(1)    NOT NULL DEFAULT 1 COMMENT '是否启用 1=启用 0=停用',
  priority          INT           NOT NULL DEFAULT 0 COMMENT '匹配优先级，越大越先匹配',
  created_at        DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (rule_id),
  KEY idx_approval_rule_match (category, department, enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;

-- 兜底规则：未命中任何规则时使用（三级都指向默认人，避免流程因缺审批人卡死）
INSERT INTO approval_rule
  (rule_name, category, department, min_amount, max_amount,
   manager_assignee, finance_assignee, cashier_assignee, enabled, priority)
VALUES
  ('默认兜底规则', '', '', NULL, NULL, 'manager', 'finance', 'cashier', 1, -999);

-- ============ 3. 审批留痕表 ============
-- 每一级审批完成时写入一行，记录该级是谁、通过还是驳回、意见、时间。
-- 与 ai_audit_result 的最终结论（human_decision/human_note）区分：
--   ai_audit_result 只存「最终结论」，approval_step 存「每一级的完整轨迹」。
CREATE TABLE IF NOT EXISTS approval_step (
  step_id       BIGINT       NOT NULL AUTO_INCREMENT COMMENT '留痕主键',
  instance_id   VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '流程实例 ID',
  business_key  VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '业务键（单据ID）',
  bill_id       VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '单据ID',
  step_order    INT          NOT NULL DEFAULT 0 COMMENT '第几级（1/2/3）',
  step_name     VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '该级名称（部门经理/财务/出纳）',
  task_def_key  VARCHAR(64)  NOT NULL DEFAULT '' COMMENT 'BPMN userTask 定义键',
  assignee      VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '该级审批人',
  decision      VARCHAR(16)  NOT NULL DEFAULT '' COMMENT 'approve/reject',
  note          VARCHAR(1024) NOT NULL DEFAULT '' COMMENT '该级审批意见',
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '该级审批完成时间',
  PRIMARY KEY (step_id),
  KEY idx_approval_step_instance (instance_id),
  KEY idx_approval_step_bill (bill_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;
