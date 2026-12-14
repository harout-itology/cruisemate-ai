# CruiseMate AI

A chat site that answers cruise questions. It is front end only for now: there is no backend or AI model yet, and the answers are samples in `web/app.js`.

## Run it

You need Docker running, `make`, and port 8080 free.

```sh
make install
```

Then open http://localhost:8080.

| Command | What it does |
| --- | --- |
| `make install` | Creates `.env` if it is missing, downloads what is needed and starts the site |
| `make restart` | Applies changes to `.env`, nginx or `docker-compose.yml` |
| `make stop` | Stops the site |

After editing files in `web/`, just refresh the browser.

## Settings

`SITE_URL` in `.env` is the public address of the site, without a trailing slash. Search engines and social previews use it.

## Files

- `web/`: the site, in plain HTML, CSS and JavaScript
- `nginx/`: the web server config
- `docker-compose.yml`: runs nginx

## Adding a backend later

The API the site expects is described at the top of `web/app.js`. To connect one, add a `chat` service to `docker-compose.yml`, enable `/chat` in `nginx/default.conf.template` and add a similar block for `/feedback`, then set `USE_MOCK` to `false` in `web/app.js`.
