"""InnoDB tables for the support and commerce MySQL schemas."""

GUARD = """
CREATE TABLE IF NOT EXISTS transaction_guard (id INT PRIMARY KEY) ENGINE=InnoDB;
INSERT IGNORE INTO transaction_guard(id) VALUES(1);
"""

TICKETS = GUARD + """
CREATE TABLE IF NOT EXISTS tickets (
    id INT PRIMARY KEY AUTO_INCREMENT, username VARCHAR(255) NOT NULL, title TEXT NOT NULL,
    description TEXT NOT NULL, status VARCHAR(32) NOT NULL DEFAULT '待处理',
    created_at VARCHAR(40) NOT NULL, idempotency_key VARCHAR(120) UNIQUE
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS audit_logs (
    id INT PRIMARY KEY AUTO_INCREMENT, ticket_id INT NOT NULL, action VARCHAR(50) NOT NULL,
    old_value TEXT, new_value TEXT, operator VARCHAR(255) NOT NULL DEFAULT 'system',
    created_at VARCHAR(40) NOT NULL, idempotency_key VARCHAR(120) UNIQUE
) ENGINE=InnoDB;
"""

USERS = """
CREATE TABLE IF NOT EXISTS users (
    id INT PRIMARY KEY AUTO_INCREMENT, username VARCHAR(255) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL, role VARCHAR(10) NOT NULL DEFAULT 'user', created_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB;
"""

COMMERCE = GUARD + """
CREATE TABLE IF NOT EXISTS products (
    sku VARCHAR(32) PRIMARY KEY, name VARCHAR(120) NOT NULL, category VARCHAR(20) NOT NULL,
    price_cents INT NOT NULL CHECK(price_cents>0), description TEXT NOT NULL,
    active BOOLEAN NOT NULL, updated_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS orders (
    id VARCHAR(32) PRIMARY KEY, owner VARCHAR(50) NOT NULL, status VARCHAR(20) NOT NULL,
    created_at VARCHAR(40) NOT NULL, delivered_at VARCHAR(40),
    INDEX orders_owner(owner,created_at)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS order_items (
    order_id VARCHAR(32) NOT NULL, sku VARCHAR(32) NOT NULL, name VARCHAR(120) NOT NULL,
    unit_price_cents INT NOT NULL, quantity INT NOT NULL, PRIMARY KEY(order_id,sku),
    FOREIGN KEY(order_id) REFERENCES orders(id), FOREIGN KEY(sku) REFERENCES products(sku)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS order_operations (
    id VARCHAR(32) PRIMARY KEY, actor VARCHAR(50) NOT NULL, payload TEXT NOT NULL,
    order_id VARCHAR(32) NOT NULL, FOREIGN KEY(order_id) REFERENCES orders(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS tracking_events (
    id BIGINT PRIMARY KEY AUTO_INCREMENT, order_id VARCHAR(32) NOT NULL,
    carrier VARCHAR(120) NOT NULL, tracking_number VARCHAR(120) NOT NULL,
    status VARCHAR(20) NOT NULL, note TEXT NOT NULL, created_at VARCHAR(40) NOT NULL,
    INDEX tracking_order(order_id,id), FOREIGN KEY(order_id) REFERENCES orders(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS cases (
    id VARCHAR(32) PRIMARY KEY, order_id VARCHAR(32) NOT NULL, owner VARCHAR(50) NOT NULL,
    sku VARCHAR(32) NOT NULL, kind VARCHAR(24) NOT NULL, reason VARCHAR(300) NOT NULL,
    status VARCHAR(24) NOT NULL, amount_cents BIGINT NOT NULL, public_note VARCHAR(500) NOT NULL DEFAULT '',
    reference VARCHAR(120), created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
    version INT NOT NULL DEFAULT 1,
    active_sku VARCHAR(32) GENERATED ALWAYS AS (CASE WHEN status <> 'rejected' THEN sku END) STORED,
    refunded_reference VARCHAR(120) GENERATED ALWAYS AS (CASE WHEN status = 'refunded' THEN reference END) STORED,
    UNIQUE KEY one_active_case_per_item(order_id,active_sku), UNIQUE KEY payment_reference(refunded_reference),
    INDEX cases_owner(owner,created_at), FOREIGN KEY(order_id,sku) REFERENCES order_items(order_id,sku)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS operations (
    id VARCHAR(32) PRIMARY KEY, owner VARCHAR(50) NOT NULL, payload TEXT NOT NULL,
    case_id VARCHAR(32) NOT NULL, FOREIGN KEY(case_id) REFERENCES cases(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS business_audit (
    id BIGINT PRIMARY KEY AUTO_INCREMENT, subject VARCHAR(32) NOT NULL, actor VARCHAR(50) NOT NULL,
    action VARCHAR(72) NOT NULL, previous_status VARCHAR(50), new_status VARCHAR(50) NOT NULL,
    created_at VARCHAR(40) NOT NULL, INDEX audit_subject(subject,id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS simulated_payments (
    order_id VARCHAR(32) PRIMARY KEY, reference VARCHAR(120) UNIQUE NOT NULL,
    amount_cents BIGINT NOT NULL CHECK(amount_cents>0), FOREIGN KEY(order_id) REFERENCES orders(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS replacement_stock (
    sku VARCHAR(32) PRIMARY KEY, family VARCHAR(32) NOT NULL,
    available INT NOT NULL CHECK(available>=0), FOREIGN KEY(sku) REFERENCES products(sku)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS automated_cases (
    case_id VARCHAR(32) PRIMARY KEY, stage VARCHAR(50) NOT NULL, exception_reason VARCHAR(500),
    return_tracking VARCHAR(120) UNIQUE, replacement_sku VARCHAR(32), quantity INT NOT NULL,
    reserved BOOLEAN NOT NULL DEFAULT 0, FOREIGN KEY(case_id) REFERENCES cases(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS fulfillment_holds (
    order_id VARCHAR(32) PRIMARY KEY, case_id VARCHAR(32) NOT NULL,
    state VARCHAR(12) NOT NULL CHECK(state IN ('held','closed')),
    FOREIGN KEY(order_id) REFERENCES orders(id), FOREIGN KEY(case_id) REFERENCES cases(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS provider_jobs (
    id VARCHAR(48) PRIMARY KEY, case_id VARCHAR(32) NOT NULL, payload TEXT NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'queued', due_at DOUBLE NOT NULL, attempts INT NOT NULL DEFAULT 0,
    INDEX provider_jobs_due(status,due_at), FOREIGN KEY(case_id) REFERENCES cases(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS provider_inbox (
    event_id VARCHAR(120) PRIMARY KEY, job_id VARCHAR(48) NOT NULL, digest CHAR(64) NOT NULL,
    FOREIGN KEY(job_id) REFERENCES provider_jobs(id)
) ENGINE=InnoDB;
"""
