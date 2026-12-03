"""
FastAPI Backend for BGGI (Baker Organization Growth Incentive) Tracker
"""

from __future__ import annotations

import csv
import io
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bggi_engine import (
    BASE_DIR,
    DATA_DIR,
    DEFAULT_SEPT_UPLIFT_PV,
    MONTH_META,
    QUALIFYING_PERIODS,
    browse_google_drive_folders,
    build_standalone_seed_payload,
    clean_str,
    compute_bggi_dashboard,
    detect_bonus_period_from_csv,
    is_created_after_month_end,
    iso_to_local_date,
    load_config,
    maybe_auto_sync_drive,
    parse_amway_csv,
    save_config,
    select_drive_folder,
    start_gdrive_auth_login,
    sync_from_google_drive,
    sync_standalone_html_files,
)

app = FastAPI(title="BGGI Tracker — Zuniga Organization")


@app.middleware("http")
async def allow_private_network_cors(request: Request, call_next):
    response = await call_next(request)
    if request.headers.get("access-control-request-private-network") == "true" or request.method == "OPTIONS":
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class DriveSelectFolderRequest(BaseModel):
    folder_id: str
    folder_name: str = ""
    source: str = "gdrive_cli"


class SettingsUpdateRequest(BaseModel):
    exclude_enabled: Optional[bool] = None
    exclude_john_jenny: Optional[bool] = None
    exclude_abdiel: Optional[bool] = None
    close_pv_window: Optional[float] = None
    focus_period: Optional[str] = None
    period_mode: Optional[Dict[str, str]] = None
    period_as_of: Optional[Dict[str, str]] = None


@app.get("/", response_class=HTMLResponse)
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/flyer.png")
def serve_flyer() -> FileResponse:
    for candidate in (STATIC_DIR / "flyer.png", BASE_DIR / "IMG_6118.png"):
        if candidate.exists():
            return FileResponse(candidate)
    raise HTTPException(status_code=404, detail="Flyer image not found")


@app.get("/download/bggi-tracker.zip")
def download_project_zip() -> FileResponse:
    zip_path = BASE_DIR / "bggi-tracker-portable.zip"
    if zip_path.exists():
        return FileResponse(
            zip_path,
            media_type="application/zip",
            filename="bggi-tracker.zip",
        )
    raise HTTPException(status_code=404, detail="Project ZIP not generated yet")


@app.get("/api/dashboard")
def get_dashboard(auto_sync: bool = True) -> Dict[str, Any]:
    if auto_sync:
        maybe_auto_sync_drive()
    return compute_bggi_dashboard()


@app.post("/api/upload-csv")
async def upload_csv(
    file: UploadFile = File(...),
    period_override: str = Form(""),
    mode: str = Form("auto"),
    as_of: str = Form(""),
    created_date: str = Form(""),
) -> Dict[str, Any]:
    content_bytes = await file.read()
    text = content_bytes.decode("utf-8-sig", errors="replace")

    detected = clean_str(period_override) or detect_bonus_period_from_csv(text, file.filename or "")
    if not detected or detected not in MONTH_META:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Could not detect a BGGI Bonus Period (202608–202702) from '{file.filename}'. "
                "Please select the target month explicitly before uploading."
            ),
        )

    dest_path = DATA_DIR / f"{detected}.csv"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(content_bytes)

    # Validate parse immediately
    try:
        _, recs = parse_amway_csv(dest_path)
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Invalid Amway CSV format: {exc}")

    cfg = load_config()
    resolved_created = (
        iso_to_local_date(clean_str(created_date) or clean_str(as_of))
        or datetime.now().strftime("%Y-%m-%d")
    )
    resolved_mode = mode
    if resolved_mode == "auto":
        resolved_mode = "final" if is_created_after_month_end(detected, resolved_created) else "progress"

    cfg.setdefault("period_meta", {})[detected] = {
        "mode": resolved_mode,
        "mode_manual": mode in ("progress", "final"),
        "as_of": resolved_created,
        "created_date": resolved_created,
        "filename": file.filename or f"{detected}.csv",
    }

    # Automatically focus on a newly uploaded qualifying period
    if detected in QUALIFYING_PERIODS:
        cfg["focus_period"] = detected

    save_config(cfg)
    sync_standalone_html_files()
    return {
        "ok": True,
        "period": detected,
        "label": MONTH_META[detected]["label"],
        "rows_parsed": len(recs),
        "dashboard": compute_bggi_dashboard(),
    }


@app.delete("/api/period/{period}")
def delete_period(period: str) -> Dict[str, Any]:
    if period not in MONTH_META:
        raise HTTPException(status_code=400, detail="Unknown bonus period")
    target = DATA_DIR / f"{period}.csv"
    if target.exists():
        target.unlink()
    sync_standalone_html_files()
    return {"ok": True, "dashboard": compute_bggi_dashboard()}


