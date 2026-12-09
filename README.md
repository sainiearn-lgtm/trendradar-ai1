# TrendRadar AI

TrendRadar AI is a responsive creator-intelligence dashboard. It combines public trend feeds and an optional YouTube Data API signal, ranks source-backed topics with a transparent estimate, and generates video scripts through Google Gemini.

## Current repository layout

This project uses a **single root-level layout**. The backend and frontend files are not inside separate `backend/` or `frontend/` folders.

```text
trendradar-ai1/
├── main.py
├── index.html
├── requirements.txt
├── render.yaml
├── tests/
│   └── test_news_facts.py
└── .github/
    └── workflows/
```

## Features

- FastAPI backend with `/`, `/api/health`, `/api/trends`, `/api/script`, `/api/news`, and `/api/facts`.
- Public Google Trends RSS and GDELT news feed integrations.
- Optional YouTube Data API `mostPopular` integration (requires an API key).
- Region support: India, US, UK, Canada, Australia, Germany.
- Trend scoring using recency, repeated feed mentions, source coverage and optional popularity indicators.
- Gemini-powered Hindi, Hinglish and English scripts for Shorts and long videos.
- Voice Studio with voice and speaking controls.
- Responsive static frontend in the root `index.html`.

### News and Evergreen Facts

- `GET /api/news` keeps the existing RSS article fields and adds conservative freshness labels: `breaking`, `developing`, `recent`, `old`, or `date_unknown`.
- Viral status is explicitly `not_measured`; a recent headline is not automatically viral.
- `GET /api/facts?category=all&limit=20` discovers topic candidates from public indexed sources for space, human body, history, technology, nature and science.
- Facts discovery results are marked `unverified`. A search result is not proof of a scientific or historical claim. Open and verify the linked source before publishing.
- Future publication timestamps are not classified as breaking news.

## Important notes

1. Google Trends RSS and GDELT are public endpoints, but they can change, throttle, or occasionally be unavailable. The API reports source status.
2. GDELT results are recent articles matching the selected region, not a certified list of viral topics. Google Trends RSS is the search-trend signal. Optional YouTube results are the platform's `mostPopular` chart, not Instagram trends.
3. TrendRadar scores are estimates, not official virality metrics.
4. Instagram does not provide a general public trending-topics API. This project does not claim to fetch private Instagram analytics or fabricate Instagram trends.
5. Gemini is optional for trend discovery, but required for AI script generation. Keep its key on the backend only.
6. The free Render instance may sleep when idle. The first request after inactivity can take longer. In-memory cache resets when the service restarts.

## Run locally

You need Python 3.10+.

### 1. Open the project root

Extract or clone the repository, then open a terminal in the folder containing `main.py`, `index.html`, and `requirements.txt`.

### 2. Create and activate a virtual environment

Windows:

```bash
py -m venv .venv
.venv\\Scripts\\activate
```

macOS / Linux / Termux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Create a `.env` file in the project root. Add your Gemini key:

```env
GEMINI_API_KEY=your_real_key
CORS_ORIGINS=*
```

Get a key from [Google AI Studio](https://aistudio.google.com/app/apikey).

Optional: set `YOUTUBE_API_KEY` if you want the YouTube most-popular source. Never put Gemini or YouTube API keys in `index.html`, a public repository, or other frontend code.

### 5. Start the backend

Run this command from the project root:

```bash
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Check these URLs:

- http://127.0.0.1:8000/
- http://127.0.0.1:8000/api/health
- http://127.0.0.1:8000/docs

### 6. Open the frontend

Open the root-level `index.html` in a browser. Its `API_BASE` setting must point to the backend:

- Local testing: `http://127.0.0.1:8000`
- Hosted use: your deployed backend URL, without a trailing slash.

If you change `API_BASE`, make sure the backend's `CORS_ORIGINS` allows the frontend origin.

## Deploy the backend to Render

The repository includes a root-level `render.yaml` Blueprint. It already specifies:

- Root Directory: `.` (repository root)
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Health Check Path: `/api/health`

To create a new Render service from this Blueprint:

1. In Render, choose **New + → Blueprint** and connect this GitHub repository.
2. Review the service settings loaded from `render.yaml`. Do not set the root directory to `backend`; there is no separate backend folder.
3. In the backend service's **Environment** settings, add `GEMINI_API_KEY`. Add `YOUTUBE_API_KEY` only if you use the optional YouTube source.
4. Set `CORS_ORIGINS` to the frontend origin (or temporarily use `*` while testing).
5. Deploy and wait for the service to become live.

After deployment, test:

- `https://YOUR-BACKEND.onrender.com/api/health`
- `https://YOUR-BACKEND.onrender.com/api/trends?region=IN`
- `https://YOUR-BACKEND.onrender.com/api/news`
- `https://YOUR-BACKEND.onrender.com/api/facts?category=all&limit=20`

## Deploy the frontend to Render Static Site

The frontend file is the root-level `index.html`. There is no `frontend/` directory.

1. In Render, choose **New + → Static Site** and connect this GitHub repository.
2. Set **Root Directory** to `.` (repository root).
3. Leave the **Build Command** blank.
4. Set **Publish Directory** to `.`.
5. Before publishing, confirm the `API_BASE` value in the root `index.html` points to your backend URL.
6. Deploy the static site.
7. Set the backend's `CORS_ORIGINS` to the exact static-site URL, including `https://` and without a trailing slash, then redeploy the backend if you changed that setting.

Do not add API secrets to the static site. The browser only needs the public backend URL.

## API reference

### `GET /`

Returns API name, status and version.

### `GET /api/health`

Returns health state and whether Gemini / YouTube keys are configured. It never returns secret values.

### `GET /api/trends?region=IN&q=ai`

Supported region codes: `IN`, `US`, `GB`, `CA`, `AU`, `DE`. The optional `q` filters returned topics. The response includes trends, source statuses, update time and score explanation.

### `GET /api/news`

Returns RSS news articles with freshness classification and source information. Viral status is not measured.

### `GET /api/facts?category=all&limit=20`

Returns evergreen topic candidates. Treat results as unverified research leads and verify their linked sources before publishing.

### `POST /api/script`

Example request:

```json
{
  "topic": "Artificial Intelligence",
  "language": "Hinglish",
  "format": "Shorts (60 seconds)"
}
```

Allowed languages: `Hindi`, `Hinglish`, `English`.

## Run tests

From the project root:

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

GitHub Actions also runs backend Python syntax checks, API regression tests (including News and Facts), and frontend JavaScript syntax checks.

## Troubleshooting

- **Backend is sleeping / first load is slow:** Render free services can spin down. Wait for the service to wake and retry.
- **CORS error:** Set `CORS_ORIGINS` to the exact frontend origin, including `https://` and with no trailing slash, then redeploy the backend.
- **AI says not configured:** Add `GEMINI_API_KEY` to the backend Render service's Environment settings. The key is not required in the frontend service.
- **Trend or news source temporarily unavailable:** Retry later. External feeds can throttle or become unavailable.
- **Wrong API endpoint in frontend:** Check the `API_BASE` value in the root `index.html`.

## Security and production considerations

This starter is designed for a small creator dashboard. The in-memory cache and IP rate limiter are per process and reset on restart. For a larger deployment, consider Redis-backed caching/rate limiting, authentication, API quota monitoring, and restricting CORS to the frontend domain. Source titles and summaries should be treated as untrusted external content.
