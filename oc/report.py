"""把统一后的数据导出成可直接用于复盘的产物。

输出两样：
  report.md   —— 人读：概览、官方物料时间线、各平台头部内容、层级统计、缺口
  bundle.json —— 机读：按平台分组的记录与统计，便于二次加工
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .core import PLATFORMS, audit, audit_markdown, read_jsonl


def _dt(ts) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def _short(s: str, n: int = 60) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s[:n] + ("…" if len(s) > n else "")


def build(rows: list[dict], plan: dict | None = None) -> tuple[str, dict]:
    stats = audit(rows)
    by_platform: dict[str, list[dict]] = {p: [] for p in PLATFORMS}
    for r in rows:
        by_platform.setdefault(r["platform"], []).append(r)

    lines: list[str] = []
    title = (plan or {}).get("query") or "舆论与官方物料采集"
    lines.append(f"# {title} · 采集结果")
    lines.append("")
    if plan:
        w = plan.get("window", {})
        lines.append(f"- 厂商：{plan.get('company_name') or '未识别'}")
        lines.append(f"- 时间窗：{w.get('since_iso')} ~ {w.get('until_iso')}")
    lines.append(f"- 生成时间：{_dt(datetime.now(timezone.utc).timestamp())}")
    lines.append(f"- 记录总数：{len(rows)}")
    lines.append("")

    # ---- 官方物料
    off = sorted([r for r in by_platform.get("official", [])
                  if r["kind"] == "post" and r.get("time")], key=lambda x: -(x["time"] or 0))
    lines.append("## 官方物料")
    lines.append("")
    if off:
        lines.append("| 日期 | 子源 | 标题 | 正文 | 链接 |")
        lines.append("|---|---|---|---:|---|")
        for r in off[:30]:
            lines.append(
                f"| {_dt(r.get('time'))} | {r['extra'].get('subsource', '')} "
                f"| {_short(r['extra'].get('title') or r['id'], 46)} "
                f"| {len(r['text'])} | [原页]({r['url']}) |")
    else:
        lines.append("未采到官方物料。")
    lines.append("")

    # ---- 各平台头部内容
    lines.append("## 各平台头部内容（按互动量）")
    lines.append("")
    for p in PLATFORMS:
        if p == "official":
            continue
        posts = [r for r in by_platform.get(p, []) if r["kind"] == "post"]
        if not posts:
            continue
        posts.sort(key=lambda x: -(x.get("like") or 0))
        lines.append(f"**{p}**（{len(posts)} 条主帖）")
        lines.append("")
        for r in posts[:5]:
            t = r["extra"].get("title") or _short(r["text"], 52)
            lines.append(f"- {_dt(r.get('time'))} ｜ {_short(t, 52)} ｜ ♥{r.get('like') or 0} ｜ {r['url']}")
        lines.append("")

    # ---- 层级统计
    lines.append("## 评论层级与覆盖率")
    lines.append("")
    lines.append(audit_markdown(stats))
    lines.append("")

    # ---- 缺口
    lines.append("## 缺口")
    lines.append("")
    gaps = []
    for p in PLATFORMS:
        v = stats.get(p, {})
        if not v.get("posts"):
            gaps.append(f"- {p}：没有采到任何主帖")
        elif p not in ("official", "wechat") and not v.get("has_level2"):
            gaps.append(f"- {p}：有主帖但无二级评论，楼层结构不足")
    for p, rs in by_platform.items():
        for r in rs:
            st = r["extra"].get("comments_status")
            if st and st.startswith("error"):
                gaps.append(f"- wechat 留言：{st}（需登录态）")
                break
    lines.extend(gaps or ["- 无"])
    lines.append("")

    bundle = {
        "title": title,
        "generated_at": int(datetime.now(timezone.utc).timestamp()),
        "window": (plan or {}).get("window"),
        "stats": stats,
        "counts": {p: len(v) for p, v in by_platform.items()},
    }
    return "\n".join(lines), bundle


def write(data: Path, rows: list[dict], plan: dict | None = None) -> tuple[Path, Path]:
    md, bundle = build(rows, plan)
    md_path = data / "report.md"
    js_path = data / "bundle.json"
    md_path.write_text(md, encoding="utf-8")
    js_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path, js_path


def load_plan(data: Path) -> dict | None:
    p = data / "plan.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def read_unified(data: Path) -> list[dict]:
    return read_jsonl(data / "unified.jsonl")
