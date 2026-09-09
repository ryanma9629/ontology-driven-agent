-- Import the PKDD'99/Berka pipe-delimited source files into PostgreSQL.
-- bootstrap.sh runs psql with the extracted source directory as its working
-- directory, so \copy can use the same relative paths in Docker and local modes.

BEGIN;

CREATE SCHEMA IF NOT EXISTS berka;
DROP TABLE IF EXISTS berka.payment_card CASCADE;
DROP TABLE IF EXISTS berka.account_transaction CASCADE;
DROP TABLE IF EXISTS berka.payment_order CASCADE;
DROP TABLE IF EXISTS berka.loan CASCADE;
DROP TABLE IF EXISTS berka.account_authorization CASCADE;
DROP TABLE IF EXISTS berka.account CASCADE;
DROP TABLE IF EXISTS berka.client CASCADE;
DROP TABLE IF EXISTS berka.district CASCADE;

CREATE TABLE berka.district (
    district_id integer PRIMARY KEY,
    name text NOT NULL,
    region text NOT NULL,
    population integer NOT NULL,
    municipalities_lt_499 integer NOT NULL,
    municipalities_500_1999 integer NOT NULL,
    municipalities_2000_9999 integer NOT NULL,
    municipalities_ge_10000 integer NOT NULL,
    cities integer NOT NULL,
    urban_population_pct numeric(5, 2) NOT NULL,
    average_salary integer NOT NULL,
    unemployment_rate_1995 numeric(5, 2),
    unemployment_rate_1996 numeric(5, 2) NOT NULL,
    entrepreneurs_per_1000 integer NOT NULL,
    crimes_1995 integer,
    crimes_1996 integer NOT NULL
);

CREATE TABLE berka.client (
    client_id integer PRIMARY KEY,
    birth_number text NOT NULL,
    district_id integer NOT NULL REFERENCES berka.district(district_id)
);

CREATE TABLE berka.account (
    account_id integer PRIMARY KEY,
    district_id integer NOT NULL REFERENCES berka.district(district_id),
    statement_frequency text NOT NULL,
    opened_on date NOT NULL
);

CREATE TABLE berka.account_authorization (
    authorization_id integer PRIMARY KEY,
    client_id integer NOT NULL REFERENCES berka.client(client_id),
    account_id integer NOT NULL REFERENCES berka.account(account_id),
    authorization_role text NOT NULL
);

CREATE TABLE berka.payment_card (
    card_id integer PRIMARY KEY,
    authorization_id integer NOT NULL REFERENCES berka.account_authorization(authorization_id),
    card_type text NOT NULL,
    issued_on date NOT NULL
);

CREATE TABLE berka.loan (
    loan_id integer PRIMARY KEY,
    account_id integer NOT NULL REFERENCES berka.account(account_id),
    originated_on date NOT NULL,
    amount integer NOT NULL,
    duration_months integer NOT NULL,
    monthly_payment numeric(12, 2) NOT NULL,
    status text NOT NULL
);

CREATE TABLE berka.payment_order (
    payment_order_id integer PRIMARY KEY,
    account_id integer NOT NULL REFERENCES berka.account(account_id),
    recipient_bank_code text NOT NULL,
    recipient_account_number text NOT NULL,
    amount numeric(12, 2) NOT NULL,
    purpose_code text
);

CREATE TABLE berka.account_transaction (
    transaction_id integer PRIMARY KEY,
    account_id integer NOT NULL REFERENCES berka.account(account_id),
    posted_on date NOT NULL,
    direction text NOT NULL,
    operation text,
    amount numeric(12, 2) NOT NULL,
    balance numeric(12, 2) NOT NULL,
    purpose_code text,
    counterparty_bank_code text,
    counterparty_account_number text
);

CREATE INDEX account_district_id_idx ON berka.account(district_id);
CREATE INDEX account_authorization_client_id_idx ON berka.account_authorization(client_id);
CREATE INDEX account_authorization_account_id_idx ON berka.account_authorization(account_id);
CREATE INDEX payment_card_authorization_id_idx ON berka.payment_card(authorization_id);
CREATE INDEX loan_account_id_idx ON berka.loan(account_id);
CREATE INDEX payment_order_account_id_idx ON berka.payment_order(account_id);
CREATE INDEX account_transaction_account_id_idx ON berka.account_transaction(account_id);
CREATE INDEX account_transaction_posted_on_idx ON berka.account_transaction(posted_on);

