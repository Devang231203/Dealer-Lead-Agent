-- 1. Conversion rate by lead source
-- Which channels bring leads that actually buy? Helps the manager decide where
-- to spend marketing money. Conversion rate = bought leads / all leads, in %.
SELECT
    source,
    COUNT(*) AS leads,
    SUM(CASE WHEN outcome = 'bought' THEN 1 ELSE 0 END) AS bought,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'bought' THEN 1 ELSE 0 END) / COUNT(*), 1) AS conversion_pct
FROM leads
GROUP BY source
ORDER BY conversion_pct DESC;

-- 2. Conversion rate by salesperson
-- How well does each salesperson turn leads into sales? The JOIN adds the
-- salesperson's name from the salespeople table.
SELECT
    l.salesperson_id,
    s.salesperson_name,
    COUNT(*) AS leads,
    SUM(CASE WHEN l.outcome = 'bought' THEN 1 ELSE 0 END) AS bought,
    ROUND(100.0 * SUM(CASE WHEN l.outcome = 'bought' THEN 1 ELSE 0 END) / COUNT(*), 1) AS conversion_pct
FROM leads AS l
JOIN salespeople AS s ON s.salesperson_id = l.salesperson_id
GROUP BY l.salesperson_id, s.salesperson_name
ORDER BY conversion_pct DESC;

-- 3. Open leads with no contact in the last 7 days
-- Leads that have not bought and nobody has spoken to for more than a week.
-- These are at risk of going cold. Test-drive leads are listed first because
-- they were the warmest.
SELECT
    lead_id,
    customer_name,
    source,
    car_model,
    test_drive_booked,
    days_since_last_contact,
    salesperson_id
FROM leads
WHERE outcome = 'not_bought'
  AND days_since_last_contact > 7
ORDER BY test_drive_booked DESC, days_since_last_contact ASC;

-- 4. Conversion rate and average budget by car model
-- Which models sell best, and what customers expect to spend on each.
SELECT
    car_model,
    COUNT(*) AS leads,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'bought' THEN 1 ELSE 0 END) / COUNT(*), 1) AS conversion_pct,
    ROUND(AVG(budget_lakh), 2) AS avg_budget_lakh
FROM leads
GROUP BY car_model
ORDER BY conversion_pct DESC;

-- 5. Leads that booked a test drive but have not bought
-- Customers who were interested enough to drive the car but did not buy yet:
-- the best follow-up list. Most recently contacted first.
SELECT
    lead_id,
    customer_name,
    car_model,
    finance_enquiry,
    days_since_last_contact,
    salesperson_id
FROM leads
WHERE test_drive_booked = 1
  AND outcome = 'not_bought'
ORDER BY days_since_last_contact ASC;
