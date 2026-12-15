#!/bin/bash
# FnHub fpk 构建脚本
#
# 产出 fnhub_<version>_all.fpk
#   fpk = tar.gz，内部结构：
#     app.tgz      ← app/ 目录整体打包（ui + seed）
#     cmd/         ← 安装/启动/卸载脚本
#     config/      ← privilege + resource
#     manifest     ← 应用元数据（版本号在此）
#     wizard/      ← 安装向导
#     ICON*.PNG
#
# 用法：
#   ./build.sh              # 构建
#   ./build.sh --clean      # 构建前清理产物
#
# 打包后建议校验：
#   trim-cli app install-fpk fnhub_1.0.0_all.fpk --dry-run --yes

set -euo pipefail

cd "$(dirname "$0")"

APP_NAME="fnhub"
PLATFORM="all"

if [ "${1:-}" = "--clean" ]; then
    echo "[clean] 清理旧的 fpk 与 app.tgz"
    rm -f ./*.fpk ./app.tgz
fi

# ---- 1. 读取版本号（manifest 是唯一权威来源）----
if [ ! -f manifest ]; then
    echo "[fail] 找不到 manifest" >&2
    exit 1
fi
VERSION="$(awk -F= '/^version[[:space:]]*=/ {gsub(/[[:space:]]/, "", $2); print $2}' manifest)"
if [ -z "$VERSION" ]; then
    echo "[fail] 无法从 manifest 解析 version" >&2
    exit 1
fi

APPNAME_IN_MANIFEST="$(awk -F= '/^appname[[:space:]]*=/ {gsub(/[[:space:]]/, "", $2); print $2}' manifest)"
if [ "$APPNAME_IN_MANIFEST" != "$APP_NAME" ]; then
    echo "[fail] manifest 的 appname=$APPNAME_IN_MANIFEST，与脚本预期 $APP_NAME 不一致" >&2
    exit 1
fi

OUT="${APP_NAME}_${VERSION}_${PLATFORM}.fpk"

echo "[1/6] 版本号: $VERSION"

# ---- 2. 检查必需文件 ----
REQUIRED="manifest app/ui/fnhub_server.py app/ui/index.cgi app/ui/index.html app/ui/power_tariff.py app/seed/default_themes.json app/seed/theme_cache cmd/main cmd/install_callback cmd/uninstall_callback cmd/restore_system.py cmd/restore_deferred.sh cmd/repair_shells.sh"
for f in $REQUIRED; do
    if [ ! -e "$f" ]; then
        echo "[fail] 缺少必需文件: $f" >&2
        exit 1
    fi
done
echo "[2/6] 必需文件检查通过"

# ---- 3. 打包 app/ → app.tgz ----
echo "[3/6] 打包 app/ → app.tgz"
rm -f app.tgz
# fnOS 的 app.tgz 内不含 app/ 前缀，且需要内含一份 config/
# （privilege / resource），与官方发行包结构保持一致
TMP_APP="$(mktemp -d)"
TMP_OUT=""
VERIFY_DIR=""
trap 'rm -rf "$TMP_APP" ${VERIFY_DIR:+"$VERIFY_DIR"} ${TMP_OUT:+"$TMP_OUT"}' EXIT
# ⚠️⚠️ 必须用 `ditto --norsrc` 而不是 `cp -R`（2026-11-30 实测）：
#    macOS 的 `cp -R` 会**自动生成 AppleDouble 资源叉文件**（`._*.png`），
#    实测包内混进了 5 个 `seed/fnhub/._*.png` —— 它们在源目录里并不存在，
#    是拷贝瞬间产生的。`--norsrc` = 不保留资源分叉 ⇒ 干净。
#    （`find ... ! -name '._*'` 排除**没用**：文件是 cp 之后才生成的，
#      而 portable_find_sorted 跑在 cp 之后 —— 排除其实该生效，
#      但 `!` 在 zsh 里会被历史扩展吃掉，必须写成 `\!` 或用单引号包住整个表达式；
#      这里直接用 ditto 从源头断掉，更可靠。）
if command -v ditto >/dev/null 2>&1; then
    ditto --norsrc --noqtn app/. "$TMP_APP/"
else
    # 回退：cp 之后手工清掉资源叉文件
    cp -R app/. "$TMP_APP/"
    find "$TMP_APP" -name '._*' -type f -delete 2>/dev/null || true
fi
# ⚠️ v1.2.57：清掉复制进来的构建临时文件。
#    verify/verify_update_check.py 把 index.cgi 复制成 app/ui/.update_check_cgi.tmp
#    （占位符替换成真实版本号后**就地落在源码树里**，跑一次探针就生成一个）。
#    它在 .gitignore 里 ⇒ 明确是构建临时文件 ⇒ 绝不该进发行包。
#    ★ 实测危害：v1.2.57 首包里它带的是**陈旧的 1.2.56**（上次跑探针留下的副本）
#      ⇒ 包里出现两个 index.cgi、两个版本号 ⇒ 对外版本号打架。
#    （最终闸门仍是 portable_find_sorted 的 ! -name 排除 —— 两道都留着。）
find "$TMP_APP" -name '.update_check_cgi.tmp' -type f -delete 2>/dev/null || true
if [ -d config ]; then
    rm -rf "$TMP_APP/config"
    cp -R config "$TMP_APP/config"
fi

# ---- 3bis 注入版本号到 app/ui/app_version.py（v1.2.4 新增）----
#
# 🔴🔴🔴 为什么必须注入（2026-12-04 NAS 实机事故定案）：
#    运行时要用「主应用版本号」当桌面入口版本闸门的判据，
#    但 version.json **不在打包清单** ⇒ NAS 上读不到 ⇒ 版本号恒为 "0.0.0"
#    ⇒ 闸门恒判「需刷新」⇒ 每次发布都卸载重装
#    ⇒ appcenter-cli uninstall 重置桌面布局 ⇒ 老板的桌面图标全没了。
#
#    ⇒ 必须在**打包副本**里把版本号写成常量（app_version.py 路径 A）。
#    ⚠️ 只改 $TMP_APP 里的副本，**不动源码** ——
#        否则：① 工作区被污染 ② 每次构建产物不同（破坏可重复构建铁律）
#    ⚠️ 用 perl 定点替换占位符，不用 sed -i（macOS sed -i 需要后缀参数）。
if [ -f "$TMP_APP/ui/app_version.py" ]; then
    # ⚠️ 必须替换**整行**：源码里写的是 `__APP_VERSION__ = "unset"`，
    #    若只替换占位符本身会得到 `"1.2.4" = ""1.2.4""` ⇒ 语法错误。
    perl -pi -e 's/^__APP_VERSION__ = .*$/__APP_VERSION__ = "'"$VERSION"'"/' \
        "$TMP_APP/ui/app_version.py"
    if ! grep -q "^__APP_VERSION__ = \"$VERSION\"$" "$TMP_APP/ui/app_version.py"; then
        echo "[fail] 版本号注入 app_version.py 失败" >&2
        exit 1
    fi
    echo "[3b/6] 版本号已注入 ui/app_version.py: $VERSION"
else
    echo "[fail] 缺少 ui/app_version.py" >&2
    exit 1
fi

# 🔴🔴🔴 v1.2.31：**同样注入 index.cgi 的 APP_VERSION**。
#
#   事故（2026-12-10 实机）：v1.2.30 升版时**漏改了 index.cgi 的 APP_VERSION**
#   ⇒ NAS 上 `/api/version` 返回 current="1.2.29"
#   ⇒ 页面顶部胶囊 v1.2.30、更新横幅却写「（当前 v1.2.29）」⇒ 同页两版本号打架
#   ⇒ 且「立即更新」会把已经是 1.2.30 的包再装一遍。
#
#   ★ 根因是**机制性缺陷**：版本号散落 7 个文件，只有 app_version.py 被注入，
#     其余 6 处全靠人工 ⇒ 漏一处就溜到实机，且**没有任何探针能发现**。
#   ⇒ 正解：把「靠人工」的点全部收进构建期注入，
#     再由 verify/probe_version_consistency.py 兜底（7 处必须全等）。
#
#   ⚠️ 同样只改打包副本，不动源码（保可重复构建铁律）。
if [ -f "$TMP_APP/ui/index.cgi" ]; then
    # ⚠️ 必须替换**整行**：源码里写的是 `APP_VERSION="__APP_VERSION__"`，
    #    只替换占位符本身会得到 `APP_VERSION=""1.2.31""` ⇒ CGI 语法错误。
    perl -pi -e 's/^APP_VERSION\s*=\s*"[^"]*"/APP_VERSION="'"$VERSION"'"/' \
        "$TMP_APP/ui/index.cgi"
    if ! grep -q "^APP_VERSION=\"$VERSION\"$" "$TMP_APP/ui/index.cgi"; then
        echo "[fail] 版本号注入 index.cgi 失败" >&2
        exit 1
    fi
    # ⚠️ 注入后 CGI 必须仍是合法 shell（语法错 ⇒ 整个 CGI 500）
    if ! bash -n "$TMP_APP/ui/index.cgi" 2>/dev/null; then
        echo "[fail] 注入后 index.cgi 语法错误" >&2
        exit 1
    fi
    echo "[3c/6] 版本号已注入 ui/index.cgi: $VERSION"
else
    echo "[fail] 缺少 ui/index.cgi" >&2
    exit 1
fi

# 🔴🔴🔴🔴 v1.2.50：**前端静态资源的版本号也必须注入**（不能靠人工改）。
#
#   事故（2026-12-13 19:13 实机，老板截图）：顶栏胶囊显示 **v1.2.48「已是最新」**，
#   而 NAS 上后端 CGI 已是 1.2.49、GitHub latest 也是 1.2.49 ⇒ 前后端版本打架。
#
#   ★ 根因（时间线坐实）：
#       19:13:47  构建 fpk（此时 app.js 里还是 1.2.48）
#       19:13:51  才把 app.js 的 APP_VERSION 改成 1.2.49  ← 晚 4 秒
#       19:14:21  commit
#     ⇒ **先构建、后改版本号** ⇒ fpk 里锁死了 1.2.48 的前端。
#
#   ★ 为什么探针没抓到：probe_version_consistency.py 只查**源码** 7 处一致，
#     看不见**包内**是什么 ⇒ 这是探针的盲区（规则 103 同类问题）。
#
#   ⇒ 正解两条：
#     ① 把 app.js / index.html 也纳入**构建期注入**（本段）——
#        不再依赖人工改这两个文件。
#     ② 构建**末尾**加「包内一致性自检」（见第 6 步）——
#        即使漏注入，构建直接失败，**绝不产出前后端不一致的包**。
#
#   ⚠️ 源码里这两个位置**保留真实版本号**（本地预览可读），
#      但构建时**无条件覆盖**成 manifest 的 version
#      ⇒ 无论源码当时是什么版本，产出的包必然一致。
inject_frontend_version() {
    local rel="$1" file="$2" pat="$3" fmt="$4"
    if [ ! -f "$file" ]; then
        echo "[fail] 缺少 $rel" >&2
        exit 1
    fi
    # ⚠️⚠️ 必须用**环境变量**传递替换串，不能直接插进 perl 表达式：
    #    替换串里含双引号（id="verPill"）⇒ 直接插进 -e "s/$pat/$fmt/" 时
    #    shell 会先把引号吃掉 ⇒ perl 报 "Bareword found where operator expected"。
    #    ⇒ 走环境变量 + $ENV{...} 读取，绕开 shell 的引号解析。
    FNHUB_PAT="$pat" FNHUB_FMT="$fmt" \
        perl -pi -e 's/$ENV{FNHUB_PAT}/$ENV{FNHUB_FMT}/' "$file"
    # ⚠️ 校验的是**注入后的新内容**，不是旧模式
    #    （旧模式在替换成功后已经不匹配了 ⇒ 用旧模式校验必然误报失败）
    #    用 `grep -F` 做**字面**匹配（`-F` 关掉正则元字符解释），
    #    不用 perl -ne + exit —— 后者在 -p/-n 循环里退出码语义容易踩坑。
    if ! grep -qF -- "$fmt" "$file"; then
        echo "[fail] 版本号注入 $rel 失败（产物中找不到目标版本）" >&2
        exit 1
    fi
    echo "      版本号已注入 $rel: $VERSION"
}

# ① app.js：var APP_VERSION = '任意版本号';
inject_frontend_version \
    "ui/static/js/app.js" "$TMP_APP/ui/static/js/app.js" \
    "var APP_VERSION = '[^']*';" \
    "var APP_VERSION = '${VERSION}';"

# ② index.html：<span class="ver-pill" id="verPill" ...>v任意版本号</span>
#    ⚠️ 替换串里含双引号 ⇒ 整串用**单引号**包住，版本号用 ${VERSION} 在单引号外拼接
#       （实测写成 '"$VERSION"' 会被 shell 解析成变量名 VERSION' ⇒ unbound variable）
inject_frontend_version \
    "ui/index.html" "$TMP_APP/ui/index.html" \
    'id="verPill"[^>]*>v[0-9][^<]*</span>' \
    'id="verPill" title="当前版本">v'${VERSION}'</span>'

# ⚠️⚠️ 必须让构建**可重复**（deterministic）！
#
#   问题（2026-11-13 实测）：`tar czf` 会把
#     ① gzip 头里的**当前时间戳**
#     ② 每个文件的**原始 mtime**
#   一起写进包 ⇒ 同一份源码连续构建两次，产出的 fpk
#   大小/MD5/SHA256 **全都不同**（实测 1224967 / 1224980 字节两个值）。
#   ⇒ README 里写的校验值永远对不上，用户下载后一校验就发现不一致，
#     反而以为是安装包被篡改。
#
#   修法：
#     · gzip 用 -n（不写时间戳、不写原文件名）—— 这一步消除了最大的不确定性
#     · 所有文件的 mtime 用 touch 统一固定（tar 会记录 mtime）
#     · 文件顺序固定（GNU tar 用 --sort=name；
#       macOS 的 BSD tar 不支持该选项 ⇒ 退化为「先 find 排序再逐个传入」）
#     · owner/group 固定为 0:0（避免不同机器构建出不同包）
#
# ⚠️⚠️ macOS 自带的是 BSD tar：
#    不支持 --sort=name，也不支持 --mtime='...'（长选项形式）。
#    ⇒ mtime 统一靠 touch 落地，tar 选项只用 BSD 也支持的那些。
#    （GNU tar 上同样可正常工作：touch 过的 mtime 会被原样记录）

# 统一的构建时间戳（固定值 ⇒ 产物可重复）
BUILD_EPOCH="202001010000"

# 把所有文件的 mtime 统一成固定值
normalize_mtimes() {
    local dir="$1"
    find "$dir" -exec touch -t "$BUILD_EPOCH" {} + 2>/dev/null || true
}

portable_find_sorted() {
    # 在 $1 目录下递归列出**相对文件路径**（只列文件），按 LC_ALL=C 排序
    #
    # ⚠️ 只列文件，不列目录：
    #     tar 遇到目录会**递归打包**其内容；若目录与文件都列进参数，
    #     同一份内容会被存两遍（实测 app.tgz 从 1.5MB 膨胀到 4.7MB）。
    #     tar 在打包文件时会自动补出所需的目录条目。
    #
    # ⚠️ 排除规则必须写成「prune 后不 print」：
    #     find . -mindepth 1 \( -name X -o -name Y \) -prune -o -print
    #   -prune 命中时 **不执行 -print**（-o 的短路语义），
    #   被排除的目录及其全部子内容都不会出现在列表里。
    #   之前写成 `-name A -prune -o -name B -prune -o -print` 时，
    #   __pycache__ 目录本身虽被 prune，但**它内部的 .pyc 文件
    #   仍会被列出**（prune 只阻止目录向下递归）—— 实测 app.tgz 混进了 __pycache__。
    #
    # ⚠️⚠️ `._*` 是 macOS 的 **AppleDouble 资源叉文件**（拷贝时产生），
    #    它是**文件**不是目录 ⇒ `-name '._*' -prune` 对它**无效**
    #    （prune 只对目录生效）⇒ 必须用 `-type f ! -name '._*'` 排除。
    #    2026-11-30 实测：包内混进了 5 个 `seed/fnhub/._*.png`。
    #
    # ⚠️⚠️ v1.2.57 新增排除：`.update_check_cgi.tmp`
    #    verify/verify_update_check.py 会把 index.cgi 复制一份、把占位符
    #    替换成真实版本号后**就地落在 app/ui/ 下**（探针跑一次就生成）。
    #    它在 .gitignore 里（明确是构建临时文件）⇒ 不该进发行包。
    #    ★ 实际危害（2026-12-15 实测）：v1.2.57 首包里它带着**陈旧的 1.2.56**，
    #      因为它是上一次跑探针留下的副本 ⇒ 包里出现两个 index.cgi 版本号。
    ( cd "$1" && find . -mindepth 1 \
        \( -name '__pycache__' -o -name '.DS_Store' \) -prune -o \
        -type f ! -name '*.pyc' ! -name '._*' ! -name '.update_check_cgi.tmp' -print \
        | sed 's|^\./||' | LC_ALL=C sort )
}

normalize_mtimes "$TMP_APP"
APP_FILES="$(portable_find_sorted "$TMP_APP")"
tar --owner=0 --group=0 --numeric-owner \
    -cf - -C "$TMP_APP" $APP_FILES | gzip -n -9 > app.tgz

APP_TGZ_MD5="$(md5 -q app.tgz)"

# ---- 4. 写入 manifest 的 checksum（= app.tgz 的 MD5）----
echo "[4/5] 写入 manifest checksum"
if grep -qE '^[[:space:]]*checksum[[:space:]]*=' manifest; then
    # 替换已有行
    sed -i.bak -E "s|^[[:space:]]*checksum[[:space:]]*=.*$|checksum              = ${APP_TGZ_MD5}|" manifest
    rm -f manifest.bak
else
    # 追加到末尾
    printf 'checksum              = %s\n' "$APP_TGZ_MD5" >> manifest
fi
echo "      checksum = $APP_TGZ_MD5"

# ---- 5. 组装 fpk ----
echo "[5/6] 组装 $OUT"
rm -f "$OUT"
# 顺序无关，但 manifest 放前面便于人工 inspect
# ⚠️ 同样要固定时间戳/属主/顺序，保证构建可重复（见第 3 步的说明）
#    外层包用独立的暂存目录组装 —— 避免对整个仓库（含 .git）做 touch
TMP_OUT="$(mktemp -d)"
for entry in manifest app.tgz cmd config wizard ICON.PNG ICON_256.PNG; do
    cp -R "$entry" "$TMP_OUT/"
done
# 🔴🔴🔴 2026-12-04 实机事故修复：统一 cmd/ 下生命周期脚本的可执行位。
#   起因：`cp -R` 会**保留原权限** ⇒ 仓库里漏 chmod 的脚本
#   （实测 cmd/restore_deferred.sh 是 644，其余是 755）会以 644 打进 fpk。
#   fnOS 生命周期回调按权限位决定是否直接执行该脚本 ⇒ 644 的
#   restore_deferred.sh 会执行失败（升级收尾不跑 ⇒ 桌面入口不刷新）。
#   ⇒ 这里在打包前**强制**统一，不依赖仓库里的权限位是否正确。
for f in "$TMP_OUT"/cmd/*; do
    [ -f "$f" ] || continue
    case "$(basename "$f")" in
        *.sh|main|*_callback|*_init)
            chmod 755 "$f"
            ;;
    esac
done
normalize_mtimes "$TMP_OUT"
OUT_FILES="$(portable_find_sorted "$TMP_OUT")"
tar --owner=0 --group=0 --numeric-owner \
    -cf - -C "$TMP_OUT" $OUT_FILES | gzip -n -9 > "$OUT"

# ---- 6. 校验产出 ----
echo "[6/6] 校验产出"
if [ ! -s "$OUT" ]; then
    echo "[fail] 产出的 fpk 为空" >&2
    exit 1
fi

# 🔴🔴🔴🔴 v1.2.50：**包内版本一致性自检**（构建闸门 —— 绝不产出前后端不一致的包）
#
#   事故（2026-12-13 19:13 实机）：fpk 里 index.cgi=1.2.49 而 app.js/index.html=1.2.48
#   ⇒ NAS 上顶栏显示 v1.2.48「已是最新」，而后端已是 1.2.49 ⇒ 老板以为升级没生效。
#
#   ★ 为什么这里必须查「包内」而不是「源码」：
#     probe_version_consistency.py 查的是**源码** 7 处一致，
#     而事故恰恰是「源码已改对、但包是改之前构建的」⇒ 源码探针**永远抓不到**。
#     ⇒ 闸门必须落在**产物**上。
#
#   ⚠️ 检查方法：解开刚产出的 fpk → 再解开里面的 app.tgz → 逐层比对 3 个版本号。
#      不依赖任何外部工具链，纯 tar + grep。
VERIFY_DIR="$(mktemp -d)"
if ! tar -xzf "$OUT" -C "$VERIFY_DIR" 2>/dev/null; then
    echo "[fail] 无法解开产出的 fpk（自检失败）" >&2
    exit 1
fi
if ! tar -xzf "$VERIFY_DIR/app.tgz" -C "$VERIFY_DIR" 2>/dev/null; then
    echo "[fail] 无法解开 app.tgz（自检失败）" >&2
    exit 1
fi

PKG_CGI_VER="$(grep -o '^APP_VERSION="[^"]*"' "$VERIFY_DIR/ui/index.cgi" 2>/dev/null \
    | head -1 | sed 's/^APP_VERSION="//; s/"$//')"
PKG_JS_VER="$(grep -o "var APP_VERSION = '[^']*'" "$VERIFY_DIR/ui/static/js/app.js" 2>/dev/null \
    | head -1 | sed "s/^var APP_VERSION = '//; s/'$//")"
PKG_HTML_VER="$(grep -o 'id="verPill"[^>]*>v[0-9][^<]*</span>' "$VERIFY_DIR/ui/index.html" 2>/dev/null \
    | head -1 | sed 's/.*>v//; s/<.*//')"