CREATE TEMP TABLE district_source (
    district_id text, name text, region text, population text, municipalities_lt_499 text,
    municipalities_500_1999 text, municipalities_2000_9999 text, municipalities_ge_10000 text,
    cities text, urban_population_pct text, average_salary text, unemployment_rate_1995 text,
    unemployment_rate_1996 text, entrepreneurs_per_1000 text, crimes_1995 text, crimes_1996 text
);
\copy district_source FROM 'district.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.district
SELECT district_id::integer, name, region, population::integer, municipalities_lt_499::integer,
       municipalities_500_1999::integer, municipalities_2000_9999::integer,
       municipalities_ge_10000::integer, cities::integer, urban_population_pct::numeric,
       average_salary::integer, NULLIF(unemployment_rate_1995, '?')::numeric, unemployment_rate_1996::numeric,
       entrepreneurs_per_1000::integer, NULLIF(crimes_1995, '?')::integer, crimes_1996::integer
FROM district_source;

CREATE TEMP TABLE client_source (client_id text, birth_number text, district_id text);
\copy client_source FROM 'client.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.client
SELECT client_id::integer, birth_number, district_id::integer FROM client_source;

CREATE TEMP TABLE account_source (account_id text, district_id text, statement_frequency text, opened_on text);
\copy account_source FROM 'account.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.account
SELECT account_id::integer, district_id::integer, statement_frequency,
       make_date(1900 + substring(opened_on, 1, 2)::integer,
                 substring(opened_on, 3, 2)::integer, substring(opened_on, 5, 2)::integer)
FROM account_source;

CREATE TEMP TABLE authorization_source (authorization_id text, client_id text, account_id text, authorization_role text);
\copy authorization_source FROM 'disp.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.account_authorization
SELECT authorization_id::integer, client_id::integer, account_id::integer, authorization_role
FROM authorization_source;

CREATE TEMP TABLE card_source (card_id text, authorization_id text, card_type text, issued_on text);
\copy card_source FROM 'card.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.payment_card
SELECT card_id::integer, authorization_id::integer, card_type,
       make_date(1900 + substring(issued_on, 1, 2)::integer,
                 substring(issued_on, 3, 2)::integer, substring(issued_on, 5, 2)::integer)
FROM card_source;

CREATE TEMP TABLE loan_source (loan_id text, account_id text, originated_on text, amount text, duration_months text, monthly_payment text, status text);
\copy loan_source FROM 'loan.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.loan
SELECT loan_id::integer, account_id::integer,
       make_date(1900 + substring(originated_on, 1, 2)::integer,
                 substring(originated_on, 3, 2)::integer, substring(originated_on, 5, 2)::integer),
       amount::integer, duration_months::integer, monthly_payment::numeric, status
FROM loan_source;

CREATE TEMP TABLE payment_order_source (payment_order_id text, account_id text, recipient_bank_code text, recipient_account_number text, amount text, purpose_code text);
\copy payment_order_source FROM 'order.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.payment_order
SELECT payment_order_id::integer, account_id::integer, recipient_bank_code, recipient_account_number,
       amount::numeric, NULLIF(purpose_code, '')
FROM payment_order_source;

CREATE TEMP TABLE transaction_source (
    transaction_id text, account_id text, posted_on text, direction text, operation text,
    amount text, balance text, purpose_code text, counterparty_bank_code text,
    counterparty_account_number text
);
\copy transaction_source FROM 'trans.asc' WITH (FORMAT csv, HEADER true, DELIMITER ';', QUOTE '"')
INSERT INTO berka.account_transaction
SELECT transaction_id::integer, account_id::integer,
       make_date(1900 + substring(posted_on, 1, 2)::integer,
                 substring(posted_on, 3, 2)::integer, substring(posted_on, 5, 2)::integer),
       direction, NULLIF(operation, ''), amount::numeric, balance::numeric, NULLIF(purpose_code, ''),
       NULLIF(counterparty_bank_code, ''), NULLIF(counterparty_account_number, '')
FROM transaction_source;

CREATE VIEW berka.district_economic_snapshot AS
SELECT
    district_id,
    1995::integer AS observed_year,
    unemployment_rate_1995 AS unemployment_rate,
    crimes_1995 AS crime_count,
    crimes_1995 * 1000.0 / NULLIF(population, 0) AS crime_rate_per_1000_residents
FROM berka.district
UNION ALL
SELECT
    district_id,
    1996::integer AS observed_year,
    unemployment_rate_1996 AS unemployment_rate,
    crimes_1996 AS crime_count,
    crimes_1996 * 1000.0 / NULLIF(population, 0) AS crime_rate_per_1000_residents
FROM berka.district;

COMMIT;
