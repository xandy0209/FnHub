#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从真实源码生成「指向 NAS 真实路径」的更新脚本（实机验证用）。

用途：把 app/ui/fnstyle_server.py 里 _launch_detached_installer 生成的
      bash 脚本，原样生成出来、只把路径替换成 NAS 上的真实路径，
      再上传到 NAS 跑一遍 ⇒ 端到端验证「自动更新安装链路」在真机上成立。

用法：
    python3 verify/_gen_real_updater.py > /tmp/fnstyle_updater_real.sh
"""
import os
import sys

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
sys.path.insert(0, os.path.join(ROOT, "verify"))
import probe_auto_update_install as P  # noqa: E402

# NAS 上的真实路径（应用中心可见的数据卷）
NAS_DIR = "/vol1/@appshare/fnstyle/deskdata/update"
NAS_FPK = NAS_DIR + "/fnstyle_1.2.45_all.fpk"


def main():
    src = open(P.SRC, encoding="utf-8").read()
    local = "/tmp/gen_upd_real"
    os.makedirs(local, exist_ok=True)
    _, sc = P.build_script(src, "/tmp/x.fpk", version="1.2.45", persist_dir=local)
    sc = sc.replace("'%s/" % local, "'%s/" % NAS_DIR)
    sc = sc.replace("'/tmp/x.fpk'", "'%s'" % NAS_FPK)
    sys.stdout.write(sc)


if __name__ == "__main__":
    main()
