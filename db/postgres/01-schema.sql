-- Demo schema + data for DB_BACKEND=postgres (same data as the SQLite sandbox).
-- Loaded automatically by the postgres service in docker-compose.yml.
-- COMMENT ON notes are read by the agent and included in the LLM prompt.

CREATE TABLE customers (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL,
    city        TEXT,
    joined_date DATE
);

CREATE TABLE products (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,
    category TEXT,
    price    NUMERIC(10, 2) NOT NULL,
    stock    INTEGER DEFAULT 0
);

CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    product_id  INTEGER NOT NULL REFERENCES products(id),
    quantity    INTEGER NOT NULL DEFAULT 1,
    order_date  DATE,
    status      TEXT CHECK (status IN ('completed', 'pending', 'cancelled'))
);

COMMENT ON TABLE orders IS 'One row per order line. Revenue/sales/spend = SUM(products.price * orders.quantity) over completed orders only, unless the question says otherwise. "Placed an order" counts any status.';
COMMENT ON COLUMN orders.status IS 'Only: completed, pending, cancelled. Revenue and quantity sold count completed only.';
COMMENT ON COLUMN orders.order_date IS 'Can be NULL — exclude with IS NOT NULL for date logic.';
COMMENT ON COLUMN products.category IS 'Only: Electronics, Furniture, Stationery.';
COMMENT ON COLUMN products.price IS 'Unit price. There is no price column on orders — join products.';
COMMENT ON TABLE customers IS 'Some customers have no orders.';

INSERT INTO customers VALUES
  (1, 'Alice Johnson', 'alice@example.com', 'New York', '2022-01-15'),
  (2, 'Bob Smith', 'bob@example.com', 'Los Angeles', '2022-03-20'),
  (3, 'Carol White', 'carol@example.com', 'Chicago', '2021-11-08'),
  (4, 'David Lee', 'david@example.com', 'Houston', '2023-02-14'),
  (5, 'Eva Brown', 'eva@example.com', 'Phoenix', '2022-07-30'),
  (6, 'Frank Davis', 'frank@example.com', 'San Antonio', '2021-05-19'),
  (7, 'Grace Wilson', 'grace@example.com', 'New York', '2023-06-01'),
  (8, 'Henry Moore', 'henry@example.com', 'Los Angeles', '2022-09-12'),
  (9, 'Isla Carter', 'isla@example.com', 'Miami', '2023-08-10'),
  (10, 'Jack Turner', 'jack@example.com', 'Seattle', '2022-12-05');

INSERT INTO products VALUES
  (1, 'Laptop Pro 15', 'Electronics', 1299.99, 45),
  (2, 'Wireless Mouse', 'Electronics', 29.99, 200),
  (3, 'Mechanical Keyboard', 'Electronics', 89.99, 150),
  (4, 'USB-C Hub', 'Electronics', 49.99, 300),
  (5, 'Standing Desk', 'Furniture', 599.99, 20),
  (6, 'Ergonomic Chair', 'Furniture', 449.99, 35),
  (7, 'Notebook Set', 'Stationery', 12.99, 500),
  (8, 'Ballpoint Pens', 'Stationery', 5.99, 800),
  (9, 'Monitor 27"', 'Electronics', 399.99, 60),
  (10, 'Webcam HD', 'Electronics', 79.99, 120),
  (11, 'Gaming Chair X', 'Furniture', 899.99, 10),
  (12, 'Smart Light Kit', 'Electronics', 129.99, 75);

INSERT INTO orders VALUES
  (1, 1, 1, 1, '2024-01-10', 'completed'),
  (2, 1, 2, 2, '2024-01-15', 'completed'),
  (3, 2, 3, 1, '2024-01-20', 'completed'),
  (4, 3, 5, 1, '2024-02-01', 'completed'),
  (5, 4, 9, 2, '2024-02-10', 'completed'),
  (6, 5, 6, 1, '2024-02-15', 'completed'),
  (7, 2, 4, 3, '2024-02-20', 'completed'),
  (8, 6, 1, 1, '2024-03-01', 'completed'),
  (9, 7, 10, 2, '2024-03-05', 'completed'),
  (10, 8, 7, 5, '2024-03-10', 'completed'),
  (11, 1, 9, 1, '2024-03-12', 'completed'),
  (12, 3, 2, 4, '2024-03-15', 'completed'),
  (13, 4, 3, 2, '2024-03-18', 'pending'),
  (14, 5, 8, 10, '2024-03-20', 'completed'),
  (15, 6, 4, 2, '2024-03-22', 'completed'),
  (16, 7, 5, 1, '2024-03-25', 'cancelled'),
  (17, 2, 1, 1, '2024-03-28', 'pending'),
  (18, 8, 6, 1, '2024-04-01', 'completed'),
  (19, 2, 2, 1, '2024-04-05', 'cancelled'),
  (20, 2, 3, 2, '2024-04-06', 'cancelled'),
  (21, 4, 1, 1, '2024-04-07', 'cancelled'),
  (22, 4, 5, 1, '2024-04-08', 'cancelled'),
  (23, 5, 6, 1, '2024-04-09', 'cancelled'),
  (24, 5, 7, 3, '2024-04-10', 'cancelled'),
  (25, 1, 1, 1, '2024-04-10', 'completed'),
  (26, 1, 1, 1, '2024-04-10', 'completed'),
  (27, 3, 2, 2, '2024-04-10', 'completed'),
  (28, 6, 3, 1, NULL, 'completed'),
  (29, 7, 4, 2, NULL, 'pending');
