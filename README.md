# opinion-collect

把一次模型/产品发布在**十个平台**上引发的公开讨论采下来，统一成同一套结构，
**一级评论和二级（及更深）回复都落到 `depth` 字段**；同时采集官方物料，供后续做舆论分析。

覆盖：小红书、B站、知乎、微博、微信公众号、抖音、YouTube、X、Reddit、Hacker News，外加官方物料（HuggingFace / GitHub / 官网）。

> 只取公开可见内容；不绕过登录、不破解签名。请自行确认目标平台条款与本地法规。

---

## 每个平台怎么接

| 平台 | 采集方式 | 需要登录 | 层级 |
|---|---|---|---|
| 小红书 | 浏览器 DOM（扫码登录一次） | 是 | 一级（笔记页评论） |
| B站 | 页面上下文调公开接口 | 建议 | **一级 + 二级 + 更多** |
| 知乎 | 页面上下文调接口 | 是 | **一级 + 二级** |
| 微博 | 页面上下文 + 热搜接口 | 搜索需要 | 主帖 |
| 微信公众号 | 直接抓文章页 | 否（留言需要） | 正文；留言受限 |
| 抖音 | 热榜接口 + 浏览器 DOM | 搜索需要 | 主帖 / 平铺评论 |
| YouTube | yt-dlp + youtube-comment-downloader | 否 | **一级 + 二级** |
| X | 浏览器 DOM（复用 Chrome 登录态） | 是 | 主帖 + 一级回复 |
| Reddit | 公开归档 api.pullpush.io | 否 | **一级 + 二级 + 更多** |
| Hacker News | Algolia 官方接口 | 否 | **完整评论树** |
| 官方物料 | HF / GitHub / 官网公开接口 | 否 | — |

---

## 安装

```bash
git clone <this repo> opinion-collect
cd opinion-collect
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium      # 浏览器类平台需要
python3 -m pip install yt-dlp youtube-comment-downloader   # YouTube 需要
```

macOS 如遇 `CERTIFICATE_VERIFY_FAILED`，装 `certifi` 或确保 `/etc/ssl/cert.pem` 存在即可。

---

## 快速开始

```bash
# 1) 关键词蓝图：给模型名，扩展检索词 + 账号矩阵 + 会议场合
python3 opinion_collect.py plan "Kimi K3" --days 21

# 2) 错峰采集（推荐）：各平台任务打散到时间轴，不互相空等
python3 opinion_collect.py harvest --plan --minutes 45 --from-chrome --parallel 3

# 3) 热搜/热榜
python3 opinion_collect.py hot --platform weibo,x,douyin

# 4) 合并 + 审计 + 导出
python3 opinion_collect.py normalize
python3 opinion_collect.py audit
python3 opinion_collect.py export
```

单独采某个平台：

```bash
python3 opinion_collect.py collect bilibili --plan --from-chrome
python3 opinion_collect.py collect x --from-chrome --with-replies
python3 opinion_collect.py collect hn --plan
python3 opinion_collect.py collect youtube --query "Kimi K3"
python3 opinion_collect.py collect wechat --url "https://mp.weixin.qq.com/s/xxxx"
```

---

## 登录一次，长期复用

需要登录的平台都走「人工登录一次 + 持久化 profile」，之后不再反复登录：

```bash
python3 opinion_collect.py login xiaohongshu --profile .profiles/xiaohongshu
python3 opinion_collect.py login zhihu       --profile .profiles/zhihu
python3 opinion_collect.py login weibo       --profile .profiles/weibo
python3 opinion_collect.py login douyin      --profile .profiles/douyin
```

登录窗口会一直等到**真的登录成功**才关闭（调用各站 `me` 接口验证，不是看 cookie 在不在）。
游客也会被下发 `web_session`，只看 cookie 会误判——这是踩过的坑。

X 还可以直接复用本机 Chrome：

```bash
python3 opinion_collect.py collect x --from-chrome
python3 opinion_collect.py collect x --cdp http://127.0.0.1:9222
```

- 小红书**必须**用 profile：它把会话绑设备，把别处的 cookie 注进来会被判「设备登录超限」。
- Chrome 158 起，默认配置目录不允许开调试端口；复制出来的配置会因 app-bound 加密丢 cookie。

---

## 错峰采集

