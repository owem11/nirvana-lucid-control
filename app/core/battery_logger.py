"""Battery drain logger & linear remaining-runtime estimator (data/battery_log.jsonl)."""

from __future__ import annotations

import csv
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.config_manager import BASE_DIR

BATTERY_LOG_PATH = BASE_DIR / "data" / "battery_log.jsonl"


@dataclass(frozen=True, slots=True)
class BatterySample:
    ts: float
    agent_pct: int | None
    partner_pct: int | None
    case_pct: int | None
    mode: str
    connected: bool
    charging: bool = False


@dataclass(frozen=True, slots=True)
class RuntimeEstimate:
    status: str         # 'ready' | 'collecting' | 'charging' | 'disconnected'
    eta_text: str       # e.g., '~4h 20m left' | 'Collecting drain data...' | 'Charging' | 'Disconnected'
    rate_text: str      # e.g., '~14.2%/hr'
    hours_left: float | None
    rate_per_hour: float | None
    confidence: str     # 'low' | 'medium' | 'high' | 'none'


def format_hours_eta(hours: float) -> str:
    total_mins = max(1, int(round(hours * 60.0)))
    h = total_mins // 60
    m = total_mins % 60
    if h <= 0:
        return f"~{m}m left"
    if m == 0:
        return f"~{h}h left"
    return f"~{h}h {m}m left"


def make_demo_samples(now_ts: float | None = None) -> list[BatterySample]:
    """Generate realistic in-memory demo drain samples (never written to disk)."""
    now = time.time() if now_ts is None else now_ts
    # 75 minutes of ~12%/hr drain ending around 68% / 64%
    out: list[BatterySample] = []
    steps = 15
    for i in range(steps + 1):
        t = now - (steps - i) * 300.0
        a = max(10, 83 - i)
        p = max(10, 79 - i)
        out.append(BatterySample(ts=t, agent_pct=a, partner_pct=p, case_pct=92, mode="anc", connected=True, charging=False))
    return out


def record_sample(
    agent_pct: int | None,
    partner_pct: int | None,
    case_pct: int | None,
    mode: str,
    connected: bool,
    charging: bool = False,
    log_path: Path = BATTERY_LOG_PATH,
    ts: float | None = None,
) -> None:
    """Append a real sample to data/battery_log.jsonl (never call in Demo Mode)."""
    if agent_pct is None and partner_pct is None and case_pct is None:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "ts": round(time.time() if ts is None else ts, 3),
        "agent_pct": agent_pct,
        "partner_pct": partner_pct,
        "case_pct": case_pct,
        "mode": mode,
        "connected": bool(connected),
        "charging": bool(charging),
    }
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")


def load_samples(log_path: Path = BATTERY_LOG_PATH, max_age_sec: float | None = None) -> list[BatterySample]:
    if not log_path.exists():
        return []
    cutoff = (time.time() - max_age_sec) if max_age_sec is not None else None
    out: list[BatterySample] = []
    try:
        with log_path.open("r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    d = json.loads(s)
                    ts = float(d.get("ts", 0.0))
                except (ValueError, TypeError):
                    continue
                if cutoff is not None and ts < cutoff:
                    continue
                out.append(
                    BatterySample(
                        ts=ts,
                        agent_pct=d.get("agent_pct") if isinstance(d.get("agent_pct"), int) else None,
                        partner_pct=d.get("partner_pct") if isinstance(d.get("partner_pct"), int) else None,
                        case_pct=d.get("case_pct") if isinstance(d.get("case_pct"), int) else None,
                        mode=str(d.get("mode", "unknown")),
                        connected=bool(d.get("connected", False)),
                        charging=bool(d.get("charging", False)),
                    )
                )
    except OSError:
        return []
    out.sort(key=lambda x: x.ts)
    return out


def clear_samples(log_path: Path = BATTERY_LOG_PATH) -> None:
    if log_path.exists():
        try:
            log_path.unlink()
        except OSError:
            pass


def export_csv(samples: list[BatterySample], dest_path: Path) -> None:
    with dest_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["timestamp_iso", "agent_pct", "partner_pct", "case_pct", "mode", "connected", "charging"])
        for s in samples:
            iso = datetime.fromtimestamp(s.ts).isoformat(timespec="seconds")
            w.writerow([iso, s.agent_pct, s.partner_pct, s.case_pct, s.mode, s.connected, s.charging])