@app.post("/api/sync-drive")
def api_sync_drive() -> Dict[str, Any]:
    try:
        res = sync_from_google_drive(force=True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    return {"ok": True, **res, "dashboard": compute_bggi_dashboard()}


@app.get("/api/drive/folders")
def api_browse_drive_folders(
    folder_id: str = "",
    q: str = "",
    folder_name: str = "",
) -> Dict[str, Any]:
    try:
        return browse_google_drive_folders(folder_id=folder_id, query=q, folder_name=folder_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/drive/select-folder")
def api_select_drive_folder(req: DriveSelectFolderRequest) -> Dict[str, Any]:
    try:
        res = select_drive_folder(
            folder_id=req.folder_id,
            folder_name=req.folder_name,
            source=req.source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    return {"ok": True, **res, "dashboard": compute_bggi_dashboard()}


@app.post("/api/drive/auth/start")
def api_start_drive_auth() -> Dict[str, Any]:
    return start_gdrive_auth_login()


@app.get("/api/standalone-seed")
def api_standalone_seed() -> Dict[str, Any]:
    return build_standalone_seed_payload()


@app.post("/api/settings")
def update_settings(req: SettingsUpdateRequest) -> Dict[str, Any]:
    cfg = load_config()
    if req.exclude_enabled is not None:
        cfg["exclude_enabled"] = req.exclude_enabled
    if req.exclude_john_jenny is not None:
        cfg["exclude_john_jenny"] = req.exclude_john_jenny
    if req.exclude_abdiel is not None:
        cfg["exclude_abdiel"] = req.exclude_abdiel
    if req.close_pv_window is not None:
        cfg["close_pv_window"] = max(5.0, float(req.close_pv_window))
    if req.focus_period and req.focus_period in QUALIFYING_PERIODS:
        cfg["focus_period"] = req.focus_period
    if req.period_mode:
        for p, m in req.period_mode.items():
            if p in MONTH_META and m in ("progress", "final"):
                meta = cfg.setdefault("period_meta", {}).setdefault(p, {})
                meta["mode"] = m
                meta["mode_manual"] = True
    if req.period_as_of:
        for p, dt_str in req.period_as_of.items():
            if p in MONTH_META:
                cfg.setdefault("period_meta", {}).setdefault(p, {})["as_of"] = clean_str(dt_str)
    save_config(cfg)
    sync_standalone_html_files()
    return {"ok": True, "dashboard": compute_bggi_dashboard()}


@app.get("/api/export.csv")
def export_csv(team_ibo: str = "") -> StreamingResponse:
    dash = compute_bggi_dashboard()
    focus_short = dash["config"]["focus_short"]
    buf = io.StringIO()
    writer = csv.writer(buf)

    all_rows = dash["ibos"] + dash["core_run"]
    clean_team = clean_str(team_ibo)
    if clean_team:
        export_rows = [r for r in all_rows if clean_team in r.get("upline_ibos", [])]
    else:
        export_rows = all_rows

    headers = [
        "IBO Number",
        "Name",
        "Frontline Leg",
        "Entry Date",
        "Rule Category",
        "Aug 2026 PV",
        "Sep 2026 Raw PV",
        "Sep Uplift Deducted",
        "Sep 2026 Adj PV",
        "Oct 2026 PV",
        "3-Mo Avg PV",
        "Effective Baseline PV",
        "Monthly Target PV",
        f"{focus_short} PPV",
        f"{focus_short} VCS PV",
        f"{focus_short} VCS %",
        f"{focus_short} Qualified",
        f"{focus_short} Customer (VCS) PV Needed",
        f"{focus_short} Additional Any PV Needed",
        f"{focus_short} Total PV Needed",
        f"{focus_short} Action Plan",
        "Nov Qualified",
        "Dec Qualified",
        "Jan Qualified",
        "Feb Qualified",
        "Months Qualified (of 4)",
        "Campaign Status",
    ]
    writer.writerow(headers)

    for r in export_rows:
        f = r["focus"]
        qm = r["qual_months"]
        writer.writerow(
            [
                r["ibo_number"],
                r["name"],
                r["leg_leader"],
                r["entry_date_raw"],
                r["category_label"],
                f"{r['aug_pv']:.2f}",
                f"{r['sep_raw_pv']:.2f}",
                f"{r['sep_uplift_deducted']:.2f}",
                f"{r['sep_adj_pv']:.2f}",
                f"{r['oct_pv']:.2f}",
                f"{r['raw_3mo_avg']:.2f}",
                f"{r['effective_baseline']:.2f}",
                f"{r['target_pv']:.2f}",
                f"{f['ppv']:.2f}",
                f"{f['vcs_pv']:.2f}",
                f"{f['vcs_pct']:.1f}%",
                "YES" if f["qualified"] else "NO",
                f"{f['vcs_pv_needed']:.2f}",
                f"{f['any_pv_needed']:.2f}",
                f"{f['total_orders_needed_pv']:.2f}",
                f["action_summary"],
                "YES" if qm["202611"]["qualified"] else ("-" if not qm["202611"]["loaded"] else "NO"),
                "YES" if qm["202612"]["qualified"] else ("-" if not qm["202612"]["loaded"] else "NO"),
                "YES" if qm["202701"]["qualified"] else ("-" if not qm["202701"]["loaded"] else "NO"),
                "YES" if qm["202702"]["qualified"] else ("-" if not qm["202702"]["loaded"] else "NO"),
                r["months_qualified"],
                r["campaign_label"],
            ]
        )

    team_suffix = ""
    if clean_team:
        leader = next((r for r in all_rows if r["ibo_number"] == clean_team), None)
        raw_lbl = leader["name"] if leader else clean_team
        safe_lbl = re.sub(r"[^A-Za-z0-9]+", "_", raw_lbl).strip("_")[:28]
        if safe_lbl:
            team_suffix = f"_{safe_lbl}"

    filename = f"BGGI_Tracker_{dash['config']['focus_period']}{team_suffix}_{datetime.now().strftime('%Y%m%d')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
