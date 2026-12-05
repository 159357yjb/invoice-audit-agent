package com.example.audit;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/**
 * Java business gateway entry point.
 *
 * The browser only talks to this service. All AI calls are forwarded to the
 * separate Python service, which owns rules, RAG and workflow execution.
 */
@SpringBootApplication
public class AuditGatewayApplication {

    public static void main(String[] args) {
        SpringApplication.run(AuditGatewayApplication.class, args);
    }
}
