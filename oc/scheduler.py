"""错峰采集调度器。

原则：不追求"一个平台跑完再跑下一个"，而是把各平台的小批量任务打散到时间轴上，
任何时刻同一站点最多只有一个请求在飞，且遵守每站的最小间隔与每小时上限。

状态落在 data/harvest_state.json，中断后可续跑。
"""
from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

# 每站策略：min_gap 两次任务最小间隔（秒），hourly 每小时最多任务数，
# quota 单任务抓多少条，cost 粗略耗时估计（秒），用于排序
POLICIES: dict[str, dict] = {
    "official":    {"min_gap": 0,    "hourly": 6,  "quota": 12, "cost": 15},
    "hn":          {"min_gap": 5,    "hourly": 8,  "quota": 8,  "cost": 20},
    "reddit":      {"min_gap": 8,    "hourly": 6,  "quota": 10, "cost": 25},
    "youtube":     {"min_gap": 10,   "hourly": 4,  "quota": 3,  "cost": 60},
    "x":           {"min_gap": 20,   "hourly": 3,  "quota": 6,  "cost": 60},
    "bilibili":    {"min_gap": 15,   "hourly": 4,  "quota": 15, "cost": 120},
    "weibo":       {"min_gap": 30,   "hourly": 2,  "quota": 10, "cost": 30},
    "douyin":      {"min_gap": 30,   "hourly": 2,  "quota": 3,  "cost": 45},
    "zhihu":       {"min_gap": 60,   "hourly": 1,  "quota": 15, "cost": 120},
    "wechat":      {"min_gap": 120,  "hourly": 1,  "quota": 1,  "cost": 30},
    "xiaohongshu": {"min_gap": 1800, "hourly": 1,  "quota": 12, "cost": 180},
}

# 被验证页/风险页拦过之后，该站冷却多久（秒）
BLOCK_COOLDOWN = 1800


@dataclass
class Job:
    platform: str
    terms: list[str]
    done: bool = False
    attempts: int = 0


@dataclass
class State:
    path: Path
    last_run: dict[str, float] = field(default_factory=dict)   # 平台 -> 上次任务时间
    hour_log: dict[str, list[float]] = field(default_factory=dict)
    blocked: dict[str, float] = field(default_factory=dict)    # 平台 -> 解禁时间
    jobs: list[dict] = field(default_factory=list)

    def load(self) -> "State":
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return self
            self.last_run = raw.get("last_run", {})
            self.hour_log = raw.get("hour_log", {})
            self.blocked = raw.get("blocked", {})
            self.jobs = raw.get("jobs", [])
        return self

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "last_run": self.last_run, "hour_log": self.hour_log,
            "blocked": self.blocked, "jobs": self.jobs,
        }, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---------------------------------------------------------------- 判断
    def _recent_hour(self, platform: str) -> list[float]:
        cutoff = time.time() - 3600
        return [t for t in self.hour_log.get(platform, []) if t > cutoff]

    def can_run(self, platform: str, now: float | None = None) -> tuple[bool, str]:
        now = now or time.time()
        pol = POLICIES.get(platform)
        if not pol:
            return False, "无策略"
        if now < self.blocked.get(platform, 0):
            left = int(self.blocked[platform] - now)
            return False, f"冷却中，还差 {left // 60} 分"
        last = self.last_run.get(platform, 0)
        if now - last < pol["min_gap"]:
            left = int(pol["min_gap"] - (now - last))
            return False, f"间隔不足，还差 {left} 秒"
        if len(self._recent_hour(platform)) >= pol["hourly"]:
            return False, "本小时配额已满"
        return True, ""

    def mark(self, platform: str, *, ok: bool) -> None:
        now = time.time()
        self.last_run[platform] = now
        self.hour_log.setdefault(platform, []).append(now)
        self.hour_log[platform] = self._recent_hour(platform)
        if not ok:
            self.blocked[platform] = now + BLOCK_COOLDOWN


def next_ready(state: "State", jobs: list["Job"]) -> tuple["Job | None", float]:
    """返回 (现在可跑的任务, 0) 或 (None, 距离最近一个任务解禁的秒数)。"""
    now = time.time()
    soonest = None
    for job in jobs:
        if job.done:
            continue
        ok, _ = state.can_run(job.platform, now)
        if ok:
            return job, 0.0
        pol = POLICIES[job.platform]
        ready_at = max(state.last_run.get(job.platform, 0) + pol["min_gap"],
                       state.blocked.get(job.platform, 0))
        # 本小时配额满了就等下一个整点窗口
        if len(state._recent_hour(job.platform)) >= pol["hourly"]:
            recent = state.hour_log.get(job.platform) or [now]
            ready_at = max(ready_at, min(recent) + 3600)
        soonest = ready_at if soonest is None else min(soonest, ready_at)
    return None, max(1.0, (soonest or now) - now)


def build_jobs(platforms: list[str], terms: list[str], *, per_job: int = 3) -> list[Job]:
    jobs: list[Job] = []
    for p in platforms:
        if p not in POLICIES:
            continue
        for i in range(0, max(1, len(terms)), per_job):
            jobs.append(Job(platform=p, terms=terms[i:i + per_job]))
    return jobs


def order(jobs: list[Job]) -> list[Job]:
    """便宜的、风控松的排前面；同优先级内随机，避免每次顺序一致。"""
    return sorted(jobs, key=lambda j: (POLICIES[j.platform]["cost"],
                                       random.random()))
