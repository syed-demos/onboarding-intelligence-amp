-- Local demo database. The same columns are created as Iceberg tables in sql/impala.sql.
-- Document numbers are stored as letters and digits only, so duplicates compare cleanly.

CREATE TABLE customers (
  customer_id TEXT PRIMARY KEY,
  full_name TEXT NOT NULL,
  dob TEXT NOT NULL,
  nationality TEXT NOT NULL,
  doc_type TEXT NOT NULL,
  doc_number TEXT NOT NULL,
  doc_expiry TEXT NOT NULL,
  email TEXT,
  phone TEXT,
  account_number TEXT,
  source TEXT NOT NULL,
  application_id TEXT,
  created_at TEXT NOT NULL,
  address TEXT,
  city TEXT,
  occupation TEXT,
  photo_path TEXT
);

CREATE TABLE applications (
  application_id TEXT PRIMARY KEY,
  reference TEXT NOT NULL,
  customer_id TEXT,
  channel TEXT NOT NULL,
  declared_name TEXT NOT NULL,
  declared_dob TEXT NOT NULL,
  declared_doc_number TEXT NOT NULL,
  doc_type TEXT NOT NULL,
  nationality TEXT,
  email TEXT,
  phone TEXT,
  doc_path TEXT,
  selfie_path TEXT,
  extracted_json TEXT,
  ocr_confidence REAL,
  face_score REAL,
  status TEXT NOT NULL,
  decision_source TEXT,
  customer_message TEXT,
  reviewer_note TEXT,
  submitted_at TEXT NOT NULL,
  processed_at TEXT,
  decided_at TEXT,
  processing_ms INTEGER,
  is_live INTEGER NOT NULL DEFAULT 0,
  address TEXT,
  city TEXT,
  occupation TEXT
);

CREATE UNIQUE INDEX applications_reference ON applications (reference);

CREATE TABLE verification_results (
  result_id TEXT PRIMARY KEY,
  application_id TEXT NOT NULL,
  check_name TEXT NOT NULL,
  outcome TEXT NOT NULL,
  expected TEXT,
  found TEXT,
  checked_at TEXT NOT NULL
);

CREATE TABLE application_events (
  event_id TEXT PRIMARY KEY,
  application_id TEXT NOT NULL,
  from_status TEXT,
  to_status TEXT NOT NULL,
  actor TEXT NOT NULL,
  note TEXT,
  event_at TEXT NOT NULL
);
