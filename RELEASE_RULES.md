# 发版规则（老板 2026-12-15 定稿）

## ★★★ Release 页面正文一律留空

**老板 2026-12-15 明确要求**：GitHub 发行版页面**不显示更新内容详情**，
「以后每个版本都不显示」。

### 为什么可以留空（已实测，不是猜的）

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
⇒ Release 正文留空，软件内弹窗照常显示 changelog，**互不影响**。

### 发版怎么做

```bash
# ✅ 正确：正文留空
gh release create v1.2.58 --title "v1.2.58" --notes "" --latest
gh release edit v1.2.58 --notes ""

# ❌ 错误：不要把 changelog 贴进 Release 正文
gh release create v1.2.58 --notes "$(cat changelog.txt)"
```

`version.json` 的 `changelog` 与 `manifest` 的 `changelog=` **照常写**（软件内弹窗要用）。

### ⚠️ 历史版本（已全部清空）

老板 2026-12-15 追加要求：「v1.2.57 和以前的 Release 正文也一起清掉」。
已于同日执行完毕 —— **97 个 Release，正文全部清空**：

- 清空前有 89 个正文非空（共 93390 字符），8 个本来就是空的
- **备份**：`design_icons/release_notes_backup/`
  · `ALL_releases.json`（97 个 Release 全字段，最保真）
  · `v*.md` 逐个正文（89 个，含 tag / id / 创建时间）
- 只 PATCH 了 `body` 字段 ⇒ **tag / name / assets 全部完好**（97 个资产都在）
- 执行中 v1.2.36 因网络抖动失败一次，重试后成功；全量复核确认正文总字符 = 0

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
