-- Optional export extension for ls-v2-1. The legacy tables and vectors are unchanged.
PRAGMA foreign_keys = ON;

CREATE TABLE ls_parent_blocks (
  parent_id TEXT PRIMARY KEY REFERENCES clauses(article_id),
  doc_id TEXT NOT NULL,
  version_id TEXT NOT NULL,
  chapter_path TEXT NOT NULL,
  display_title TEXT NOT NULL,
  is_complete INTEGER NOT NULL CHECK (is_complete IN (0, 1))
);

CREATE TABLE ls_parent_members (
  rowid INTEGER PRIMARY KEY REFERENCES clauses(rowid),
  parent_id TEXT NOT NULL REFERENCES ls_parent_blocks(parent_id),
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  kind TEXT NOT NULL,
  table_header_rowid INTEGER REFERENCES clauses(rowid),
  UNIQUE (parent_id, ordinal)
);

CREATE TABLE ls_pdf_spans (
  rowid INTEGER NOT NULL REFERENCES clauses(rowid),
  page INTEGER NOT NULL CHECK (page >= 1),
  start_utf16 INTEGER NOT NULL CHECK (start_utf16 >= 0),
  end_utf16 INTEGER NOT NULL CHECK (end_utf16 > start_utf16),
  PRIMARY KEY (rowid, page, start_utf16)
) WITHOUT ROWID;
