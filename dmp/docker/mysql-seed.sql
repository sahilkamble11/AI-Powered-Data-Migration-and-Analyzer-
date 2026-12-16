-- Demo data for the bundled development MySQL container (portable: MySQL 8 and MariaDB).
CREATE DATABASE IF NOT EXISTS demo;
USE demo;
DROP TABLE IF EXISTS orders; DROP TABLE IF EXISTS customers;
CREATE TABLE customers (
  id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY, email VARCHAR(120) NOT NULL UNIQUE, name VARCHAR(80),
  balance DECIMAL(12,2), active TINYINT(1) DEFAULT 1, created_at DATETIME,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB;
CREATE TABLE orders (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, customer_id INT UNSIGNED NOT NULL, total DECIMAL(10,2) NOT NULL,
  status ENUM('new','paid','shipped') NOT NULL, notes TEXT, payload JSON NULL, placed_at DATETIME NOT NULL,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, KEY (updated_at)
) ENGINE=InnoDB;
CREATE TEMPORARY TABLE digits (d INT);
INSERT INTO digits VALUES (0),(1),(2),(3),(4),(5),(6),(7),(8),(9);
INSERT INTO customers (email, name, balance, active, created_at)
SELECT CONCAT('user', n.seq, '@example.com'), CONCAT('User ', n.seq), n.seq * 1.25, n.seq % 2,
       TIMESTAMP('2024-01-01 00:00:00') + INTERVAL n.seq MINUTE
FROM (SELECT a.d + b.d*10 + c.d*100 + e.d*1000 + 1 AS seq FROM digits a, digits b, digits c, digits e) n WHERE n.seq <= 2500;
INSERT INTO orders (customer_id, total, status, notes, payload, placed_at)
SELECT 1 + (n.seq % 2500), (n.seq % 500) + 0.99, ELT(1 + n.seq % 3, 'new', 'paid', 'shipped'),
       IF(n.seq % 7 = 0, NULL, CONCAT('Order note ', n.seq)), JSON_OBJECT('seq', n.seq), TIMESTAMP('2024-02-01 00:00:00') + INTERVAL n.seq MINUTE
FROM (SELECT a.d + b.d*10 + c.d*100 + e.d*1000 + 1 AS seq FROM digits a, digits b, digits c, digits e) n WHERE n.seq <= 9000;
