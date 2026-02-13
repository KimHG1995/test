#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
PM2 bundle incident report (minimal flags, fixed outputs)

Usage:
  # (추천) 시간창 자동(최신 로그 기준 최근 90분)
  python3 pm2_incident_report.py ./pm2_bundle_20260213_101323

  # 시간창 직접 지정
  python3 pm2_incident_report.py ./pm2_bundle_20260213_101323 \
    --start "2026-02-12 14:00:00" --end "2026-02-12 15:30:00"

Optional:
  --app "cmes-server"        (default: auto-detect)
  --outdir ./report_out      (default: ./report_<start>_<end>)
  --timezone Asia/Seoul      (default: Asia/Seoul)
  --top 20                  (default: 20)
  --min-total 20            (default: 20)
  --auto-minutes 90         (default: 90; when start/end omitted)
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo


# ---- ANSI escape (color) ----
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

def strip_ansi(s: str) -> str:
    # remove ANSI color codes + stray control chars except \t
    s = ANSI_RE.sub("", s)
    s = s.replace("\r", "")
    return s


# ---- timestamp patterns (supports Nest format) ----
TS_REGEXES = (
    # 2026-02-12 14:57:42
    re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"),
    # 2026-02-12T14:57:42.123Z / 2026-02-12T14:57:42Z
    re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)"),
    # 02/12/2026, 2:57:42 PM  (Nest default)
    re.compile(r"(\d{2}/\d{2}/\d{4},? \d{1,2}:\d{2}:\d{2} (?:AM|PM))", re.IGNORECASE),
)

# Restart / reload marker heuristics
RESTART_TAG_PATTERNS = {
    "max_memory_restart": ("max_memory_restart", "max memory", "memory limit"),
    "oom": ("oom", "out of memory", "killed process", "oom-killer", "oom killer"),
    "uncaught": ("uncaught", "unhandledrejection", "unhandled rejection", "uncaughtexception"),
    "exit": (" exited", "exit code", "code [", "exit signal", "process exited"),
    "kill": (" killed ", " killing ", " kill ", "sigkill", "sigterm"),
    "restart": (" restart", "restarting", "reload", "gracefulreload", "reload all"),
    "online": (" online", "ready", "starting", "launched", "app online", "starting nest application"),
}

STACK_HINTS = ("at ", "traceback", "caused by", "unhandled", "exception", "error")


@dataclass
class PipelineError(Exception):
    stage: str
    message: str
    exit_code: int = 1

    def __str__(self) -> str:
        return f"[{self.stage}] {self.message}"


def progress(message: str) -> None:
    print(f"[progress] {message}", flush=True)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="PM2 bundle incident report (minimal flags)")
    ap.add_argument("bundle_dir", help="bundle directory (e.g. ./pm2_bundle_20260213_101323)")
    ap.add_argument("--start", default="", help="YYYY-MM-DD HH:MM:SS (local). If omitted, auto window.")
    ap.add_argument("--end", default="", help="YYYY-MM-DD HH:MM:SS (local). If omitted, auto window.")
    ap.add_argument("--auto-minutes", type=int, default=90, help="auto window minutes (default 90)")
    ap.add_argument("--timezone", default="Asia/Seoul", help="IANA timezone (default Asia/Seoul)")
    ap.add_argument("--app", default="", help="pm2 app name (default: auto-detect)")
    ap.add_argument("--outdir", default="", help="output directory (default auto)")
    ap.add_argument("--top", type=int, default=20, help="top N (default 20)")
    ap.add_argument("--min-total", type=int, default=20, help="min total for error-rate ranking (default 20)")
    return ap.parse_args()


def parse_input_dt(value: str, tzinfo: ZoneInfo) -> datetime:
    try:
        naive = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise PipelineError("input_time", f"invalid datetime '{value}': {exc}", 2) from exc
    return naive.replace(tzinfo=tzinfo)


def parse_timestamp_value(raw: str, tzinfo: ZoneInfo) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()

    # ISO Z
    if "T" in raw and raw.endswith("Z"):
        base = raw[:-1]
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(base, fmt).replace(tzinfo=timezone.utc)
                return dt.astimezone(tzinfo)
            except ValueError:
                pass

    # Local formats
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y, %H:%M:%S",
    ):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tzinfo)
        except ValueError:
            pass

    # Nest AM/PM
    for fmt in (
        "%m/%d/%Y, %I:%M:%S %p",
        "%m/%d/%Y %I:%M:%S %p",
    ):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tzinfo)
        except ValueError:
            pass

    return None


