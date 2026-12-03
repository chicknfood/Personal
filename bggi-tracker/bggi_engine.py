"""
BGGI (Baker Organization Growth Incentive) Core Data & Rules Engine
Incentive Period: November 2026 - February 2027 (3 of 4 months to qualify)
Baseline Months: August, September (minus 74.84 PV uplift if flagged), October 2026
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
SEPT_UPLIFT_CSV_PATH = DATA_DIR / "Customer Leads Volume Allocation - September 2026.csv"

AMWAY_PERSONAL_FOLDER_ID = os.environ.get("BGGI_DRIVE_PARENT_FOLDER_ID", "")
DRIVE_DATA_FOLDER_ID = os.environ.get("BGGI_DRIVE_DATA_FOLDER_ID", "")
GARCIA_ROOT_IBO = "6464701"        # GARCIA, DAVID & STACEY
JOHN_JENNY_ROOT_IBO = "8156397"    # Rivera, Jenny & Offi, John
ABDIEL_ROOT_IBO = "6555568"        # Montes, Abdiel-Rene
DEFAULT_EXCLUDED_ROOTS = [GARCIA_ROOT_IBO]
DEFAULT_SEPT_UPLIFT_PV = 74.84

_LAST_AUTO_SYNC_TS: float = 0.0

MONTH_META = {
    "202608": {"label": "August 2026", "short": "Aug", "role": "baseline"},
    "202609": {"label": "September 2026", "short": "Sep", "role": "baseline"},
    "202610": {"label": "October 2026", "short": "Oct", "role": "baseline"},
    "202611": {"label": "November 2026", "short": "Nov", "role": "qualifying"},
    "202612": {"label": "December 2026", "short": "Dec", "role": "qualifying"},
    "202701": {"label": "January 2027", "short": "Jan", "role": "qualifying"},
    "202702": {"label": "February 2027", "short": "Feb", "role": "qualifying"},
}

BASELINE_PERIODS = ["202608", "202609", "202610"]
QUALIFYING_PERIODS = ["202611", "202612", "202701", "202702"]


def load_config() -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    default_cfg: Dict[str, Any] = {
        "excluded_roots": DEFAULT_EXCLUDED_ROOTS,
        "exclude_enabled": True,
        "exclude_john_jenny": False,
        "exclude_abdiel": False,
        "default_uplift_pv": DEFAULT_SEPT_UPLIFT_PV,
        # List of {"query": str, "ibo_number": Optional[str], "amount": float, "note": str}
        "september_uplifts": [],
        # Per qualifying period metadata: {"202611": {"mode": "progress" | "final", "as_of": "2026-11-29", "filename": ...}}
        "period_meta": {},
        "close_pv_window": 75.0,
        "focus_period": "202611",
        "drive_folder_id": DRIVE_DATA_FOLDER_ID,
        "drive_folder_name": "Amway Personal / Data",
        "drive_local_dir": "",
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            default_cfg.update(saved)
        except Exception:
            pass
    return default_cfg


def save_config(cfg: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    while s.startswith("'"):
        s = s[1:].strip()
    return s


def extract_drive_folder_id(raw: str) -> str:
    s = clean_str(raw)
    if not s:
        return ""
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", s)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([A-Za-z0-9_-]+)", s)
    if m2:
        return m2.group(1)
    return s


def period_month_end_date(period: str) -> str:
    if not re.fullmatch(r"20\d{4}", clean_str(period)):
        return ""
    year = int(period[:4])
    month = int(period[4:6])
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-{last_day:02d}"


def iso_to_local_date(ts: str) -> str:
    s = clean_str(ts)
    if not s:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    try:
        iso_str = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        if len(s) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s[:10]):
            return s[:10]
        return ""


def is_created_after_month_end(period: str, created_date_str: str) -> bool:
    month_end = period_month_end_date(period)
    local_dt = iso_to_local_date(created_date_str)
    if not month_end or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", local_dt):
        return False
    return local_dt > month_end


def effective_file_date(meta: Dict[str, Any]) -> str:
    dates = []
    for key in ("created_date", "modified_date", "as_of"):
        dt_str = iso_to_local_date(meta.get(key, ""))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt_str):
            dates.append(dt_str)
    return max(dates) if dates else ""


def should_prefer_candidate(
    period: str,
    cand_eff_date: str,
    existing_eff_date: str,
    cand_sync_key: str = "",
    existing_sync_key: str = "",
    force: bool = False,
) -> bool:
    """
    Returns True if a candidate CSV should replace an existing CSV for `period`.
    Strictly prefers post-month-end (Final) files over in-month (Progress) files,
    and newer effective dates over older dates. Never downgrades a newer/final file
    to an older partial report unless `force=True`.
    """
    if force:
        return True
    if cand_sync_key and cand_sync_key == existing_sync_key:
        return False

    cand_dt = iso_to_local_date(cand_eff_date)
    exist_dt = iso_to_local_date(existing_eff_date)
    cand_rank = (is_created_after_month_end(period, cand_dt), cand_dt)
    exist_rank = (is_created_after_month_end(period, exist_dt), exist_dt)

    if cand_rank > exist_rank:
        return True
    if cand_rank < exist_rank:
        return False
    return cand_sync_key != existing_sync_key


def parse_float(val: Any) -> float:
    s = clean_str(val)
    if not s:
        return 0.0
    s = s.replace(",", "").replace("$", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_int(val: Any, default: int = 0) -> int:
    s = clean_str(val)
    if not s:
        return default
    try:
        return int(float(s.replace(",", "")))
    except ValueError:
        return default


def parse_entry_date(val: Any) -> Optional[datetime]:
    s = clean_str(val)
    if not s:
        return None
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def normalize_name_tokens(name: str) -> Set[str]:
    cleaned = re.sub(r"[^A-Z0-9\s]", " ", clean_str(name).upper())
    return {tok for tok in cleaned.split() if tok}


def detect_bonus_period_from_csv(text: str, filename: str = "") -> Optional[str]:
    if text:
        reader = csv.reader(io.StringIO(text))
        for idx, row in enumerate(reader):
            if idx > 5:
                break
            if len(row) >= 2 and clean_str(row[0]).lower() == "bonus period":
                bp = clean_str(row[1])
                if bp in MONTH_META:
                    return bp
                if re.fullmatch(r"20\d{4}", bp):
                    return None

    fn_lower = clean_str(filename).lower()
    if any(
        skip_tok in fn_lower
        for skip_tok in (
            "bggi_tracker",
            "raffle",
            "verification",
            "audit",
            "master_ibo",
            "_report",
            "customer leads",
            "volume allocation",
        )
    ):
        return None

    # If filename carries an explicit YYYYMM / YYYY-MM / YYYY_MM token, trust it strictly
    ym_matches = [
        f"{y}{m}"
        for y, m in re.findall(r"(?<!\d)(20\d{2})[-_]?(0[1-9]|1[0-2])(?!\d)", fn_lower)
    ]
    if ym_matches:
        for code in ym_matches:
            if code in MONTH_META:
                return code
        return None

    years_in_name = set(re.findall(r"\b(20\d{2})\b", fn_lower))

    if not years_in_name or "2026" in years_in_name:
        month_2026 = [
            (r"\b(?:august|aug)\b", "202608"),
            (r"\b(?:september|sept|sep)\b", "202609"),
            (r"\b(?:october|oct)\b", "202610"),
            (r"\b(?:november|nov)\b", "202611"),
            (r"\b(?:december|dec)\b", "202612"),
        ]
        for pattern, code in month_2026:
            if re.search(pattern, fn_lower):
                return code

    if "2027" in years_in_name:
        month_2027 = [
            (r"\b(?:january|jan)\b", "202701"),
            (r"\b(?:february|feb)\b", "202702"),
        ]
        for pattern, code in month_2027:
            if re.search(pattern, fn_lower):
                return code

    return None


@dataclass
class IBOMonthRecord:
    ibo_number: str
    sponsor_ibo: str
    level: int
    name: str
    entry_date_raw: str
    entry_date_iso: Optional[str]
    entry_year: Optional[int]
    entry_month: Optional[int]
    ppv: float
    gpv: float
    vcs_pv: float
    non_vcs_pv: float
    vcs_pct: float
    customers: int
    phone: str
    email: str
    leg_leader: str


def parse_amway_csv(file_path: Path) -> Tuple[Optional[str], List[IBOMonthRecord]]:
    raw_text = file_path.read_text(encoding="utf-8-sig", errors="replace")
    bonus_period = detect_bonus_period_from_csv(raw_text, file_path.name)

    rows = list(csv.reader(io.StringIO(raw_text)))
    header_idx: Optional[int] = None
    for i, r in enumerate(rows[:15]):
        joined = " | ".join(clean_str(c) for c in r)
        if "IBO Number" in joined and ("PPV" in joined or "IBO Level" in joined):
            header_idx = i
            break

    if header_idx is None:
        raise ValueError(f"Could not locate Amway LOS header row in {file_path.name}")

    headers = [clean_str(c) for c in rows[header_idx]]
    records: List[IBOMonthRecord] = []

    # Track frontline leg (level 2) as we walk depth-first LOS export
    current_leg_leader = "Personal (Level 1)"

    for r in rows[header_idx + 1 :]:
        if not r or not any(clean_str(c) for c in r):
            continue
        row_map = {headers[j]: r[j] if j < len(r) else "" for j in range(len(headers))}
        ibo_num = clean_str(row_map.get("IBO Number", ""))
        if not ibo_num or not re.search(r"\d", ibo_num):
            continue

        lvl = parse_int(row_map.get("IBO Level"), default=99)
        name = clean_str(row_map.get("Name", ""))
        if lvl == 1:
            current_leg_leader = f"{name} (Platinum)"
        elif lvl == 2:
            current_leg_leader = name

        dt = parse_entry_date(row_map.get("Entry Date", ""))
        ppv = parse_float(row_map.get("PPV", 0.0))
        gpv = parse_float(row_map.get("GPV", 0.0))
        vcs_pv = parse_float(row_map.get("VCS PV", 0.0))
        non_vcs_pv = parse_float(row_map.get("Non VCS PV", 0.0))
        raw_vcs_pct = parse_float(row_map.get("VCS %", 0.0))
        # Note: Amway sets VCS % = '100%' when PPV == 0 on brand-new inactive accounts!
        if ppv <= 0.0:
            vcs_pct = 0.0
        else:
            vcs_pct = raw_vcs_pct

        records.append(
            IBOMonthRecord(
                ibo_number=ibo_num,
                sponsor_ibo=clean_str(row_map.get("Sponsor IBO Number", "")),
                level=lvl,
                name=name,
                entry_date_raw=clean_str(row_map.get("Entry Date", "")),
                entry_date_iso=dt.strftime("%Y-%m-%d") if dt else None,
                entry_year=dt.year if dt else None,
                entry_month=dt.month if dt else None,
                ppv=round(ppv, 2),
                gpv=round(gpv, 2),
                vcs_pv=round(vcs_pv, 2),
                non_vcs_pv=round(non_vcs_pv, 2),
                vcs_pct=round(vcs_pct, 2),
                customers=parse_int(row_map.get("Customers", 0)),
                phone=clean_str(row_map.get("Phone", "")),
                email=clean_str(row_map.get("Email", "")),
                leg_leader=current_leg_leader,
            )
        )

    return bonus_period, records


def compute_excluded_ibos(
    period_records: Dict[str, List[IBOMonthRecord]], root_ids: List[str]
) -> Set[str]:
    excluded: Set[str] = {clean_str(r) for r in root_ids if clean_str(r)}
    if not excluded:
        return set()

    # Pass 1: Positional level-based hierarchy within each CSV (matches Amway Raffle Analyzer)
    for recs in period_records.values():
        stack: List[Tuple[int, str]] = []
        for rec in recs:
            while stack and stack[-1][0] >= rec.level:
                stack.pop()
            parent_id = stack[-1][1] if stack else None
            if rec.ibo_number in excluded or (parent_id and parent_id in excluded):
                excluded.add(rec.ibo_number)
            stack.append((rec.level, rec.ibo_number))

    # Pass 2: Sponsor IBO Number transitive closure across all loaded months
    changed = True
    while changed:
        changed = False
        for recs in period_records.values():
            for rec in recs:
                if rec.sponsor_ibo in excluded and rec.ibo_number not in excluded:
                    excluded.add(rec.ibo_number)
                    changed = True

    return excluded


def load_september_uplifts_from_csv() -> List[Dict[str, Any]]:
    """
    Loads the fixed September Customer Leads Volume Allocation CSV from DATA_DIR
    and aggregates uplift PV per IBO Number.
    """
    if not SEPT_UPLIFT_CSV_PATH.exists():
        return []

    by_ibo: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    with SEPT_UPLIFT_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ibo_num = clean_str(row.get("IBO Number", ""))
            name = clean_str(row.get("Name", ""))
            if not ibo_num and not name:
                continue
            pv_val = parse_float(row.get("PV", DEFAULT_SEPT_UPLIFT_PV))
            key = ibo_num or name.upper()
            if key not in by_ibo:
                by_ibo[key] = {
                    "query": ibo_num or name,
                    "ibo_number": ibo_num or None,
                    "name": name,
                    "amount": 0.0,
                    "invoice": clean_str(row.get("Invoice", "")),
                    "date": clean_str(row.get("Date", "")),
                    "description": clean_str(row.get("Description", "")),
                }
                order.append(key)
            by_ibo[key]["amount"] = round(by_ibo[key]["amount"] + pv_val, 2)

    return [by_ibo[k] for k in order]


def resolve_uplift_entries(
    uplift_entries: List[Dict[str, Any]],
    roster: Dict[str, Dict[str, Any]],
    default_amount: float,
) -> Tuple[Dict[str, float], List[Dict[str, Any]]]:
    """
    Maps configured uplift entries (by IBO Number or Name match) to IBO Numbers.
    Returns (ibo_to_uplift_pv, resolved_diagnostics).
    """
    ibo_uplifts: Dict[str, float] = {}
    resolved_list: List[Dict[str, Any]] = []

    for entry in uplift_entries:
        raw_query = clean_str(entry.get("query", ""))
        explicit_ibo = clean_str(entry.get("ibo_number", ""))
        amt_raw = entry.get("amount", default_amount)
        amount = float(amt_raw) if amt_raw is not None else default_amount

        matched_ibo: Optional[str] = None
        matched_name: Optional[str] = None

        if explicit_ibo and explicit_ibo in roster:
            matched_ibo = explicit_ibo
            matched_name = roster[explicit_ibo]["name"]
        elif re.fullmatch(r"\d{6,12}", raw_query) and raw_query in roster:
            matched_ibo = raw_query
            matched_name = roster[raw_query]["name"]
        elif raw_query:
            q_tokens = normalize_name_tokens(raw_query)
            q_upper = raw_query.upper().replace(",", " ").strip()
            # Exact / substring or token subset match
            candidates: List[Tuple[int, str, str]] = []
            for ibo_id, info in roster.items():
                r_name = info["name"]
                r_tokens = normalize_name_tokens(r_name)
                if not q_tokens:
                    continue
                if q_tokens == r_tokens:
                    candidates.append((100, ibo_id, r_name))
                elif q_tokens.issubset(r_tokens):
                    candidates.append((80 + len(q_tokens), ibo_id, r_name))
                elif q_upper in r_name.upper():
                    candidates.append((70, ibo_id, r_name))
            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                _, matched_ibo, matched_name = candidates[0]

        if matched_ibo:
            ibo_uplifts[matched_ibo] = round(amount, 2)

        resolved_list.append(
            {
                "query": raw_query or explicit_ibo,
                "ibo_number": matched_ibo or (explicit_ibo or None),
                "matched_name": matched_name or clean_str(entry.get("name", "")) or None,
                "name": clean_str(entry.get("name", "")) or matched_name or "",
                "amount": round(amount, 2),
                "matched": matched_ibo is not None,
                "invoice": clean_str(entry.get("invoice", "")),
                "date": clean_str(entry.get("date", "")),
                "description": clean_str(entry.get("description", "")),
            }
        )

    return ibo_uplifts, resolved_list


def evaluate_month_performance(
    rec: Optional[IBOMonthRecord],
    target_pv: float,
    close_pv_window: float = 75.0,
) -> Dict[str, Any]:
    """
    Evaluates a single qualifying month (Nov, Dec, Jan, or Feb) against the IBO's target PV and 60% VCS rule.
    Calculates exact Customer PV (VCS) and Personal/Other PV needed to qualify!
    """
    if rec is None:
        min_vcs_for_target = round(0.60 * target_pv, 2)
        return {
            "present": False,
            "ppv": 0.0,
            "vcs_pv": 0.0,
            "vcs_pct": 0.0,
            "pv_met": False,
            "vcs_met": False,
            "qualified": False,
            "pv_gap": round(target_pv, 2),
            "vcs_pv_needed": min_vcs_for_target,
            "any_pv_needed": round(max(0.0, target_pv - min_vcs_for_target), 2),
            "total_orders_needed_pv": round(target_pv, 2),
            "is_close": False,
            "status_tag": "no_volume",
            "action_summary": f"Needs {target_pv:.2f} PV (incl. {min_vcs_for_target:.2f}+ VCS PV)",
        }

    ppv = rec.ppv
    vcs_pv = rec.vcs_pv
    vcs_pct = rec.vcs_pct

    pv_met = ppv >= (target_pv - 1e-6)
    # Use Amway's reported VCS % >= 60 OR exact VCS PV / PPV >= 0.60
    exact_vcs_ratio = (vcs_pv / ppv * 100.0) if ppv > 0 else 0.0
    vcs_met = ppv > 0 and (vcs_pct >= 60.0 or exact_vcs_ratio >= 60.0 - 1e-6)
    qualified = bool(pv_met and vcs_met)

    pv_gap = round(max(0.0, target_pv - ppv), 2)

    # Smart actionable math:
    # Suppose an IBO adds `v` Customer (VCS) PV and `o` non-VCS PV.
    # Final PPV = ppv + v + o >= target_pv
    # Final VCS = vcs_pv + v >= 0.60 * (ppv + v + o)
    # To minimize total additional PV added:
    #   Case A: Reaching `target_pv` (adding pv_gap total PV) is enough IF `vcs_pv + pv_gap >= 0.60 * target_pv`.
    #           Specifically, at `target_pv`, required VCS PV is `0.60 * target_pv`.
    #           Minimum new VCS PV needed to hit 60% at `target_pv` is `max(0, 0.60 * target_pv - vcs_pv)`.
    #   Case B: Current non-VCS PV (`ppv - vcs_pv`) is already > 40% of `target_pv` (or PPV is already >= target_pv
    #           with low VCS %). Even if 100% of new orders are VCS, we need:
    #           `(vcs_pv + v) / (ppv + v) >= 0.60`  =>  `0.40 * v >= 0.60 * ppv - vcs_pv`
    #           => `v >= 1.5 * ppv - 2.5 * vcs_pv`.
    if qualified:
        vcs_pv_needed = 0.0
        any_pv_needed = 0.0
        total_needed = 0.0
        action_summary = "Qualified for month"
        status_tag = "qualified"
    else:
        min_vcs_for_ratio = max(0.0, 1.5 * ppv - 2.5 * vcs_pv)
        min_vcs_at_target = max(0.0, 0.60 * target_pv - vcs_pv)
        vcs_pv_needed = round(max(min_vcs_for_ratio, min_vcs_at_target), 2)
        # After adding `vcs_pv_needed` of VCS PV, new PPV is `ppv + vcs_pv_needed`.
        # Any remaining gap to `target_pv` can be either VCS or Personal PV:
        remaining_any = max(0.0, target_pv - (ppv + vcs_pv_needed))
        any_pv_needed = round(remaining_any, 2)
        total_needed = round(vcs_pv_needed + any_pv_needed, 2)

        if pv_met and not vcs_met:
            status_tag = "vcs_short"
            action_summary = (
                f"PV met ({ppv:.1f})! Needs +{vcs_pv_needed:.2f} VCS PV to reach 60% VCS "
                f"(currently {vcs_pct:.0f}%)"
            )
        elif vcs_pv_needed > 0 and any_pv_needed > 0:
            status_tag = "pv_and_vcs_gap"
            action_summary = (
                f"Needs +{total_needed:.2f} PV total "
                f"(at least {vcs_pv_needed:.2f} VCS PV + {any_pv_needed:.2f} any PV)"
            )
        elif vcs_pv_needed > 0:
            status_tag = "vcs_only_gap"
            action_summary = f"Needs +{vcs_pv_needed:.2f} Customer (VCS) PV"
        else:
            status_tag = "pv_only_gap"
            action_summary = f"VCS strong ({vcs_pct:.0f}%) — needs +{any_pv_needed:.2f} PV (any type)"

    # Who counts as "Close"?
    # 1) PV already met, just short on VCS %
    # 2) Within `close_pv_window` (default 75 PV) of qualifying
    # 3) At least 75% of the way to their target PV (and > 0 PV)
    is_close = (not qualified) and (
        (pv_met and not vcs_met)
        or (ppv > 0 and pv_gap <= close_pv_window)
        or (ppv >= 0.75 * target_pv and ppv > 0)
    )

    return {
        "present": True,
        "ppv": round(ppv, 2),
        "vcs_pv": round(vcs_pv, 2),
        "vcs_pct": round(vcs_pct, 1),
        "pv_met": pv_met,
        "vcs_met": vcs_met,
        "qualified": qualified,
        "pv_gap": pv_gap,
        "vcs_pv_needed": vcs_pv_needed,
        "any_pv_needed": any_pv_needed,
        "total_orders_needed_pv": total_needed,
        "is_close": is_close,
        "status_tag": status_tag,
        "action_summary": action_summary,
    }


def compute_bggi_dashboard() -> Dict[str, Any]:
    cfg = load_config()
    loaded_periods: Dict[str, List[IBOMonthRecord]] = {}
    period_files_info: Dict[str, Dict[str, Any]] = {}

    for period in list(MONTH_META.keys()):
        csv_path = DATA_DIR / f"{period}.csv"
        meta_cfg = cfg.get("period_meta", {}).get(period, {})
        if csv_path.exists():
            _, recs = parse_amway_csv(csv_path)
            loaded_periods[period] = recs
            created_dt = meta_cfg.get("created_date") or meta_cfg.get("as_of", "")
            mod_dt = meta_cfg.get("modified_date", "")
            period_files_info[period] = {
                "period": period,
                "label": MONTH_META[period]["label"],
                "short": MONTH_META[period]["short"],
                "role": MONTH_META[period]["role"],
                "loaded": True,
                "row_count": len(recs),
                "mode": meta_cfg.get("mode", "progress"),
                "as_of": meta_cfg.get("as_of", ""),
                "created_date": created_dt,
                "modified_date": mod_dt,
                "month_end": period_month_end_date(period),
                "filename": meta_cfg.get("filename", f"{period}.csv"),
            }
        else:
            period_files_info[period] = {
                "period": period,
                "label": MONTH_META[period]["label"],
                "short": MONTH_META[period]["short"],
                "role": MONTH_META[period]["role"],
                "loaded": False,
                "row_count": 0,
                "mode": meta_cfg.get("mode", "progress"),
                "as_of": meta_cfg.get("as_of", ""),
                "created_date": meta_cfg.get("created_date") or meta_cfg.get("as_of", ""),
                "modified_date": meta_cfg.get("modified_date", ""),
                "month_end": period_month_end_date(period),
                "filename": None,
            }

    active_excluded_roots: List[str] = []
    if cfg.get("exclude_enabled", True):
        active_excluded_roots.extend(cfg.get("excluded_roots", DEFAULT_EXCLUDED_ROOTS))
    if cfg.get("exclude_john_jenny", False):
        active_excluded_roots.append(JOHN_JENNY_ROOT_IBO)
    if cfg.get("exclude_abdiel", False):
        active_excluded_roots.append(ABDIEL_ROOT_IBO)

    excluded_ibos: Set[str] = (
        compute_excluded_ibos(loaded_periods, active_excluded_roots)
        if active_excluded_roots
        else set()
    )

    # Build unified roster across all loaded CSVs (preferring most recent month's metadata/order)
    ordered_loaded = sorted(loaded_periods.keys())
    roster: Dict[str, Dict[str, Any]] = {}
    ibo_order: List[str] = []

    # Use latest loaded file for primary LOS tree ordering, then append any historical-only IBOs
    for period in reversed(ordered_loaded):
        for rec in loaded_periods[period]:
            if rec.ibo_number not in roster:
                roster[rec.ibo_number] = {
                    "ibo_number": rec.ibo_number,
                    "name": rec.name,
                    "sponsor_ibo": rec.sponsor_ibo,
                    "level": rec.level,
                    "entry_date_raw": rec.entry_date_raw,
                    "entry_date_iso": rec.entry_date_iso,
                    "entry_year": rec.entry_year,
                    "entry_month": rec.entry_month,
                    "leg_leader": rec.leg_leader,
                    "phone": rec.phone,
                    "email": rec.email,
                }
                ibo_order.append(rec.ibo_number)

    roster_ids = set(roster.keys())
    garcia_org_count = len(
        compute_excluded_ibos(loaded_periods, cfg.get("excluded_roots", DEFAULT_EXCLUDED_ROOTS)) & roster_ids
    )
    john_jenny_org_count = len(
        compute_excluded_ibos(loaded_periods, [JOHN_JENNY_ROOT_IBO]) & roster_ids
    )
    abdiel_org_count = len(
        compute_excluded_ibos(loaded_periods, [ABDIEL_ROOT_IBO]) & roster_ids
    )

    # Index records by (period, ibo_number)
    by_period_ibo: Dict[str, Dict[str, IBOMonthRecord]] = {
        p: {r.ibo_number: r for r in recs} for p, recs in loaded_periods.items()
    }

    # Resolve September uplifts (fixed backend CSV overrides legacy config entries)
    default_uplift = float(cfg.get("default_uplift_pv", DEFAULT_SEPT_UPLIFT_PV))
    uplift_source = (
        load_september_uplifts_from_csv()
        if SEPT_UPLIFT_CSV_PATH.exists()
        else cfg.get("september_uplifts", [])
    )
    ibo_uplifts, uplift_diagnostics = resolve_uplift_entries(
        uplift_source, roster, default_uplift
    )

    loaded_baseline_periods = [p for p in BASELINE_PERIODS if p in loaded_periods]
    loaded_qual_periods = [p for p in QUALIFYING_PERIODS if p in loaded_periods]

    # Choose active focus qualifying month (user-selected if loaded, else latest loaded qualifying month, else 202611)
    requested_focus = cfg.get("focus_period", "202611")
    if requested_focus in loaded_qual_periods:
        focus_period = requested_focus
    elif loaded_qual_periods:
        focus_period = loaded_qual_periods[-1]
    else:
        focus_period = "202611"

    close_window = float(cfg.get("close_pv_window", 75.0))

    bggi_ibos: List[Dict[str, Any]] = []
    core_run_ibos: List[Dict[str, Any]] = []
    excluded_count = 0

    for ibo_id in ibo_order:
        if ibo_id in excluded_ibos:
            excluded_count += 1
            continue

        info = roster[ibo_id]
        entry_iso = info["entry_date_iso"]

        # Determine BGGI Rule Category from Entry Date:
        # 1. Post-Nov 1, 2026 (Entry Date >= 2026-11-01): Platinum's Core Run
        # 2. October 2026 New IBO (Entry Date in 2026-10): 150 PV minimum w/ 60% VCS (3 of 4 months)
        # 3. Standard All IBOs (Registered before Oct 1, 2026):
        #    Baseline = max(150, avg(Aug, Sep_adj, Oct)), Target = Baseline + 100 PV w/ 60% VCS (3 of 4 months)
        category = "all_ibos"
        category_label = "Standard IBO (+100 PV)"
        if entry_iso and entry_iso >= "2026-11-01":
            category = "core_run"
            category_label = "Post-Nov 1 (Core Run)"
        elif info["entry_year"] == 2026 and info["entry_month"] == 10:
            category = "oct_new"
            category_label = "Oct New IBO (150 PV)"

        # Baseline months extraction
        aug_rec = by_period_ibo.get("202608", {}).get(ibo_id)
        sep_rec = by_period_ibo.get("202609", {}).get(ibo_id)
        oct_rec = by_period_ibo.get("202610", {}).get(ibo_id)

        aug_pv = aug_rec.ppv if aug_rec else 0.0
        sep_raw_pv = sep_rec.ppv if sep_rec else 0.0
        uplift_deduction = ibo_uplifts.get(ibo_id, 0.0)
        sep_adj_pv = round(max(0.0, sep_raw_pv - uplift_deduction), 2)
        oct_pv = oct_rec.ppv if oct_rec else 0.0

        # Calculate 3-month average
        # When all 3 baseline files are loaded, divide by 3.
        # If some baseline files haven't been uploaded yet, divide by the count of loaded baseline files
        # so partial previews are still meaningful (and flag baseline_complete = False).
        baseline_values_map = {
            "202608": aug_pv,
            "202609": sep_adj_pv,
            "202610": oct_pv,
        }
        if len(loaded_baseline_periods) == 3:
            raw_avg = (aug_pv + sep_adj_pv + oct_pv) / 3.0
            baseline_complete = True
        elif len(loaded_baseline_periods) > 0:
            raw_avg = sum(baseline_values_map[p] for p in loaded_baseline_periods) / len(
                loaded_baseline_periods
            )
            baseline_complete = False
        else:
            raw_avg = 0.0
            baseline_complete = False

        raw_avg = round(raw_avg, 2)

        if category == "oct_new":
            effective_baseline = 0.0
            target_pv = 150.0
            min_floor_applied = False
        elif category == "core_run":
            effective_baseline = 0.0
            target_pv = 150.0  # Reference benchmark for Core Run display
            min_floor_applied = False
        else:
            min_floor_applied = raw_avg < 150.0
            effective_baseline = round(max(150.0, raw_avg), 2)
            target_pv = round(effective_baseline + 100.0, 2)

        # Evaluate each of the 4 qualifying months (Nov, Dec, Jan, Feb)
        qual_evals: Dict[str, Dict[str, Any]] = {}
        months_qualified_count = 0
        final_months_missed = 0

        for qp in QUALIFYING_PERIODS:
            q_rec = by_period_ibo.get(qp, {}).get(ibo_id)
            ev = evaluate_month_performance(q_rec, target_pv, close_window)
            ev["loaded"] = qp in loaded_periods
            ev["mode"] = period_files_info[qp]["mode"]
            qual_evals[qp] = ev

            if qp in loaded_periods:
                if ev["qualified"]:
                    months_qualified_count += 1
                elif period_files_info[qp]["mode"] == "final":
                    final_months_missed += 1

        focus_eval = qual_evals[focus_period]
        focus_mode = period_files_info[focus_period]["mode"]
        focus_loaded = focus_period in loaded_periods

        # Overall 3-of-4 Campaign Standing
        # There are 4 total months; missing at most 1 final month keeps 3-of-4 alive!
        months_remaining_needed = max(0, 3 - months_qualified_count)
        # Available opportunities left = unloaded months + current in-progress month (if not yet qualified)
        unloaded_qual_count = sum(1 for qp in QUALIFYING_PERIODS if qp not in loaded_periods)
        in_progress_unqualified = sum(
            1
            for qp in loaded_qual_periods
            if period_files_info[qp]["mode"] == "progress" and not qual_evals[qp]["qualified"]
        )
        max_possible_wins = months_qualified_count + unloaded_qual_count + in_progress_unqualified

        if months_qualified_count >= 3:
            campaign_status = "bggi_winner"
            campaign_label = "BGGI Qualified (3+ Months!)"
        elif max_possible_wins < 3:
            campaign_status = "eliminated"
            campaign_label = "Cannot Reach 3 of 4"
        elif focus_loaded and focus_eval["qualified"]:
            campaign_status = "on_track"
            campaign_label = (
                f"Qualified in {MONTH_META[focus_period]['short']}"
                if focus_mode == "final"
                else f"On Track ({MONTH_META[focus_period]['short']} Met)"
            )
        elif focus_loaded and focus_eval["is_close"]:
            campaign_status = "close"
            campaign_label = f"Close in {MONTH_META[focus_period]['short']}"
        elif months_qualified_count > 0:
            campaign_status = "has_wins"
            campaign_label = f"{months_qualified_count}/3 Months Banked"
        else:
            campaign_status = "in_play"
            campaign_label = "Needs Push"

        row_payload = {
            **info,
            "category": category,
            "category_label": category_label,
            "aug_pv": round(aug_pv, 2),
            "sep_raw_pv": round(sep_raw_pv, 2),
            "sep_uplift_deducted": round(uplift_deduction, 2),
            "sep_adj_pv": round(sep_adj_pv, 2),
            "oct_pv": round(oct_pv, 2),
            "raw_3mo_avg": raw_avg,
            "baseline_complete": baseline_complete,
            "min_floor_applied": min_floor_applied,
            "effective_baseline": effective_baseline,
            "target_pv": target_pv,
            "qual_months": qual_evals,
            "focus_period": focus_period,
            "focus": focus_eval,
            "months_qualified": months_qualified_count,
            "months_remaining_needed": months_remaining_needed,
            "max_possible_wins": max_possible_wins,
            "campaign_status": campaign_status,
            "campaign_label": campaign_label,
        }

        if category == "core_run":
            core_run_ibos.append(row_payload)
        else:
            bggi_ibos.append(row_payload)

    # Sort BGGI IBOs nicely by priority:
    # 1. Qualified / On Track in focus month (highest PPV first)
    # 2. Close in focus month (smallest total_orders_needed_pv first!)
    # 3. Active PV > 0 in focus month or baseline > 0 (smallest gap first)
    # 4. Inactive 0 PV
    status_priority = {
        "bggi_winner": 0,
        "on_track": 1,
        "close": 2,
        "has_wins": 3,
        "in_play": 4,
        "eliminated": 5,
    }
    bggi_ibos.sort(
        key=lambda r: (
            status_priority.get(r["campaign_status"], 9),
            0 if r["focus"]["ppv"] > 0 else (1 if r["raw_3mo_avg"] > 0 else 2),
            r["focus"]["total_orders_needed_pv"] if r["focus"]["ppv"] > 0 else -r["raw_3mo_avg"],
            -r["focus"]["ppv"],
            r["name"],
        )
    )

    core_run_ibos.sort(key=lambda r: (-r["focus"]["ppv"], r["name"]))

    team_leaders = _attach_team_hierarchy(bggi_ibos, core_run_ibos, loaded_periods)

    # Summary KPIs
    focus_qualified = [r for r in bggi_ibos if r["focus"]["qualified"]]
    focus_close = [r for r in bggi_ibos if r["focus"]["is_close"]]
    focus_vcs_only = [
        r for r in bggi_ibos if (not r["focus"]["qualified"]) and r["focus"]["pv_met"]
    ]
    active_participants = [
        r for r in bggi_ibos if r["focus"]["ppv"] > 0 or r["raw_3mo_avg"] > 0
    ]
    overall_winners = [r for r in bggi_ibos if r["months_qualified"] >= 3]

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "config": {
            "exclude_enabled": bool(cfg.get("exclude_enabled", True)),
            "exclude_john_jenny": bool(cfg.get("exclude_john_jenny", False)),
            "exclude_abdiel": bool(cfg.get("exclude_abdiel", False)),
            "excluded_roots": cfg.get("excluded_roots", DEFAULT_EXCLUDED_ROOTS),
            "excluded_ibo_count": excluded_count,
            "org_exclusion_counts": {
                "garcia": garcia_org_count,
                "john_jenny": john_jenny_org_count,
                "abdiel": abdiel_org_count,
            },
            "default_uplift_pv": default_uplift,
            "close_pv_window": close_window,
            "focus_period": focus_period,
            "focus_label": MONTH_META[focus_period]["label"],
            "focus_short": MONTH_META[focus_period]["short"],
            "focus_loaded": focus_period in loaded_periods,
            "focus_mode": period_files_info[focus_period]["mode"],
            "focus_as_of": period_files_info[focus_period]["as_of"],
            "focus_created_date": period_files_info[focus_period]["created_date"],
            "drive_sync": cfg.get("last_drive_sync"),
            "drive_folder_id": cfg.get("drive_folder_id", DRIVE_DATA_FOLDER_ID),
            "drive_folder_name": cfg.get("drive_folder_name", "Amway Personal / Data"),
            "drive_local_dir": cfg.get("drive_local_dir", ""),
        },
        "baseline_status": {
            "loaded_periods": loaded_baseline_periods,
            "missing_periods": [p for p in BASELINE_PERIODS if p not in loaded_periods],
            "is_complete": len(loaded_baseline_periods) == 3,
        },
        "periods": period_files_info,
        "uplifts": uplift_diagnostics,
        "summary": {
            "total_tracked_ibos": len(bggi_ibos),
            "active_ibos": len(active_participants),
            "oct_new_ibos": sum(1 for r in bggi_ibos if r["category"] == "oct_new"),
            "core_run_ibos": len(core_run_ibos),
            "uplift_count": sum(1 for u in uplift_diagnostics if u["matched"]),
            "focus_qualified_count": len(focus_qualified),
            "focus_close_count": len(focus_close),
            "focus_vcs_short_count": len(focus_vcs_only),
            "overall_3of4_winners": len(overall_winners),
        },
        "ibos": bggi_ibos,
        "core_run": core_run_ibos,
        "team_leaders": team_leaders,
        "roster_lookup": [
            {"ibo_number": k, "name": v["name"]}
            for k, v in sorted(roster.items(), key=lambda x: x[1]["name"])
            if k not in excluded_ibos
        ],
    }


def _attach_team_hierarchy(
    bggi_ibos: List[Dict[str, Any]],
    core_run_ibos: List[Dict[str, Any]],
    loaded_periods: Dict[str, List[IBOMonthRecord]],
) -> List[Dict[str, Any]]:
    """
    Computes full upline chains (`upline_ibos`) and total team sizes (`team_size`)
    for every tracked IBO so users can filter by any sub-organization leader's team,
    not only Level-2 frontline legs.
    """
    all_rows = bggi_ibos + core_run_ibos
    row_by_ibo: Dict[str, Dict[str, Any]] = {r["ibo_number"]: r for r in all_rows}
    parent_map: Dict[str, Optional[str]] = {}

    for r in all_rows:
        sp = clean_str(r.get("sponsor_ibo", ""))
        if sp in row_by_ibo and sp != r["ibo_number"]:
            parent_map[r["ibo_number"]] = sp

    # Fallback via positional LOS level stack across loaded CSVs (newest first)
    for period in sorted(loaded_periods.keys(), reverse=True):
        stack: List[Tuple[int, str]] = []
        for rec in loaded_periods[period]:
            while stack and stack[-1][0] >= rec.level:
                stack.pop()
            if rec.ibo_number in row_by_ibo and rec.ibo_number not in parent_map:
                for _, anc_ibo in reversed(stack):
                    if anc_ibo in row_by_ibo and anc_ibo != rec.ibo_number:
                        parent_map[rec.ibo_number] = anc_ibo
                        break
            stack.append((rec.level, rec.ibo_number))

    children_map: Dict[str, List[str]] = {ibo: [] for ibo in row_by_ibo}
    roots: List[str] = []
    for r in all_rows:
        ibo = r["ibo_number"]
        p = parent_map.get(ibo)
        if p and p in children_map:
            children_map[p].append(ibo)
        else:
            roots.append(ibo)

    team_size: Dict[str, int] = {ibo: 0 for ibo in row_by_ibo}
    for r in all_rows:
        chain: List[str] = []
        seen: Set[str] = set()
        cur: Optional[str] = r["ibo_number"]
        while cur and cur in row_by_ibo and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            cur = parent_map.get(cur)
        chain.reverse()
        r["upline_ibos"] = chain
        for u in chain:
            team_size[u] = team_size.get(u, 0) + 1

    for r in all_rows:
        r["team_size"] = team_size.get(r["ibo_number"], 1)

    team_leaders: List[Dict[str, Any]] = []

    def _walk(node_ibo: str, depth: int) -> None:
        node = row_by_ibo[node_ibo]
        sz = team_size.get(node_ibo, 1)
        child_depth = depth
        if node.get("level", 99) > 1:
            if sz > 1:
                team_leaders.append(
                    {
                        "ibo_number": node_ibo,
                        "name": node["name"],
                        "level": node["level"],
                        "depth": depth,
                        "team_size": sz,
                        "downline_count": sz - 1,
                        "leg_leader": node["leg_leader"],
                    }
                )
            child_depth = depth + 1
        for child_ibo in sorted(
            children_map.get(node_ibo, []),
            key=lambda c: (-team_size.get(c, 1), row_by_ibo[c]["name"]),
        ):
            _walk(child_ibo, child_depth)

    for root_ibo in sorted(roots, key=lambda c: (-team_size.get(c, 1), row_by_ibo[c]["name"])):
        _walk(root_ibo, 0)

    return team_leaders


def _reconcile_period_modes_and_focus(cfg: Dict[str, Any], newly_imported: List[str]) -> None:
    """
    Updates period modes using the creation-date rule and automatically selects
    the latest loaded qualifying month as focus_period when new qualifying months arrive.

    Rule: A file whose creation date (local time) is not strictly after the end of the
    bonus month (created_date <= YYYY-MM-{last_day}) is an in-progress report ('progress'),
    even if a later month's CSV is also present.
    """
    loaded_periods = sorted(p for p in MONTH_META if (DATA_DIR / f"{p}.csv").exists())
    loaded_qual = [p for p in QUALIFYING_PERIODS if p in loaded_periods]
    period_meta = cfg.setdefault("period_meta", {})

    for p in loaded_periods:
        meta = period_meta.setdefault(p, {})
        eff_dt = effective_file_date(meta)
        if eff_dt:
            if not clean_str(meta.get("created_date", "")):
                meta["created_date"] = eff_dt
            meta["as_of"] = eff_dt
        is_final_file = is_created_after_month_end(p, eff_dt)
        if is_final_file:
            if not meta.get("mode_manual") or p in newly_imported:
                meta["mode"] = "final"
                meta["mode_manual"] = False
        elif not meta.get("mode_manual"):
            meta["mode"] = "progress"

    max_qual = loaded_qual[-1] if loaded_qual else "202611"
    if (
        any(p in QUALIFYING_PERIODS for p in newly_imported)
        or max_qual > cfg.get("last_auto_focus_qual", "")
        or cfg.get("focus_period") not in loaded_qual
    ):
        cfg["focus_period"] = max_qual
        cfg["last_auto_focus_qual"] = max_qual


def build_standalone_seed_payload() -> Dict[str, Any]:
    cfg = load_config()
    periods_seed: Dict[str, List[Dict[str, Any]]] = {}
    period_meta_seed: Dict[str, Dict[str, Any]] = {}

    for period in MONTH_META:
        csv_path = DATA_DIR / f"{period}.csv"
        if not csv_path.exists():
            continue
        try:
            _, recs = parse_amway_csv(csv_path)
        except Exception:
            continue
        periods_seed[period] = [
            {
                "ibo": r.ibo_number,
                "sp": r.sponsor_ibo,
                "lvl": r.level,
                "name": r.name,
                "dt": r.entry_date_raw,
                "ppv": r.ppv,
                "gpv": r.gpv,
                "vcs_pv": r.vcs_pv,
                "vcs_pct": r.vcs_pct,
                "leg": r.leg_leader,
            }
            for r in recs
        ]
        meta = cfg.get("period_meta", {}).get(period, {})
        created_dt = iso_to_local_date(meta.get("created_date") or meta.get("as_of", ""))
        mod_dt = iso_to_local_date(meta.get("modified_date", ""))
        eff_dt = effective_file_date(meta)
        period_meta_seed[period] = {
            "mode": meta.get("mode", "final" if is_created_after_month_end(period, eff_dt) else "progress"),
            "filename": meta.get("filename", f"{period}.csv"),
            "as_of": eff_dt or meta.get("as_of", ""),
            "created_date": created_dt,
            "modified_date": mod_dt,
            "modeManual": bool(meta.get("mode_manual")),
            "sync_key": meta.get("sync_key", ""),
        }

    uplift_source = (
        load_september_uplifts_from_csv()
        if SEPT_UPLIFT_CSV_PATH.exists()
        else cfg.get("september_uplifts", [])
    )
    return {
        "periods": periods_seed,
        "periodMeta": period_meta_seed,
        "uplifts": [
            {
                "query": u.get("query") or u.get("ibo_number") or "",
                "ibo": u.get("ibo_number") or "",
                "name": u.get("name") or "",
                "amount": u.get("amount", DEFAULT_SEPT_UPLIFT_PV),
                "invoice": u.get("invoice") or "",
                "date": u.get("date") or "",
            }
            for u in uplift_source
            if (u.get("query") or u.get("ibo_number"))
        ],
        "excludeGarcia": bool(cfg.get("exclude_enabled", True)),
        "excludeJohnJenny": bool(cfg.get("exclude_john_jenny", False)),
        "excludeAbdiel": bool(cfg.get("exclude_abdiel", False)),
        "focusPeriod": cfg.get("focus_period", "202611"),
        "driveFolderId": cfg.get("drive_folder_id", DRIVE_DATA_FOLDER_ID),
        "driveFolderName": cfg.get("drive_folder_name", "Amway Personal / Data"),
        "syncedAt": (cfg.get("last_drive_sync") or {}).get("synced_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def sync_standalone_html_files() -> None:
    """
    Embeds all loaded periods and settings from DATA_DIR into the standalone HTML files
    so opening BGGI_Qualification_Tracker.html offline immediately shows matched months.
    """
    seed_payload = build_standalone_seed_payload()

    seed_block = (
        "/* __BGGI_SEED_START__ */\n"
        f"    const SEED_DATA = {json.dumps(seed_payload, ensure_ascii=False, separators=(',', ':'))};\n"
        "    /* __BGGI_SEED_END__ */"
    )
    pattern = re.compile(r"/\* __BGGI_SEED_START__ \*/.*?/\* __BGGI_SEED_END__ \*/", re.DOTALL)

    targets = [BASE_DIR / "BGGI_Qualification_Tracker_Standalone.html"]
    if not (BASE_DIR.parent / ".git").exists():
        targets.insert(0, BASE_DIR.parent / "BGGI_Qualification_Tracker.html")

    for html_path in targets:
        if html_path.exists():
            txt = html_path.read_text(encoding="utf-8")
            if "__BGGI_SEED_START__" in txt and "__BGGI_SEED_END__" in txt:
                updated = pattern.sub(lambda _: seed_block, txt, count=1)
                if updated != txt:
                    html_path.write_text(updated, encoding="utf-8")


def _find_local_drive_root() -> Optional[Path]:
    candidates: List[Path] = []
    try:
        candidates.extend(
            sorted((Path.home() / "Library/CloudStorage").glob("GoogleDrive-*/My Drive"))
        )
    except OSError:
        pass
    candidates.append(Path.home() / "Google Drive/My Drive")
    for p in candidates:
        try:
            if p.is_dir():
                return p
        except OSError:
            continue
    return None


def _find_local_drive_data_dir(cfg: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    candidates: List[Path] = []
    if cfg:
        cfg_local = clean_str(cfg.get("drive_local_dir", ""))
        if cfg_local:
            candidates.append(Path(cfg_local))
    env_dir = clean_str(os.environ.get("BGGI_DRIVE_DATA_DIR", ""))
    if env_dir:
        candidates.append(Path(env_dir))

    # If user picked a custom remote Drive folder ID without a local path, use gdrive CLI for it
    custom_remote = bool(
        cfg
        and clean_str(cfg.get("drive_folder_id", ""))
        and clean_str(cfg.get("drive_folder_id", "")) != DRIVE_DATA_FOLDER_ID
        and not clean_str(cfg.get("drive_local_dir", ""))
    )
    if not custom_remote:
        try:
            candidates.extend(
                sorted((Path.home() / "Library/CloudStorage").glob("GoogleDrive-*/My Drive/Amway Personal/Data"))
            )
        except OSError:
            pass
        candidates.append(Path.home() / "Google Drive/My Drive/Amway Personal/Data")

    for p in candidates:
        try:
            if p.is_dir():
                return p
        except OSError:
            continue
    return None


def _resolve_gdrive_bin() -> Optional[str]:
    found = shutil.which("gdrive")
    if found:
        return found
    fallback = Path.home() / ".gemini/antigravity/bin/gdrive"
    if fallback.exists():
        return str(fallback)
    return None


def _gdrive_list_folder(gdrive_bin: str, folder_id: str) -> List[Dict[str, Any]]:
    proc = subprocess.run(
        [gdrive_bin, "readonly", "ls", folder_id, "--max", "200", "--json"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"Failed to list Google Drive folder {folder_id}")
    payload = json.loads(proc.stdout)
    return payload if isinstance(payload, list) else payload.get("files", [])


def _gdrive_get_created_time(gdrive_bin: str, fid: str, fallback_mod: str) -> str:
    try:
        proc = subprocess.run(
            [gdrive_bin, "readonly", "info", fid, "--json"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            info = json.loads(proc.stdout)
            if isinstance(info, dict) and info.get("createdTime"):
                return str(info["createdTime"])
    except Exception:
        pass
    return fallback_mod


def _validate_csv_period(tmp_dest: Path, fallback_period: str) -> Optional[str]:
    try:
        actual_period, _ = parse_amway_csv(tmp_dest)
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        return None

    if actual_period and actual_period not in MONTH_META:
        tmp_dest.unlink(missing_ok=True)
        return None

    return actual_period if actual_period in MONTH_META else fallback_period


def _commit_validated_csv(tmp_dest: Path, fallback_period: str) -> Optional[str]:
    target_period = _validate_csv_period(tmp_dest, fallback_period)
    if not target_period:
        return None
    final_dest = DATA_DIR / f"{target_period}.csv"
    tmp_dest.replace(final_dest)
    return target_period


def sync_from_google_drive(force: bool = False) -> Dict[str, Any]:
    """
    Scans `Amway Personal/Data` (via mounted Google Drive for Desktop or `gdrive` CLI)
    and automatically imports any matching August 2026 - February 2027 CSV files,
    updating period modes (by creation date vs month-end), focus month, and standalone HTML seeds.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    period_meta = cfg.setdefault("period_meta", {})
    imported: List[Dict[str, str]] = []
    newly_imported_periods: List[str] = []

    def _should_skip_existing(period_code: str, cand_eff: str, cand_sync_key: str) -> bool:
        dest_file = DATA_DIR / f"{period_code}.csv"
        if force or not dest_file.exists():
            return False
        existing_meta = period_meta.get(period_code, {})
        existing_sync_key = clean_str(existing_meta.get("sync_key", ""))
        if existing_sync_key == cand_sync_key:
            return True
        return not should_prefer_candidate(
            period_code,
            cand_eff,
            effective_file_date(existing_meta),
            cand_sync_key=cand_sync_key,
            existing_sync_key=existing_sync_key,
            force=False,
        )

    local_dir = _find_local_drive_data_dir(cfg)
    if local_dir is not None:
        source_label = "local_drive"
        candidates_by_period: Dict[str, List[Tuple[Tuple[bool, float], Path, os.stat_result]]] = {}
        for csv_file in sorted(local_dir.glob("*.csv")):
            period = detect_bonus_period_from_csv("", csv_file.name)
            if period and period in MONTH_META:
                st = csv_file.stat()
                created_ts = getattr(st, "st_birthtime", None) or st.st_mtime
                mod_ts = st.st_mtime
                eff_ts = max(created_ts, mod_ts)
                eff_local = datetime.fromtimestamp(eff_ts).strftime("%Y-%m-%d")
                rank = (is_created_after_month_end(period, eff_local), eff_ts)
                candidates_by_period.setdefault(period, []).append((rank, csv_file, st))

        for period, cand_list in sorted(candidates_by_period.items()):
            cand_list.sort(key=lambda item: item[0], reverse=True)
            for (_, _), src_path, st in cand_list:
                created_ts = getattr(st, "st_birthtime", None) or st.st_mtime
                mod_ts = st.st_mtime
                eff_ts = max(created_ts, mod_ts)
                created_local = datetime.fromtimestamp(created_ts).strftime("%Y-%m-%d")
                mod_local = datetime.fromtimestamp(mod_ts).strftime("%Y-%m-%d")
                eff_local = datetime.fromtimestamp(eff_ts).strftime("%Y-%m-%d")
                sync_key = f"local:{int(created_ts)}:{st.st_mtime_ns}:{st.st_size}"

                if _should_skip_existing(period, eff_local, sync_key):
                    break

                tmp_dest = DATA_DIR / f".tmp_{period}.csv"
                shutil.copy2(src_path, tmp_dest)
                target_period = _validate_csv_period(tmp_dest, period)
                if not target_period:
                    continue

                if target_period != period and _should_skip_existing(target_period, eff_local, sync_key):
                    tmp_dest.unlink(missing_ok=True)
                    break

                tmp_dest.replace(DATA_DIR / f"{target_period}.csv")
                prev_meta = period_meta.get(target_period, {})
                auto_mode = "final" if is_created_after_month_end(target_period, eff_local) else "progress"
                period_meta[target_period] = {
                    **prev_meta,
                    "mode": auto_mode,
                    "mode_manual": False,
                    "as_of": eff_local,
                    "created_date": created_local,
                    "modified_date": mod_local,
                    "filename": src_path.name,
                    "sync_key": sync_key,
                }
                imported.append({"period": target_period, "filename": src_path.name})
                newly_imported_periods.append(target_period)
                break
    else:
        source_label = "gdrive_cli"
        gdrive_bin = _resolve_gdrive_bin()
        if not gdrive_bin:
            raise RuntimeError("gdrive CLI not found and no local Google Drive Data folder mounted")

        target_folder_id = clean_str(cfg.get("drive_folder_id", "")) or DRIVE_DATA_FOLDER_ID
        files: List[Dict[str, Any]] = []
        if target_folder_id:
            try:
                files = _gdrive_list_folder(gdrive_bin, target_folder_id)
            except Exception:
                files = []

        if (
            not files
            and target_folder_id
            and target_folder_id == DRIVE_DATA_FOLDER_ID
            and AMWAY_PERSONAL_FOLDER_ID
        ):
            parent_items = _gdrive_list_folder(gdrive_bin, AMWAY_PERSONAL_FOLDER_ID)
            data_folder_id = next(
                (
                    item.get("id")
                    for item in parent_items
                    if item.get("mimeType") == "application/vnd.google-apps.folder"
                    and clean_str(item.get("name", "")).lower() == "data"
                ),
                DRIVE_DATA_FOLDER_ID,
            )
            files = _gdrive_list_folder(gdrive_bin, data_folder_id)

        remote_by_period: Dict[str, List[Tuple[Tuple[bool, str], str, Dict[str, Any]]]] = {}
        for f in files:
            name = f.get("name", "")
            mime = f.get("mimeType", "")
            fid = f.get("id", "")
            if not fid or (not name.lower().endswith(".csv") and mime != "text/csv"):
                continue
            period = detect_bonus_period_from_csv("", name)
            if period and period in MONTH_META:
                mod_time = str(f.get("modifiedTime", "") or "")
                created_time = str(f.get("createdTime", "") or "")
                eff_iso = max((t for t in (created_time, mod_time) if t), default="")
                eff_local = iso_to_local_date(eff_iso)
                rank = (is_created_after_month_end(period, eff_local), eff_iso)
                remote_by_period.setdefault(period, []).append((rank, mod_time, f))

        for period, cand_list in sorted(remote_by_period.items()):
            cand_list.sort(key=lambda item: item[0], reverse=True)
            for (_, _), mod_time, f in cand_list:
                fid = f.get("id", "")
                name = f.get("name", "")
                size = str(f.get("size", ""))
                sync_key = f"gdrive:{fid}:{mod_time}:{size}"

                raw_created = str(f.get("createdTime") or "")
                cand_created_local = iso_to_local_date(raw_created)
                cand_mod_local = iso_to_local_date(mod_time)
                cand_eff_dates = [d for d in (cand_created_local, cand_mod_local) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
                cand_eff_local = max(cand_eff_dates) if cand_eff_dates else ""

                if _should_skip_existing(period, cand_eff_local, sync_key):
                    break

                tmp_dest = DATA_DIR / f".tmp_{period}.csv"
                dl = subprocess.run(
                    [gdrive_bin, "readonly", "download", fid, "--out", str(tmp_dest)],
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                if dl.returncode != 0 or not tmp_dest.exists():
                    tmp_dest.unlink(missing_ok=True)
                    continue

                target_period = _validate_csv_period(tmp_dest, period)
                if not target_period:
                    continue

                if not raw_created:
                    raw_created = _gdrive_get_created_time(gdrive_bin, fid, mod_time)
                created_local = iso_to_local_date(raw_created)
                mod_local = iso_to_local_date(mod_time)
                eff_candidates = [d for d in (created_local, mod_local) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
                eff_local = max(eff_candidates) if eff_candidates else datetime.now().strftime("%Y-%m-%d")

                if _should_skip_existing(target_period, eff_local, sync_key):
                    tmp_dest.unlink(missing_ok=True)
                    break

                tmp_dest.replace(DATA_DIR / f"{target_period}.csv")
                prev_meta = period_meta.get(target_period, {})
                auto_mode = "final" if is_created_after_month_end(target_period, eff_local) else "progress"
                period_meta[target_period] = {
                    **prev_meta,
                    "mode": auto_mode,
                    "mode_manual": False,
                    "as_of": eff_local,
                    "created_date": created_local or eff_local,
                    "modified_date": mod_local or eff_local,
                    "filename": name,
                    "sync_key": sync_key,
                }
                imported.append({"period": target_period, "filename": name})
                newly_imported_periods.append(target_period)
                break

    _reconcile_period_modes_and_focus(cfg, newly_imported_periods)
    matched_periods = sorted(p for p in MONTH_META if (DATA_DIR / f"{p}.csv").exists())
    cfg["last_drive_sync"] = {
        "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source_label,
        "matched_periods": matched_periods,
        "imported_count": len(imported),
    }
    save_config(cfg)
    sync_standalone_html_files()
    return {
        "imported": imported,
        "matched_periods": matched_periods,
        "focus_period": cfg.get("focus_period", "202611"),
        "source": source_label,
    }


def maybe_auto_sync_drive(min_interval_sec: int = 45) -> Dict[str, Any]:
    global _LAST_AUTO_SYNC_TS
    now = time.time()
    if now - _LAST_AUTO_SYNC_TS < min_interval_sec:
        return {"attempted": False}
    _LAST_AUTO_SYNC_TS = now
    try:
        res = sync_from_google_drive(force=False)
        return {"attempted": True, "ok": True, **res}
    except Exception as exc:
        return {"attempted": True, "ok": False, "error": str(exc)}


def _is_gdrive_auth_error(msg: str) -> bool:
    low = (msg or "").lower()
    return (
        "no credentials" in low
        or "auth login" in low
        or "gcli_access_token" in low
        or "needs authentication" in low
        or "unauthenticated" in low
    )


def browse_google_drive_folders(
    folder_id: str = "",
    query: str = "",
    folder_name: str = "",
) -> Dict[str, Any]:
    """
    Lists subfolders and matching BGGI CSVs inside Google Drive (using mounted
    Google Drive for Desktop if available, otherwise the `gdrive` CLI).
    """
    cfg = load_config()
    selected_id = cfg.get("drive_folder_id", DRIVE_DATA_FOLDER_ID)
    selected_name = cfg.get("drive_folder_name", "Amway Personal / Data")
    q_clean = clean_str(query)

    local_root = _find_local_drive_root()
    if local_root is not None:
        root_res = local_root.resolve()
        rel_input = clean_str(folder_id)
        if rel_input in ("", "root"):
            target_dir = root_res
        else:
            cand = Path(rel_input)
            target_dir = (cand if cand.is_absolute() else (root_res / cand)).resolve()
            if os.path.commonpath([str(root_res), str(target_dir)]) != str(root_res):
                raise ValueError("Invalid folder path outside Google Drive root")
            if not target_dir.is_dir():
                target_dir = root_res

        folders: List[Dict[str, Any]] = []
        matching_csvs: List[Dict[str, Any]] = []

        if q_clean:
            q_low = q_clean.lower()
            for cur_root, dirnames, _ in os.walk(root_res):
                rel_depth = len(Path(cur_root).relative_to(root_res).parts)
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                if rel_depth >= 4:
                    dirnames[:] = []
                    continue
                for d in dirnames:
                    if q_low in d.lower():
                        full_d = Path(cur_root) / d
                        rel_d = str(full_d.relative_to(root_res))
                        folders.append({"id": rel_d, "name": rel_d, "source": "local_drive"})
                        if len(folders) >= 50:
                            break
                if len(folders) >= 50:
                    break
        else:
            for entry in sorted(target_dir.iterdir(), key=lambda p: p.name.lower()):
                if entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    rel_d = str(entry.relative_to(root_res))
                    folders.append({"id": rel_d, "name": entry.name, "source": "local_drive"})
                elif entry.is_file() and entry.suffix.lower() == ".csv":
                    period = detect_bonus_period_from_csv("", entry.name)
                    if period and period in MONTH_META:
                        matching_csvs.append(
                            {
                                "period": period,
                                "short": MONTH_META[period]["short"],
                                "label": MONTH_META[period]["label"],
                                "name": entry.name,
                            }
                        )

        rel_cur = "" if target_dir == root_res else str(target_dir.relative_to(root_res))
        parent_rel = (
            None
            if target_dir == root_res
            else ("" if target_dir.parent == root_res else str(target_dir.parent.relative_to(root_res)))
        )
        return {
            "connected": True,
            "source": "local_drive",
            "current_id": rel_cur or "root",
            "current_name": "My Drive" if not rel_cur else rel_cur.replace("/", " / "),
            "parent_id": parent_rel,
            "folders": folders,
            "matching_csvs": sorted(matching_csvs, key=lambda x: x["period"]),
            "selected_folder_id": cfg.get("drive_local_dir") or selected_id,
            "selected_folder_name": selected_name,
        }

    gdrive_bin = _resolve_gdrive_bin()
    if not gdrive_bin:
        return {
            "connected": False,
            "needs_auth": False,
            "source": "gdrive_cli",
            "error": "gdrive CLI not found and Google Drive for Desktop is not mounted.",
            "selected_folder_id": selected_id,
            "selected_folder_name": selected_name,
        }

    clean_id = extract_drive_folder_id(folder_id) if folder_id and folder_id != "root" else ""
    if q_clean:
        cmd = [
            gdrive_bin,
            "readonly",
            "search",
            "--name-contains",
            q_clean,
            "--type",
            "folder",
            "--max",
            "50",
            "--json",
        ]
    elif clean_id:
        cmd = [gdrive_bin, "readonly", "ls", clean_id, "--max", "200", "--json"]
    else:
        cmd = [gdrive_bin, "readonly", "ls", "--max", "200", "--json"]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        err_text = clean_str(proc.stderr or proc.stdout)
        needs_auth = _is_gdrive_auth_error(err_text)
        return {
            "connected": False,
            "needs_auth": needs_auth,
            "can_start_auth": needs_auth,
            "source": "gdrive_cli",
            "error": (
                "Sign in to your Google Drive account to browse folders."
                if needs_auth
                else (err_text or "Failed to browse Google Drive")
            ),
            "selected_folder_id": selected_id,
            "selected_folder_name": selected_name,
        }

    payload = json.loads(proc.stdout or "[]")
    items = payload if isinstance(payload, list) else payload.get("files", [])

    folders = []
    matching_csvs = []
    for item in items:
        mime = item.get("mimeType", "")
        name = item.get("name", "")
        fid = item.get("id", "")
        if not fid:
            continue
        if mime == "application/vnd.google-apps.folder":
            folders.append({"id": fid, "name": name, "source": "gdrive_cli"})
        elif name.lower().endswith(".csv") or mime == "text/csv":
            period = detect_bonus_period_from_csv("", name)
            if period and period in MONTH_META:
                matching_csvs.append(
                    {
                        "period": period,
                        "short": MONTH_META[period]["short"],
                        "label": MONTH_META[period]["label"],
                        "name": name,
                    }
                )

    folders.sort(key=lambda x: x["name"].lower())
    matching_csvs.sort(key=lambda x: x["period"])

    if q_clean:
        cur_name = f'Search: "{q_clean}"'
    elif not clean_id:
        cur_name = "My Drive"
    elif clean_str(folder_name):
        cur_name = clean_str(folder_name)
    elif clean_id == selected_id:
        cur_name = selected_name
    else:
        cur_name = clean_id

    return {
        "connected": True,
        "source": "gdrive_cli",
        "current_id": clean_id or "root",
        "current_name": cur_name,
        "folders": folders,
        "matching_csvs": matching_csvs,
        "selected_folder_id": selected_id,
        "selected_folder_name": selected_name,
    }


def select_drive_folder(
    folder_id: str,
    folder_name: str = "",
    source: str = "gdrive_cli",
) -> Dict[str, Any]:
    """
    Persists the chosen Google Drive folder and immediately syncs matching CSVs from it.
    """
    cfg = load_config()
    if source == "local_drive":
        local_root = _find_local_drive_root()
        if local_root is None:
            raise ValueError("Google Drive for Desktop root is not mounted")
        root_res = local_root.resolve()
        rel_input = clean_str(folder_id)
        if not rel_input or rel_input == "root":
            target_dir = root_res
        else:
            cand = Path(rel_input)
            target_dir = (cand if cand.is_absolute() else (root_res / cand)).resolve()
            if os.path.commonpath([str(root_res), str(target_dir)]) != str(root_res):
                raise ValueError("Invalid folder path outside Google Drive root")
        if not target_dir.is_dir():
            raise ValueError("Selected folder does not exist")
        cfg["drive_local_dir"] = str(target_dir)
        cfg["drive_folder_name"] = clean_str(folder_name) or target_dir.name
    else:
        clean_id = extract_drive_folder_id(folder_id)
        if not clean_id or clean_id == "root":
            raise ValueError("Please open a specific folder (not My Drive root) to match CSVs.")
        cfg["drive_local_dir"] = ""
        cfg["drive_folder_id"] = clean_id
        cfg["drive_folder_name"] = clean_str(folder_name) or clean_id

    save_config(cfg)
    res = sync_from_google_drive(force=True)
    updated_cfg = load_config()
    return {
        **res,
        "drive_folder_id": updated_cfg.get("drive_folder_id", DRIVE_DATA_FOLDER_ID),
        "drive_folder_name": updated_cfg.get("drive_folder_name", "Amway Personal / Data"),
    }


def start_gdrive_auth_login() -> Dict[str, Any]:
    """
    Launches `gdrive auth login` in the background, captures the OAuth URL,
    and returns it so the browser UI can open Google Sign-In directly.
    """
    gdrive_bin = _resolve_gdrive_bin()
    if not gdrive_bin:
        return {"ok": False, "error": "gdrive CLI not found."}

    proc = subprocess.Popen(
        [gdrive_bin, "auth", "login"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    found_url: Dict[str, str] = {"url": "", "output": ""}
    ready = threading.Event()

    def _reader() -> None:
        lines: List[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            if not found_url["url"]:
                m = re.search(r"(https://accounts\.google\.com/\S+)", line)
                if m:
                    found_url["url"] = m.group(1)
                    ready.set()
        found_url["output"] = "".join(lines)
        ready.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    ready.wait(timeout=5.0)

    if found_url["url"]:
        return {"ok": True, "auth_url": found_url["url"]}
    return {
        "ok": False,
        "error": clean_str(found_url["output"]) or "Timed out waiting for Google Drive sign-in URL.",
    }
