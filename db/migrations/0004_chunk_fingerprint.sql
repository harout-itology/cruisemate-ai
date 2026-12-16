-- A short hash of everything stored for a chunk (text, details, which embedding),
-- so `make load` sends only the chunks that changed instead of every vector.

-- migrate:up
ALTER TABLE chunks ADD COLUMN fingerprint text NOT NULL DEFAULT '';

-- migrate:down
ALTER TABLE chunks DROP COLUMN fingerprint;
