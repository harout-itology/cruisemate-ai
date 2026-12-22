# CruiseMate AI

A chat site that answers cruise questions. Emma, the host, answers with Claude on Amazon Bedrock, using CruiseMate's guides stored in Postgres.

## How it works

```
Browser ──POST /api/chat──► Caddy ──► API (FastAPI)
                                       1. check limits and budget   (Postgres)
                                       2. turn the question into a vector  (Titan, Bedrock)
                                       3. hybrid search of the guides      (Postgres: pgvector + full text)
                                       4. Claude writes the answer         (Bedrock)
Browser ◄── the answer, word by word, then its sources ──┘
```

- **Search:** the 20 closest chunks by meaning and the 20 best by keywords are merged (Reciprocal Rank Fusion). Only chunks close enough in meaning reach Claude, so "hi" gets no passages.
- **Answers:** facts come only from the passages, cited as [1], [2]. If nothing answers the question, Emma says she doesn't have that information yet. Greetings, general cruise ideas and simple harmless questions need no passages; sensitive topics and long or creative off-topic requests are declined. The prompt is `SYSTEM_PROMPT` in `api/cruisemate_api/llm.py`.
- **Choices:** a general question, or one about a line CruiseMate doesn't cover, offers the 6 cruise lines. A question about one of the 6 offers up to 6 of its ships. Ships, decks, cabins, stateroom categories, ports and specific sailings offer nothing.
- **Languages:** the page and Emma speak English, Russian, Arabic, Armenian and German. The guides are in English, so a non-English question is translated before the search (German is spotted by its own letters and words; a short German question without them is searched as written).
- **Links:** only questions about booking or a specific sailing link the official website.
- **Limits and budget:** per-IP limits and a daily, weekly and monthly budget, all in `api/limits.yaml`. Each answer reserves its maximum cost first, so the budget can't be overrun.
- **Privacy:** questions, answers and real IPs are never stored. The `guests` table has one row per hashed IP and device (type and system) with its country, questions and total cost, deleted 12 months after the last visit; the country comes from a local file, so no IP is sent anywhere. The note for visitors is in the page's footer. The `chat_answers` table keeps a hashed IP (cleared after 2 days), tokens, cost and the 👍/👎 rating (deleted after 35 days).

## Files

| Folder | What it holds |
|---|---|
| `web/` | The site: plain HTML, CSS and JavaScript, no build step |
| `api/` | The chat API (FastAPI) |
| `ingest/` | Turns the source files into chunks and vectors, loads the database, runs migrations |
| `db/migrations/` | The database tables, one SQL file per change |
| `nginx/`, `Caddyfile`, `docker-compose.yml` | Serving the site; Caddy handles HTTPS on the server |

## Run it

You need Docker, `make` and [uv](https://docs.astral.sh/uv/). `make install` creates `.env` from `.env.example` the first time; fill it in.

Locally, the private database is reached through an SSH tunnel, so start it first:

```sh
make tunnel     # local only: in its own terminal; keep it running
make install
```

On the server, skip `make tunnel` and run only `make install`.

Then open http://localhost. After editing files in `web/`, just refresh the browser.

| Command | What it does |
|---|---|
| `make install` | Downloads what is needed and starts the site |
| `make restart` | Applies changes to code, `.env` or `api/limits.yaml` |
| `make stop` | Stops the site |
| `make logs` | Follows the API's logs: one line per answer with tokens, cost and timings |
| `make geoip` | Gets this month's IP-to-country file (DB-IP Lite); `make install` gets it the first time. Run `make restart` after it |
| `make tunnel` | Local only: keeps the SSH tunnel to the database open; needed by the site, `make migrate` and `make load` |
| `make test` | Runs all the tests |
| `make migrate` | Creates any missing tables |
| `make chunk` | Downloads the sources from S3 and splits them into chunks |
| `make embed` | Turns new or changed chunks into vectors with Titan |
| `make load` | Makes the database match the chunks and vectors |

## Loading the guides

The sources (cruise-line FAQ pages, about-us, safety and stateroom-category guides and ship pages in Markdown, deck-plan PDFs, CSVs) are in a private S3 bucket and are never committed. The first time:

```sh
make chunk                  # download from S3 and split into chunks
make embed                  # vectors with Titan (about $0.01 for everything)
make migrate                # create the tables
make load                   # put everything in the database
```

After the sources change: `make chunk embed load`. Each step only redoes what changed. `make chunk` goes by file name and warns about any file it skips; guides must be named `<LINE>/<name>-about-us.md`, `<LINE>/<name>-safety-security.md` or `<LINE>/<name>-staterooms.md` (the stateroom categories by ship class). Ship pages must be `<LINE>/Ships/<ship>.md`, named like the ship or the end of its web address; text that is the same on several ships is kept once, with the ships it applies to. `make load ARGS="--dry-run"` shows the changes without saving them.

## Database

Postgres with pgvector on RDS, private. Locally, everything that uses the database (the site, `make migrate`, `make load`) goes through `make tunnel`, so keep it running. The server reaches the database directly and never uses the tunnel.

Migrations are SQL files in `db/migrations/`, run in name order. To change a table, edit its existing file, then delete all the tables, `schema_migrations` included, and run `make migrate` and `make load`. Without deleting them first, `make migrate` skips the edited file because it already ran.

## Settings in `.env`

`.env.example` lists every setting with a short note. The main ones:

| Setting | What it is |
|---|---|
| `SITE_URL`, `SITE_ADDRESS`, `WWW_ADDRESS` | The site's address. Keep the localhost defaults on a laptop |
| `DATABASE_URL` | The database. Locally, also set `API_DATABASE_URL` and the `SSH_TUNNEL_*` settings |
| `AWS_REGION`, `AWS_DIR` | Bedrock region. `AWS_DIR` is laptop only; the server uses its IAM role |
| `CHAT_MODEL`, `CHAT_PRICE_INPUT`, `CHAT_PRICE_OUTPUT` | The Claude model and its prices per million tokens. Change them together |
| `IP_HASH_SECRET` | Secret for hashing IPs: `openssl rand -hex 32`. Keep it unchanged |
| `SOURCE_BUCKET` | The S3 bucket with the sources |

## On the server

- Caddy serves https://cruisemate.am and renews its certificates on its own. DNS for `cruisemate.am` and `www.cruisemate.am` must point to the server, with ports 80 and 443 open.
- The server's IAM role must allow `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` for Claude and Titan Text Embeddings V2, with the instance metadata hop limit set to 2.
- `DATABASE_URL` points at the database directly. Don't run `make tunnel`, and leave `API_DATABASE_URL` and the `SSH_TUNNEL_*` settings empty.

## Tests

`make test` runs everything. Tests that need Postgres run only with a throwaway database, because they wipe it:

```sh
docker run -d --rm --name cm-test -e POSTGRES_PASSWORD=test -p 55432:5432 pgvector/pgvector:pg16
TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/cruisemate_test make test
docker stop cm-test
```
