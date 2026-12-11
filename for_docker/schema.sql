SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS collection_runs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    started_at DATETIME(6) NOT NULL,
    finished_at DATETIME(6) NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    max_pages INT UNSIGNED NOT NULL,
    requested_sources JSON NOT NULL,
    model_enabled BOOLEAN NOT NULL,
    status ENUM('running', 'complete', 'partial', 'interrupted', 'failed') NOT NULL,
    collected_count INT UNSIGNED NOT NULL DEFAULT 0,
    review_count INT UNSIGNED NOT NULL DEFAULT 0,
    failed_sources JSON NULL,
    failure_reason TEXT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs;

CREATE TABLE IF NOT EXISTS notices (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    source VARCHAR(100) NOT NULL,
    detail_url TEXT NOT NULL,
    detail_url_hash BINARY(32) NOT NULL,
    title TEXT NOT NULL,
    published DATE NOT NULL,
    category TEXT NOT NULL,
    screening_status ENUM('仅初筛', '模型通过', '待复核') NOT NULL,
    review_reason TEXT NULL,
    procuring_party_names JSON NULL,
    detail_failure_reason TEXT NULL,
    first_run_id BIGINT UNSIGNED NOT NULL,
    last_run_id BIGINT UNSIGNED NOT NULL,
    CONSTRAINT uq_notice_source_link UNIQUE (source, detail_url_hash),
    CONSTRAINT fk_notice_first_run FOREIGN KEY (first_run_id) REFERENCES collection_runs (id),
    CONSTRAINT fk_notice_last_run FOREIGN KEY (last_run_id) REFERENCES collection_runs (id),
    INDEX ix_notice_published (published),
    INDEX ix_notice_screening_date (screening_status, published)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs;
