package com.example.audit.common;

/** Raised when the downstream Python AI service is unreachable or returns an error. */
public class AiServiceException extends RuntimeException {

    public AiServiceException(String message) {
        super(message);
    }

    public AiServiceException(String message, Throwable cause) {
        super(message, cause);
    }
}
