-- 002 业务单据结构化改造（MySQL 5.6 / MariaDB，无 JSON 函数）
-- 把 ai_audit_result.report_json 里的 invoice 对象提为结构化列：
--   invoice_bill  = 发票/单据主表
--   ai_audit_result.bill_id -> invoice_bill.bill_id
-- report_json 只保留 checks 明细，不再作为发票字段的唯一来源。
-- 回填因无 JSON 函数，需用外部脚本解析（见 .workbuddy/memory 日志）。

CREATE TABLE IF NOT EXISTS invoice_bill (
  bill_id        VARCHAR(64)   NOT NULL COMMENT '单据主键',
  invoice_code   VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '发票代码',
  invoice_number VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '发票号码',
  issue_date     VARCHAR(32)   NOT NULL DEFAULT '' COMMENT '开票日期',
  seller         VARCHAR(256)  NOT NULL DEFAULT '' COMMENT '销售方名称',
  seller_tax_id  VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '销售方税号',
  buyer          VARCHAR(256)  NOT NULL DEFAULT '' COMMENT '购买方名称',
  buyer_tax_id   VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '购买方税号',
  category       VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '商品服务类别',
  amount         DECIMAL(18,2) NOT NULL DEFAULT 0  COMMENT '不含税金额',
  tax            DECIMAL(18,2) NOT NULL DEFAULT 0  COMMENT '税额',
  total          DECIMAL(18,2) NOT NULL DEFAULT 0  COMMENT '价税合计',
  source         VARCHAR(32)   NOT NULL DEFAULT '' COMMENT '单据来源',
  extractor      VARCHAR(32)   NOT NULL DEFAULT '' COMMENT '抽取器',
  fingerprint    VARCHAR(64)   NOT NULL DEFAULT '' COMMENT '查重指纹',
  created_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (bill_id),
  KEY idx_invoice_bill_number (invoice_number),
  KEY idx_invoice_bill_fingerprint (fingerprint),
  KEY idx_invoice_bill_issue_date (issue_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;

ALTER TABLE ai_audit_result ADD COLUMN bill_id VARCHAR(64) DEFAULT NULL;
ALTER TABLE ai_audit_result ADD KEY idx_ai_audit_result_bill (bill_id);
