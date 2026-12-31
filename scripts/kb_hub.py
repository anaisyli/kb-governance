#!/usr/bin/env python3
"""Read-only scan of knowledge bases and raw-material folders, rendered as offline HTML dashboards.

Prototype for ADR-0004 phase 1. It never writes into a knowledge base or a raw-material folder:
the only files it writes are the dashboards in --out.

    python kb_hub.py scan --config hub-config.json --out <folder>

Writes <out>/总看板.html (all groups, with the specialist's to-do list), one <out>/<组>看板.html
per group, and <out>/hub-index.json (the scanned rows).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE.parent / "assets" / "dashboard.html"
STATE = Path("05_数据与审核/70_构建状态")
RUN_LOG = Path("05_数据与审核/50_运行记录")
FEEDBACK = Path("05_数据与审核/10_确认网页与反馈/交付客户")
INTERNAL_FEEDBACK = Path("05_数据与审核/10_确认网页与反馈/内部决策")
VAULT_NAME = re.compile(r"^([A-Z]-\d{3,4})[_\-\s]+(.+?)(?:知识库)?$")
RAW_NOISE = re.compile(r"^\s*\d+\s*[.．、_\-]\s*|客户提供知识库资料|客户提供知识库|企业知识库|知识库|资料|\(\d+\)|（\d+）|\bSEO\b|\s+")


def load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def external_board(vault: Path, records: list[Any]) -> dict[str, Any]:
    """External research at a glance, from compile's research.py (read only): pages by origin, what waits for a tick,
    a spot check or a recheck, and the newest ops batch in SEO-Runs/<项目>/03_运营策划/原件. Never fails the scan."""
    try:
        import research  # type: ignore  # on sys.path once kb_status is imported
    except Exception:  # noqa: BLE001
        return {}
    ops = [Path(str(r)).parent / "03_运营策划" for r in records if Path(str(r)).name.startswith("02_初筛记录")]
    try:
        return research.board(vault, ops or None)
    except Exception as exc:  # noqa: BLE001
        return {"stage": "读取失败", "error": str(exc)[:160]}


def external_tasks(ext: dict[str, Any]) -> list[tuple[int, str]]:
    """Specialist tasks from external research; tier 1 first, like the rest of the board."""
    if not ext or ext.get("stage") in (None, "", "读取失败"):
        return []
    out: list[tuple[int, str]] = []
    stage = ext["stage"]
    if not stage.startswith("可以做") and ext.get("eligible"):  # e.g. 待抽检 from a few article pages, but no round yet
        stage = "可以做·" + ext["eligible"]
    if stage == "可以做·话题库":
        out.append((2, f"有运营资料（{ext.get('ops_latest')}，{ext.get('ops_files', 0)} 份），还没做集中外部调研：用 enrich-external-knowledge 出题"))
    elif stage == "可以做·产品线":
        out.append((3, f"行业知识有 {ext.get('public_gaps', 0)} 个小板块缺或薄弱，没做过集中外部调研：先问优化师要话题和竞品，没有就按产品线出题"))
    elif stage == "有新资料":
        out.append((2, f"运营资料有新批次 {ext.get('ops_latest')}：重新识别，只给新增的题出题"))
    if ext.get("plan_waiting"):
        out.append((2, f"外部调研清单有 {ext['plan_waiting']} 题等勾选（plan.md）"))
    if ext.get("overdue"):
        out.append((2, f"外部公共知识 {ext['overdue']} 页过了复查日期，要重查"))
    if ext.get("to_spot_check"):
        out.append((3, f"外部公共知识 {ext['to_spot_check']} 页待抽检，抽完用 research.py mark 标记"))
    if ext.get("recheck"):
        out.append((3, f"外部公共知识 {ext['recheck']} 页摘录太短或来源不够，建议按新规则重查"))
    return out


def import_kb_status(scripts: Path):
    """Reuse the read-only helpers of compile-enterprise-knowledge's kb_status.py."""
    sys.path.insert(0, str(scripts))
    import kb_status  # type: ignore
    from kb_relink import check_links  # type: ignore
    return kb_status, check_links


def core_name(text: str) -> str:
    return RAW_NOISE.sub("", text)


def project_info(vault: Path) -> dict[str, str]:
    info: dict[str, str] = {}
    path = vault / "01_工作台/10_项目基础信息.md"
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s*-\s*([^：:]+)[：:]\s*(.+?)\s*$", line)
            if m:
                info[m.group(1).strip()] = m.group(2).strip()
    return info


def unread_pages(vault: Path) -> int | None:
    todo = vault / STATE / "page-check" / "todo.jsonl"
    if not todo.is_file():
        return None
    return sum(1 for line in todo.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip())


PARTIAL = "完整版（部分核对）"


def build_mode(cfg: dict[str, Any], release: dict[str, Any], unread: int | None) -> str:
    """极速版 comes from kb-config's express_mode flag (or 极速版 page_check skip);
    0 unread pages alone does NOT make an express build 完整版 because it still skipped
    the two confirmation pages (internal decision + customer confirmation)."""
    skip = str((cfg.get("page_check") or {}).get("skip") or "")
    if cfg.get("express_mode") or skip.startswith("极速版"):
        return "极速版"
    if release.get("build_mode") == "极速版" and unread:
        return "极速版"
    return PARTIAL if skip else "完整版"


REPLY_SUFFIXES = {".json", ".csv", ".xlsx"}  # what apply_answers.py --answers accepts
PROJECT_REPLY_NAME = re.compile(r"客户确认反馈|确认反馈|回传|feedback", re.I)
RAW_IGNORE = re.compile(r"^(?:~\$.*|\.~.*|Thumbs\.db|desktop\.ini|\.DS_Store)$", re.I)


NEW_REPLY, DONE_REPLY = "有新回传待更新", "回传已处理"


def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_reply_files(records: list[str] | None) -> list[Path]:
    """Scan SEO-Runs/<项目>/ top level for client reply files dropped beside the screening record."""
    found: list[Path] = []
    seen_dirs: set[str] = set()
    for rec in records or []:
        rp = Path(rec)
        proj_dir = rp.parent if rp.name.startswith("02_") else rp
        key = os.path.normcase(os.path.normpath(str(proj_dir)))
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        try:
            with os.scandir(proj_dir) as it:
                for entry in it:
                    if not entry.is_file() or RAW_IGNORE.match(entry.name):
                        continue
                    p = Path(entry.path)
                    if p.suffix.lower() in REPLY_SUFFIXES and PROJECT_REPLY_NAME.search(entry.name):
                        found.append(p)
        except OSError:
            continue
    return sorted(found, key=lambda p: p.name)


def page_review_states(vault: Path, pages: list[str]) -> dict[str, str]:
    states: dict[str, str] = {}
    for page in pages:
        try:
            with (vault / FEEDBACK / page).open("rb") as stream:
                states[page] = "已复核" if b'<meta name="customer-review" content="verified">' in stream.read(2048) else "待复核"
        except OSError:
            states[page] = "无法核验"
    return states


def review_status(vault: Path, pages: list[str]) -> str:
    if not pages:
        return ""
    states = list(page_review_states(vault, pages).values())
    if "无法核验" in states:
        return "无法核验"
    if "待复核" in states:
        return "待复核"
    return "已复核"


