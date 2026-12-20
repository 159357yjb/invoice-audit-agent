"""一次性回填：把 ai_audit_result.report_json 里的 invoice 提到 invoice_bill 结构化表。

MySQL 5.6 无 JSON 函数，只能在外部解析。幂等：已有 bill_id 的记录跳过。
逐条用 TO_BASE64(report_json) 读取，避开 JSON 内换行/制表符/引号对按行分割的干扰。
用法：python java/sql/backfill_invoice_bill.py
"""
import base64
import json
import subprocess
import uuid


def mysql(sql):
    cmd = ["mysql", "-uroot", "-p1234", "--default-character-set=utf8mb4",
           "--raw", "-N", "-B", "-D", "invoice_audit", "-e", sql]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    return r.stdout


def esc(v):
    return "" if v is None else str(v).replace("\\", "\\\\").replace("'", "''")


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def load_report(result_id):
    """逐条取 base64（--raw 下每 76 字符换行），去掉换行后 decode。"""
    raw = mysql("SELECT TO_BASE64(report_json) FROM ai_audit_result WHERE result_id='{}';"
                .format(esc(result_id)))
    b64 = "".join(raw.split())
    return json.loads(base64.b64decode(b64).decode("utf-8"))


def main():
    ids = [x.strip() for x in mysql(
        "SELECT result_id FROM ai_audit_result WHERE bill_id IS NULL;").splitlines()
        if x.strip()]
    done = skipped = 0
    for result_id in ids:
        try:
            inv = load_report(result_id).get("invoice") or {}
        except Exception as e:
            print("SKIP invalid json", result_id, e)
            continue

        bill_id = "bill-" + uuid.uuid4().hex[:20]
        sql = (
            "INSERT INTO invoice_bill "
            "(bill_id, invoice_code, invoice_number, issue_date, seller, seller_tax_id, "
            " buyer, buyer_tax_id, category, amount, tax, total, source, extractor, fingerprint) "
            "VALUES ('{bid}','{code}','{number}','{date}','{seller}','{stax}',"
            "'{buyer}','{btax}','{cat}',{amt},{tax},{total},'{src}','{ext}','{fp}');"
        ).format(
            bid=esc(bill_id),
            code=esc(inv.get("code")),
            number=esc(inv.get("number")),
            date=esc(inv.get("issue_date")),
            seller=esc(inv.get("seller")),
            stax=esc(inv.get("seller_tax_id")),
            buyer=esc(inv.get("buyer")),
            btax=esc(inv.get("buyer_tax_id")),
            cat=esc(inv.get("category")),
            amt=num(inv.get("amount")),
            tax=num(inv.get("tax")),
            total=num(inv.get("total")),
            src=esc(inv.get("source")),
            ext=esc(inv.get("extractor")),
            fp=esc(inv.get("fingerprint")),
        )
        mysql(sql)
        mysql("UPDATE ai_audit_result SET bill_id='{bid}' WHERE result_id='{rid}';".format(
            bid=esc(bill_id), rid=esc(result_id)))
        done += 1
        print("BACKFILL", result_id[:8], "->", bill_id, inv.get("number"))
    print("done={} skipped={}".format(done, skipped))


if __name__ == "__main__":
    main()
