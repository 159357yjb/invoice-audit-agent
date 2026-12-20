package com.example.audit.config;

import org.activiti.engine.HistoryService;
import org.activiti.engine.ProcessEngine;
import org.activiti.engine.ProcessEngineConfiguration;
import org.activiti.engine.RepositoryService;
import org.activiti.engine.RuntimeService;
import org.activiti.engine.TaskService;
import org.activiti.engine.repository.ProcessDefinition;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class ActivitiConfig {

    private static final Logger log = LoggerFactory.getLogger(ActivitiConfig.class);

    @Bean
    public ProcessEngine processEngine() {
        String url = System.getenv().getOrDefault(
                "ACTIVITY_DB_URL",
                "jdbc:mysql://127.0.0.1:3306/invoice_audit?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Shanghai&characterEncoding=utf8");
        String username = System.getenv().getOrDefault("MYSQL_USER", "root");
        String password = System.getenv().getOrDefault("MYSQL_PASSWORD", "");

        ProcessEngineConfiguration config = ProcessEngineConfiguration
                .createStandaloneProcessEngineConfiguration()
                .setJdbcUrl(url)
                .setJdbcUsername(username)
                .setJdbcPassword(password)
                .setJdbcDriver("com.mysql.cj.jdbc.Driver")
                .setDatabaseSchemaUpdate(ProcessEngineConfiguration.DB_SCHEMA_UPDATE_TRUE);

        ProcessEngine engine = config.buildProcessEngine();
        deployProcessIfMissing(engine);
        return engine;
    }

    private void deployProcessIfMissing(ProcessEngine engine) {
        RepositoryService repository = engine.getRepositoryService();
        ProcessDefinition existing = repository.createProcessDefinitionQuery()
                .processDefinitionKey("expenseApproval")
                .latestVersion()
                .singleResult();
        if (existing == null) {
            repository.createDeployment()
                    .addClasspathResource("processes/expense-approval.bpmn20.xml")
                    .disableSchemaValidation()
                    .deploy();
            log.info("Deployed expenseApproval BPMN process");
        }
    }

    @Bean
    public RepositoryService repositoryService(ProcessEngine engine) {
        return engine.getRepositoryService();
    }

    @Bean
    public RuntimeService runtimeService(ProcessEngine engine) {
        return engine.getRuntimeService();
    }

    @Bean
    public TaskService taskService(ProcessEngine engine) {
        return engine.getTaskService();
    }

    @Bean
    public HistoryService historyService(ProcessEngine engine) {
        return engine.getHistoryService();
    }

}
