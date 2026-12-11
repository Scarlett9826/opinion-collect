# opinion-collect

一个命令行工具：把一次模型/产品发布在六个平台上引发的公开讨论采下来，统一成同一套结构，
**一级评论和二级（及更深）回复都落到 `depth` 字段**；同时采集官方物料，供后续做舆论分析。

覆盖：小红书、B站、知乎、微信公众号、X、Reddit，外加官方物料（HuggingFace / GitHub / 官网）。

> 只取公开可见内容；不绕过访问控制，不请求账号密码。请自行确认目标平台条款与本地法规。

---

## 它解决什么

做竞品发布复盘时，常见三个坑：只看到通稿看不到评论区、只有一级评论没有楼层、各平台各搜各的。
这个工具的处理方式是：

1. **统一 schema**：六个平台的记录长得一样，`depth` 直接给到层级；
2. **父子关系不丢**：父节点缺失记 `depth=-1`（不冒充一级评论），审计里单列"未解析"；
3. **关键词蓝图**：给一个模型名，自动扩展出公司、创始人、产品、账号矩阵、会议场合；
4. **官方物料并采**：模型卡、release notes、官网页面，和舆论数据放同一时间轴；
5. **失败不静默**：抓不到就写明确原因，不写成"0 条"。

---

## 安装

```bash
git clone <this repo> opinion-collect
cd opinion-collect
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium   # 首次需要；X/公众号走浏览器时需要
```

macOS 上如遇到 `CERTIFICATE_VERIFY_FAILED`，装 `certifi` 或确保 `/etc/ssl/cert.pem` 存在即可，
代码会自动优先使用 certifi。

---

## 快速开始

```bash
# 1) 关键词蓝图：给模型名，扩展检索词 + 账号矩阵 + 会议场合
python3 opinion_collect.py plan "Kimi K3" --days 21

# 2) 各源采集
python3 opinion_collect.py collect official            # HuggingFace / GitHub / 官网
python3 opinion_collect.py collect x --from-chrome     # 复用本机 Chrome 的登录态
python3 opinion_collect.py collect wechat --url "https://mp.weixin.qq.com/s/xxxx"
python3 opinion_collect.py collect reddit --plan data/plan.json

# 3) 合并 + 审计 + 导出
python3 opinion_collect.py normalize
python3 opinion_collect.py audit
python3 opinion_collect.py export      # 产出 report.md 与 bundle.json
python3 opinion_collect.py status      # 一眼看哪个源还没就绪
```

一条命令跑完（任一步失败不中断其它源）：

```bash
python3 opinion_collect.py run "Kimi K3" --days 30 \
    --playbook /path/to/crawler-playbook \
    --url "https://mp.weixin.qq.com/s/xxxx"
```

---

## 各平台怎么接

| 平台 | 方式 | 说明 |
|---|---|---|
| 小红书 / B站 / 知乎 | `import --playbook <path>` | 复用 [crawler-playbook](https://github.com/Scarlett9826/crawler-playbook) 里已跑通的 MediaCrawler 产物，本工具只做结构归一 |
| 微信公众号 | `collect wechat --url ...` | 给链接即可；搜狗检索对本机常返回空，工具不硬闯检索 |
| X | `collect x --from-chrome` | 从本机 Chrome 解密登录态；也可 `--cookie` 或 `login x` |
| Reddit | `collect reddit` | 走公开归档 `api.pullpush.io`（Reddit 官方 JSON 对非浏览器常返回 403） |
| 官方物料 | `collect official` | HF 模型卡、GitHub release、官网正文，均无需登录 |

### X 的三种登录方式

```bash
# A. 直接复用本机 Chrome 已登录的会话（macOS，Keychain 解密，不打印 cookie）
python3 opinion_collect.py collect x --from-chrome

# B. 接管带调试端口的 Chrome（最接近真人浏览）
python3 opinion_collect.py collect x --cdp http://127.0.0.1:9222

# C. 在独立 profile 里登录一次，长期复用
python3 opinion_collect.py login x --profile .profiles/x
```

注意 Chrome 136+ 的两条限制：默认配置目录不允许开调试端口（须 `--user-data-dir`）；
复制出来的配置因 app-bound 加密会丢失 cookie。

---

## 输出

- `data/plan.json` —— 检索蓝图（关键词、账号矩阵、会议场合、各平台查询）
- `data/raw/<platform>.jsonl` —— 各源原始记录（统一 schema）
- `data/unified.jsonl` —— 合并并按父子关系算好 `depth` 的全量
- `data/audit.json` —— 各平台主帖 / 一级 / 二级 / 未解析 / 覆盖率
- `data/report.md` + `data/bundle.json` —— 人读报告与机读汇总

统一字段：

```
platform  kind(post|comment)  id  root_id  parent_id  relation(root|reply|quote)
text  author  time  like  url  collected_at  source  depth  extra{}
```

`depth`：0 主帖，1 一级评论，2 二级回复，≥3 更深，**-1 表示父节点缺失**。

---

## 当前验证状态

| 平台 | 状态 |
|---|---|
| 小红书 / B站 / 知乎 | 真实数据验证，含二级及更深回复 |
| X | 真实数据验证：账号页与搜索页主帖 + 详情页一级回复；**二级回复不可得**（见下） |
| 微信公众号 | 真实文章验证，正文 6,908 字；留言需登录态 |
| Reddit | 实时验证，含二级 |
| 官方物料 | 实时验证（HF 模型卡 / GitHub release / 官网） |

33 个单元测试：

```bash
python3 -m unittest discover -s tests -v
```

---

## 已知限制

- **X 二级回复**：详情页把回复平铺渲染，DOM 无嵌套，接口也不再下发 `in_reply_to`，
  因此只能建一级评论，记录标 `depth_confidence: low`，不做启发式猜测。
- **小红书/B站/知乎**：依赖 crawler-playbook 的 MediaCrawler 产物。上游 MediaCrawler 已停止维护，
  需自备可用副本；本工具不内置该代码。
- **微信留言**：只有开启留言的文章才有，且只展示"精选留言"；接口需登录态，取不到记
  `error:ret-3:no session`，不写成 0 条。
- **Reddit**：归档滞后于实时，新帖可能还没有评论；单次返回上限 100。
- **时间近似**：X 的相对时间（`9h` / `Dec 2`）是近似值，记录带 `time_approx`。

---

## 隐私与合规

- 仓库不含任何 API key、cookie、登录态或采集数据；`.gitignore` 已排除 `data/`、`.profiles/`。
- 工具只读取本机浏览器已有的登录态（`--from-chrome`），不索取账号密码。
- 报告里的用户原话请脱敏后再对外；不要把原始用户数据提交进任何仓库。
- 请遵守目标平台的用户协议与 robots 约定，控制频率，不用于骚扰或画像。

---

## 路线图

- [ ] 分析层：主题编码、立场标注、一页纸简报与完整报告（框架见 `ANALYSIS-FRAMEWORK.md`）
- [ ] 小红书楼中楼在缺少原生父 id 时的补充定位
- [ ] X 详情页在接口恢复后自动接上二级回复

## 许可

MIT
