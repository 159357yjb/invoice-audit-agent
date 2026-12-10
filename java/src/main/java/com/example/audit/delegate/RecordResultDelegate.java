package com.example.audit.delegate;

import org.activiti.engine.delegate.DelegateExecution;
import org.activiti.engine.delegate.JavaDelegate;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import java.util.UUID;

public class RecordResultDelegate implements JavaDelegate {

    private final JdbcTemplate jdbcTemplate;

    public RecordResultDelegate() {
        String url = System.getenv().getOrDefault(
                "ACTIVITY_DB_URL",
                "jdbc:mysql://127.0.0.1:3306/invoice_audit?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Shanghai&characterEncoding=utf8");
        DriverManagerDataSource dataSource = new DriverManagerDataSource(url);
        dataSource.setDriverClassName("com.mysql.cj.jdbc.Driver");
        dataSource.setUsername(System.getenv().getOrDefault("MYSQL_USER", "root"));
        dataSource.setPassword(System.getenv().getOrDefault("MYSQL_PASSWORD", ""));
        this.jdbcTemplate = new JdbcTemplate(dataSource);
    }

    @Override
    public void execute(DelegateExecution execution) {
        Object humanDecision = execution.getVariable("decision");
        String verdict;
        if ("approve".equals(humanDecision)) {
            verdict = "pass";
        } else if ("reject".equals(humanDecision)) {
            verdict = "reject";
        } else {
            verdict = String.valueOf(execution.getVariable("auditVerdict"));
        }

        jdbcTemplate.update(
                "INSERT INTO ai_audit_result " +
                        "(result_id, instance_id, business_key, verdict, summary, report_json) " +
                        "VALUES (?, ?, ?, ?, ?, ?)",
                UUID.randomUUID().toString(),
                execution.getProcessInstanceId(),
                String.valueOf(execution.getProcessInstanceBusinessKey()),
                verdict,
                String.valueOf(execution.getVariable("auditSummary")),
                String.valueOf(execution.getVariable("auditReportJson")));
        execution.setVariable("finalVerdict", verdict);
    }
}
