-- One row per answer the chat API starts. It holds what the limits need, never
-- the question or the answer: the visitor's IP as a keyed hash (for the per-IP
-- limits), and the cost (for the day, week and month budgets).
-- While an answer is being written, cost_usd holds the most it can cost, so
-- answers running at the same time cannot overspend; at the end it holds the
-- real cost. The API clears ip_hash after 2 days and deletes rows after 35.

-- migrate:up
CREATE TABLE chat_answers (
    id            uuid PRIMARY KEY,
    created_at    timestamptz NOT NULL DEFAULT now(),
    ip_hash       text,
    status        text NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'done', 'stopped', 'failed')),
    model         text NOT NULL,
    input_tokens  int,
    output_tokens int,
    cost_usd      numeric(12, 6) NOT NULL CHECK (cost_usd >= 0),
    rating        text CHECK (rating IN ('up', 'down')),
    finished_at   timestamptz
);
CREATE INDEX chat_answers_created_at ON chat_answers (created_at);
CREATE INDEX chat_answers_ip_hash ON chat_answers (ip_hash, created_at) WHERE ip_hash IS NOT NULL;

-- migrate:down
DROP TABLE chat_answers;