def extract_line_timestamp(line: str, tzinfo: ZoneInfo) -> datetime | None:
    for rgx in TS_REGEXES:
        m = rgx.search(line)
        if not m:
            continue
        return parse_timestamp_value(m.group(1), tzinfo)
    return None


def safe_json_load(line: str) -> dict[str, Any] | None:
    """
    개선점:
    - ANSI 컬러코드/프리픽스가 있어도 JSON을 잡아내기 위해
      첫 '{' 위치부터 파싱 시도
    """
    s = strip_ansi(line).strip()
    if not s:
        return None

    # find first '{'
    i = s.find("{")
    if i < 0:
        return None

    candidate = s[i:]

    # quick reject
    if not candidate.startswith("{"):
        return None

    try:
        obj = json.loads(candidate)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        # 일부 라인은 뒤에 쓰레기(예: suffix) 붙는 경우가 있어 마지막 '}'까지 잘라 재시도
        j = candidate.rfind("}")
        if j > 0:
            try:
                obj = json.loads(candidate[: j + 1])
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
        return None


def extract_http_from_json(obj: dict[str, Any], tzinfo: ZoneInfo) -> tuple[datetime | None, dict[str, Any] | None]:
    # timestamp (top-level or body)
    ts_val: str | None = None
    for key in ("@timestamp", "timestamp", "time", "datetime"):
        if isinstance(obj.get(key), str):
            ts_val = obj[key]
            break

    body = obj.get("body") if isinstance(obj.get("body"), dict) else {}
    if ts_val is None:
        for key in ("@timestamp", "timestamp", "time", "datetime"):
            if isinstance(body.get(key), str):
                ts_val = body[key]
                break

    dt = parse_timestamp_value(ts_val, tzinfo) if ts_val else None

    method = body.get("method") or obj.get("method")
    url = body.get("url") or obj.get("url") or body.get("path") or obj.get("path")
    status_raw = body.get("statusCode") or obj.get("statusCode") or body.get("status") or obj.get("status")

    req = body.get("request") if isinstance(body.get("request"), dict) else {}
    header = req.get("header") if isinstance(req.get("header"), dict) else {}
    host = header.get("host") or header.get("x-forwarded-host") or obj.get("host")

    if not method or not url:
        return dt, None

    status_int = None
    if status_raw is not None:
        try:
            status_int = int(status_raw)
        except (ValueError, TypeError):
            status_int = None

    return dt, {"method": str(method), "url": str(url), "status": status_int, "host": host}


def classify_restart_tags(text: str) -> list[str]:
    lower = f" {strip_ansi(text).lower()} "
    tags = []
    for tag, needles in RESTART_TAG_PATTERNS.items():
        if any(n in lower for n in needles):
            tags.append(tag)
    return tags


def is_stackish(line: str) -> bool:
    s = strip_ansi(line).strip()
    if not s:
        return False
    if line.startswith((" ", "\t")):
        return True
    sl = s.lower()
    return any(sl.startswith(h) for h in STACK_HINTS)


def looks_like_bundle_root(path: Path) -> bool:
    must_any = {"pm2_jlist.json", "pm2_report.txt", "pm2.log", "logs"}
    names = {p.name for p in path.iterdir()}
    return bool(must_any.intersection(names))


def resolve_bundle_root(bundle_dir: Path) -> Path:
    if not bundle_dir.exists() or not bundle_dir.is_dir():
        raise PipelineError("bundle", f"bundle_dir not found: {bundle_dir}", 3)

    if looks_like_bundle_root(bundle_dir):
        return bundle_dir

    children = [p for p in bundle_dir.iterdir() if p.is_dir()]
    for c in children:
        if looks_like_bundle_root(c):
            return c

    for c in children:
        gchildren = [p for p in c.iterdir() if p.is_dir()]
        for gc in gchildren:
            if looks_like_bundle_root(gc):
                return gc

    raise PipelineError("bundle", f"cannot locate bundle root under: {bundle_dir}", 4)


def autodetect_app(bundle_root: Path) -> str:
    j = bundle_root / "pm2_jlist.json"
    if j.exists():
        try:
            data = json.loads(j.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, list):
                names = []
                for it in data:
                    if not isinstance(it, dict):
                        continue
                    n = it.get("name")
                    if isinstance(n, str) and n.strip():
                        names.append(n.strip())
                for n in names:
                    if n != "pm2-metrics":
                        return n
                if names:
                    return names[0]
        except Exception:
            pass

    logs_dir = bundle_root / "logs"
    if logs_dir.is_dir():
        for p in logs_dir.glob("*-out*.log"):
            base = p.name.replace("-out", "").replace(".log", "")
            return base.split("-")[0]
    return "cmes-server"


