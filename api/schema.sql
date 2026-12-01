CREATE TABLE IF NOT EXISTS news (
  url          TEXT PRIMARY KEY,
  source_url   TEXT,
  image        TEXT,
  description  TEXT,
  thumb_tries  INTEGER,
  title        TEXT NOT NULL,
  nationality  TEXT,
  publisher    TEXT,
  pref         TEXT,
  topic        TEXT,
  detected_at  TEXT,
  collected_at TEXT,
  first_seen   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS news_detected_idx ON news (detected_at DESC);

CREATE TABLE IF NOT EXISTS courts (
  id          INTEGER PRIMARY KEY,
  date        TEXT NOT NULL,
  pref        TEXT,
  cat         TEXT,
  case_no     TEXT,
  case_name   TEXT,
  court       TEXT,
  result      TEXT,
  lower_court TEXT,
  kind        TEXT,
  url         TEXT,
  pdf         TEXT
);
CREATE INDEX IF NOT EXISTS courts_date_idx ON courts (date DESC);
CREATE INDEX IF NOT EXISTS courts_cat_idx ON courts (cat, date DESC);

CREATE TABLE IF NOT EXISTS cases (
  url      TEXT PRIMARY KEY,
  date     TEXT NOT NULL,
  pref     TEXT,
  cat      TEXT,
  title    TEXT NOT NULL,
  descr    TEXT,
  media    TEXT,
  sentence TEXT,
  years    REAL,
  status   TEXT NOT NULL DEFAULT 'judgment'
);

CREATE TABLE IF NOT EXISTS wanted (
  name       TEXT NOT NULL,
  agency     TEXT NOT NULL DEFAULT '',
  age        INTEGER,
  photo      TEXT,
  features   TEXT,
  charges    TEXT,
  url        TEXT,
  source     TEXT,
  first_seen TEXT NOT NULL DEFAULT (datetime('now')),
  last_seen  TEXT NOT NULL DEFAULT (datetime('now')),
  active     INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (name, agency)
);

CREATE TABLE IF NOT EXISTS ingest_log (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  ran_at        TEXT NOT NULL DEFAULT (datetime('now')),
  source        TEXT NOT NULL,
  ok            INTEGER NOT NULL,
  rows_affected INTEGER,
  error         TEXT
);

CREATE TABLE IF NOT EXISTS messages (
  id         TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  kind       TEXT NOT NULL,
  target     TEXT,
  message    TEXT NOT NULL,
  email      TEXT,
  ip_hash    TEXT NOT NULL,
  user_agent TEXT,
  status     TEXT NOT NULL DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS messages_ip_idx ON messages (ip_hash, created_at);
CREATE INDEX IF NOT EXISTS messages_created_idx ON messages (created_at);