不按「跑完一个平台再跑下一个」。`harvest` 把任务打散，**不同平台并行、同一平台串行**，
并遵守每站的最小间隔与每小时上限：

```bash
python3 opinion_collect.py harvest --plan --minutes 60 --parallel 3 --from-chrome
python3 opinion_collect.py harvest --plan --dry-run      # 只看排程
```

| 平台 | 最小间隔 | 每小时上限 | 单次条数 |
|---|---:|---:|---:|
| official / hn / reddit | 0–8s | 6–8 | 8–12 |
| youtube | 10s | 4 | 3 |
| bilibili / x | 15–20s | 3–4 | 3–6 |
| weibo / douyin | 30s | 2 | 3–10 |
| zhihu | 60s | 1 | 4 |
| wechat | 120s | 1 | 1 |
| xiaohongshu | **1800s** | 1 | 3 |

- 被验证页/风险页拦一次，该站冷却 30 分钟；
- 没有可执行任务时，精确等到下一个解禁时刻，不做固定轮询；
- 进度写在 `data/harvest_state.json`，中断可续跑；
- 结果按 `id` 合并，多个任务不互相覆盖。

---

## 输出的统一字段

```
platform  kind(post|comment)  id  root_id  parent_id  relation(root|reply|quote)
text  author  time  like  url  collected_at  source  depth  extra{}
```

`depth`：0 主帖，1 一级评论，2 二级回复，≥3 更深，**-1 表示父节点缺失**（不冒充一级评论）。

产物：

- `data/raw/<platform>.jsonl` —— 各源统一结构
- `data/unified.jsonl` —— 合并并算好层级
- `data/audit.json` —— 主帖 / 一级 / 二级 / 未解析 / 覆盖率
- `data/report.md` + `data/bundle.json` —— 人读报告与机读汇总
- `data/hot/<platform>.jsonl` —— 热搜/热榜

---

## 已知限制

- **X 二级回复**：详情页把回复平铺渲染，DOM 无嵌套、接口也不下发 `in_reply_to`，只能建一级，
  记录标 `depth_confidence: low`，不做启发式猜测。
- **小红书评论**：默认只搜笔记不开详情页（打不开的页面反复去开只会加重风控），
  需要评论时显式加 `--with-comments`。
- **公众号发现**：搜狗微信搜索接口目前**返回 HTTP 200 + 空响应**（`Content-Type: text/plain`,
  `Content-Length: 0`），裸请求、带 cookie、带 Referer、真实浏览器内请求都一样；
  其首页仍可访问（68 KB），说明是搜索接口被服务端关闭，不是本地网络问题。
  MediaCrawler 本身**没有微信模块**（`media_platform` 只有 xhs/douyin/kuaishou/tieba/weibo/zhihu），
  所以复用它也拿不到微信。

  可用的两条路：
  1. `--discover`：抓「今日热榜」的微信 24 小时热文榜，能拿到 30 条真实文章链接（已验证可抓正文）；
  2. `--url` / `--url-file`：直接给文章链接，最可靠。

  `--sogou` 仍保留实现，若搜狗恢复可直接用。
- **公众号留言**：只有开启留言的文章才有，且需登录态；取不到记 `error:ret-3:no session`，不写 0。
- **抖音搜索**需要登录；热榜不需要。
- **微博搜索**需要登录；热搜不需要。
- **时间近似**：X 的相对时间（`9h` / `Dec 2`）是近似值，记录带 `time_approx`。
- **平台改版**：DOM 与接口随时会变（X 就改过一次），选择器失效时要跟着改。

---

## 反检测与合规

详细清单见 [ANTI-DETECTION.md](ANTI-DETECTION.md)，包含 18 项实测触发过的特征与处理方式，
以及 5 项无法消除的残余风险（TLS 指纹、设备指纹、IP 信誉、账号行为模型、平台改版）。

要点：UA 跟随真实 Chrome 版本、补齐浏览器请求头、间隔随机抖动、单会话串行、
一次登录长期复用、被拦即停不重试。

- 仓库不含任何 API key、cookie 或采集数据（`.gitignore` 已排除 `data/`、`.profiles/`）。
- 工具只读取本机浏览器已有的登录态，不索取账号密码。
- 报告里的用户原话请脱敏后再对外。

---

## 测试

```bash
python3 -m unittest discover -s tests -v     # 33 项
```

## 许可

MIT