def pick_text_sources(bundle_root: Path, app: str) -> dict[str, list[Path]]:
    src: dict[str, list[Path]] = {}

    for name in ("pm2.log", "pm2-daemon.log", "pm2_report.txt", "pm2_list.txt", "uname.txt", "uptime.txt"):
        p = bundle_root / name
        if p.exists() and p.is_file():
            src.setdefault("core", []).append(p)

    src["probes"] = sorted(bundle_root.glob("pm2_context_probe*.txt"))
    src["describe"] = sorted(bundle_root.glob(f"pm2_describe_{app}.txt")) + sorted(bundle_root.glob("pm2_describe_*.txt"))

    logs_dir = bundle_root / "logs"
    if logs_dir.is_dir():
        src["app_out"] = sorted(logs_dir.glob(f"*{app}*out*.log"))
        src["app_err"] = sorted(logs_dir.glob(f"*{app}*error*.log"))
        src["all_logs_for_markers"] = sorted(logs_dir.glob("*.log"))

    # de-dup
    for k in list(src.keys()):
        uniq: list[Path] = []
        seen = set()
        for p in src[k]:
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                uniq.append(p)
        src[k] = uniq

    return src


def iter_lines(paths: Iterable[Path]) -> Iterable[tuple[Path, int, str]]:
    for p in paths:
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for i, line in enumerate(f, start=1):
                    yield p, i, strip_ansi(line.rstrip("\n"))
        except Exception:
            continue


def scan_time_range_for_auto_window(
    sources: dict[str, list[Path]],
    tzinfo: ZoneInfo,
    max_files: int = 40,
    max_lines_per_file: int = 20000,
) -> tuple[datetime | None, datetime | None]:
    """
    start/end 미지정 시: 로그에서 (min_ts, max_ts) 추정.
    너무 무겁지 않게 파일/라인 상한 둠.
    """
    candidates: list[Path] = []
    for k in ("app_out", "app_err", "core", "all_logs_for_markers"):
        candidates.extend(sources.get(k, []))

    # 큰 로그가 많을 수 있으니 size 큰 순으로도 의미 있는데, 여기서는 그냥 상한만 둠
    candidates = candidates[:max_files]

    min_ts: datetime | None = None
    max_ts: datetime | None = None

    for p in candidates:
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for idx, line in enumerate(f, start=1):
                    if idx > max_lines_per_file:
                        break
                    line = strip_ansi(line)
                    dt = extract_line_timestamp(line, tzinfo)
                    if dt is None:
                        obj = safe_json_load(line)
                        if obj is not None:
                            req_dt, _ = extract_http_from_json(obj, tzinfo)
                            dt = req_dt
                    if dt is None:
                        continue
                    if min_ts is None or dt < min_ts:
                        min_ts = dt
                    if max_ts is None or dt > max_ts:
                        max_ts = dt
        except Exception:
            continue

    return min_ts, max_ts


