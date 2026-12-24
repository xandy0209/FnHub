#!/usr/bin/env python3
"""FnHub —— 主题库源元信息解析器

用途：给 index.cgi 的 /api/proxy-json 路由提供 JSON 处理能力。

背景（v1.2.80 起）：
    主题库来源统一使用「自描述」JSON：
        { "_meta": {"name": ..., "desc": ..., "from": ...}, "data": [ ... ] }
    添加库源时前端会拉 `api/proxy-json?url=...` 读取 `_meta`。
    ★ 不再去任何外部清单（旧版曾按 URL 去 FnDesk 官方 theme_list.json 查表，
      v1.2.80 已彻底移除，软件与官方主题库再无关系）。

本脚本的职责（只做透传与解包，不做外部查询）：
    输入：一个远程 URL（可带 ?v=时间戳）
    输出：JSON
        - 远程体本身是对象且含 _meta  → 原样透传
        - 远程体是纯数组（旧格式）     → 输出 {"_meta": null, "data": [...], "url": ...}
                                         （前端提示「未命名库源」，可手工补名称/描述）
        - 其它对象                     → 原样透传
    拉取失败 → 输出 {"success":false,"message":"..."}

用法：
    lib_meta.py <url>
    退出码恒为 0，stdout 恒为一个 JSON 文档。
"""
import json
import ssl
import sys
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FnHub/1.0"

_TIMEOUT = 30


def _ctx():
    """fnOS 宿主可能没有系统 CA 证书，退化为不校验（仅用于拉取公开 JSON）。"""
    try:
        return ssl.create_default_context()
    except Exception:
        return ssl._create_unverified_context()


def http_get(url):
    """返回 bytes；失败抛异常。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,*/*"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT, context=_ctx()) as resp:
        return resp.read()


def strip_cache_bust(url):
    """去掉 ?v=时间戳 之类的缓存击穿参数，只留 ?v= 之前的主路径。"""
    if not url:
        return url
    base = url.split("?", 1)[0]
    return base


def main():
    if len(sys.argv) < 2:
        json.dump({"success": False, "message": "缺少 url 参数"}, sys.stdout, ensure_ascii=False)
        return
    url = sys.argv[1].strip()
    if not url.lower().startswith(("http://", "https://")):
        json.dump({"success": False, "message": "仅支持 http/https"}, sys.stdout, ensure_ascii=False)
        return

    try:
        raw = http_get(url)
    except urllib.error.HTTPError as e:
        json.dump({"success": False, "message": "远程拉取失败：HTTP %s" % e.code},
                  sys.stdout, ensure_ascii=False)
        return
    except Exception as e:
        json.dump({"success": False, "message": "远程拉取失败：%s" % (e.message if hasattr(e, "message") else e)},
                  sys.stdout, ensure_ascii=False)
        return

    text = raw.decode("utf-8", "replace")
    try:
        data = json.loads(text)
    except Exception:
        # 不是合法 JSON —— 原样回传，让前端自己处理
        sys.stdout.write(text)
        return

    # 情况 1：远程体是对象且自带 _meta —— 原样透传
    if isinstance(data, dict) and isinstance(data.get("_meta"), dict):
        sys.stdout.write(json.dumps(data, ensure_ascii=False))
        return

    # 情况 2：远程体是纯数组（不带 _meta 的旧格式）—— 不查任何清单，_meta 置 null
    if isinstance(data, list):
        out = {"_meta": None, "data": data, "url": strip_cache_bust(url)}
        sys.stdout.write(json.dumps(out, ensure_ascii=False))
        return

    # 情况 3：其它对象 —— 原样透传
    sys.stdout.write(json.dumps(data, ensure_ascii=False))


if __name__ == "__main__":
    main()
