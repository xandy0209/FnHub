#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""列 NAS 上某个目录的内容（只读）。

为什么需要
----------
`nas_fetch_api.py --fetch <path>` 只能取**文件**（走 file.download），
列目录拿不到 uri ⇒ 直接调 fnOS 的 `dir.list` RPC。

⚠️ 只读、不改 NAS 上任何东西。

用法
----
    python3 verify/nas_ls.py /vol1/@appshare/fnstyle/deskdata/docker_desktop
    python3 verify/nas_ls.py --json /vol1/@appshare/fnstyle/deskdata
"""
from __future__ import print_function

import argparse
import json
import os
import ssl
import subprocess
import sys
import urllib.request

DEFAULT_HOST = 'mynas.dpdns.org'
DEFAULT_PORT = 5443
DEFAULT_PROFILE = 'home'


def get_token(profile):
    for service in ('fnos-cli.session', 'trim-cli.session'):
        out = subprocess.run(
            ['security', 'find-generic-password', '-s', service,
             '-a', 'profile:%s' % profile, '-w'],
            capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            sess = json.loads(out.stdout.strip())
            if sess.get('accessToken'):
                return sess.get('accessToken')
    sys.exit('[nas_ls] keychain 里没有 profile:%s 的 session' % profile)


def make_opener():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx))


def rpc(opener, host, port, token, req, extra=None, timeout=30):
    payload = {'req': req, 'reqid': 'fnosrelay00000001'}
    if extra:
        payload.update(extra)
    r = urllib.request.Request(
        'https://%s:%d/ogh/ac/w' % (host, port),
        data=json.dumps(payload).encode(), method='POST')
    r.add_header('authorization', 'Bearer %s' % token)
    r.add_header('Content-Type', 'application/json')
    with opener.open(r, timeout=timeout) as resp:
        body = json.loads(resp.read().decode('utf-8', 'replace'))
    return body[0] if isinstance(body, list) else body


def main():
    ap = argparse.ArgumentParser(description='列 NAS 目录内容（只读）')
    ap.add_argument('path')
    ap.add_argument('--profile', default=DEFAULT_PROFILE)
    ap.add_argument('--host', default=DEFAULT_HOST)
    ap.add_argument('--port', type=int, default=DEFAULT_PORT)
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    token = get_token(args.profile)
    opener = make_opener()
    res = rpc(opener, args.host, args.port, token, 'dir.list',
              {'dir': args.path, 'need_content': False})
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return
    # fnOS 的 dir.list 返回体形状随版本略有差异 ⇒ 尽量兼容地摊平
    items = res.get('dirents') or res.get('list') or res.get('items') or []
    if isinstance(items, dict):
        items = items.get('dirent') or items.get('entries') or []
    if not items:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get('name') or it.get('filename') or ''
        typ = it.get('type') or ('dir' if it.get('isdir') else 'file')
        size = it.get('size') or it.get('length') or ''
        print('%-6s %12s  %s' % (typ, size, name))


if __name__ == '__main__':
    main()
