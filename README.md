# Swiggy Restaurant Search API

FastAPI service that searches Swiggy's public dish results for a city and food item. Results include matching dishes, prices, available ratings, delivery times, and restaurant links.

## API

- `GET /health` — health check
- `GET /docs` — interactive Swagger documentation
- `POST /v1/swiggy/search` — authenticated Swiggy dish search

Request body:

```json
{
  "city": "Ahmedabad",
  "item": "Pizza",
  "max_restaurants": 50
}
```

Send the server API key in the `X-API-Key` header. `max_restaurants` is optional and accepts 1–50 (default 50). Omit `match_regex` for normal matching against contiguous dish-name words; if provided, the regex replaces that matching. For a more precise delivery area, pass a city and locality separated by a comma (for example, `"Bhuj, Sanskar Nagar"`); both must be confirmed by Swiggy's location picker.

The JSON response contains `success`, `city`, `item`, selected Swiggy `location`, restaurant and dish counts, and a `data` array. Each result includes restaurant and dish names, prices, ratings where available, delivery time, category, and the Swiggy restaurant URL.

Example:

```cmd
curl -X POST http://127.0.0.1:8000/v1/swiggy/search -H "Content-Type: application/json" -H "X-API-Key: YOUR_API_KEY" -d "{\"city\":\"Ahmedabad\",\"item\":\"Pizza\",\"max_restaurants\":50}"
```

For a deployed server, replace the local URL with `https://YOUR-DOMAIN/v1/swiggy/search`.

## Local run on Windows

```cmd
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
set "API_KEY=YOUR_NEW_RANDOM_SECRET"
uvicorn app:app --host 127.0.0.1 --port 8000
```

The local scraper uses installed Google Chrome by default. To use Browserless locally, set `BROWSERLESS_TOKEN` or `BROWSERLESS_WS_ENDPOINT` before starting the API. An explicit endpoint takes precedence; otherwise, the Browserless token uses `wss://production-sfo.browserless.io?token=...`.

Open `http://127.0.0.1:8000/docs` to try the endpoint. Click **Authorize** and enter the API key.

## Vercel deployment

Deploy this folder as its own Vercel project. In **Project Settings → Environment Variables**, set:

- `API_KEY` — a newly generated random secret.
- `BROWSERLESS_TOKEN` — your Browserless token; the app connects to the root CDP WebSocket endpoint shown in Browserless's Playwright example.
- `BROWSERLESS_WS_ENDPOINT` — optional exact CDP WebSocket URL; if set, it takes precedence over `BROWSERLESS_TOKEN`.
- `ALLOWED_ORIGINS` — optional comma-separated frontend origins.

Redeploy after setting environment variables. Vercel does not have access to your computer's installed Chrome, so configure the remote browser endpoint.

Keep `API_KEY` and the browser endpoint secret on the server. Do not place them in frontend JavaScript or commit them to source control. For browser-based clients, call this API through your own backend.

If a deployed search returns `502`, check **Vercel → Project → Logs → Functions** for the failure details. The API response includes a sanitized exception message; browser endpoint URLs and tokens are redacted. Confirm that `BROWSERLESS_WS_ENDPOINT` is a valid, active Playwright/CDP WebSocket endpoint and redeploy after changing environment variables.

The service only uses public Swiggy pages and does not bypass authentication, access denials, CAPTCHA, or rate limits. Search results and coverage depend on what Swiggy exposes for the selected location.

## Deploy with Docker (Render or Railway)

Use a Docker web service if Vercel returns `Connection closed while reading from the driver`. The Docker image installs Playwright's Linux system dependencies required to start its driver, then connects to Browserless remotely without installing a local browser. On Render, confirm the service runtime is **Docker**; a native Python runtime will ignore the Dockerfile.

1. Push this project to a private GitHub repository. Do not commit `.env` files or real tokens.
2. Create a Docker-based Web Service on Render or Railway and connect that repository. Set the project folder as the service root if the files are in a subfolder.
3. Configure `API_KEY` with a new random secret and `BROWSERLESS_TOKEN` with a newly rotated Browserless token. Optionally set `ALLOWED_ORIGINS`.
4. Deploy and check `https://YOUR-SERVICE/health`, then call `POST https://YOUR-SERVICE/v1/swiggy/search`.

The Dockerfile uses the platform-provided `PORT`. Choose an always-on service for reliable response times; free plans may sleep between requests. If using `BROWSERLESS_WS_ENDPOINT` instead of `BROWSERLESS_TOKEN`, set the exact endpoint and leave the token variable unset.
