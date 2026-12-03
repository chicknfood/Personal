# BGGI Qualification Tracker — Zuniga Organization

Web and local application for tracking the **Baker Organization Growth Incentive (BGGI)** from **November 2026 – February 2027**.

## Web Version (GitHub Pages)

👉 **[Open BGGI Qualification Tracker](https://chicknfood.github.io/Personal/BGGI_Qualification_Tracker.html)** (or launch from the [App Portal](https://chicknfood.github.io/Personal/))

- **100% Private Browser Processing:** All Amway LOS CSVs you drop or load via **Match Data → Choose Local / Synced Folder** stay strictly in your browser (`localStorage`) — no CSV or IBO data is stored in this repository.
- **Newest-File Auto-Matching:** Automatically detects Aug 2026 – Feb 2027 LOS exports, defaults post-month-end files to **Month-End Summary** (vs. **In-Progress Report**), and prioritizes newer reports over older partial exports.
- **Team & Org Filtering:** Filter by any leader's full team hierarchy and toggle exclusions for Garcia (`6464701`), John & Jenny (`8156397`), or Abdiel (`6555568`) organizations.

---

## Optional Local Server Setup (with Google Drive Bridge)

Run the local FastAPI backend in `bggi-tracker/` when you want server-side syncing with Google Drive:

### macOS / Linux
```bash
cd bggi-tracker
chmod +x run.sh
./run.sh
```

### Windows (PowerShell / Command Prompt)
```bat
cd bggi-tracker
run.bat
```

The script creates an isolated `.venv`, installs `fastapi`, `uvicorn`, and `python-multipart`, and opens **`http://127.0.0.1:8000`** in your browser. Place your private Amway CSVs in `bggi-tracker/data/` (gitignored).

---

## Project Structure

- `../BGGI_Qualification_Tracker.html` — Web / standalone single-file tracker served on GitHub Pages.
- `bggi_engine.py` — Amway LOS CSV parser (handles BOM, preambles, leading `'` apostrophes, `0 PPV / 100% VCS` edge cases, and org exclusion trees) + BGGI 3-of-4 qualification & VCS math engine.
- `app.py` — FastAPI backend serving the dashboard UI, CSV drag-and-drop uploads, September uplift list, Google Drive folder picker bridge, and CSV export.
- `static/` — Vanilla HTML/CSS/JS frontend (`index.html`, `styles.css`, `app.js`, `flyer.png`).
- `data/` — Gitignored local directory for your private monthly CSVs and `config.json`.
