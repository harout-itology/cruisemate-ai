# CruiseMate AI

A chat site that answers cruise questions. Claude (on Amazon Bedrock) writes the answers through the chat API in `api/`. It answers from general knowledge for now: searching the cruise data in the database comes next.

## Run it

You need Docker running, `make`, [uv](https://docs.astral.sh/uv/), and port 80 free. For the chat to answer, `.env` needs the chat API settings (see [Chat API](#chat-api)), and on a laptop the database tunnel must be open:

```sh
make tunnel     # in its own terminal; keep it running
make install
```

Then open http://localhost.

| Command | What it does |
| --- | --- |
| `make install` | Creates `.env` if it is missing, downloads what is needed and starts the site |
| `make restart` | Rebuilds the API and applies changes to `.env`, `api/limits.yaml`, nginx or `docker-compose.yml` |
| `make stop` | Stops the site |
| `make logs` | Follows the chat API's logs: one line per answer with its tokens, cost and time |
| `make tunnel` | Laptop only: keeps the SSH tunnel to the database open for the API |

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
- `api/`: the chat API (FastAPI): sends questions to Claude, streams the answers, enforces the limits
- `docker-compose.yml`: runs nginx, the API and Caddy
- `Caddyfile`: the HTTPS front door for cruisemate.am
- `ingest/`: downloads the chatbot's source files from S3 and splits them into chunks
- `db/migrations/`: the database tables, one SQL file per change

## Chat API

The browser never talks to the model: it sends the question to the API, which checks the limits, asks Claude on Amazon Bedrock, and streams the answer back word by word.

```
Browser ──POST /api/chat──► Caddy ──► API ──► checks: question length, per-IP limits,
                                               day / week / month budget (Postgres)
                                          ──► Claude on Bedrock (question + last 4 exchanges)
Browser ◄── answer, word by word (Server-Sent Events) ──┘
                                          ──► saves the answer's cost (Postgres)
```

- **Routes:** `POST /api/chat`, `POST /api/feedback` (thumbs up or down) and `GET /api/health`. Caddy sends `/api/*` to the API and everything else to nginx. The request and reply formats are described at the top of `web/app.js` and `api/cruisemate_api/app.py`; `/api/docs` shows them too.
- **Limits:** all the numbers are in `api/limits.yaml`: per IP 10 questions a minute and 50 a day; questions up to 500 characters and answers up to 400 tokens; 4 answers at a time with up to 10 waiting; a budget of $1 a day, $5 a week (from Monday) and $15 a month, in UTC. Change a number, then `make restart`.
- **The budget can't be overrun:** before each answer the API reserves the most it can cost, and after it writes the real cost, from the tokens Bedrock reports. Questions arriving at once are checked one at a time.
- **Privacy:** the database never holds the questions, the answers or real IP addresses. The `chat_answers` table keeps, per answer, a keyed hash of the IP, the tokens, the cost and the rating. Hashes are cleared after 2 days, rows deleted after 35.
- **Conversation:** the page keeps the chat in the tab's session storage (it survives a reload, not closing the tab) and sends the last 4 exchanges with each question, so follow-ups make sense. After 10 questions, or with **New chat**, it starts over.
- **Model:** set in `.env` with its prices (`CHAT_MODEL`, `CHAT_EFFORT`, `CHAT_PRICE_INPUT`, `CHAT_PRICE_OUTPUT`); the budget uses those prices, so change them together. The API won't start without them. It is Claude Haiku 4.5 for now, because Claude Haiku 5.5 is not yet enabled on the AWS account; `.env.example` shows the lines for 5.5.

### Settings in `.env`

| Setting | What it is |
|---|---|
| `IP_HASH_SECRET` | Long random secret for hashing IPs: `openssl rand -hex 32`. Keep it unchanged |
| `API_DATABASE_URL` | Laptop only: `DATABASE_URL` with `host.docker.internal` in place of `localhost`, used through `make tunnel` |
| `AWS_DIR` | Laptop only: your AWS settings folder (e.g. `/Users/you/.aws`), for Bedrock. On the server leave it empty: the EC2 instance's IAM role is used |
| `AWS_REGION` | Bedrock region, `us-east-1` |
| `CHAT_MODEL` | The Claude model on Bedrock, e.g. `us.anthropic.claude-haiku-4-5-20251001-v1:0` |
| `CHAT_EFFORT` | Effort level, only for models that take it (`low` for Haiku 5.5); empty for Haiku 4.5 |
| `CHAT_PRICE_INPUT`, `CHAT_PRICE_OUTPUT` | The model's price in US dollars per million input and output tokens; the budget uses them |

The `chat_answers` table comes from migration `0005`: run `make migrate` once. On the server the API container needs an IAM role allowed to call `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream`, with the instance metadata hop limit set to 2 so a container can reach it.

`make test-api` runs the API's tests. Those that need Postgres run only with `TEST_DATABASE_URL` set, as described under [Loading the data](#loading-the-data).

## Data pipeline: the order to run the commands

Each step reads what the one before it wrote. The details of each are in the sections below.

**The first time:**

```sh
make chunk                    # 1. download the sources from S3, split them into chunks
make embed                    # 2. turn the chunks into vectors with Titan (about $0.01 for everything)
make migrate                  # 3. create the database and its tables
make load ARGS="--dry-run"    # 4. see what the load would change, without saving
make load                     # 5. put the tables, chunks and vectors in the database
```

**After the source files change:**

```sh
make chunk embed load
```

Each step only does the work that changed: `chunk` downloads only changed files, `embed` pays only for new or changed chunks, and `load` sends only the rows that changed.

**After a new file appears in `db/migrations/`:** run `make migrate` before `make load`. `make load` stops and says so if the database is missing a table or column.

`make test` runs the tests at any time.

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

## Embeddings

`make embed` turns each chunk's text into 1,024 numbers with Amazon Titan Text Embeddings V2 on Bedrock, and writes them to `data/processed/embeddings.jsonl`. Each line remembers a fingerprint of its text, so a later run only embeds chunks that are new or changed: a text is paid for once. All the chunks together are about 645,000 tokens, roughly $0.01. `make embed ARGS="--limit 5"` embeds only a few, as a test. It needs AWS credentials allowed to call `bedrock:InvokeModel` in us-east-1.

## Database

The chatbot's Postgres runs on RDS and is private, so from a laptop you reach it through an SSH tunnel via the server. Set `DATABASE_URL` and the `SSH_TUNNEL_*` settings in `.env` (see `.env.example`), and the commands below open the tunnel, run, and close it. If you already have a tunnel open on that port, they use it. On the server, point `DATABASE_URL` at the database directly and leave `SSH_TUNNEL_SERVER` empty.

| Command | What it does |
|---|---|
| `make migrate` | Creates the database if needed, then runs every migration that has not run yet |
| `make load` | Makes the database match `data/processed/`: the tables, the chunks and their vectors. Run `make chunk` and `make embed` first (see [Data pipeline](#data-pipeline-the-order-to-run-the-commands)) |
| `make migrate-status` | Lists each migration as ran or pending |
| `make migrate-rollback` | Undoes the last batch |

Migrations are plain SQL files in `db/migrations/`, run in name order. Each has a `-- migrate:up` part and a `-- migrate:down` part, and runs in one transaction. The `schema_migrations` table records which ran. To change the schema, add a new file such as `0005_add_x.sql`. Don't edit one that already ran: `make migrate-status` flags it as changed.

### Loading the data

`make load` adds what is new, updates what changed, deletes what is gone from the files, and leaves the rest alone. Each chunk row keeps a fingerprint of its text, details and embedding, so a re-run sends only the chunks that changed. Everything happens in one transaction: the chatbot sees the old data or the new, never a mix.

- `make load ARGS="--dry-run"` shows what would change, then undoes it.
- It stops if a chunk has no embedding for its current text: run `make embed` first. `ARGS="--allow-missing"` loads those chunks anyway, without a vector (keyword search only).

Tests that need a database run only when `TEST_DATABASE_URL` points at a throwaway Postgres with pgvector, because they wipe it:

```
docker run -d --rm --name cm-test -e POSTGRES_PASSWORD=test -p 55432:5432 pgvector/pgvector:pg16
TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/cruisemate_test make test
docker stop cm-test
```
