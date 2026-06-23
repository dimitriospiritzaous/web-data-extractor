# Upwork Freelancer Finder

Simple local UI to search Upwork freelancers by keyword. Results stream in **batches of 5** until you click **Stop**.

Uses **[CloakBrowser](https://cloakbrowser.dev/)** only — stealth Chromium with `humanize=True`. Session saved in `data/cloak_profile/`.

**Step 1** opens search with **all filters in the URL**: `loc=americas,europe,oceania`, `pt=independent` (Freelancers), `nss=90` (JSS 90%+), `price=HourlyRate_20-*`, `revenue=10000` ($10K+ earned). No sidebar clicking.  
**Step 2** scrolls the list and checks each card (badges, Available Now) — no profile clicks yet.  
**Step 3** opens a profile **only if Step 2 passes**, to check active contracts / enterprise.

## Setup

```bash
cd /Volumes/Work/Project/upwork-top-guys
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# CloakBrowser downloads its own stealth Chromium on first run (~200MB)
```

## Run

```bash
source .venv/bin/activate
uvicorn app.main:app --port 3119
```

Open **http://localhost:3119**

1. Enter a keyword (e.g. `React developer`)
2. Click **Run** — CloakBrowser opens
3. On first run: log in to Upwork and complete any Cloudflare challenge in that window
4. Click **Continue** in the UI after Cloudflare passes
5. Results appear **5 links at a time**
6. Click **Stop** when you have enough (closes the browser)

Results are also appended to `output/results.csv`.

## Ollama (optional but recommended)

```bash
ollama pull qwen2.5:7b
ollama serve   # if not already running
```

The app calls `http://localhost:11434` automatically. Override with:

```bash
export OLLAMA_MODEL=qwen2.5:7b
export OLLAMA_HOST=http://localhost:11434
```

## Cloudflare

CloakBrowser handles most bot checks, but Upwork may still show a manual challenge.

1. Click **Run** — CloakBrowser opens Upwork
2. In that window: pass Cloudflare and log in
3. In the UI: click **“I passed Cloudflare — Continue”**
4. Scraping starts after Continue

## Notes

- Login is stored in `data/cloak_profile/` (gitignored).
- Only **one** CloakBrowser window runs at a time. A new **Run** closes the previous window.
- Profile verification opens a **second tab** in the same CloakBrowser window (not a second browser).
