-- Cruise sailings from the Traveltek (TTK) search API, filled by `make sailings`.
-- IDs are Traveltek's, the same ones cruise_lines, ships and ports use, but there
-- are no foreign keys: Traveltek can list a ship or port before our tables have it.
--
-- price is the "from" price: the cheapest cabin, total for 2 adults, in US dollars,
-- from Traveltek's cache (up to about a day old). NULL when Traveltek gave none,
-- which does not mean sold out. price_per_night is price / nights, per cabin.

-- migrate:up
CREATE TABLE sailings (
    codetocruiseid  text PRIMARY KEY,
    name            text NOT NULL,
    line_id         text NOT NULL,
    line_name       text NOT NULL,
    ship_id         text NOT NULL,
    ship_name       text NOT NULL,
    ship_image_url  text NOT NULL,
    voyage_code     text,
    start_date      date NOT NULL,
    end_date        date NOT NULL CHECK (end_date >= start_date),
    nights          int  NOT NULL CHECK (nights > 0),
    port_names      jsonb NOT NULL CHECK (jsonb_typeof(port_names) = 'array' AND jsonb_array_length(port_names) >= 2),
    port_ids        jsonb NOT NULL CHECK (jsonb_typeof(port_ids) = 'array'),
    start_port      text NOT NULL,
    end_port        text NOT NULL,
    regions         jsonb NOT NULL CHECK (jsonb_typeof(regions) = 'array' AND jsonb_array_length(regions) >= 1),
    price           numeric(10, 2) CHECK (price > 0),
    price_per_night numeric(10, 2),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sailings_start_date ON sailings (start_date);
CREATE INDEX sailings_line_start ON sailings (line_id, start_date);
CREATE INDEX sailings_ship_start ON sailings (ship_id, start_date);
CREATE INDEX sailings_regions ON sailings USING gin (regions);
CREATE INDEX sailings_port_ids ON sailings USING gin (port_ids);

-- migrate:down
DROP TABLE sailings;
