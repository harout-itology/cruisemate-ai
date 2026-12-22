-- Text chunks for hybrid search: embedding for meaning, text_search for exact words.

-- migrate:up
CREATE TABLE chunks (
    id          text PRIMARY KEY,
    kind        text NOT NULL CHECK (kind IN ('faq', 'deck_plan', 'ship', 'port', 'cruise_line', 'about', 'policy', 'category')),
    text        text NOT NULL,
    title       text NOT NULL,
    source_key  text NOT NULL,
    source_url  text,
    line_code   text,
    metadata    jsonb NOT NULL DEFAULT '{}',
    tokens      int NOT NULL,
    -- A short hash of everything stored for the chunk (text, details, which
    -- embedding), so `make load` sends only the chunks that changed.
    fingerprint text NOT NULL DEFAULT '',
    embedding   vector(1024),
    text_search tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_text_search ON chunks USING gin (text_search);
CREATE INDEX chunks_line_code ON chunks (line_code);
CREATE INDEX chunks_source_key ON chunks (source_key);
CREATE INDEX chunks_ship_id ON chunks ((metadata ->> 'ship_id'));

-- migrate:down
DROP TABLE chunks;