def analyze_window(
    sources: dict[str, list[Path]],
    start: datetime,
    end: datetime,
    tzinfo: ZoneInfo,
    top_n: int,
    min_total: int,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    url_total: Counter[str] = Counter()
    url_4xx: Counter[str] = Counter()
    url_5xx: Counter[str] = Counter()
    url_err: Counter[str] = Counter()
    by_status: Counter[int] = Counter()

    restart_events: list[dict[str, Any]] = []

    http_candidates: list[Path] = []
    for k in ("app_out", "app_err", "core"):
        http_candidates.extend(sources.get(k, []))

    marker_candidates: list[Path] = []
    for k in ("core", "app_err", "all_logs_for_markers", "probes", "describe"):
        marker_candidates.extend(sources.get(k, []))

    # ---- HTTP pass ----
    if progress_cb:
        progress_cb(f"HTTP 패스 시작: {len(http_candidates)}개 파일")
    for idx, p in enumerate(http_candidates, start=1):
        if progress_cb:
            progress_cb(f"HTTP [{idx}/{len(http_candidates)}] {p.name}")
        prev_ts: datetime | None = None
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for line_no, line in enumerate(f, start=1):
                    line = strip_ansi(line.rstrip("\n"))
                    dt = extract_line_timestamp(line, tzinfo)
                    if dt is not None:
                        prev_ts = dt

                    obj = safe_json_load(line)
                    if obj is None:
                        continue

                    req_dt, req = extract_http_from_json(obj, tzinfo)
                    if req_dt is not None:
                        dt = req_dt
                        prev_ts = req_dt
                    else:
                        dt = prev_ts

                    if dt is None or not (start <= dt <= end):
                        continue
                    if req is None:
                        continue

                    url = req["url"]
                    st = req.get("status")
                    url_total[url] += 1
                    if isinstance(st, int):
                        by_status[st] += 1
                        if 400 <= st <= 499:
                            url_4xx[url] += 1
                            url_err[url] += 1
                        elif 500 <= st <= 599:
                            url_5xx[url] += 1
                            url_err[url] += 1
                        elif st >= 400:
                            url_err[url] += 1
        except Exception:
            continue

    # ---- Marker pass ----
    if progress_cb:
        progress_cb(f"마커 패스 시작: {len(marker_candidates)}개 파일")
    for idx, p in enumerate(marker_candidates, start=1):
        if progress_cb:
            progress_cb(f"마커 [{idx}/{len(marker_candidates)}] {p.name}")
        prev_ts: datetime | None = None
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for line_no, line in enumerate(f, start=1):
                    line = strip_ansi(line.rstrip("\n"))
                    dt = extract_line_timestamp(line, tzinfo)
                    if dt is not None:
                        prev_ts = dt
                    elif prev_ts is not None and is_stackish(line):
                        dt = prev_ts
                    else:
                        dt = None

                    obj = safe_json_load(line)
                    if obj is not None:
                        req_dt, _ = extract_http_from_json(obj, tzinfo)
                        if req_dt is not None:
                            dt = req_dt
                            prev_ts = req_dt

                    if dt is None or not (start <= dt <= end):
                        continue

                    tags = classify_restart_tags(line)
                    if not tags:
                        continue

                    restart_events.append(
                        {
                            "ts": dt.isoformat(),
                            "file": str(p.name),
                            "line": line_no,
                            "tags": tags,
                            "message": line[:5000],
                        }
                    )
        except Exception:
            continue

    restart_events.sort(key=lambda x: x["ts"])

    top_urls = []
    for url, total in url_total.most_common(top_n):
        err = url_err.get(url, 0)
        top_urls.append(
            {
                "url": url,
                "total": total,
                "4xx": url_4xx.get(url, 0),
                "5xx": url_5xx.get(url, 0),
                "error_rate": (err / total) if total else 0.0,
            }
        )

    err_rate = []
    for url, total in url_total.items():
        if total < min_total:
            continue
        err = url_err.get(url, 0)
        err_rate.append({"url": url, "error": err, "total": total, "error_rate": (err / total) if total else 0.0})
    err_rate.sort(key=lambda r: (r["error_rate"], r["error"], r["total"]), reverse=True)
    err_rate = err_rate[:top_n]

    return {
        "http": {
            "total": int(sum(url_total.values())),
            "by_status": {str(k): v for k, v in sorted(by_status.items())},
            "top_urls": top_urls,
            "error_rate_top": err_rate,
        },
        "restart": {"count": len(restart_events), "events": restart_events[:200]},
    }


def ensure_outdir(outdir_arg: str, start: datetime, end: datetime) -> Path:
    if outdir_arg.strip():
        out = Path(outdir_arg).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        return out
    stem = f"{start.strftime('%Y%m%d-%H%M%S')}_{end.strftime('%Y%m%d-%H%M%S')}"
    out = Path(f"./report_{stem}").resolve()
    out.mkdir(parents=True, exist_ok=True)
    return out


def write_fixed_outputs(outdir: Path, payload: dict[str, Any]) -> None:
    (outdir / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md = []
    md.append(f"# PM2 Incident Report")
    md.append("")
    md.append("## Window")
    md.append(f"- start: `{payload['window']['start']}`")
    md.append(f"- end  : `{payload['window']['end']}`")
    md.append(f"- tz   : `{payload['window']['timezone']}`")
    md.append("")
    md.append("## Inputs")
    md.append(f"- bundle_root: `{payload['sources']['bundle_root']}`")
    md.append(f"- app: `{payload['sources']['app']}`")
    md.append("")
    md.append("## HTTP")
    md.append(f"- total_requests: `{payload['http']['total']}`")
    if payload["http"]["by_status"]:
        md.append("- by_status:")
        for code, cnt in payload["http"]["by_status"].items():
            md.append(f"  - `{code}`: {cnt}")
    else:
        md.append("- by_status: (none)")
    md.append("")
    md.append("### Top URLs (count)")
    if payload["http"]["top_urls"]:
        for r in payload["http"]["top_urls"]:
            md.append(f"- `{r['url']}` total={r['total']} 4xx={r['4xx']} 5xx={r['5xx']} err_rate={r['error_rate']:.2%}")
    else:
        md.append("- (none)")
    md.append("")
    md.append("### Error-rate Top (min_total applied)")
    if payload["http"]["error_rate_top"]:
        for r in payload["http"]["error_rate_top"]:
            md.append(f"- `{r['url']}` err={r['error']} total={r['total']} rate={r['error_rate']:.2%}")
    else:
        md.append("- (none)")
    md.append("")
    md.append("## Restart Markers")
    md.append(f"- count: `{payload['restart']['count']}`")
    if payload["restart"]["events"]:
        for ev in payload["restart"]["events"][:50]:
            md.append(f"- `{ev['ts']}` {ev['file']}:{ev['line']} tags={','.join(ev['tags'])}")
    else:
        md.append("- (none)")
    md.append("")
    (outdir / "report.md").write_text("\n".join(md), encoding="utf-8")

    with (outdir / "http_top_urls.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["url", "total", "4xx", "5xx", "error_rate"])
        w.writeheader()
        for r in payload["http"]["top_urls"]:
            w.writerow(r)

    with (outdir / "http_error_rate_top.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["url", "error", "total", "error_rate"])
        w.writeheader()
        for r in payload["http"]["error_rate_top"]:
            w.writerow(r)

    (outdir / "restart_markers.json").write_text(json.dumps(payload["restart"], ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "sources.json").write_text(json.dumps(payload["sources"], ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    args = parse_args()
    progress("인자 파싱 완료")

    try:
        tzinfo = ZoneInfo(args.timezone)
    except Exception as exc:
        raise PipelineError("timezone", f"invalid timezone '{args.timezone}': {exc}", 5) from exc
    progress(f"타임존 확인: {tzinfo.key}")

    bundle_dir = Path(args.bundle_dir).expanduser().resolve()
    bundle_root = resolve_bundle_root(bundle_dir)
    progress(f"번들 루트 확인: {bundle_root}")

    app = args.app.strip() or autodetect_app(bundle_root)
    progress(f"앱 식별: {app}")

    sources = pick_text_sources(bundle_root, app)
    total_inputs = sum(len(v) for v in sources.values())
    progress(f"입력 소스 수집: {total_inputs}개 파일")

    # window 결정
    if args.start.strip() and args.end.strip():
        start = parse_input_dt(args.start, tzinfo)
        end = parse_input_dt(args.end, tzinfo)
        if end < start:
            raise PipelineError("input_time", "--end must be >= --start", 2)
        progress(f"분석 구간(수동): {start.isoformat()} ~ {end.isoformat()}")
    else:
        min_ts, max_ts = scan_time_range_for_auto_window(sources, tzinfo)
        if max_ts is None:
            raise PipelineError("window", "cannot auto-detect timestamps from logs (no timestamps found)", 6)
        end = max_ts
        start = end - timedelta(minutes=args.auto_minutes)
        progress(f"분석 구간(자동): {start.isoformat()} ~ {end.isoformat()} (last {args.auto_minutes}m)")

    analysis = analyze_window(
        sources=sources,
        start=start,
        end=end,
        tzinfo=tzinfo,
        top_n=args.top,
        min_total=args.min_total,
        progress_cb=progress,
    )
    progress("로그 분석 완료")

    outdir = ensure_outdir(args.outdir, start, end)
    progress(f"출력 디렉터리 준비: {outdir}")

    payload = {
        "window": {"start": start.isoformat(), "end": end.isoformat(), "timezone": tzinfo.key},
        "sources": {
            "bundle_root": str(bundle_root),
            "app": app,
            "read_files": {k: [str(p.relative_to(bundle_root)) for p in v] for k, v in sources.items()},
        },
        "http": analysis["http"],
        "restart": analysis["restart"],
    }

    write_fixed_outputs(outdir, payload)
    progress("출력 파일 생성 완료")

    print("OK")
    print(f"- outdir: {outdir}")
    print(f"- report: {outdir / 'report.md'}")
    print(f"- summary: {outdir / 'summary.json'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PipelineError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(exc.exit_code)