def confirm_reply_meta(vault: Path) -> dict[str, Any]:
    """Read 70_构建状态/applied-feedback.jsonl to summarize processed client replies."""
    applied = vault / STATE / "applied-feedback.jsonl"
    if not applied.is_file():
        return {"applied_count": 0, "last_reply_at": "", "last_reply_ts": "", "applied_files": [], "applied_revisions": []}
    seen: set[str] = set()
    files: list[str] = []
    revisions: list[str] = []
    last_at = ""
    last_ts = ""
    for line in applied.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        key = str(rec.get("sha256") or rec.get("file") or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        fname = str(rec.get("file") or "").strip()
        if fname:
            files.append(fname)
        rev = str(rec.get("revision") or "").strip()
        if rev and rev not in revisions:
            revisions.append(rev)
        ts = str(rec.get("applied_at") or "").strip()
        if ts and ts > last_ts:
            last_ts = ts
        at = ts[:10]
        if at and at > last_at:
            last_at = at
    return {
        "applied_count": len(files) or len(seen),
        "last_reply_at": last_at,
        "last_reply_ts": last_ts,
        "applied_files": files,
        "applied_revisions": revisions,
    }


def confirm_answered_pages(vault: Path, pages: list[str], reply_meta: dict[str, Any]) -> list[str]:
    """Identify HTML confirmation pages in 交付客户/ that were already answered and applied."""
    if not pages or not reply_meta.get("applied_count"):
        return []
    folder = vault / FEEDBACK
    applied_files = [str(f) for f in (reply_meta.get("applied_files") or []) if f]
    applied_revs = {str(r) for r in (reply_meta.get("applied_revisions") or []) if r}
    last_dt = _parse_iso_dt(reply_meta.get("last_reply_ts") or reply_meta.get("last_reply_at") or "")
    last_ts = last_dt.timestamp() if last_dt else None

    mtimes: dict[str, float] = {}
    revs: dict[str, str] = {}
    for name in pages:
        p = folder / name
        if not p.is_file():
            continue
        try:
            mtimes[name] = p.stat().st_mtime
            txt = p.read_text(encoding="utf-8", errors="ignore")
            m_rev = re.search(r'"revision"\s*:\s*"([^"]+)"', txt)
            if m_rev:
                revs[name] = m_rev.group(1).strip()
        except OSError:
            continue

    has_newer_after_reply = bool(last_ts is not None and any(mt > last_ts for mt in mtimes.values()))
    done: list[str] = []
    for name in pages:
        rev = revs.get(name, "")
        if rev and (rev in applied_revs or any(rev in af for af in applied_files)):
            done.append(name)
            continue
        if has_newer_after_reply and last_ts is not None and name in mtimes and mtimes[name] < last_ts:
            done.append(name)
    return done


def confirm_track(vault: Path, records: list[str] | None = None) -> tuple[str, list[str], list[str]]:
    """Reply files in 交付客户/ and SEO-Runs/<项目>/ are compared by sha256 with 70_构建状态/applied-feedback.jsonl
    (written by apply_answers.py on a real run and carried into the vault on publish): returns only replies not applied yet."""
    folder = vault / FEEDBACK
    pages = sorted(p.name for p in folder.iterdir() if p.suffix.lower() == ".html") if folder.is_dir() else []
    files = sorted((p for p in folder.rglob("*")
                    if p.is_file() and p.suffix.lower() in REPLY_SUFFIXES and not RAW_IGNORE.match(p.name)),
                   key=lambda p: p.name) if folder.is_dir() else []
    files += _project_reply_files(records)
    if not files:
        return ("已出页" if pages else "未出页"), pages, []
    done: set[str] = set()
    applied = vault / STATE / "applied-feedback.jsonl"
    if applied.is_file():
        for line in applied.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                done.add(json.loads(line).get("sha256", ""))
            except ValueError:
                continue
    new: list[str] = []
    seen_hashes: set[str] = set()
    for p in files:
        try:
            digest = _sha256(p)
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            if digest not in done:
                new.append(p.name)
        except OSError:
            if p.name not in new:
                new.append(p.name)
    return (NEW_REPLY if new else DONE_REPLY), pages, new


def screen_records(vault: Path, release: dict[str, Any]) -> list[str]:
    """Where this vault's screening records (or old 初筛包) are: run-info first, then the release receipt."""
    found = list((load_json(vault / STATE / "run-info.json", {}) or {}).get("packages") or [])
    for key in ("shared_package", "canonical_package"):
        if release.get(key) and release[key] not in found:
            found.append(release[key])
    return found


def record_roots(record: Path) -> dict[str, str]:
    """初筛设置.json roots, e.g. {"R1": "<原始资料目录>"}; old 初筛包 have none."""
    roots = (load_json(record / "初筛设置.json", {}) or {}).get("roots") or {}
    if isinstance(roots, list):
        roots = {f"R{i + 1}": (r.get("path") if isinstance(r, dict) else r) for i, r in enumerate(roots)}
    return {k: str(v) for k, v in roots.items() if v}


def _norm_fs_path(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def record_embedded_packages(record: Path) -> set[str]:
    """初筛设置.json embedded_packages: old 初筛包 dirs/zips kept inside raw folders and intentionally excluded from 初筛清单.csv."""
    pkgs = (load_json(record / "初筛设置.json", {}) or {}).get("embedded_packages") or []
    return {_norm_fs_path(p) for p in pkgs if p}


def walk_files(root: Path, skip_paths: set[str] | None = None) -> dict[str, int]:
    """Relative path -> size. os.scandir gets sizes from the directory listing (no extra SMB call per file)."""
    found: dict[str, int] = {}
    stack = [(root, "")]
    while stack:
        folder, prefix = stack.pop()
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    if RAW_IGNORE.match(entry.name):
                        continue
                    if skip_paths and _norm_fs_path(entry.path) in skip_paths:
                        continue
                    rel = f"{prefix}{entry.name}"
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((Path(entry.path), rel + "/"))
                    elif entry.is_file(follow_symlinks=False):
                        found[rel] = entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return found


def _has_real_files(folder: Path) -> bool:
    try:
        with os.scandir(folder) as it:
            return any(not RAW_IGNORE.match(e.name) for e in it)
    except OSError:
        return False


def _has_newer_real_file(folder: Path, after_ts: float) -> bool:
    """True only when a non-ignored file inside folder was actually added/modified after after_ts.

    Avoids false positives when Windows Explorer updates Thumbs.db and bumps the parent folder's mtime.
    """
    stack = [folder]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if RAW_IGNORE.match(entry.name):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime > after_ts:
                            return True
                    except OSError:
                        continue
        except OSError:
            continue
    return False


def raw_changes(
    record: Path,
    roots: dict[str, str],
    deep: bool = False,
    covered_roots: set[str] | None = None,
) -> dict[str, Any] | None:
    """Compare the raw folders with 初筛清单.csv since screening.

    Default (ADR-0004: never walk 400 raw trees on every refresh): only the first level of each raw
    folder, one directory listing per project; a client adding a new top folder or file is caught,
    a file changed deep inside is not. deep=True walks every file (size compare) on demand."""
    listing = record / "初筛清单.csv"
    if not roots or not listing.is_file():
        return None
    skip_paths = set(covered_roots or set()) | record_embedded_packages(record)
    if not deep:
        import csv
        top: dict[str, dict[str, int]] = {rid: {} for rid in roots}  # first segment -> size (-1 for a folder)
        with listing.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                rid, rel = row.get("根目录") or "", (row.get("相对位置") or "").replace("\\", "/")
                if (row.get("原因代码") or "").strip() == "source_missing":
                    continue
                if rid not in top or not rel or (row.get("所属压缩包") or "").strip() or RAW_IGNORE.match(rel.rsplit("/", 1)[-1]):
                    continue
                head, _, rest = rel.partition("/")
                try:
                    top[rid][head] = -1 if rest else int(row.get("字节数") or -1)
                except ValueError:
                    top[rid][head] = -1
        added = changed = missing = 0
        for rid, path in roots.items():
            seen: set[str] = set()
            try:
                with os.scandir(path) as it:
                    entries = list(it)
            except OSError:
                continue
            for entry in entries:
                if RAW_IGNORE.match(entry.name):
                    continue
                if skip_paths and _norm_fs_path(entry.path) in skip_paths:
                    continue
                seen.add(entry.name)
                was = top[rid].get(entry.name)
                if was is None:
                    if entry.is_file() or _has_real_files(Path(entry.path)):
                        added += 1
                elif was >= 0 and entry.is_file() and entry.stat().st_size != was:
                    changed += 1
            missing += sum(1 for name in top[rid] if name not in seen)
        return {"added": added, "changed": changed, "missing": missing, "depth": "top"}
    import csv
    known: dict[str, dict[str, int]] = {rid: {} for rid in roots}
    with listing.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            rid, rel = row.get("根目录") or "", (row.get("相对位置") or "").replace("\\", "/")
            if (row.get("原因代码") or "").strip() == "source_missing":
                continue
            if RAW_IGNORE.match(rel.rsplit("/", 1)[-1]):  # walk_files skips these too
                continue
            if rid in known and rel and not (row.get("所属压缩包") or "").strip():
                try:
                    known[rid][rel] = int(row.get("字节数") or -1)
                except ValueError:
                    known[rid][rel] = -1
    added = changed = missing = 0
    for rid, path in roots.items():
        now = walk_files(Path(path), skip_paths=skip_paths)
        was = known[rid]
        added += sum(1 for rel in now if rel not in was)
        missing += sum(1 for rel in was if rel not in now)
        changed += sum(1 for rel, size in now.items() if rel in was and was[rel] >= 0 and was[rel] != size)
    return {"added": added, "changed": changed, "missing": missing, "depth": "deep"}


SUMMARY_SCHEMA = "kb-summary.v1"
# What can change a summary's numbers without a new publish or health check.
WATCHED_FILES = (
    "01_工作台/10_项目基础信息.md", "04_文章任务/00_文章台账.md",
    "05_数据与审核/20_知识库覆盖与缺口/01_知识库覆盖与缺口.md",
    "05_数据与审核/50_运行记录/release-receipt.json",
    "05_数据与审核/50_运行记录/compile-enterprise-knowledge-receipt.json",
    "05_数据与审核/70_构建状态/kb-config.json", "05_数据与审核/70_构建状态/page-check/todo.jsonl",
    "05_数据与审核/70_构建状态/light-finalize.json", "05_数据与审核/70_构建状态/客户词典.json",
)
WATCHED_DIRS = ("05_数据与审核/30_异常与待决定", "05_数据与审核/10_确认网页与反馈/交付客户")


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def summary_fresh(vault: Path, summary: dict[str, Any]) -> bool:
    """True when kb-summary.json is newer than everything that feeds its numbers (a few stats, no reads)."""
    if summary.get("schema") != SUMMARY_SCHEMA:
        return False
    written = _mtime(vault / STATE / "kb-summary.json")
    newest = max((_mtime(vault / rel) for rel in WATCHED_FILES), default=0.0)
    for rel in WATCHED_DIRS:
        folder = vault / rel
        newest = max(newest, _mtime(folder))
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    newest = max(newest, entry.stat().st_mtime)
                    if entry.is_dir():
                        with os.scandir(entry.path) as inner:
                            for sub in inner:
                                newest = max(newest, sub.stat().st_mtime)
        except OSError:
            continue
    return written >= newest


def stamp_text(value: Any) -> str:
    """'20261215-103332' / '2026-12-15T10:33:32' / '2026-12-15 10:33' -> '2026-12-15 10:33' (sortable)."""
    text = str(value or "")
    if re.match(r"^\d{8}-\d{6}$", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]} {text[9:11]}:{text[11:13]}"
    return text.replace("T", " ")[:16]


def last_build_log(vault: Path) -> str:
    """published_at of the last line of 知识库构建记录.jsonl (publish_vault.py appends one per publish)."""
    path = vault / RUN_LOG / "知识库构建记录.jsonl"
    try:
        lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        return str(json.loads(lines[-1]).get("published_at") or "") if lines else ""
    except (OSError, ValueError):
        return ""


def website_text(info: dict[str, str]) -> str:
    raw = info.get("官网", "")
    m = re.search(r"https?://[^\s）)]+", raw)
    return m.group(0) if m else raw


def _parse_iso_dt(text: str) -> datetime | None:
    s = str(text or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y%m%d-%H%M%S"):
        try:
            return datetime.strptime(s[:len(fmt) + 2], fmt)
        except ValueError:
            continue
    return None


def _internal_page_meta(internal_dir: Path, internal_pages: list[str], vault_build_id: str, published_at: str) -> dict[str, str]:
    if not internal_pages or not internal_dir.is_dir():
        return {"state": "missing", "file": "", "path": "", "generated_at": "", "build_id": ""}
    # Prefer the standard 待审决策页.html when present; otherwise pick newest HTML file by mtime.
    candidates = [internal_dir / name for name in internal_pages if (internal_dir / name).is_file()]
    if not candidates:
        return {"state": "missing", "file": "", "path": "", "generated_at": "", "build_id": ""}
    preferred = next((p for p in candidates if p.name == "待审决策页.html"), None)
    latest = preferred or max(candidates, key=lambda p: p.stat().st_mtime)
    gen_at = ""
    page_bid = ""
    try:
        head_tail = latest.read_text(encoding="utf-8", errors="ignore")
        m_gen = re.search(r'"generatedAt"\s*:\s*"([^"]+)"', head_tail)
        if m_gen:
            gen_at = m_gen.group(1).strip()
        m_bid = re.search(r'"buildId"\s*:\s*"([^"]*)"', head_tail)
        if m_bid:
            page_bid = m_bid.group(1).strip()
    except OSError:
        pass
    if not gen_at:
        gen_at = datetime.fromtimestamp(latest.stat().st_mtime).strftime("%Y-%m-%d %H:%M")

    stale = False
    if page_bid and vault_build_id and page_bid != vault_build_id:
        stale = True
    else:
        pub_dt = _parse_iso_dt(published_at)
        gen_dt = _parse_iso_dt(gen_at) or datetime.fromtimestamp(latest.stat().st_mtime)
        if pub_dt and gen_dt and (pub_dt - gen_dt).total_seconds() > 120:
            stale = True
    return {
        "state": "stale" if stale else "fresh",
        "file": latest.name,
        "path": str(latest),
        "generated_at": gen_at,
        "build_id": page_bid,
    }


PENDING_REVIEW_KEYS = ("d", "t3", "awaiting_cus", "restricted", "reference", "total")
T3_AUDIT_MIN_FILES = 20  # compile-enterprise-knowledge review_cells.MIN_AUDITED_FILES


def _pending_review_info(vault: Path, summary: dict[str, Any]) -> dict[str, int]:
    """Same buckets as compile-enterprise-knowledge kb_summary._pending_review_counts; total = d + t3 only.

    Summaries written before awaiting_cus/restricted existed are re-counted from the vault instead of trusted.
    """
    pr = summary.get("pending_review")
    if isinstance(pr, dict) and "total" in pr and "awaiting_cus" in pr:
        return {k: int(pr.get(k) or 0) for k in PENDING_REVIEW_KEYS}
    state = vault / STATE
    statuses = load_json(state / "statuses.json", {}) or {}
    docs_path = state / "docs.jsonl"
    counts = {k: 0 for k in PENDING_REVIEW_KEYS}
    if isinstance(statuses, dict) and statuses and docs_path.is_file():
        try:
            routes = load_json(state / "routes.json", {}) or {}
            audit = load_json(state / "cell-review" / "t3-audit.json", {}) or {}
            # Approximates compile's t3_gate (which also needs every cell judged) without importing compile.
            t3_open = not (audit.get("passed") is True and int(audit.get("files_read") or 0) >= T3_AUDIT_MIN_FILES)
            for line in docs_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                doc = json.loads(line)
                st = statuses.get(doc.get("doc_id") or "") or ""
                if st == "参考稿" or doc.get("role") == "reference":
                    counts["reference"] += 1
                elif st != "待审":
                    continue
                elif doc.get("d_unapproved"):
                    waiting = doc.get("d_by") == "pending_client" or \
                        (routes.get(doc.get("item_id") or "") or {}).get("reason") == "awaiting_client"
                    counts["awaiting_cus" if waiting else "d"] += 1
                elif doc.get("tier") == "T3":
                    counts["t3" if t3_open else "restricted"] += 1
                else:
                    counts["restricted"] += 1
        except (OSError, ValueError):
            pass
    counts["total"] = counts["d"] + counts["t3"]
    return counts


def scan_vault(vault: Path, group: str, kb_status, check_links, month: str, deep_links: bool = False,
               raw_check: str = "top") -> dict[str, Any]:
    m = VAULT_NAME.match(vault.name)
    cfg = load_json(vault / STATE / "kb-config.json", {}) or {}
    release = load_json(vault / RUN_LOG / "release-receipt.json", {}) or {}
    compile_receipt = load_json(vault / RUN_LOG / "compile-enterprise-knowledge-receipt.json", {}) or {}
    summary = load_json(vault / STATE / "kb-summary.json", {}) or {}
    fresh = summary_fresh(vault, summary)
    info = project_info(vault)
    if fresh:  # ADR-0004 #8: the vault has not changed since kb-summary.json was written; skip re-reading it
        unread = summary.get("unread_pages")  # None when the vault has no page-check todo list
        ledgers = {k: dict(v) for k, v in (summary.get("ledgers") or {}).items()}
        if "articles_excluded" not in summary and (vault / "04_文章任务/00_文章台账.md").is_file():
            articles = kb_status.gather_articles(vault, month)
        else:
            articles = {
                "total": summary.get("articles", 0),
                "in_progress": summary.get("articles_in_progress", 0),
                "excluded": summary.get("articles_excluded", 0),
                "missing_trace": 0,
            }
        site_pages, site_oldest = summary.get("website_pages", 0), summary.get("website_oldest") or None
        site_stale = bool(site_oldest) and (datetime.now() - datetime.fromisoformat(site_oldest)).days > 31
        if "website_failed_non404" in summary:
            site_health = {
                "failed_non404": int(summary.get("website_failed_non404") or 0),
                "needs_browser": int(summary.get("website_needs_browser") or 0),
                "hit_limit": bool(summary.get("website_hit_limit")),
            }
        else:
            site_health = kb_status.gather_website_fetch_health(vault) if hasattr(kb_status, "gather_website_fetch_health") else {}
        if "light_version" in summary:
            coverage = {
                "unhandled_segments": summary.get("unhandled_segments", 0),
                "uncited_docs": summary.get("uncited_docs", 0),
                "section_summary": "",
                "light_version": bool(summary.get("light_version")),
                "finalize_ok": summary.get("finalize_ok"),
                "section_counts": summary.get("section_counts") or {},
                "self_test": summary.get("self_test") or {},
                "dictionary_pending": int(summary.get("dictionary_pending") or 0),
            }
        else:
            coverage = kb_status.gather_coverage_vault(vault)
    else:
        unread = unread_pages(vault)
        _, ledgers = kb_status.gather_ledgers_vault(vault)
        articles = kb_status.gather_articles(vault, month)
        site_pages, site_oldest, site_stale = kb_status.gather_website_vault(vault)
        site_health = kb_status.gather_website_fetch_health(vault) if hasattr(kb_status, "gather_website_fetch_health") else {}
        coverage = kb_status.gather_coverage_vault(vault)
    mode = build_mode(cfg, release, unread)
    # release-receipt.json is written only by batch-kb; a single compile publish or a repair publish updates
    # compile-enterprise-knowledge-receipt.json and 知识库构建记录.jsonl only. The newest of them is the last publish.
    release_at = stamp_text(release.get("released_at"))
    published = max(release_at, stamp_text(compile_receipt.get("published_at")), stamp_text(last_build_log(vault)))
    # A full link check reads every page and takes 15 s or more per vault over SMB, so the normal scan
    # trusts the newest recorded counts (release receipt or kb-summary.json); --deep-links checks them live.
    from_release = "broken_links" in release
    from_summary = "broken_links" in summary
    if from_release and from_summary and stamp_text(summary.get("generated_at")) > release_at:
        from_release = False
    if deep_links:
        links, links_known = check_links(vault), True
    elif from_release:
        links = {"broken": int(release.get("broken_links") or 0), "wiki_broken": int(release.get("wiki_broken") or 0)}
        links_known = True
    elif from_summary:  # kb-summary.json from the last publish or health check (single builds too)
        links = {"broken": int(summary.get("broken_links") or 0), "wiki_broken": int(summary.get("wiki_broken") or 0)}
        links_known = True
    else:
        links, links_known = {"broken": 0, "wiki_broken": 0}, False
    index_path = vault / "02_源资料/knowledge-index.sqlite"
    overview_path = vault / "01_工作台/00_知识库总览.md"
    is_skeleton = (
        not published
        and not index_path.is_file()
        and not (vault / "02_源资料/10_净化原文").is_dir()
        and not (vault / STATE / "published.json").is_file()
        and overview_path.is_file()
        and "发布后自动更新" in overview_path.read_text(encoding="utf-8", errors="ignore")
    )
    vstate = {
        "coverage": coverage, "links": links, "index_exists": index_path.is_file(), "token_days": None,
        "ledger_counts": ledgers, "website_stale": site_stale, "website_oldest": site_oldest,
        "website_health": site_health,
        "external": None, "articles": articles,
    }
    light, issues = kb_status.classify_health(vstate)
    if fresh and summary.get("reasons"):  # the summary's own check also saw month-only items (traces, external)
        extra = [r for r in summary["reasons"] if r != "无异常" and not r.startswith("MinerU Token") and r not in issues]
        issues = [i for i in issues if i != "无异常"] + extra
        if extra and light.startswith("🟢"):
            light = "🟡 待关注"
    if mode == "极速版":
        note = f"极速版，{unread} 页没看图核对" if unread else "极速版，暂未补全内部决策页与客户确认页"
        issues = [i for i in issues if i != "无异常"] + [note]
        if light.startswith("🟢"):
            light = "🟡 待关注"
    if mode == PARTIAL:
        issues = [i for i in issues if i != "无异常"] + ["看图核对只做了一部分，其余页用的是文字层或 MinerU 初稿"]
    if not links_known:
        issues = [i for i in issues if i != "无异常"] + ["断链未体检（老库没有发布回执，可用 --deep-links 检查）"]
    records = screen_records(vault, release)
    rec_roots = [(Path(rec), record_roots(Path(rec))) for rec in records]
    raw_roots: list[str] = []
    for _, roots in rec_roots:
        raw_roots += [r for r in roots.values() if r not in raw_roots]
    covered_roots = {norm_path(r) for r in raw_roots}
    change: dict[str, Any] = {"added": 0, "changed": 0, "missing": 0, "depth": raw_check}
    change_known = False
    for rec_path, roots in rec_roots:
        diff = raw_changes(rec_path, roots, deep=raw_check == "deep", covered_roots=covered_roots) if raw_check in ("top", "deep") else None
        if diff is not None:
            change_known = True
            for k in ("added", "changed", "missing"):
                change[k] += diff[k]
    counts = {k: change[k] for k in ("added", "changed", "missing")}
    if change_known and any(counts.values()):
        unit = "项（第一层）" if raw_check == "top" else "份"
        parts = [f"{label} {change[k]} {unit}" for k, label in (("added", "新增"), ("changed", "改动"), ("missing", "少了")) if change[k]]
        issues = [i for i in issues if i != "无异常"] + ["原始资料有变化：" + "，".join(parts)]
        if light.startswith("🟢"):
            light = "🟡 待关注"
    external = {} if is_skeleton else external_board(vault, records)
    track, pages, replies = confirm_track(vault, records)
    reply_meta = confirm_reply_meta(vault)
    internal_dir = vault / INTERNAL_FEEDBACK
    all_internal = sorted(p.name for p in internal_dir.glob("*.html")) if internal_dir.is_dir() else []
    internal_pages = ["待审决策页.html"] if "待审决策页.html" in all_internal else all_internal
    vault_build_id = str(summary.get("build_id") or compile_receipt.get("build_id") or "")
    internal_meta = _internal_page_meta(internal_dir, internal_pages, vault_build_id, published)
    pending_rev = _pending_review_info(vault, summary if fresh else {})
    cus_info = ledgers.get("CUS") or {}
    if fresh and cus_info.get("pending", 0) and "awaiting_reply" not in cus_info:
        # Older kb-summary.json lacks the CUS stage breakdown: read just the small CUS ledger once.
        _, live_ledgers = kb_status.gather_ledgers_vault(vault)
        cus_info = live_ledgers.get("CUS") or cus_info
    if track == "未出页" and not cus_info.get("pending", 0):
        track = "无需出页"
    card = project_card(records)
    placeholder = {"待指定", "内容运营（待指定）", "内容运营", "Codex"}
    owner = next((o for o in (info.get("内容运营负责人"), release.get("owner"), summary.get("owner"), card.get("owner"))
                  if o and o not in placeholder), "")
    dictionary = load_json(vault / STATE / "客户词典.json", {}) or {}
    wp = cfg.get("website_profile") if isinstance(cfg.get("website_profile"), dict) else {}
    wp_ind = (wp.get("fields") or {}).get("行业或业务类别") if isinstance(wp.get("fields"), dict) else {}
    industry = str(
        summary.get("industry")
        or cfg.get("industry")
        or (wp_ind.get("value") if isinstance(wp_ind, dict) and wp_ind.get("judgment") != "官网不足" else "")
        or dictionary.get("industry")
        or ""
    ).strip()
    if is_skeleton:
        curation_state = ""
    elif not coverage.get("light_version"):
        curation_state = "旧版（未建词典）"
    else:
        c_parts = ["新版"]
        if coverage.get("finalize_ok") is False:
            c_parts.append("收尾失败")
        sc = coverage.get("section_counts") or {}
        if sc:
            c_parts.append(f"待整理 {int(sc.get('待整理') or 0)}")
            c_parts.append(f"缺 {int(sc.get('缺') or 0)}")
        st = coverage.get("self_test") or {}
        st_total = int(st.get("sections") or 0)
        st_found = int(st.get("found") or 0)
        if st_total > 0:
            c_parts.append(f"找回 {st_found * 100 // st_total}%")
        if int(coverage.get("dictionary_pending") or 0) > 0:
            c_parts.append(f"补词典 {int(coverage['dictionary_pending'])}")
        curation_state = " · ".join(c_parts)
    return {
        "id": cfg.get("project_id") or (m.group(1) if m else ""),
        "company": cfg.get("company") or (m.group(2) if m else vault.name),
        "short": m.group(2) if m else vault.name,
        "industry": industry,
        "curation_state": curation_state,
        "external": external,
        "light_version": bool(coverage.get("light_version")),
        "finalize_ok": coverage.get("finalize_ok"),
        "section_counts": coverage.get("section_counts") or {},
        "self_test": coverage.get("self_test") or {},
        "dictionary_pending": int(coverage.get("dictionary_pending") or 0),
        "group": group,
        "owner": owner or "未填写",
        "status": "建库中" if is_skeleton else ("已发布·" + mode),
        "mode": "" if is_skeleton else mode,
        "light": "grey" if is_skeleton else {"🔴": "red", "🟡": "yellow", "🟢": "green"}.get(light[:1], "yellow"),
        "issues": ["仅初始化项目骨架，尚未正式建库发布"] if is_skeleton else [i for i in issues if i != "无异常"],
        "confirm": "—" if is_skeleton else track,
        "confirm_pages": [] if is_skeleton else pages,
        "confirm_done_pages": [] if is_skeleton else confirm_answered_pages(vault, pages, reply_meta),
        "internal_pages": [] if is_skeleton else internal_pages,
        "internal_page_state": "" if is_skeleton else internal_meta["state"],
        "internal_page_path": "" if is_skeleton else internal_meta["path"],
        "internal_page_generated": "" if is_skeleton else internal_meta["generated_at"],
        "internal_page_build_id": "" if is_skeleton else internal_meta["build_id"],
        "build_id": "" if is_skeleton else vault_build_id,
        "pending_review": {k: 0 for k in PENDING_REVIEW_KEYS} if is_skeleton else pending_rev,
        "confirm_review": review_status(vault, pages) if (not is_skeleton and track == "已出页") else "",
        "confirm_page_reviews": page_review_states(vault, pages) if (not is_skeleton and track == "已出页") else {},
        "confirm_replies": [] if is_skeleton else replies,
        "confirm_applied_count": 0 if is_skeleton else reply_meta["applied_count"],
        "confirm_last_reply": "" if is_skeleton else reply_meta["last_reply_at"],
        "confirm_applied_files": [] if is_skeleton else reply_meta["applied_files"],
        "cus": cus_info.get("pending", 0),
        "cus_awaiting": cus_info.get("awaiting_reply", 0),
        "cus_verify": cus_info.get("to_verify", 0),
        "cus_unsent": cus_info.get("unsent", 0),
        "cus_draft": (cus_info["draft"] if "draft" in cus_info else (
            kb_status.gather_ledgers_vault(vault)[1].get("CUS", {}).get("draft", 0)
            if cus_info.get("unsent", 0) > 0 else 0
        )),
        "mat": ledgers.get("MAT", {}).get("pending", 0),
        "anm": ledgers.get("ANM", {}).get("pending", 0),
        "broken": int(links.get("broken", 0)) + int(links.get("wiki_broken", 0)) if links_known else None,
        "broken_links": int(links.get("broken", 0)) if links_known else None,
        "wiki_broken": int(links.get("wiki_broken", 0)) if links_known else None,
        "unread": unread or 0,
        "articles": articles.get("total", 0),
        "articles_in_progress": articles.get("in_progress", 0),
        "articles_excluded": articles.get("excluded", 0),
        "website": website_text(info),
        "website_oldest": site_oldest or "",
        "website_pages": site_pages,
        "published": published,
        "batch": release.get("batch_id", ""),
        "has_release_receipt": bool(release),
        "vault": str(vault),
        "raw": "",
        "raw_roots": raw_roots,
        "records": records,
        "raw_change": change if change_known else None,
        "build_note": "",
        "email_pkg": False,
        "card_group": str(card.get("group") or info.get("所属小组") or ""),
    }


def project_card(records: list[str]) -> dict[str, Any]:
    """项目卡.json of the vault's screening record (or beside an old 初筛包): group and owner are labels
    that can change (ADR-0004 #3), so the board shows the vault under the card's group."""
    try:
        from claim_id import read_card  # compile-enterprise-knowledge/scripts is on sys.path
    except ImportError:
        return {}
    for rec in records:
        card = read_card(Path(rec))
        if card:
            return card
    return {}


def has_email_package(folder: Path) -> bool:
    try:
        for child in folder.iterdir():
            name = child.name
            if name.startswith("02_初筛包") or name.startswith("mail-manifest"):
                return True
    except OSError:
        return False
    return False


def not_created_yet(root: Path) -> bool:
    """The folder is missing but its parent is reachable: a group that has no libraries / cards yet,
    not an outage. Only an unreachable parent (share offline, no permission) is a read error."""
    try:
        return not root.exists() and root.parent.is_dir()
    except OSError:
        return False


def subfolders(root: Path, label: str, errors: list[str]) -> list[Path]:
    if not_created_yet(root):
        return []
    try:
        return sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as exc:
        errors.append(f"{label}目录无法读取，统计不完整（{root}）：{exc}")
        return []


def raw_projects(cfg: dict[str, Any], errors: list[str] | None = None) -> list[dict[str, Any]]:
    """Each folder under a raw root is one client, except configured group containers."""
    errors = [] if errors is None else errors
    found = []
    for root_cfg in cfg.get("raw_roots", []):
        root = Path(root_cfg["path"])
        containers = root_cfg.get("containers", {})
        for child in subfolders(root, "原始资料", errors):
            group = containers.get(child.name) or group_in_name(child.name, cfg)
            if group:
                for sub in subfolders(child, group, errors):
                    found.append({"path": sub, "group": group})
            else:
                found.append({"path": child, "group": root_cfg.get("group", "")})
    return found


def legacy_raw_changes(raw_folder: Path, published: str) -> dict[str, Any] | None:
    """Fallback for old 初筛包 vaults without 初筛设置.json: flag first-level items newer than last publish."""
    if not published:
        return None
    try:
        pub_ts = datetime.strptime(published[:16], "%Y-%m-%d %H:%M").timestamp() + 300
    except ValueError:
        return None
    added = 0
    try:
        with os.scandir(raw_folder) as it:
            for entry in it:
                if RAW_IGNORE.match(entry.name):
                    continue
                try:
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if mtime > pub_ts and (entry.is_file(follow_symlinks=False) or _has_newer_real_file(Path(entry.path), pub_ts)):
                    added += 1
    except OSError:
        return None
    return {"added": added, "changed": 0, "missing": 0, "depth": "top"}


def match_raw(rows: list[dict[str, Any]], raws: list[dict[str, Any]]) -> list[dict[str, Any]]:
    norm = norm_path

    def linked(row: dict[str, Any], raw_path: Path) -> bool:
        """The screening record names this raw folder (or a folder inside it) as one of its roots."""
        rp = norm(raw_path)
        return any(norm(r) == rp or norm(r).startswith(rp + os.sep) for r in row.get("raw_roots", []))

    unmatched = []
    for raw in raws:
        hit = next((row for row in rows if not row["raw"] and linked(row, raw["path"])), None)
        if hit is None:  # old 初筛包 do not record their raw folder: fall back to the client name
            key = core_name(raw["path"].name)
            for row in rows:
                if row["raw"] or row.get("raw_roots"):
                    continue
                names = {core_name(row["company"]), core_name(row["short"])}
                if any(n and (n in key or key in n) for n in names):
                    hit = row
                    hit["raw_by_name"] = True
                    break
        if hit:
            hit["raw"] = str(raw["path"])
            hit["email_pkg"] = has_email_package(raw["path"])
            if hit.get("raw_change") is None and not hit.get("raw_roots") and hit.get("published"):
                diff = legacy_raw_changes(raw["path"], str(hit["published"]))
                if diff is not None:
                    hit["raw_change"] = diff
                    if diff["added"]:
                        hit["issues"] = [i for i in hit.get("issues", []) if i != "无异常"] + [
                            f"原始资料有变化：新增 {diff['added']} 项（第一层，晚于最近发布时间）"
                        ]
                        if hit.get("light") == "green":
                            hit["light"] = "yellow"
        else:
            row = blank_row(raw["path"].name, raw["group"] or "未分组", str(raw["path"]),
                            has_email_package(raw["path"]))
            row["raw_uploaded"], row["raw_age_days"] = raw_upload_info(raw["path"])
            unmatched.append(row)
    return unmatched


UNBUILT_ESCALATE_DAYS = 7  # hub-config "unbuilt_escalate_days" overrides


def raw_upload_info(folder: Path) -> tuple[str, int | None]:
    """Return (YYYY-MM-DD, age_days) from the raw folder's own mtime (when uploaded/updated on the share)."""
    try:
        dt = datetime.fromtimestamp(folder.stat().st_mtime)
    except OSError:
        return "", None
    return dt.strftime("%Y-%m-%d"), max(0, (datetime.now() - dt).days)


def clean_short_name(name: str) -> str:
    cleaned = re.sub(r"(?:企业知识库|知识库)\s*(?:[（(]\d+[）)])?$", "", name).strip(" _-")
    return cleaned or name


def blank_row(name: str, group: str, raw: str, email_pkg: bool = False) -> dict[str, Any]:
    return {
        "id": "", "company": name, "short": clean_short_name(name), "group": group,
        "owner": "未填写", "status": "未建库", "mode": "", "light": "grey", "issues": [],
        "confirm": "—", "confirm_pages": [], "confirm_done_pages": [], "confirm_replies": [],
        "confirm_applied_count": 0, "confirm_last_reply": "", "confirm_applied_files": [],
        "cus": 0, "mat": 0, "anm": 0,
        "broken": 0, "broken_links": 0, "wiki_broken": 0, "unread": 0, "articles": 0, "articles_in_progress": 0, "articles_excluded": 0, "website": "", "website_oldest": "", "website_pages": 0,
        "published": "", "batch": "", "has_release_receipt": False, "vault": "", "raw": raw,
        "raw_uploaded": "", "raw_age_days": None,
        "raw_roots": [], "records": [], "raw_change": None, "build_note": "", "email_pkg": email_pkg,
    }


FAILED_STATES = {"失败", "需人处理"}  # batch-kb pauses the project for a person; the build is not over
STUCK = "建库中（需人处理）"
STALLED = "进度停滞"
STALL_HOURS = 24  # hub-config "stall_hours" overrides


def apply_batch_reports(rows: list[dict[str, Any]], cfg: dict[str, Any], errors: list[str] | None = None) -> list[str]:
    """Until progress cards exist, the batch-kb reports in _批量建库记录 are the only sign of builds that
    failed or stopped. The newest report per client wins; published projects are already on the board."""
    latest: dict[str, tuple[str, dict[str, Any], str]] = {}
    seen = []
    errors = [] if errors is None else errors
    for root in cfg.get("batch_report_roots", []):
        root = Path(root)
        for folder in subfolders(root, "批量报告", errors):
            report = folder / "03_批量建库报告.json"
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                errors.append(f"批量报告无法读取（{report}）：{exc}")
                continue
            when = str(data.get("generated_at") or report.parent.name)
            submitter = report.parent.name.split("_")[-1] if report.parent.name.count("_") >= 2 else ""
            seen.append(str(report))
            for p in data.get("projects") or []:
                key = str(p.get("项目ID") or "").strip() or str(p.get("公司名") or "").strip()
                if key and (key not in latest or latest[key][0] < when):
                    latest[key] = (when, p, submitter)
    for _, (when, p, submitter) in latest.items():
        name = str(p.get("公司名") or "").strip()
        pid = str(p.get("项目ID") or "").strip()
        state = str(p.get("状态") or "")
        if state == "已发布共享":
            continue
        key = core_name(name)
        # The project number is the reliable link (ADR-0004); a client name differs from folder to folder.
        by_id = next((r for r in rows if pid and r["id"] == pid), None)
        if by_id is not None:
            built = by_id if by_id["status"].startswith("已发布") else None
        else:
            built = next((r for r in rows if r["status"].startswith("已发布") and key and
                          (key in core_name(r["company"]) or key in core_name(r["short"]))), None)
        if built:  # published later by another run: the old problem no longer matters
            continue
        row = by_id or next((r for r in rows if r["status"] == "未建库" and not r["id"] and key
                             and key in core_name(r["short"])), None)
        if row is None:
            row = blank_row(name, "未分组", "")
            rows.append(row)
        if pid and not row["id"]:
            row["id"] = pid
        stuck = state in FAILED_STATES
        row["status"] = STUCK if stuck else "建库中"
        row["light"] = "yellow" if stuck else "grey"
        row["mode"] = str(p.get("模式") or "")
        row["batch"] = str(when)[:16]
        if row["owner"] == "未填写" and submitter:
            row["owner"] = submitter
        row["build_note"] = "；".join(x for x in (str(p.get("阶段") or ""), str(p.get("问题类别") or ""),
                                                 readable_note(p.get("说明"))) if x)
        if stuck:
            row["issues"].append(f"批量建库停下来等人处理：{row['build_note']}")
    return seen


def readable_note(text: Any) -> str:
    """batch-kb sometimes puts the tail of a Python traceback into 说明: show a plain hint instead."""
    text = str(text or "").strip()
    if re.search(r'line \d+, in |Traceback|\.py"', text):
        return "程序报错（详细看本机批量建库日志）"
    return text


CN_NUM = "零一二三四五六七八九"


def group_key(name: str) -> str:
    """'5组' / '五组' / '第五组' / '五组(测试)' -> '五组': people write group names in different ways."""
    text = re.sub(r"[（(]\s*测试\s*[)）]|^第|\s+", "", str(name or ""))
    return re.sub(r"\d", lambda m: CN_NUM[int(m.group())], text)


def group_resolver(cfg: dict[str, Any]):
    names = [g["name"] for g in cfg.get("groups", [])]
    by_key = {group_key(n): n for n in names}
    return lambda name: name if not name or name in names else by_key.get(group_key(name), name)


GROUP_IN_NAME = re.compile(r"第?[一二三四五六七八九十\d]组")


def group_in_name(name: str, cfg: dict[str, Any]) -> str:
    """'批量测试-五组' -> the configured 五组 (a raw-material folder that holds one group's clients)."""
    m = GROUP_IN_NAME.search(name or "")
    if not m:
        return ""
    got = group_resolver(cfg)(m.group(0))
    return got if got in {g["name"] for g in cfg.get("groups", [])} else ""


def _dirs(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_", "~")))
    except OSError:
        return []


def expand_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """share_root: derive every folder from the same layout rules batch-kb and compile use, so a new group,
    workspace or batch shows up without editing this file:
      <共享盘>\\知识库\\<组>          vaults (batch-kb default_vault_root_under)
      <共享盘>\\_进度\\<组>           progress cards (claim_id.default_progress_root)
      <共享盘>\\_发号机               claim_root
      <共享盘>\\SEO-Runs              项目卡 / 批量报告 (SEO-Runs\\_批量建库记录)
      <共享盘>\\原始资料              raw folders; a sub-folder named like a group (批量测试-五组) holds that group
    Anything written explicitly in the config is kept and wins."""
    share = cfg.get("share_root")
    if not share:
        return cfg
    s = Path(share)
    out = {**cfg}
    resolve = group_resolver(cfg)
    groups = [g for g in cfg.get("groups", [])]
    seen = {norm_path(g.get("vault_root")) for g in groups if g.get("vault_root")}
    for folder in _dirs(s / "知识库"):
        if norm_path(folder) not in seen:
            groups.append({"name": resolve(folder.name), "vault_root": str(folder)})
    out["groups"] = groups
    progress = list(cfg.get("progress_roots", []))
    for parent in [s / "_进度", *map(Path, cfg.get("progress_parents", []))]:
        progress += [str(p) for p in _dirs(parent) if str(p) not in progress]
    out["progress_roots"] = progress
    # Derived folders are only used once they exist: nothing claimed or batch-built yet is not a read error.
    if (s / "_发号机").is_dir():
        out.setdefault("claim_root", str(s / "_发号机"))
    if (s / "SEO-Runs").is_dir():
        out["record_roots"] = list(dict.fromkeys([*cfg.get("record_roots", []), str(s / "SEO-Runs")]))
    if (s / "SEO-Runs" / "_批量建库记录").is_dir():
        out["batch_report_roots"] = list(dict.fromkeys([*cfg.get("batch_report_roots", []),
                                                        str(s / "SEO-Runs" / "_批量建库记录")]))
    if (s / "原始资料").is_dir():
        out.setdefault("raw_roots", [{"path": str(s / "原始资料"), "group": "未分组"}])
    return out


DRIVE_PATH = re.compile(r"^[A-Za-z]:")


def unc(p: Any) -> str:
    """A mapped drive path (K:\\...) as the UNC path it points to (\\\\server\\share\\...).

    Records on the share are written with UNC paths; a drive letter differs per computer and may change.
    Uses compile's canonical_path (drive_mappings / EKB_DRIVE_MAPPINGS, the live mapping, the remembered
    mapping of a disconnected drive) when compile's scripts are importable, else os.path.realpath.
    Anything else is returned unchanged: local disks (junctions are not followed), UNC paths, and drive
    letters that are not mapped at all."""
    text = str(p or "")
    if not DRIVE_PATH.match(text):
        return text
    try:
        from kb_common import canonical_path  # compile-enterprise-knowledge/scripts
        real = str(canonical_path(text))
    except Exception:  # noqa: BLE001 - compile not on sys.path, or any lookup failure: fall back
        try:
            real = os.path.realpath(text)
        except (OSError, ValueError):
            return text
    return real if real.startswith("\\\\") else text


def norm_path(p: Any) -> str:
    return os.path.normcase(os.path.normpath(unc(p))).rstrip("\\/") if p else ""


def unc_config(cfg: dict[str, Any], notices: list[str]) -> dict[str, Any]:
    """Turn mapped drive letters in the folder settings into UNC paths, and say so on the board."""
    out = {**cfg}
    changed: list[str] = []
    unmapped: list[str] = []

    def fix(value: Any) -> Any:
        if not isinstance(value, str) or not DRIVE_PATH.match(value):
            return value
        real = unc(value)
        (changed if real != value else unmapped).append(value)
        return real

    for key in ("share_root", "claim_root"):
        if key in out:
            out[key] = fix(out[key])
    for key in ("progress_roots", "progress_parents", "record_roots", "batch_report_roots"):
        if isinstance(out.get(key), list):
            out[key] = [fix(v) for v in out[key]]
    for key, field in (("groups", "vault_root"), ("raw_roots", "path")):
        if isinstance(out.get(key), list):
            out[key] = [{**g, field: fix(g[field])} if isinstance(g, dict) and field in g else g for g in out[key]]
    if changed:
        notices.append("配置里用了映射盘符（" + "、".join(dict.fromkeys(changed)) + "），已按网络路径（UNC）扫描；"
                       "请把 hub-config 改成 \\\\服务器\\共享目录 写法，盘符在不同电脑上可能不同")
    if unmapped:
        notices.append("配置里的盘符路径（" + "、".join(dict.fromkeys(unmapped)) + "）在本机没有映射到网络路径或连不上，"
                       "只能按盘符扫描，可能与知识库记录对不上；请改成 UNC 写法")
    return out


def load_project_cards(cfg: dict[str, Any], errors: list[str]) -> list[dict[str, Any]]:
    """项目卡.json under each record root (SEO-Runs\\<项目>\\02_初筛记录\\ for new projects,
    SEO-Runs\\<项目>\\ beside old 初筛包). One small file per project, read straight from the folder list."""
    cards = []
    for root in cfg.get("record_roots", []):
        for folder in subfolders(Path(root), "初筛记录", errors):
            for path in (folder / "02_初筛记录" / "项目卡.json", folder / "项目卡.json"):
                card = load_json(path)
                if isinstance(card, dict) and re.match(r"^P-\d{3,4}$", str(card.get("project_id") or "")):
                    cards.append({**card, "_record": str(path.parent)})
                    break
    return cards


def apply_project_cards(rows: list[dict[str, Any]], cfg: dict[str, Any], errors: list[str]) -> int:
    """ADR-0004 #5: a raw folder with a project card has a number and is being built (建库中), whatever
    the client is called in the folder, the batch list or the card. The link is the raw folder path."""
    resolve = group_resolver(cfg)
    cards = load_project_cards(cfg, errors)
    for card in cards:
        pid = str(card["project_id"])
        if any(r["id"] == pid for r in rows):
            continue
        raws = {norm_path(d) for d in card.get("raw_dirs") or []}
        row = next((r for r in rows if not r["id"] and r["raw"] and norm_path(r["raw"]) in raws), None)
        if row is None:
            row = blank_row(str(card.get("company") or pid), "未分组", next(iter(card.get("raw_dirs") or []), ""))
            rows.append(row)
        row.update(id=pid, status="建库中", light="grey", records=[card["_record"]])
        if card.get("company"):  # the name given when the number was claimed; the raw folder stays in 位置
            row["company"] = row["short"] = str(card["company"])
        if card.get("group"):
            row["group"] = resolve(str(card["group"]))
        if card.get("owner"):
            row["owner"] = str(card["owner"])
        row["build_note"] = row["build_note"] or f"已领号（{str(card.get('claimed_at', ''))[:16].replace('T', ' ')}）"
    return len(cards)


def apply_progress_cards(rows: list[dict[str, Any]], cfg: dict[str, Any], errors: list[str] | None = None) -> int:
    """ADR-0004 progress cards (batch-kb writes one per project and computer into <组>\\_进度).
    They are fresher than batch reports, so they win. Published vaults already have their own row."""
    from progress_card import load_cards  # compile-enterprise-knowledge/scripts is on sys.path
    newest: dict[str, dict[str, Any]] = {}
    stall_hours = float(cfg.get("stall_hours", STALL_HOURS))
    now = datetime.now()
    resolve = group_resolver(cfg)
    for root in cfg.get("progress_roots", []):
        if not_created_yet(Path(root)):
            continue
        for card in load_cards(root, errors=errors):
            pid = str(card["project_id"])
            if pid not in newest or str(newest[pid].get("updated_at")) < str(card.get("updated_at")):
                newest[pid] = card

    norm = norm_path

    for pid, card in newest.items():
        if card.get("skipped"):
            continue
        state = str(card.get("status") or "")
        when = str(card.get("updated_at", ""))[:16].replace("T", " ")
        failed = state in FAILED_STATES
        try:
            idle_hours = (now - datetime.fromisoformat(str(card.get("updated_at")))).total_seconds() / 3600
        except (TypeError, ValueError):
            idle_hours = 0.0
        # A run nobody finished (closed the window, gave up) would show 建库中 forever: past stall_hours it is 停滞.
        stalled = not failed and not state.startswith("已发布") and idle_hours > stall_hours
        idle = f"{int(idle_hours // 24)} 天" if idle_hours >= 24 else f"{int(idle_hours)} 小时"
        published = next((r for r in rows if r["id"] == pid and str(r["status"]).startswith("已发布")), None)
        if published is not None:
            # A published vault being updated (new materials, 补完整版) stays visible instead of vanishing.
            if not state.startswith("已发布") and when > (published.get("published") or ""):
                what = "更新停下等人处理" if failed else f"更新停滞（{idle}没动静）" if stalled else "正在更新"
                note = f"{what}：" + "；".join(str(b) for b in (state, card.get("stage"), card.get("need_human") or card.get("note")) if b)
                published["update_note"] = f"{note}（{card.get('host', '')} {when}）"
                published["update_state"] = "failed" if failed else "stalled" if stalled else "running"
                published["issues"].append(published["update_note"])
                if (failed or stalled) and published["light"] == "green":
                    published["light"] = "yellow"
            continue
        raw = norm(str(card.get("raw_dir") or ""))
        row = next((r for r in rows if r["id"] == pid), None) or next(
            (r for r in rows if not r["id"] and raw and norm(r["raw"]) == raw), None)
        if row is None:
            row = blank_row(str(card.get("company") or pid), resolve(str(card.get("group") or "")) or "未分组",
                            str(card.get("raw_dir") or ""))
            rows.append(row)
        outside = state.startswith("已发布")
        if outside:
            row["issues"].append("进度卡说已发布，但扫描范围里找不到这个库：把它所在的分组目录加进 hub-config 的 groups")
        row["id"] = pid
        row["company"] = row["short"] = str(card.get("company") or row["short"])
        if card.get("group"):
            row["group"] = resolve(str(card["group"]))
        if card.get("owner"):
            row["owner"] = str(card["owner"])
        row["status"] = "已发布（未纳入扫描）" if outside else STUCK if failed else STALLED if stalled else "建库中"
        row["light"] = "yellow" if failed or outside or stalled else "grey"
        row["idle"] = idle if stalled else ""
        row["mode"] = str(card.get("mode") or "")
        row["batch"] = str(card.get("batch") or "")
        row["records"] = [card["record"]] if card.get("record") else row.get("records", [])
        bits = [state, card.get("stage"), card.get("problem"), card.get("need_human") or card.get("note")]
        bits[-1] = readable_note(bits[-1])
        row["build_note"] = "；".join(str(b) for b in bits if b) + f"（{card.get('host', '')} {str(card.get('updated_at', ''))[:16].replace('T', ' ')}）"
        row["issues"] = [i for i in row["issues"] if not i.startswith("批量建库")]
        if failed:
            row["issues"].append("批量建库停下来等人处理：" + row["build_note"])
    return len(newest)


def claim_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("claim_root")
    if not root:
        return {}
    from claim_id import project_id, taken_numbers
    nums = taken_numbers(Path(root), missing_ok=False)
    return {"root": root, "taken": len(nums), "highest": project_id(max(nums)) if nums else "",
            "next": project_id(max(nums or {0}) + 1)}


PILES = ("auto", "optimizer", "specialist", "client")


def triage(rows: list[dict[str, Any]], scripts: str,
           followups: dict[str, dict[str, str]] | None = None,
           escalate_days: int = UNBUILT_ESCALATE_DAYS) -> dict[str, list[dict[str, Any]]]:
    """Phase 2: sort every open problem into four piles (one project may sit in several).

    auto        系统自动修   a script can fix it; the board shows the command to copy (dry run / check first)
    optimizer   优化师跟进   the project's owner has to act
    specialist  专员处理     the knowledge-base specialist has to act; tier 1 first
    client      等待客户反馈 nothing to do on our side until the client answers
    """
    piles: dict[str, list[dict[str, Any]]] = {p: [] for p in PILES}
    fu_map = followups or {}
    # One plain command that runs the same in cmd.exe, Windows PowerShell 5.1 and PowerShell 7 (no "cd /d … &&").
    relink = f'python "{Path(scripts) / "kb_relink.py"}"'
    for r in rows:
        found: dict[str, list[tuple[int, str, str]]] = {p: [] for p in PILES}
        opt_subs: list[str] = []
        spec_subs: list[str] = []
        client_handoff = False
        client_handoff_kind = ""
        opt_handoff_cus = 0
        spec_handoff_cus = 0
        vault = r["vault"]
        if r["status"] == "未建库":
            age = r.get("raw_age_days")
            up = (r.get("raw_uploaded") or "")[5:]
            if age is not None and age >= escalate_days:
                when = f"（上传于 {up}）" if up else ""
                found["specialist"].append((2, f"原始资料已放 {age} 天未建库{when}，请跟优化师确认后由专员建库", ""))
                spec_subs.append("unbuilt_overdue")
            else:
                msg = f"原始资料上传于 {up}（{age} 天），待优化师建库" if (up and age is not None) else "只有原始资料，还没建库"
                found["optimizer"].append((2, msg, ""))
                opt_subs.append("unbuilt")
        elif r["status"] == STUCK:
            found["optimizer"].append((1, "建库停下来等人处理：" + (r["build_note"] or "看批量建库报告"), ""))
            opt_subs.append("stuck")
        elif r["status"] == STALLED:
            found["optimizer"].append((2, f"建库停了 {r.get('idle') or ''}没动静，继续做完或说明放弃：{r['build_note']}", ""))
            opt_subs.append("stuck")
        elif r["status"] in ("建库中", "待核实"):
            pass
        elif r["status"] == "已发布（未纳入扫描）":
            found["specialist"].append((2, "进度卡说已发布，但看板没扫到这个库：把它的分组目录加进 hub-config 的 groups", ""))
            spec_subs.append("review")
        else:
            change = r.get("raw_change") or {}
            if any(change.get(k) for k in ("added", "changed", "missing")):
                found["specialist"].append((2, next(i for i in r["issues"] if i.startswith("原始资料有变化"))
                                            + "，要增量更新知识库", ""))
                spec_subs.append("raw_update")
            if r.get("update_state") == "failed":  # a running update needs nobody; failed or stalled ones do
                found["specialist"].append((1, r["update_note"], ""))
                spec_subs.append("raw_update")
            elif r.get("update_state") == "stalled":
                found["specialist"].append((2, r["update_note"], ""))
                spec_subs.append("raw_update")
            if r["broken"] is None:
                found["auto"].append((2, "断链还没体检", f'{relink} --vault "{vault}" --check'))
            elif r["broken"]:
                file_broken = r.get("broken_links")
                wiki_broken = r.get("wiki_broken")
                only_wiki_broken = (
                    file_broken is not None and file_broken == 0
                    and (wiki_broken or 0) > 0
                )
                if only_wiki_broken:
                    cmd = f'{relink} --vault "{vault}" --check'
                    found["auto"].append((1, f"Wiki 断链 {wiki_broken}（原件 0，不能靠 kb_relink 重链原件，先 --check 排查）", cmd))
                else:
                    pkg_args = " ".join(f'--package "{p}"' for p in (r.get("records") or []) if p)
                    cmd = f'{relink} --vault "{vault}" {pkg_args} --dry-run' if pkg_args else f'{relink} --vault "{vault}" --check'
                    if file_broken and wiki_broken:
                        why = f"断链 {r['broken']}（原件 {file_broken} / Wiki {wiki_broken}），先预演重链原件再查 Wiki"
                    else:
                        why = f"断链 {r['broken']}，先预演再修"
                    found["auto"].append((1, why, cmd))
            for issue in r["issues"]:
                if issue.startswith("官网超"):
                    found["auto"].append((3, issue, ""))
                elif issue.startswith("官网抓取不全"):
                    found["auto"].append((2, issue, ""))
                elif issue == "缺少检索索引":
                    found["auto"].append((1, issue, ""))
                elif issue.startswith("整理未处理段") or issue.startswith("项目号重复"):
                    found["specialist"].append((1, issue, ""))
                    spec_subs.append("review")
                elif issue.startswith("未引用有效原文"):
                    found["specialist"].append((2, issue, ""))
                    spec_subs.append("uncited")
            if r["confirm"] == NEW_REPLY:
                found["specialist"].append((1, f"有 {len(r['confirm_replies'])} 份客户回传还没更新进库（先 apply_answers --dry-run 预演）", ""))
                spec_subs.append("review")
            if r["mode"] == "极速版":
                tier = 2 if r["articles"] else 3
                detail = f"{r['unread']} 页未看图" if r["unread"] else "无需看图，待补内部决策页与客户确认页"
                why = f"补全完整版 · {detail}" + (f"（已写 {r['articles']} 篇）" if r["articles"] else "")
                found["specialist"].append((tier, why, ""))
                spec_subs.append("upgrade")
            for tier, why in external_tasks(r.get("external") or {}):
                found["specialist"].append((tier, why, ""))
                spec_subs.append("external")
            if r["owner"] == "未填写":
                found["specialist"].append((3, "负责人没填", ""))
                spec_subs.append("review")
            cus_total = r.get("cus", 0)
            cus_verify = r.get("cus_verify", 0)
            cus_awaiting = r.get("cus_awaiting", 0)
            cus_unsent = r.get("cus_unsent", 0)
            cus_draft = min(cus_unsent, int(r.get("cus_draft") or 0))
            cus_legacy = max(0, cus_total - cus_verify - cus_awaiting - cus_unsent)
            if cus_legacy:
                if r["confirm"] in ("已出页", DONE_REPLY):
                    cus_awaiting += cus_legacy
                else:
                    cus_unsent += cus_legacy
            replied = r["confirm"] == DONE_REPLY  # the client already answered once; merge all leftovers
            last_reply = str(r.get("confirm_last_reply") or "")
            confirm_pages = r.get("confirm_pages") or []
            done_pages = set(r.get("confirm_done_pages") or [])
            active_pages = [p for p in confirm_pages if p not in done_pages] or confirm_pages
            fu = fu_map.get(r["id"] or r["short"])
            fu_pages = fu.get("pages") if fu else None
            if fu_pages:
                fu_covers_unsent = set(active_pages) <= set(fu_pages)
            else:
                # Legacy followup without `pages`: do not swallow a newly added second batch when
                # an earlier batch is already awaiting_reply and a new unsent batch exists.
                fu_covers_unsent = bool(fu) and not (cus_awaiting > 0 and cus_unsent > 0 and len(active_pages) > 1)
            # When the client has already replied and been processed (回传已处理), a round-1 followup
            # logged before/on the reply date with only the original single page must NOT be treated
            # as a sent round-2 follow-up page.
            fu_note = str((fu or {}).get("note") or "")
            fu_at = str((fu or {}).get("at") or "")[:10]
            fu_is_round2_explicit = any(k in fu_note for k in ("追问", "二轮"))
            fu_after_reply = bool(last_reply and fu_at and fu_at > last_reply)
            fu_before_or_on_reply = bool(last_reply and fu_at and fu_at <= last_reply)
            if replied:
                if not fu or (fu_before_or_on_reply and not fu_is_round2_explicit):
                    fu_covers_followup = False
                elif fu_pages:
                    fu_covers_followup = set(active_pages) <= set(fu_pages) and (fu_is_round2_explicit or fu_after_reply)
                elif last_reply or len(confirm_pages) >= 1:
                    fu_covers_followup = fu_is_round2_explicit or fu_after_reply
                else:
                    fu_covers_followup = True
            else:
                fu_covers_followup = fu_covers_unsent

            if replied:
                leftover = cus_verify + cus_awaiting + cus_unsent
                if leftover:
                    if fu_covers_followup:
                        at_md = fu_at[5:] if fu_at else "近期"
                        found["client"].append((2, f"二轮追问已交优化师（{at_md}），{leftover} 个追问等客户回复", ""))
                        client_handoff = True
                        client_handoff_kind = "followup"
                    elif len(confirm_pages) > 1:
                        new_pages = [p for p in active_pages if not fu_pages or p not in set(fu_pages)]
                        latest_p = new_pages[0] if new_pages else active_pages[0]
                        found["optimizer"].append((2, f"二轮追问页已出（{latest_p}，{leftover} 个问题），待发给优化师", ""))
                        opt_subs.append("confirm")
                        opt_handoff_cus = leftover
                    else:
                        reply_md = last_reply[5:] if last_reply else ""
                        prefix = f"已回传（{reply_md}），还剩 {leftover} 个问题未结清" if reply_md else f"客户回传后还剩 {leftover} 个问题未结清"
                        detail_parts = []
                        if cus_verify:
                            detail_parts.append(f"{cus_verify} 待核对")
                        if cus_unsent:
                            detail_parts.append(f"{cus_unsent} 未发")
                        if cus_awaiting:
                            detail_parts.append(f"{cus_awaiting} 待答")
                        detail_str = f"（{' / '.join(detail_parts)}）" if len(detail_parts) > 1 else ""
                        found["specialist"].append((1, f"{prefix}{detail_str}，让 Agent 核对并用 customer-confirmation-webpage 出追问页", ""))
                        spec_subs.append("review")
                        spec_handoff_cus = leftover
                cus_awaiting = 0
                cus_unsent = 0
            elif cus_verify:
                if fu_covers_unsent:
                    total_wait = cus_verify + cus_awaiting + cus_unsent
                    at_md = fu_at[5:] if fu_at else "近期"
                    found["client"].append((2, f"已交优化师（{at_md}），{total_wait} 个问题等客户回复", ""))
                    client_handoff = True
                    cus_awaiting = 0
                    cus_unsent = 0
                else:
                    found["specialist"].append((1, f"客户回传后还剩 {cus_verify} 个问题未结清，让 Agent 核对并用 customer-confirmation-webpage 出追问页", ""))
                    spec_subs.append("review")
                    spec_handoff_cus = cus_verify
            if cus_draft and r["confirm"] != "未出页" and fu_covers_unsent and not replied:
                found["specialist"].append((1, f"另有 {cus_draft} 个新增待问（待汇总）尚未进任何确认页，需核对是否补出或关闭", ""))
                spec_subs.append("review")
                cus_unsent = max(0, cus_unsent - cus_draft)
            if cus_awaiting and cus_unsent and r["confirm"] != "未出页" and fu_covers_unsent:
                at_md = fu_at[5:] if fu_at else "近期"
                found["client"].append((2, f"已交优化师（{at_md}），共 {cus_awaiting + cus_unsent} 个问题等客户回复", ""))
                client_handoff = True
                cus_awaiting = 0
                cus_unsent = 0
            if cus_awaiting:
                found["client"].append((2, f"确认页已发，{cus_awaiting} 个问题等客户回复", ""))
            if cus_unsent:
                # 极速版 skips the confirmation webpage on purpose and is fine for writing: only a reminder
                if r["confirm"] != "未出页":  # a page exists; once handed off to the optimizer, track under client wait
                    new_pages = [p for p in active_pages if not fu_pages or p not in set(fu_pages)]
                    page_reviews = r.get("confirm_page_reviews") or {}
                    if new_pages and page_reviews:
                        unsent_review = (
                            "无法核验" if any(page_reviews.get(p) == "无法核验" for p in new_pages)
                            else "待复核" if any(page_reviews.get(p) == "待复核" for p in new_pages)
                            else "已复核"
                        )
                    else:
                        unsent_review = r.get("confirm_review") or ""
                    if fu_covers_unsent:
                        at_md = fu_at[5:] if fu_at else "近期"
                        found["client"].append((2, f"已交优化师（{at_md}），{cus_unsent} 个问题等客户回复", ""))
                        client_handoff = True
                    elif unsent_review in {"待复核", "无法核验"}:
                        found["specialist"].append((1, f"已生成页面，{cus_unsent} 个待发事项需先复核题目及原件", ""))
                        spec_subs.append("review")
                    else:
                        suffix = f"（{new_pages[-1]}）" if fu and len(new_pages) == 1 else ""
                        found["optimizer"].append((2, f"确认页已出{suffix}（{cus_unsent} 个问题），待发给优化师", ""))
                        opt_subs.append("confirm")
                        opt_handoff_cus = cus_unsent
                elif r["mode"] == "极速版":
                    found["optimizer"].append((3, f"{cus_unsent} 个问题待问客户（极速版暂未出页）", ""))
                    opt_subs.append("express_note")
                else:
                    found["optimizer"].append((2, f"{cus_unsent} 个问题待问客户（未出确认页）", ""))
                    opt_subs.append("confirm")
        opt_rank = {"stuck": 0, "confirm": 1, "unbuilt": 2, "express_note": 3}
        primary_opt_sub = min(opt_subs, key=lambda s: opt_rank.get(s, 9)) if opt_subs else ""
        spec_rank = {"review": 0, "internal_todo": 1, "raw_update": 2, "unbuilt_overdue": 3, "uncited": 4, "upgrade": 5, "external": 6}
        primary_spec_sub = min(spec_subs, key=lambda s: spec_rank.get(s, 9)) if spec_subs else ""
        # Emit dedicated specialist card for internal_todo when published vault has open MAT/ANM/pending_review
        if str(r.get("status") or "").startswith("已发布"):
            mat_n = int(r.get("mat") or 0)
            anm_n = int(r.get("anm") or 0)
            pr = r.get("pending_review") or {}
            pr_total = int(pr.get("total") or 0)
            if mat_n > 0 or anm_n > 0 or pr_total > 0:
                ip_state = r.get("internal_page_state") or "missing"
                state_cn = {"fresh": "决策页最新", "stale": "决策页已过期", "missing": "尚未生成决策页"}.get(ip_state, "尚未生成决策页")
                piles["specialist"].append({
                    "id": r["id"], "short": r["short"], "group": r["group"], "owner": r["owner"],
                    "tier": 1 if ip_state == "stale" else 2,
                    "sub": "internal_todo",
                    "why": f"MAT {mat_n} · ANM {anm_n} · 待审 {pr_total}（{state_cn}）" + "".join(
                        f" · {label} {int(pr.get(key) or 0)}" for key, label in
                        (("awaiting_cus", "等客户"), ("restricted", "受限"), ("reference", "参考稿")) if int(pr.get(key) or 0)),
                    "cmds": [],
                    "mat": mat_n, "anm": anm_n, "pending_review": pr_total,
                    "internal_page_state": ip_state,
                    "internal_page_path": r.get("internal_page_path") or "",
                    "internal_page_generated": r.get("internal_page_generated") or "",
                    "vault": vault,
                })
        for pile, hits in found.items():
            if not hits:
                continue
            item = {
                "id": r["id"], "short": r["short"], "group": r["group"], "owner": r["owner"],
                "tier": min(h[0] for h in hits), "why": "；".join(h[1] for h in hits),
                "cmds": [h[2] for h in hits if h[2]],
            }
            if pile == "optimizer" and primary_opt_sub:
                item["sub"] = primary_opt_sub
                if opt_handoff_cus:
                    item["handoff_cus"] = opt_handoff_cus
                if primary_opt_sub == "unbuilt" and r.get("raw"):
                    item["raw"] = r["raw"]
            elif pile == "specialist":
                if primary_spec_sub:
                    item["sub"] = primary_spec_sub
                if spec_handoff_cus:
                    item["handoff_cus"] = spec_handoff_cus
                    item["handoff_kind"] = "followup"
                if primary_spec_sub == "unbuilt_overdue" and r.get("raw"):
                    item["raw"] = r["raw"]
            elif pile == "client" and client_handoff:
                item["sub"] = "handoff"
                if client_handoff_kind:
                    item["handoff_kind"] = client_handoff_kind
            piles[pile].append(item)
    for items in piles.values():
        items.sort(key=lambda x: (x["tier"], x["group"], x["id"] or "~", x["short"]))
    return piles


FOLLOWUPS_FILE = "followups.json"


def load_followups(out: Path) -> dict[str, dict[str, Any]]:
    """Specialist's lightweight handoff log (<out>/followups.json): {id_or_short: {at, to, note, pages?}}."""
    raw = load_json(out / FOLLOWUPS_FILE, {})
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if isinstance(v, dict) and str(k).strip():
            entry: dict[str, Any] = {
                "at": str(v.get("at") or ""),
                "to": str(v.get("to") or ""),
                "note": str(v.get("note") or ""),
            }
            if isinstance(v.get("pages"), list):
                entry["pages"] = [str(p) for p in v["pages"] if str(p).strip()]
            clean[str(k).strip()] = entry
    return clean


def update_followup(out: Path, key: str, *, to: str = "", note: str = "", at: str = "", clear: bool = False) -> dict[str, dict[str, str]]:
    data = load_followups(out)
    k = key.strip()
    if clear:
        data.pop(k, None)
    else:
        data[k] = {"at": at or datetime.now().strftime("%Y-%m-%d"), "to": to.strip(), "note": note.strip()}
    write_atomic(out / FOLLOWUPS_FILE, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return data


def render(template: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("/*__HUB_DATA__*/null", data)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def scan(cfg: dict[str, Any], out: Path, deep_links: bool = False, group_out: Path | None = None,
         raw_check: str = "top") -> dict[str, Any]:
    import_kb_status(Path(cfg["compile_scripts"]))  # puts compile's scripts on sys.path for unc()
    notices: list[str] = []
    cfg = unc_config(cfg, notices)
    out = Path(unc(out))
    if group_out is not None:
        group_out = Path(unc(group_out))
    if group_out is None:
        cfg_group_out = str(cfg.get("group_out") or "").strip()
        if cfg_group_out:
            p = Path(cfg_group_out)
            group_out = p if p.is_absolute() else (out / p)
        else:
            group_out = out
    kb_status, check_links = import_kb_status(Path(cfg["compile_scripts"]))
    month = datetime.now().strftime("%Y-%m")
    rows, errors = [], []
    if cfg.get("share_root") and not Path(cfg["share_root"]).is_dir():
        errors.append(f"共享盘连不上，统计不完整（{cfg['share_root']}）")
    cfg = expand_config(cfg)
    offline = {}
    resolve = group_resolver(cfg)
    configured = {g["name"] for g in cfg.get("groups", [])}
    for grp in cfg.get("groups", []):
        if not grp.get("vault_root"):  # a group listed only so it gets a board (its folder may not exist yet)
            continue
        root = Path(grp["vault_root"])
        previous = len(errors)
        folders = subfolders(root, grp["name"], errors)
        if len(errors) != previous:
            offline[grp["name"]] = errors[-1]
        for vault in folders:
            if not VAULT_NAME.match(vault.name):
                continue
            try:
                row = scan_vault(vault, grp["name"], kb_status, check_links, month, deep_links, raw_check)
            except Exception as exc:  # one broken vault must not stop the scan
                errors.append(f"{vault.name}: {exc}")
                continue
            # A shared folder holds several groups' vaults: the project card says whose it is.
            card_group = resolve(row.get("card_group") or "")
            if card_group in configured and card_group != row["group"]:
                row["folder_group"], row["group"] = row["group"], card_group
            rows.append(row)
    rows += match_raw(rows, raw_projects(cfg, errors))
    apply_project_cards(rows, cfg, errors)
    reports = apply_batch_reports(rows, cfg, errors)
    cards = apply_progress_cards(rows, cfg, errors)
    for row in rows:
        if row["group"] in offline and not row["vault"]:
            row["issues"].append("分组知识库目录离线，本次无法核实发布状态")
            if row["status"] in ("未建库", "已发布（未纳入扫描）"):
                row["status"] = "待核实"
                row["issues"] = [i for i in row["issues"] if "加进 hub-config" not in i]
    ids: dict[str, list[str]] = {}
    for r in rows:
        if r["id"]:
            ids.setdefault(r["id"], []).append(f"{r['group']}/{r['short']}")
    dupes = {k: v for k, v in ids.items() if len(v) > 1}
    for r in rows:
        if r["id"] in dupes:
            r["issues"].append("项目号重复：" + "、".join(dupes[r["id"]]))
            if r["light"] == "green":
                r["light"] = "yellow"
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    template = TEMPLATE.read_text(encoding="utf-8")
    try:
        claims = claim_summary(cfg)
    except OSError as exc:
        errors.append(f"发号机无法读取（{cfg.get('claim_root')}）：{exc}")
        claims = {}
    followups = load_followups(out)
    base = {"generated": generated, "source": cfg.get("label", ""), "errors": errors, "notices": notices, "dupes": dupes,
            "claims": claims, "index_path": str(out / "hub-index.json"), "followups": followups}
    scripts = cfg["compile_scripts"]
    escalate_days = int(cfg.get("unbuilt_escalate_days") or UNBUILT_ESCALATE_DAYS)
    piles = triage(rows, scripts, followups, escalate_days=escalate_days)
    # Every configured group gets a board, even before its first library, so its members can open it.
    groups = sorted({r["group"] for r in rows} | set(offline) | {g["name"] for g in cfg.get("groups", [])})
    for g in groups:
        if g == "未分组":  # folders nobody has claimed yet only show on the specialist's board
            continue
        sub = [r for r in rows if r["group"] == g]
        sub_base = {**base, "errors": [offline[g]] if g in offline else [], "dupes": {}, "claims": {}}  # the specialist's scan notes stay on the main board
        path = group_out / f"{g}看板.html"
        try:
            write_atomic(path, render(template, {**sub_base, "scope": g, "rows": sub, "piles": triage(sub, scripts, followups, escalate_days=escalate_days)}))
        except OSError as exc:
            errors.append(f"{g}分组看板写入失败（{path}）：{exc}")
    write_atomic(out / "总看板.html", render(template, {**base, "scope": "全部", "rows": rows, "piles": piles}))
    write_atomic(out / "hub-index.json", json.dumps({**base, "rows": rows, "piles": piles}, ensure_ascii=False, indent=2))
    counts = {p: len(v) for p, v in piles.items()}
    return {"rows": len(rows), "groups": groups, "piles": counts, "errors": errors, "notices": notices, "dupes": dupes,
            "batch_reports": len(reports), "progress_cards": cards, "claims": base["claims"],
            "out": str(out), "group_out": str(group_out)}


def intake_feedback(index_path: Path, sources: list[Path], apply: bool = False) -> dict[str, Any]:
    """Classify and route mixed multi-project feedback JSON files by internal schema + projectId (dry-run by default)."""
    import hashlib
    import shutil
    idx = load_json(index_path, {}) or {}
    rows = idx.get("rows") or []
    by_pid = {str(r.get("id") or "").upper(): r for r in rows if r.get("id")}
    known_shorts = {str(r.get("short") or "") for r in rows if r.get("short")}

    files: list[Path] = []
    for src in sources:
        if src.is_dir():
            files.extend(sorted(p for p in src.rglob("*.json") if p.is_file()))
        elif src.is_file():
            files.append(src)

    plan: list[dict[str, Any]] = []
    for fpath in files:
        data = load_json(fpath)
        if not isinstance(data, dict):
            plan.append({"file": str(fpath), "kind": "unknown", "status": "skip", "reason": "不是有效 JSON 对象"})
            continue
        schema = str(data.get("schema") or "")
        pid = str(data.get("projectId") or data.get("project_id") or "").strip().upper()
        if schema.startswith(("customer-review-feedback", "customer-feedback.")) or (pid and "answers" in data):
            row = by_pid.get(pid)
            if not row or not row.get("vault"):
                plan.append({"file": str(fpath), "kind": "customer_feedback", "project_id": pid, "status": "unmatched",
                             "reason": f"hub-index.json 中找不到 {pid or '(无项目号)'} 对应的已发布知识库"})
                continue
            dest = Path(row["vault"]) / FEEDBACK / fpath.name
            plan.append({"file": str(fpath), "kind": "customer_feedback", "project_id": pid, "dest": str(dest), "status": "ready"})
        elif schema.startswith(("internal-review-feedback", "governance-decisions.")) or (pid and any(k in data for k in ("decisions", "approve_docs", "keep_blocks"))):
            row = by_pid.get(pid)
            if not row or not row.get("vault"):
                plan.append({"file": str(fpath), "kind": "internal_decisions", "project_id": pid, "status": "unmatched",
                             "reason": f"hub-index.json 中找不到 {pid or '(无项目号)'} 对应的已发布知识库"})
                continue
            dest = Path(row["vault"]) / INTERNAL_FEEDBACK / fpath.name
            plan.append({"file": str(fpath), "kind": "internal_decisions", "project_id": pid, "dest": str(dest), "status": "ready"})
        elif data.get("batch_id") and isinstance(data.get("projects"), (list, dict)):
            plan.append({"file": str(fpath), "kind": "batch_approval", "batch_id": str(data["batch_id"]), "status": "report_only",
                         "reason": "批量建库勾选审批文件，供 batch_kb.py build --approval 使用"})
        elif data and all((re.match(r"^P-\d+$", k, re.I) or k in known_shorts) and isinstance(v, dict) and ("at" in v or "note" in v)
                          for k, v in data.items()):
            dest = index_path.parent / FOLLOWUPS_FILE
            plan.append({"file": str(fpath), "kind": "followups", "dest": str(dest), "entries": len(data), "status": "ready"})
        else:
            plan.append({"file": str(fpath), "kind": "unknown", "status": "skip", "reason": "无法识别 schema 或项目号"})

    applied = 0
    if apply:
        for item in plan:
            if item.get("status") != "ready":
                continue
            src = Path(item["file"])
            dest = Path(item["dest"])
            if item["kind"] == "followups":
                existing = load_json(dest, {}) or {}
                incoming = load_json(src, {}) or {}
                merged = {**existing, **incoming}
                write_atomic(dest, json.dumps(merged, ensure_ascii=False, indent=2))
                item["status"] = "merged"
                applied += 1
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            s_sha = hashlib.sha256(src.read_bytes()).hexdigest()
            dup_existing = next(
                (p for p in sorted(dest.parent.glob("*.json"))
                 if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == s_sha),
                None,
            )
            if dup_existing is not None:
                item["dest"] = str(dup_existing)
                item["status"] = "already_exists"
                continue
            if dest.is_file():
                dest = dest.with_stem(f"{dest.stem}-{s_sha[:6]}")
                if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == s_sha:
                    item["dest"] = str(dest)
                    item["status"] = "already_exists"
                    continue
                item["dest"] = str(dest)
            shutil.copy2(src, dest)
            item["status"] = "copied"
            applied += 1
    return {"apply": apply, "total": len(plan), "applied": applied, "items": plan}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="Scan read-only and write the dashboards")
    s.add_argument("--config", required=True, help="hub-config.json")
    s.add_argument("--out", required=True, help="Folder for the dashboards")
    s.add_argument("--group-out", help="Folder for the group boards (default: config group_out or --out)")
    s.add_argument("--deep-links", action="store_true", help="Check every link live (slow over SMB)")
    raw = s.add_mutually_exclusive_group()
    raw.add_argument("--no-raw-check", action="store_true", help="Skip comparing raw folders with 初筛清单.csv")
    raw.add_argument("--deep-raw-check", action="store_true",
                     help="Compare every raw file (slow over SMB); default looks at the first level only")
    f = sub.add_parser("followup", help="Record or clear a specialist handoff note in <out>/followups.json")
    f.add_argument("--out", required=True, help="Dashboard folder containing followups.json")
    f.add_argument("--id", required=True, help="Project ID (e.g. P-005) or short name")
    f.add_argument("--to", default="", help="Who was notified (optimizer name)")
    f.add_argument("--note", default="", help="Short handoff note")
    f.add_argument("--at", default="", help="Date YYYY-MM-DD (default: today)")
    f.add_argument("--clear", action="store_true", help="Remove the handoff note for this project")
    i = sub.add_parser("intake", help="Classify and route mixed multi-project feedback JSON files by projectId")
    i.add_argument("--index", required=True, help="Path to hub-index.json")
    i.add_argument("--files", nargs="+", required=True, help="Feedback JSON files or folders to sort")
    i.add_argument("--apply", action="store_true", help="Actually copy/merge files (default is dry-run preview)")
    args = parser.parse_args()
    if args.cmd == "intake":
        res = intake_feedback(Path(args.index), [Path(p) for p in args.files], apply=args.apply)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "followup":
        data = update_followup(Path(args.out), args.id, to=args.to, note=args.note, at=args.at, clear=args.clear)
        print(json.dumps({"file": str(Path(args.out) / FOLLOWUPS_FILE), "count": len(data), "item": data.get(args.id.strip())},
                         ensure_ascii=False, indent=2))
        return 0
    cfg = load_json(Path(args.config))
    if not cfg:
        raise SystemExit(f"读不到配置：{args.config}")
    group_out = Path(args.group_out) if args.group_out else None
    raw_check = "off" if args.no_raw_check else "deep" if args.deep_raw_check else "top"
    print(json.dumps(scan(cfg, Path(args.out), args.deep_links, group_out, raw_check),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
