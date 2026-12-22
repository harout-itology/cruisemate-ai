-- One row per visitor, as far as that can be told without sign-in: the same
-- address with the same kind of device is one guest. The IP is a keyed hash,
-- never the real address. The API deletes guests not seen for 12 months.
-- The limits and budgets don't use this table: they use chat_answers.

-- migrate:up
CREATE TABLE guests (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ip_hash         text NOT NULL,
    device          text NOT NULL CHECK (device IN ('desktop', 'mobile', 'tablet', 'other')),
    os              text NOT NULL CHECK (os IN ('windows', 'macos', 'linux', 'chromeos', 'android', 'ios', 'other')),
    country_code    text CHECK (country_code ~ '^[A-Z]{2}$'),  -- empty when the address is in no country's range
    questions_count int NOT NULL DEFAULT 0,
    total_cost_usd  numeric(12, 6) NOT NULL DEFAULT 0,
    first_seen_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (ip_hash, device, os)
);
CREATE INDEX guests_last_seen_at ON guests (last_seen_at);

-- migrate:down
DROP TABLE guests;
