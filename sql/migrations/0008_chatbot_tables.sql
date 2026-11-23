-- =============================================================================
-- Migration: 0008_chatbot_tables.sql
-- Description: Chatbot Issue Templates and Query Cache Tables
-- Impact: Creates chatbot_issue_templates and chatbot_query_cache tables for offline campus issue resolution and query caching.
-- Engine: MySQL / InnoDB (utf8mb4)
-- Idempotent: Safe to execute on existing databases (CREATE TABLE IF NOT EXISTS)
-- =============================================================================

CREATE TABLE IF NOT EXISTS chatbot_issue_templates (
  id INT UNSIGNED NOT NULL AUTO_INCREMENT,
  org_id VARCHAR(20) NULL DEFAULT '2000',
  keywords TEXT NOT NULL,
  intent_type VARCHAR(50) NOT NULL DEFAULT 'ticket_draft',
  department VARCHAR(100) NOT NULL,
  category_id INT UNSIGNED NULL,
  default_title VARCHAR(200) NOT NULL,
  response_text TEXT NULL,
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  hit_count INT NOT NULL DEFAULT 0,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_templates_org (org_id),
  KEY idx_templates_dept (department),
  KEY idx_templates_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chatbot_query_cache (
  id INT UNSIGNED NOT NULL AUTO_INCREMENT,
  org_id VARCHAR(20) NULL DEFAULT '2000',
  normalized_query VARCHAR(255) NOT NULL,
  response_json MEDIUMTEXT NOT NULL,
  hit_count INT NOT NULL DEFAULT 1,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_cache_org_query (org_id, normalized_query)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- DOWN
DROP TABLE IF EXISTS chatbot_query_cache;
DROP TABLE IF EXISTS chatbot_issue_templates;
