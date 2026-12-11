"""关键词扩展：给一个模型名，产出本次复盘要用的检索词与官方源。

两层来源，先确定性、后可选 LLM：
  1. 内置厂商档案（模型 → 公司、创始人、产品、官方号、HF/GitHub 组织）；
  2. 对已知厂商之外的模型，用命名规则做变体，再由 --llm 兜底补人。

产出是一份 plan，后续所有平台采集都读它，保证六个平台用的是同一套词。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

# 每个厂商：
#   names/products/people/domains/hf/github —— 基础检索与官方源
#   accounts —— 各平台账号矩阵（platform -> 账号名或 handle）
#   events   —— 该厂商惯用的发布场合
# 只登记公开、可核实的信息；不确定的 handle 不猜，留待 --handle 补充。
COMPANIES = {
    "moonshot": {
        "names": ["月之暗面", "Moonshot AI", "Moonshot"],
        "products": ["Kimi"],
        "people": ["杨植麟"],
        "domains": ["kimi.com", "moonshot.cn"],
        "hf": ["moonshotai"],
        "github": ["MoonshotAI"],
        "accounts": {
            "x": ["Kimi_Moonshot"],
            "x_projects": ["Kimi_Moonshot"],
            "wechat": ["月之暗面", "Kimi"],
            "bilibili": ["月之暗面"],
            "zhihu": ["月之暗面"],
            "xiaohongshu": ["Kimi"],
        },
        "events": ["Kimi 发布会", "月之暗面 媒体沟通会", "Kimi 开发者大会"],
    },
    "zhipu": {
        "names": ["智谱", "智谱AI", "Zhipu AI", "Z.ai"],
        "products": ["GLM", "ChatGLM", "BigModel"],
        "people": ["张鹏", "唐杰"],
        "domains": ["zhipuai.cn", "bigmodel.cn", "z.ai"],
        "hf": ["THUDM", "zai-org"],
        "github": ["THUDM", "zai-org"],
        "accounts": {
            "x": ["ZhipuAI"],
            "wechat": ["智谱", "智谱AI"],
            "bilibili": ["智谱"],
            "zhihu": ["智谱"],
            "xiaohongshu": ["智谱"],
        },
        "events": ["智谱 发布会", "智谱 开放日", "GLM 技术发布"],
    },
    "deepseek": {
        "names": ["深度求索", "DeepSeek"],
        "products": ["DeepSeek"],
        "people": ["梁文锋"],
        "domains": ["deepseek.com"],
        "hf": ["deepseek-ai"],
        "github": ["deepseek-ai"],
        "accounts": {
            "x": ["deepseek_ai"],
            "wechat": ["DeepSeek", "深度求索"],
            "bilibili": ["DeepSeek"],
            "zhihu": ["DeepSeek"],
            "xiaohongshu": ["DeepSeek"],
        },
        "events": ["DeepSeek 发布", "深度求索 技术分享"],
    },
    "minimax": {
        "names": ["MiniMax", "稀宇科技"],
        "products": ["MiniMax", "海螺", "Hailuo"],
        "people": ["闫俊杰"],
        "domains": ["minimax.io", "hailuoai.com"],
        "hf": ["MiniMaxAI"],
        "github": ["MiniMax-AI"],
        "accounts": {
            "x": ["MiniMax_AI"],
            "wechat": ["MiniMax", "稀宇科技"],
            "bilibili": ["MiniMax"],
            "zhihu": ["MiniMax"],
            "xiaohongshu": ["MiniMax"],
        },
        "events": ["MiniMax 发布会", "MiniMax 技术开放日"],
    },
    "qwen": {
        "names": ["阿里云", "Alibaba Cloud", "通义", "Qwen"],
        "products": ["Qwen", "通义千问"],
        "people": [],
        "domains": ["tongyi.aliyun.com", "qwen.ai"],
        "hf": ["Qwen"],
        "github": ["QwenLM"],
        "accounts": {
            "x": ["Alibaba_Qwen"],
            "wechat": ["通义千问", "阿里云"],
            "bilibili": ["通义千问"],
            "zhihu": ["通义千问"],
            "xiaohongshu": ["通义千问"],
        },
        "events": ["云栖大会", "Qwen 发布", "通义 技术开放日"],
    },
    "bytedance": {
        "names": ["字节跳动", "ByteDance", "Seed"],
        "products": ["豆包", "Doubao", "Seed"],
        "people": [],
        "domains": ["doubao.com", "seed.bytedance.com"],
        "hf": ["ByteDance", "ByteDance-Seed"],
        "github": ["bytedance"],
        "accounts": {
            "x": [],
            "wechat": ["豆包", "字节跳动Seed"],
            "bilibili": ["豆包"],
            "zhihu": ["豆包"],
            "xiaohongshu": ["豆包"],
        },
        "events": ["豆包 发布会", "火山引擎 大会", "Force 大会"],
    },
    "tencent": {
        "names": ["腾讯", "Tencent"],
        "products": ["混元", "Hunyuan", "元宝"],
        "people": [],
        "domains": ["hunyuan.tencent.com", "yuanbao.tencent.com"],
        "hf": ["Tencent"],
        "github": ["Tencent"],
        "accounts": {
            "x": [],
            "wechat": ["腾讯混元", "腾讯"],
            "bilibili": ["腾讯混元"],
            "zhihu": ["腾讯混元"],
            "xiaohongshu": ["腾讯混元"],
        },
        "events": ["腾讯 全球数字生态大会", "混元 发布"],
    },
    "baidu": {
        "names": ["百度", "Baidu"],
        "products": ["文心", "ERNIE", "文心一言"],
        "people": [],
        "domains": ["yiyan.baidu.com", "ernie.baidu.com"],
        "hf": ["baidu"],
        "github": [],
        "accounts": {
            "x": [],
            "wechat": ["百度", "文心"],
            "bilibili": ["文心一言"],
            "zhihu": ["文心一言"],
            "xiaohongshu": ["文心一言"],
        },
        "events": ["百度 AI 开发者大会", "文心 发布"],
    },
    "stepfun": {
        "names": ["阶跃星辰", "StepFun"],
        "products": ["Step", "跃问"],
        "people": ["姜大昕"],
        "domains": ["stepfun.com"],
        "hf": ["stepfun-ai"],
        "github": ["stepfun-ai"],
        "accounts": {"x": [], "wechat": ["阶跃星辰"], "bilibili": ["阶跃星辰"],
                     "zhihu": ["阶跃星辰"], "xiaohongshu": ["阶跃星辰"]},
        "events": ["阶跃星辰 发布会", "WAIC 阶跃星辰"],
    },
    "baichuan": {
        "names": ["百川智能", "Baichuan"],
        "products": ["Baichuan", "百小应"],
        "people": ["王小川"],
        "domains": ["baichuan-ai.com"],
        "hf": ["baichuan-inc"],
        "github": ["baichuan-inc"],
        "accounts": {"x": [], "wechat": ["百川智能"], "bilibili": ["百川智能"],
                     "zhihu": ["百川智能"], "xiaohongshu": ["百川智能"]},
        "events": ["百川智能 发布会"],
    },
    "openai": {
        "names": ["OpenAI"],
        "products": ["GPT", "ChatGPT", "o-series"],
        "people": ["Sam Altman"],
        "domains": ["openai.com"],
        "hf": ["openai"],
        "github": ["openai"],
        "accounts": {
            "x": ["OpenAI", "sama"],
            "wechat": [],
            "bilibili": [],
            "zhihu": [],
            "xiaohongshu": [],
        },
        "events": ["OpenAI DevDay", "OpenAI 发布会", "OpenAI earnings"],
    },
    "anthropic": {
        "names": ["Anthropic"],
        "products": ["Claude"],
        "people": ["Dario Amodei"],
        "domains": ["anthropic.com"],
        "hf": [],
        "github": ["anthropics"],
        "accounts": {"x": ["AnthropicAI", "DarioAmodei"], "wechat": [],
                     "bilibili": [], "zhihu": [], "xiaohongshu": []},
        "events": ["Anthropic Code with Claude", "Claude 发布"],
    },
    "google": {
        "names": ["Google", "Google DeepMind", "DeepMind"],
        "products": ["Gemini", "Veo", "Imagen"],
        "people": ["Demis Hassabis"],
        "domains": ["deepmind.google", "blog.google"],
        "hf": ["google"],
        "github": ["google-deepmind"],
        "accounts": {"x": ["GoogleDeepMind", "GoogleAI", "demishassabis"],
                     "wechat": [], "bilibili": [], "zhihu": [], "xiaohongshu": []},
        "events": ["Google I/O", "Gemini 发布", "Google Cloud Next"],
    },
    "meta": {
        "names": ["Meta", "Meta AI"],
        "products": ["Llama", "Muse"],
        "people": ["Mark Zuckerberg"],
        "domains": ["ai.meta.com"],
        "hf": ["meta-llama"],
        "github": ["meta-llama"],
        "accounts": {"x": ["AIatMeta", "finkd"], "wechat": [],
                     "bilibili": [], "zhihu": [], "xiaohongshu": []},
        "events": ["Meta Connect", "Llama 发布"],
    },
    "xai": {
        "names": ["xAI"],
        "products": ["Grok"],
        "people": ["Elon Musk"],
        "domains": ["x.ai"],
        "hf": [],
        "github": ["xai-org"],
        "accounts": {"x": ["xai", "elonmusk"], "wechat": [],
                     "bilibili": [], "zhihu": [], "xiaohongshu": []},
        "events": ["Grok 发布", "xAI 发布会"],
    },
    "mistral": {
        "names": ["Mistral AI"],
        "products": ["Mistral"],
        "people": ["Arthur Mensch"],
        "domains": ["mistral.ai"],
        "hf": ["mistralai"],
        "github": ["mistralai"],
        "accounts": {"x": ["MistralAI", "arthurmensch"], "wechat": [],
                     "bilibili": [], "zhihu": [], "xiaohongshu": []},
        "events": ["Mistral 发布", "Mistral AI 开放日"],
    },
}

# 通用场合模板：{q} 会被替换成模型名或公司名
EVENT_TEMPLATES = [
    "{q} 发布会", "{q} 媒体沟通会", "{q} 技术开放日", "{q} 开发者大会",
    "{q} 专访", "{q} 采访", "{q} 财报", "{q} 业绩会", "{q} 投资者日",
]

# 行业会议：与模型/公司无关，但常是发布场合
INDUSTRY_EVENTS = ["WAIC", "世界人工智能大会", "云栖大会", "GTC", "Google I/O",
                   "Meta Connect", "OpenAI DevDay", "中国计算机大会"]

# 不在档案里的模型，用这些通用后缀清理，得到可搜索的核心名
NOISE = ("模型", "大模型", "发布", "正式版", "内测", "预览版", "preview", "beta")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def model_variants(model: str) -> list[str]:
    """同一个模型的不同写法，去重保序。"""
    out: list[str] = []

    def add(x: str):
        x = _norm(x)
        if x and x not in out:
            out.append(x)

    add(model)
    add(model.replace(" ", ""))
    add(model.lower())
    # 去掉末尾的 Pro / Max / Turbo 等，得到族名（只是补充，不替换原名）
    fam = re.sub(r"[\s\-_]+(Pro|Max|Turbo|Ultra|Flash|Lite|Mini)\b.*$", "", model, flags=re.I)
    if fam != model:
        add(fam)
    # "Kimi K3.1 Pro" -> "K3.1" 这类短版本号也常被单独引用
    m = re.search(r"\b([A-Z]{1,5}[\s-]?\d+(?:\.\d+)?)\b", model)
    if m and m.group(1) != model:
        add(m.group(1))
    return out


def find_company(model: str) -> tuple[str | None, list[str]]:
    """Return (company key, matched terms) by looking model text against registry."""
    low = model.lower()
    for key, info in COMPANIES.items():
        terms = info["names"] + info["products"]
        if any(t.lower() in low for t in terms):
            return key, terms
        if key in low:
            return key, terms
    return None, []


def build_plan(query: str, *, days: int = 14, since: int | None = None,
               until: int | None = None, extra_keywords: list[str] | None = None,
               company: str | None = None, extra_events: list[str] | None = None,
               extra_handles: list[str] | None = None) -> dict:
    now = int(until or time.time())
    start = int(since) if since else now - days * 86400

    key = company or find_company(query)[0]
    info = COMPANIES.get(key, {}) if key else {}

    model_terms = model_variants(query)
    company_terms = list(info.get("names", []))
    people = list(info.get("people", []))
    products = [p for p in info.get("products", []) if p.lower() not in query.lower()]

    # 平台检索用：模型名 × 公司/人 的组合，避免只搜模型名漏掉公司口径的讨论
    combos: list[str] = []
    for m in model_terms[:2]:
        for c in company_terms[:2]:
            combos.append(f"{c} {m}")
        for p in people[:2]:
            combos.append(f"{p} {m}")

    keywords = {
        "model": model_terms,
        "company": company_terms,
        "people": people,
        "product": products,
        "combo": combos,
    }
    if extra_keywords:
        keywords["extra"] = [_norm(x) for x in extra_keywords if _norm(x)]

    # ---- 账号矩阵：官方主号 / 项目号 / 创始人 / 开发者 / 互动号
    raw_accounts = dict(info.get("accounts") or {})
    accounts: dict[str, list[str]] = {}
    for plat in ("x", "x_projects", "wechat", "bilibili", "zhihu", "xiaohongshu"):
        vals = [a for a in raw_accounts.get(plat, []) if a]
        if vals:
            accounts[plat] = vals
    if extra_handles:
        accounts.setdefault("x", []).extend(
            h.lstrip("@") for h in extra_handles if h.strip())
        accounts["x"] = list(dict.fromkeys(accounts["x"]))

    # ---- 事件：厂商固有场合 + 模型名套模板 + 行业会议 × 主体
    events: list[str] = []
    for e in list(info.get("events") or []):
        if e not in events:
            events.append(e)
    for tpl in EVENT_TEMPLATES:
        e = tpl.format(q=_norm(query))
        if e not in events:
            events.append(e)
    label = (company_terms or [query])[0]
    for ind in INDUSTRY_EVENTS[:6]:
        e = f"{ind} {label}"
        if e not in events:
            events.append(e)
    for e in (extra_events or []):
        if _norm(e) and _norm(e) not in events:
            events.append(_norm(e))

    # ---- 各平台查询：X 用 from: 抓账号，其余用账号名+关键词
    from_handles = accounts.get("x", [])
    platform_q = {
        "x": {
            "from": [f"from:{h}" for h in from_handles],
            "search": list(dict.fromkeys(model_terms + company_terms + events[:8])),
        },
        "wechat": list(dict.fromkeys(accounts.get("wechat", []) + model_terms
                                     + company_terms + events[:4])),
        "bilibili": list(dict.fromkeys(accounts.get("bilibili", []) + model_terms
                                       + company_terms + events[:4])),
        "zhihu": list(dict.fromkeys(accounts.get("zhihu", []) + model_terms
                                    + company_terms + events[:4])),
        "xiaohongshu": list(dict.fromkeys(accounts.get("xiaohongshu", []) + model_terms
                                          + company_terms + events[:4])),
        "reddit": list(dict.fromkeys(model_terms + company_terms + events[:6])),
    }

    official = {
        "domains": info.get("domains", []),
        "hf": info.get("hf", []),
        "github": info.get("github", []),
        "urls": [],
        "homepages": [f"https://{d}" for d in info.get("domains", [])],
    }

    return {
        "query": query,
        "company_key": key,
        "company_name": (info.get("names") or [None])[0] if info else None,
        "generated_at": int(time.time()),
        "window": {"since": start, "until": now,
                   "since_iso": _iso(start), "until_iso": _iso(now)},
        "keywords": keywords,
        "accounts": accounts,
        "events": events,
        "queries": platform_q,
        "official": official,
        "notes": [] if key else ["未匹配到内置厂商档案，仅按命名规则生成变体"],
    }


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def search_terms(plan: dict) -> list[str]:
    """所有要丢给平台搜索的词，去重保序。"""
    out: list[str] = []
    for group in ("model", "company", "people", "product", "combo", "extra"):
        for w in plan["keywords"].get(group, []):
            if w and w not in out:
                out.append(w)
    for w in plan.get("events", [])[:6]:
        if w not in out:
            out.append(w)
    return out


def save(plan: dict, path) -> None:
    from pathlib import Path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")


def load(path) -> dict:
    from pathlib import Path
    return json.loads(Path(path).read_text(encoding="utf-8"))


def plan_markdown(plan: dict) -> str:
    lines = [f"**对象**：{plan['query']}　**厂商**：{plan.get('company_name') or '未识别'}",
             f"**时间窗**：{plan['window']['since_iso']} ~ {plan['window']['until_iso']}", ""]
    rows = [("模型名", "model"), ("公司", "company"), ("创始人/一把手", "people"),
            ("产品线", "product"), ("组合检索", "combo"), ("补充", "extra")]
    for label, key in rows:
        vals = plan["keywords"].get(key, [])
        if vals:
            lines.append(f"- **{label}**：{'、'.join(vals)}")

    acc = plan.get("accounts") or {}
    if acc:
        lines.append("")
        lines.append("**官方账号矩阵**")
        names = {"x": "X 主号", "x_projects": "X 项目/开发者号", "wechat": "公众号",
                 "bilibili": "B站", "zhihu": "知乎", "xiaohongshu": "小红书"}
        for plat, label in names.items():
            if acc.get(plat):
                lines.append(f"- {label}：{'、'.join(acc[plat])}")
        if acc.get("wechat") and not acc.get("x"):
            lines.append("- 注：该厂商无内置 X 账号，可用 `--handle` 补充")

    ev = plan.get("events") or []
    if ev:
        lines.append("")
        lines.append(f"**会议/采访/投资者场合**（{len(ev)} 条，前 8 条用于检索）")
        for e in ev[:8]:
            lines.append(f"- {e}")
        if len(ev) > 8:
            lines.append(f"- … 其余 {len(ev) - 8} 条见 plan.json")

    off = plan["official"]
    lines.append("")
    for label, key in (("官网", "domains"), ("HuggingFace", "hf"), ("GitHub", "github")):
        if off.get(key):
            lines.append(f"- **{label}**：{'、'.join(off[key])}")
    if plan.get("notes"):
        lines += ["", "> " + "；".join(plan["notes"])]
    return "\n".join(lines)
