-- Iceberg tables for Cloudera Data Warehouse. Run with scripts/load_impala.py, which
-- replaces {database} with IMPALA_DATABASE (default onboarding).
-- format-version 2 is what allows the bank's UPDATE and the re-upload DELETE.
-- Impala has no unique constraints. The application checks duplicates before it writes.

CREATE DATABASE IF NOT EXISTS {database};

CREATE TABLE IF NOT EXISTS {database}.customers (
  customer_id STRING,
  full_name STRING,
  dob STRING,
  nationality STRING,
  doc_type STRING,
  doc_number STRING,
  doc_expiry STRING,
  email STRING,
  phone STRING,
  account_number STRING,
  source STRING,
  application_id STRING,
  created_at STRING,
  address STRING,
  city STRING,
  occupation STRING,
  photo_path STRING
) STORED AS ICEBERG
TBLPROPERTIES ('format-version'='2');

CREATE TABLE IF NOT EXISTS {database}.applications (
  application_id STRING,
  reference STRING,
  customer_id STRING,
  channel STRING,
  declared_name STRING,
  declared_dob STRING,
  declared_doc_number STRING,
  doc_type STRING,
  nationality STRING,
  email STRING,
  phone STRING,
  doc_path STRING,
  selfie_path STRING,
  extracted_json STRING,
  ocr_confidence DOUBLE,
  face_score DOUBLE,
  status STRING,
  decision_source STRING,
  customer_message STRING,
  reviewer_note STRING,
  submitted_at STRING,
  processed_at STRING,
  decided_at STRING,
  processing_ms BIGINT,
  is_live BIGINT,
  address STRING,
  city STRING,
  occupation STRING
) STORED AS ICEBERG
TBLPROPERTIES ('format-version'='2');

CREATE TABLE IF NOT EXISTS {database}.verification_results (
  result_id STRING,
  application_id STRING,
  check_name STRING,
  outcome STRING,
  expected STRING,
  found STRING,
  checked_at STRING
) STORED AS ICEBERG
TBLPROPERTIES ('format-version'='2');

CREATE TABLE IF NOT EXISTS {database}.application_events (
  event_id STRING,
  application_id STRING,
  from_status STRING,
  to_status STRING,
  actor STRING,
  note STRING,
  event_at STRING
) STORED AS ICEBERG
TBLPROPERTIES ('format-version'='2');
