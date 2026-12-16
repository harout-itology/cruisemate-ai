# CruiseMate AI

A chat site that answers cruise questions. It is front end only for now: there is no backend or AI model yet, and the answers are samples in `web/app.js`.

## Run it

You need Docker running, `make`, and port 80 free.

```sh
make install
```

Then open http://localhost.

| Command | What it does |
| --- | --- |
| `make install` | Creates `.env` if it is missing, downloads what is needed and starts the site |
| `make restart` | Applies changes to `.env`, nginx or `docker-compose.yml` |
| `make stop` | Stops the site |

After editing files in `web/`, just refresh the browser.

## Settings

`SITE_URL` in `.env` is the public address of the site, without a trailing slash. Search engines and social previews use it.

## HTTPS

On the server, Caddy sits in front of nginx and serves https://cruisemate.am. It gets and renews Let's Encrypt certificates on its own and keeps them in the `caddy_data` volume, so they survive restarts. `www.cruisemate.am` redirects to `cruisemate.am`.

For this to work:

- The DNS A records for `cruisemate.am` and `www.cruisemate.am` must point to the server's Elastic IP.
- Ports 80 and 443 must be open to the internet (Let's Encrypt checks over port 80).
- `.env` on the server must have:

  ```sh
  SITE_URL=https://cruisemate.am
  SITE_ADDRESS=cruisemate.am
  WWW_ADDRESS=www.cruisemate.am
  ```

On your own machine keep the defaults from `.env.example` (`SITE_ADDRESS=http://localhost`). The `http://` tells Caddy to serve plain HTTP with no certificate, so the site opens at http://localhost as before.

## Files

- `web/`: the site, in plain HTML, CSS and JavaScript
- `nginx/`: the web server config
- `docker-compose.yml`: runs nginx and Caddy
- `Caddyfile`: the HTTPS front door for cruisemate.am
- `ingest/`: downloads the chatbot's source files from S3 and splits them into chunks
- `db/migrations/`: the database tables, one SQL file per change

## Adding a backend later

The API the site expects is described at the top of `web/app.js`. To connect one, add a `chat` service to `docker-compose.yml`, enable `/chat` in `nginx/default.conf.template` and add a similar block for `/feedback`, then set `USE_MOCK` to `false` in `web/app.js`.

## Source data and chunks

The chatbot's sources (cruise-line FAQ pages, deck-plan PDFs and three CSVs) are in a private S3 bucket. They are copied from cruise-line sites and the CSVs hold business data, so they are never committed.

You need [uv](https://docs.astral.sh/uv/) and AWS credentials that can read the bucket. Put the bucket name in `.env`:

```sh
SOURCE_BUCKET=your-bucket-name
```

Then:

```sh
make chunk                    # download changed files to data/raw/, write data/processed/
make chunk ARGS=--upload      # the same, then upload the results to processed/ in the bucket
make test                     # run the ingest tests
```

The first run downloads about 535 MB; later runs only download files whose ETag changed.

What it writes to `data/processed/`:

| File | What it holds |
| --- | --- |
| `chunks.jsonl` | Text to embed: FAQ answers, deck-plan pages, one entry per cruise line and per ship. Each has a stable `id`, `kind`, `text`, `title`, `source_key`, `source_url`, `line_code` and `metadata` |
| `tables/cruise_lines.jsonl`, `tables/ships.jsonl` | The CSVs without commission, API addresses and query strings |
| `tables/ports.jsonl` | Port id, name and country, for lookups |
| `tables/cabins.jsonl` | One row per stateroom listing in the deck plans, for exact lookups. `page_deck` is the deck the page is labelled with; Holland America pages also list cabins of other decks, so treat it as a hint there |
| `manifest.json` | Counts, chunk settings and the ETag of every source file |

How the files are split:

- **FAQ pages**: each question and its answer is one section, titled with the headings above it ("Carnival Cruise Line FAQ: Eating & Drinks > What are my dining options?"). Long answers are split at paragraphs into chunks of at most 500 tokens with about 60 tokens of overlap, and every chunk starts with the title.
- **Deck plans**: one chunk per page, which is usually one deck, with the page text and a stateroom count. Norwegian's PDFs have no text layer, so they produce no chunks.
- **CSVs**: lines and ships become short chunks and clean tables; ports stay a table.

## Database

The chatbot's Postgres runs on RDS and is private, so from a laptop you reach it through an SSH tunnel via the server. Set `DATABASE_URL` and the `SSH_TUNNEL_*` settings in `.env` (see `.env.example`), and the commands below open the tunnel, run, and close it. If you already have a tunnel open on that port, they use it. On the server, point `DATABASE_URL` at the database directly and leave `SSH_TUNNEL_SERVER` empty.

| Command | What it does |
|---|---|
| `make migrate` | Creates the database if needed, then runs every migration that has not run yet |
| `make migrate-status` | Lists each migration as ran or pending |
| `make migrate-rollback` | Undoes the last batch |

Migrations are plain SQL files in `db/migrations/`, run in name order. Each has a `-- migrate:up` part and a `-- migrate:down` part, and runs in one transaction. The `schema_migrations` table records which ran. To change the schema, add a new file such as `0004_add_x.sql`. Don't edit one that already ran: `make migrate-status` flags it as changed.