echo "      包内版本：index.cgi=$PKG_CGI_VER  app.js=$PKG_JS_VER  index.html=$PKG_HTML_VER"
if [ "$PKG_CGI_VER" != "$VERSION" ] || [ "$PKG_JS_VER" != "$VERSION" ] \
   || [ "$PKG_HTML_VER" != "$VERSION" ]; then
    # ⚠️⚠️ 必须**删掉产物**再退出：
    #    否则上一版同名 fpk 会留在原地 ⇒ 可能被误当成新包发布
    #    （实测：构建失败后 fnhub_<ver>_all.fpk 仍是旧内容但 mtime 是新的）。
    rm -f "$OUT"
    echo "[fail] ★ 包内版本不一致（期望 $VERSION）⇒ 构建中止，已删除产物" >&2
    exit 1
fi
echo "      ✅ 包内三层版本一致：$VERSION"

SIZE="$(wc -c < "$OUT" | tr -d ' ')"
MD5="$(md5 -q "$OUT")"
SHA256="$(shasum -a 256 "$OUT" | cut -d' ' -f1)"

echo ""
echo "构建完成"
echo "  文件    : $OUT"
echo "  大小    : $SIZE 字节"
echo "  MD5     : $MD5"
echo "  SHA256  : $SHA256"
echo ""
echo "建议在 NAS 上先做 dry-run 校验："
echo "  trim-cli app install-fpk $OUT --dry-run --yes"
echo ""
echo "注意：fpk 不支持覆盖安装，已安装需先卸载。"