def _stream_slope(
    pts: list[tuple[float, int]],
    max_gap_sec: float,
    min_span_sec: float,
    min_drop_pct: int,
) -> tuple[float, float, int] | None:
    """Walk backward from latest sample to extract contiguous discharging segment and return (rate_pct_per_hr, hours_left, span_sec)."""
    if len(pts) < 2:
        return None

    # Walk backward from newest sample, stopping at >max_gap_sec or upward recharge jump (> +1%)
    seg = [pts[-1]]
    for i in range(len(pts) - 2, -1, -1):
        t_cur, v_cur = pts[i]
        t_next, v_next = seg[-1]
        if (t_next - t_cur) > max_gap_sec:
            break
        if v_next > v_cur + 1:
            # Upward battery jump indicates charging/case top-up; stop segment before jump
            break
        seg.append((t_cur, v_cur))

    seg.reverse()
    if len(seg) < 2:
        return None

    span_sec = seg[-1][0] - seg[0][0]
    drop_pct = seg[0][1] - seg[-1][1]
    if span_sec < min_span_sec or drop_pct < min_drop_pct:
        return None

    # Ordinary least squares slope on the contiguous discharging window (clamped >= 0.5%/hr)
    n = float(len(seg))
    t0 = seg[0][0]
    xs = [(t - t0) / 3600.0 for t, _ in seg]
    ys = [float(v) for _, v in seg]
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 1e-9:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    rate_per_hr = max(0.5, -slope)
    cur_pct = seg[-1][1]
    hours_left = max(0.0, cur_pct / rate_per_hr)
    return rate_per_hr, hours_left, int(span_sec)


def estimate_runtime(
    samples: list[BatterySample],
    connected: bool,
    charging: bool = False,
    current_agent: int | None = None,
    current_partner: int | None = None,
    min_span_sec: float = 900.0,   # 15 minutes default
    min_drop_pct: int = 2,
    max_gap_sec: float = 1800.0,   # 30 minutes max gap
    agent_charging: bool = False,
    partner_charging: bool = False,
) -> RuntimeEstimate:
    """Compute conservative remaining battery ETA from contiguous recent discharge samples."""
    if not connected:
        return RuntimeEstimate("disconnected", "Disconnected", "--", None, None, "none")
    if charging or (agent_charging and partner_charging):
        return RuntimeEstimate("charging", "Charging", "--", None, None, "none")

    valid = [s for s in samples if s.connected and not s.charging]
    if len(valid) < 2:
        return RuntimeEstimate("collecting", "Collecting drain data...", "--", None, None, "none")

    est_a = None if agent_charging else _stream_slope(
        [(s.ts, s.agent_pct) for s in valid if s.agent_pct is not None],
        max_gap_sec,
        min_span_sec,
        min_drop_pct,
    )
    est_p = None if partner_charging else _stream_slope(
        [(s.ts, s.partner_pct) for s in valid if s.partner_pct is not None],
        max_gap_sec,
        min_span_sec,
        min_drop_pct,
    )

    candidates = [e for e in (est_a, est_p) if e is not None]
    if not candidates:
        return RuntimeEstimate("collecting", "Collecting drain data...", "--", None, None, "none")

    # Conservative: choose the bud with fewer remaining hours (limiting earbud)
    best_rate, best_hours, span = min(candidates, key=lambda x: x[1])
    live_pair = [
        v for v, chg in ((current_agent, agent_charging), (current_partner, partner_charging))
        if (v is not None and not chg)
    ]
    if live_pair:
        best_hours = max(0.0, min(live_pair) / best_rate)

    if span >= 3600:
        conf = "high"
    elif span >= 1800:
        conf = "medium"
    else:
        conf = "low"

    return RuntimeEstimate(
        status="ready",
        eta_text=format_hours_eta(best_hours),
        rate_text=f"~{best_rate:.1f}%/hr",
        hours_left=best_hours,
        rate_per_hour=best_rate,
        confidence=conf,
    )
