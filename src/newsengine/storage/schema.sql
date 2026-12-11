-- Schema version 2 (v2 added `stories`). Bump SCHEMA_VERSION in sqlite.py on every change.
-- Changes so far are additive (CREATE ... IF NOT EXISTS), so older files upgrade on open.

CREATE TABLE IF NOT EXISTS articles (
    id            INTEGER PRIMARY KEY,
    url           TEXT    NOT NULL UNIQUE,       -- canonical URL, the article identity
    title         TEXT    NOT NULL,
    description   TEXT    NOT NULL DEFAULT '',   -- from the feed
    body          TEXT    NOT NULL DEFAULT '',   -- extracted from the page
    source        TEXT    NOT NULL,              -- publisher domain
    feed_url      TEXT,
    language      TEXT,
    fetch_status  TEXT    NOT NULL DEFAULT 'pending'
                  CHECK (fetch_status IN ('pending', 'ok', 'blocked', 'failed')),
    published_at  TEXT    NOT NULL,              -- ISO 8601, UTC
    indexed_at    TEXT    NOT NULL               -- ISO 8601, UTC; first time we stored it
);

CREATE INDEX IF NOT EXISTS idx_articles_published_at ON articles (published_at);
CREATE INDEX IF NOT EXISTS idx_articles_fetch_status ON articles (fetch_status);

-- Poll state per feed (used by the collector for conditional GET and error tracking).
CREATE TABLE IF NOT EXISTS feeds (
    url             TEXT    PRIMARY KEY,
    last_polled_at  TEXT,
    etag            TEXT,
    last_modified   TEXT,
    error_count     INTEGER NOT NULL DEFAULT 0
);

-- Full-text index over articles (external content: text lives only in `articles`).
-- porter = English stemming, unicode61 = case folding and diacritics removal.
CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5 (
    title,
    body,
    content = 'articles',
    content_rowid = 'id',
    tokenize = 'porter unicode61 remove_diacritics 2'
);

-- Keep the FTS index in sync. The indexed body falls back to the feed description
-- while the page is not fetched yet, so new articles are searchable right away.
CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
    INSERT INTO articles_fts (rowid, title, body)
    VALUES (new.id, new.title, CASE WHEN new.body != '' THEN new.body ELSE new.description END);
END;

CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
    INSERT INTO articles_fts (articles_fts, rowid, title, body)
    VALUES ('delete', old.id, old.title,
            CASE WHEN old.body != '' THEN old.body ELSE old.description END);
END;

CREATE TRIGGER IF NOT EXISTS articles_au AFTER UPDATE ON articles BEGIN
    INSERT INTO articles_fts (articles_fts, rowid, title, body)
    VALUES ('delete', old.id, old.title,
            CASE WHEN old.body != '' THEN old.body ELSE old.description END);
    INSERT INTO articles_fts (rowid, title, body)
    VALUES (new.id, new.title, CASE WHEN new.body != '' THEN new.body ELSE new.description END);
END;

-- Story clusters: which articles report the same event. Derived data, rebuilt from
-- `articles` by `newsengine stories` (and after each collector poll).
CREATE TABLE IF NOT EXISTS stories (
    article_id  INTEGER PRIMARY KEY REFERENCES articles (id) ON DELETE CASCADE,
    story_id    INTEGER NOT NULL      -- id of the story's first article
);

CREATE INDEX IF NOT EXISTS idx_stories_story_id ON stories (story_id);
