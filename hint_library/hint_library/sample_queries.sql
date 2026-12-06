-- 1 single table, equality filter
SELECT * FROM employees e WHERE e.employee_id = 100;

-- 2 leading wildcard LIKE
SELECT * FROM customers c WHERE c.last_name LIKE '%son';

-- 3 function on column
SELECT * FROM employees e WHERE UPPER(e.last_name) = 'KING';

-- 4 small + large table join (explicit JOIN)
SELECT e.last_name, d.department_name
FROM employees e JOIN departments d ON e.department_id = d.department_id
WHERE d.location_id = 1700;

-- 5 two large tables, no filter (implicit join)
SELECT o.order_id, i.product_id FROM orders o, order_items i WHERE o.order_id = i.order_id;

-- 6 two large tables with filter
SELECT o.order_id, c.cust_name FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE c.customer_id = 42;

-- 7 four-table join
SELECT c.cust_name, o.order_id, i.product_id, d.department_name
FROM customers c
JOIN orders o ON c.customer_id = o.customer_id
JOIN order_items i ON o.order_id = i.order_id
JOIN departments d ON c.dept_id = d.department_id;

-- 8 large aggregate, no filter
SELECT department_id, COUNT(*), AVG(salary) FROM employees GROUP BY department_id;

-- 9 row limit
SELECT * FROM orders o WHERE o.status = 'OPEN' ORDER BY o.order_date DESC FETCH FIRST 10 ROWS ONLY;

-- 10 cartesian product warning
SELECT * FROM employees e, departments d;
