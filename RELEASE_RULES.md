# 发版规则（老板 2026-12-15 定稿）

## ★★★ Release 页面不得显示任何更新说明（正文用零宽空格占位）

**老板 2026-12-15 明确要求**：GitHub 发行版页面**不显示更新内容详情**，
「以后每个版本都不显示」。
2026-12-15 v1.2.66 发版后老板再次拿截图质问「为什么还是有？」 ——
因为**「正文留空」这条做法本身是错的**，下面是被实测证伪的经过。

### ⛔ 先记住结论：「正文留空」会招来 commit 信息回填

`body` 为**空**（`null` 或 `""`）时，GitHub 会**自动把该 tag 指向的那条 commit
的提交信息回填**，并渲染在原本显示正文的位置（页面上 assets 上方）。

实测（2026-12-15）：
- v1.2.66 `body` 留空 → 页面 HTML 出现
  `<pre class="text-small color-fg-muted ws-pre-wrap">fix(ui): v1.2.66 更新提醒横幅移到顶部标题栏下方…</pre>`
- 同一时段复查 v1.2.65 / v1.2.63 / v1.2.58 —— **全部都有 1 个回填块**
⇒ 这不是某一版的问题，是「留空」这个策略从第一天起就没生效过。

**三种做法对照，务必区分：**

| 做法 | 页面结果 |
|---|---|
| `--notes ""` / `--notes null`（留空） | ❌ GitHub 回填 commit 信息，**中文更新说明照常显示** |
| `--notes '<!-- 本页不展示说明 -->'`（HTML 注释） | ❌ **更糟**：注释被当原文转义，页面直接看到 `&lt;!-- … --&gt;` 一串符号 |
| `--notes $'\u200b'`（零宽空格 U+200B） | ✅ 回填块整块消失，那块彻底空白，**肉眼看不到任何字符** |

### 为什么正文本来就不需要（数据源是分开的）

更新内容有**两条完全独立的数据源**：

| 位置 | 读的是什么 | 来源 |
|---|---|---|
| GitHub Release 页面 | Release 的 `body`（发版时 `--notes` 传入） | `gh release create/edit` |
| 软件内更新弹窗 | `version.json` 的 `changelog` 字段 | `index.cgi` 的 `parse_remote()` |

`app/ui/index.cgi` 第 2311 行：
```python
note = d.get('changelog') or d.get('body') or ''
```
⇒ **只要 `version.json` 里有 `changelog`，GitHub Release 的 `body` 完全不参与**。
⇒ Release 正文用零宽空格占位，软件内弹窗照常显示 changelog，**互不影响**。

### 发版怎么做

```bash
# ✅ 正确：零宽空格占位（U+200B）—— 页面空白、肉眼无字符、不回填 commit
gh release create v1.2.67 --title "v1.2.67" --notes $'\u200b' --latest
gh release edit   v1.2.67 --notes $'\u200b'

# ❌ 错误 1：留空 ⇒ GitHub 回填该 tag 的 commit 信息
gh release create v1.2.67 --notes ""

# ❌ 错误 2：HTML 注释 ⇒ 被转义成原文，页面上看得见 &lt;!-- --&gt;
gh release create v1.2.67 --notes '<!-- 本页不展示更新说明 -->'

# ❌ 错误 3：不要把 changelog 贴进 Release 正文
gh release create v1.2.67 --notes "$(cat changelog.txt)"
```

`version.json` 的 `changelog` 与 `manifest` 的 `changelog=` **照常写**（软件内弹窗要用）。

### 怎么复核「真的没显示」

**不要**用「正文总字符数 = 0」当复核口径 —— **字符数 0 正是触发回填的条件**，
旧口径把最坏情况判成了合格。正确口径是抓页面 HTML 数回填块：

```bash
curl -sL "https://github.com/xandy0209/FnHub/releases/tag/v1.2.67" \
  | grep -c 'class="text-small color-fg-muted ws-pre-wrap"'
# 期望输出 0
```

### ⚠️ 历史版本（已全部清空 + 补零宽占位）

老板 2026-12-15 要求：「v1.2.57 和以前的 Release 正文也一起清掉」。

- **第一轮**（同日）：清空正文，**97 个 Release**，清空前 89 个正文非空
  （共 93390 字符），8 个本来就是空的。
  **备份**：`design_icons/release_notes_backup/`
  · `ALL_releases.json`（97 个 Release 全字段，最保真）
  · `v*.md` 逐个正文（89 个，含 tag / id / 创建时间）
- **第二轮**（同日，v1.2.66 老板截图质问后）：发现留空全部触发 commit 回填，
  于是遍历 `gh release list --limit 200` 的 **104 个 Release**，逐个 `--notes "\u200b"`
  ⇒ **成功 104 / 失败 0**。抽查 v1.2.66 / v1.2.65 / v1.2.63 / v1.2.58 / v1.1.0
  五个页面：回填块 = 0、中文字符数均为 22（只剩页脚固定文案）。
- 两轮都只 PATCH 了 `body` 字段 ⇒ **tag / name / assets 全部完好**。
- 第一轮执行中 v1.2.36 因网络抖动失败一次，重试后成功。

⚠️ 备份在 `design_icons/`（不进 fpk、不入 git）⇒ 若要长期留存请另存。

---

## 其他发版铁律

1. **不得代替老板在 NAS 上执行安装/升级/卸载/启停** —— 只出包 + 发 Release，
   由老板手动更新。
2. **官方飞牛 LOGO 必须零变形**（v1.2.56 老板定稿）。
3. **图标是四处必须同步的同一份资源**：
   `ICON.PNG` / `ICON_256.PNG` / `app/ui/images/icon_64.png` / `app/ui/images/icon_256.png`
   ⇒ 64 两处 MD5 必须一致、256 两处 MD5 必须一致
   （由 `verify/probe_logo_icon.py` 的 A 段钉死）。
4. **只跑与改动相关的探针**，不做全量回归
   （老板 2026-12-15：「修改了啥测试相关的部分功能即可」）。
5. **探针必须做变异测试防假绿** —— 改语义必同步改探针断言。
6. NAS 上「我产生的一切，收尾必须全清」；只删自己造的。
7. **发 Release 必须带 `--notes $'\u200b'`**，发完抓页面核 `pre` 回填块 = 0
   （见本文第一节；`--notes ""` 会导致 commit 信息被回填到页面顶部）。
   **直接用 `python3 verify/_make_release.py <版本号>`** —— 它写死零宽占位，
   并自带「正文闸门」（回查 `body` 不等于 `U+200B` 就 `exit 1`）。
   ⚠️ 这个脚本 2026-12-16 之前写的是 `f.write(vj["changelog"])`，
   **每次发版都在往 Release 正文里塞整段中文更新说明** —— 这才是老板两次质问的根源，已修。
