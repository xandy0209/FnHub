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

### ⚠️ 历史版本

老板本次只要求以后不显示。历史 Release（v1.2.57 及以前）的正文
**保持原样未清** —— 如需一并清空，老板明确说了再动。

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
