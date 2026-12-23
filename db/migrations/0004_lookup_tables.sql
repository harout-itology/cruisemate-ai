-- Exact facts from data/processed/tables/*.jsonl: cruise lines, ships, ports, cabins.
-- ships.code is the 2 letters after the line code (HE in RCCHE, Hero of the Seas):
-- unique within a line only (SU is Sun Princess and Norwegian Sun), and may be empty.

-- migrate:up
CREATE TABLE cruise_lines (
    line_id text PRIMARY KEY,
    code    text NOT NULL UNIQUE,
    name    text NOT NULL,
    website text
);

CREATE TABLE ships (
    ship_id   text PRIMARY KEY,
    name      text NOT NULL,
    code      text CHECK (code ~ '^[A-Z]{2}$'),
    slug      text,
    line_id   text NOT NULL REFERENCES cruise_lines (line_id),
    line_code text NOT NULL,
    line_name text,
    website   text,
    UNIQUE (line_id, code)
);
CREATE INDEX ships_line_id ON ships (line_id);

CREATE TABLE ports (
    port_id text PRIMARY KEY,
    name    text NOT NULL,
    country text
);
CREATE INDEX ports_name_trgm ON ports USING gin (name gin_trgm_ops);

-- page_deck is the deck of the PDF page the cabin was listed on, which is a
-- hint and not proof (Holland America lists every cabin on every page).
CREATE TABLE cabins (
    ship_id    text NOT NULL REFERENCES ships (ship_id),
    cabin      text NOT NULL,
    page       int  NOT NULL,
    page_deck  int,
    listed_on  text NOT NULL,
    line_code  text NOT NULL,
    ship_name  text NOT NULL,
    source_key text NOT NULL,
    PRIMARY KEY (ship_id, cabin, page)
);
CREATE INDEX cabins_cabin ON cabins (cabin);

-- migrate:down
DROP TABLE cabins;
DROP TABLE ports;
DROP TABLE ships;
DROP TABLE cruise_lines;
