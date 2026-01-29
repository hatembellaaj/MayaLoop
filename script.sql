CREATE DATABASE IF NOT EXISTS audio_processing_db;
USE audio_processing_db;

-- Table des processus
CREATE TABLE processes (
    id CHAR(36) PRIMARY KEY,  -- UUID
    call_id VARCHAR(255) NOT NULL,
    campaign_id VARCHAR(255) NOT NULL,
    campaign_name VARCHAR(255),
    status VARCHAR(50) DEFAULT 'in progress',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

ALTER TABLE process_status 
  ADD COLUMN intention_categorie VARCHAR(50) NULL,
  ADD COLUMN intention_sous VARCHAR(100) NULL,
  ADD COLUMN intention_resume TEXT NULL;


-- Table des messages
CREATE TABLE messages (
    id CHAR(36) PRIMARY KEY,  -- UUID
    process_id CHAR(36),
    role ENUM('user', 'assistant') NOT NULL,
    content TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (process_id) REFERENCES processes(id) ON DELETE CASCADE
);
