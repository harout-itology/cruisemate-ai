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

## Adding a backend later

The API the site expects is described at the top of `web/app.js`. To connect one, add a `chat` service to `docker-compose.yml`, enable `/chat` in `nginx/default.conf.template` and add a similar block for `/feedback`, then set `USE_MOCK` to `false` in `web/app.js`.
