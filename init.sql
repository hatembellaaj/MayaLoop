CREATE DATABASE IF NOT EXISTS audio_processing_db;
USE audio_processing_db;

CREATE TABLE IF NOT EXISTS process_status (
    process_id VARCHAR(100) PRIMARY KEY,
    client_ip VARCHAR(45) NOT NULL,
    client_port INT NOT NULL,
    server_port INT NOT NULL,
    status ENUM('En cours', 'Termine', 'Echec', 'Supprime') NOT NULL DEFAULT 'En cours',
    dictated_number VARCHAR(20) NULL,  -- Stocke le numéro dicté par l'utilisateur
    history JSON NULL,  -- Stocke l'historique sous forme JSON
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE process_status ADD COLUMN nom VARCHAR(100);
ALTER TABLE process_status ADD COLUMN prenom VARCHAR(100);


CREATE TABLE IF NOT EXISTS logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    process_id VARCHAR(100),
    log_message TEXT,
    log_level ENUM('INFO', 'WARNING', 'ERROR'),
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (process_id) REFERENCES process_status(process_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audio_records (
    id INT AUTO_INCREMENT PRIMARY KEY,
    process_id VARCHAR(100),
    audio_path VARCHAR(255),
    transcription TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (process_id) REFERENCES process_status(process_id) ON DELETE CASCADE
);

