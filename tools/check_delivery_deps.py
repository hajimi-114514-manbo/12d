# -*- coding: utf-8 -*-
"""tools/check_delivery_deps.py —— 交付包依赖完整性门禁（P0-4）。

## 为什么需要（这次的真实事故）

我给 GPT 的 r4 包里漏了 `effect_verify.py`（342 行，被 8 处引用）。
包能打成、仓库里测试全绿 —— **没有任何东西会告诉我漏了**。

根因：打包脚本的 `SRC_FILES` 是我**手动维护**的白名单。手动白名单必漏。

## 两层门禁（用户要求）

### 第一层：静态依赖扫描

扫描源码里所有本地模块引用，与「包里实际文件清单」比对。
不只看 `import x`，还要看：
    · `from x import y`
    · `importlib.import_module("x")` 动态导入
    · 延迟导入（函数体内的 import —— ast 能抓到）
    · `__import__("x")`

### 第二层：ZIP 隔离测试

把 ZIP 解压到临时目录，**只在那里**导入核心模块并跑一次冒烟。
不依赖开发仓库里的任何文件 —— 这正是「仓库里有、包里没有」的盲区。

第二层是根本：第一层可能因动态/配置加载漏，隔离测试是端到端真验证。

## 用法

    python tools/check_delivery_deps.py <zip路径>
    python tools/check_delivery_deps.py <zip路径> --isolation   # 加跑隔离测试

退出码 0 = 通过；1 = 有缺失（列出缺什么、谁引用了它）。
"""
import ast
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 这些是「本地模块」的判定：文件名存在于仓库根目录的 .py
def local_modules():
    out = set()
    for f in os.listdir(ROOT):
        if f.endswith(".py") and not f.startswith("_"):
            out.add(f[:-3])
    return out


def scan_imports(src_path):
    """从一份源码里抽出所有**本地模块**引用名。"""
    try:
        tree = ast.parse(io.open(src_path, encoding="utf-8",
                                 errors="replace").read())
    except SyntaxError:
        return set()
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add((a.name or "").split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mods.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            # importlib.import_module("x") / __import__("x")
            fn = node.func
            nm = ""
            if isinstance(fn, ast.Attribute):
                nm = fn.attr
            elif isinstance(fn, ast.Name):
                nm = fn.id
            if nm in ("import_module", "__import__"):
                if node.args and isinstance(node.args[0], ast.Constant):
                    v = node.args[0].value
                    if isinstance(v, str):
                        mods.add(v.split(".")[0])
    return mods


def main():
    if len(sys.argv) < 2:
        print("用法: python tools/check_delivery_deps.py <zip路径> [--isolation]")
        return 2
    zp = sys.argv[1]
    do_isolation = "--isolation" in sys.argv
    if not os.path.isfile(zp):
        print("✗ 包不存在: %s" % zp)
        return 2

    z = zipfile.ZipFile(zp)
    names = z.namelist()
    # 包里提供了哪些本地模块（src/ 下的 .py，去掉扩展名）
    provided = set()
    for n in names:
        if n.startswith("src/") and n.endswith(".py"):
            provided.add(os.path.basename(n)[:-3])
    print("=" * 74)
    print("交付包: %s" % os.path.basename(zp))
    print("  %d 个条目，src/ 提供 %d 个模块" % (len(names), len(provided)))
    print("=" * 74)

    # ---------- 第一层：静态依赖 ----------
    print()
    print("第一层：静态依赖扫描")
    lm = local_modules()
    print("  仓库本地模块 %d 个" % len(lm))

    # 扫包里所有 .py 的 import（包括 src/ 和 tests/）
    need = {}          # module -> [引用它的文件]
    scanned = 0
    for n in names:
        if not n.endswith(".py"):
            continue
        try:
            data = z.read(n)
        except Exception:
            continue
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("wb", suffix=".py",
                                             delete=False) as f:
                f.write(data)
                tmp = f.name
            mods = scan_imports(tmp)
            scanned += 1
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)
        for m in mods:
            if m in lm:
                need.setdefault(m, []).append(n)
    print("  扫描 %d 个 .py，涉及 %d 个本地模块" % (scanned, len(need)))

    missing = sorted(m for m in need if m not in provided)

    # ★ 两种包形态，判定标准不同
    #
    #   selective（评审包）：只放部分核心文件，**必然**有大量外部引用
    #                        -> 只检查「包内文件之间」的引用是否闭合
    #   full（可运行包）：  src/ 放齐所有模块
    #                        -> 检查所有引用都满足
    #
    # 用 --full 声明是完整包。默认按 selective 判定。
    #
    # 为什么这样分：r4 包就是 selective（21 个核心文件），
    # 对它要求「59 个模块齐全」是错的判定，门禁会一直红，最后没人看。
    full_mode = "--full" in sys.argv

    if full_mode:
        bad = missing
        print()
        if bad:
            print("  ✗ 缺失 %d 个模块：" % len(bad))
            for m in bad:
                who = need[m]
                print("     %-24s 被 %d 处引用，例如 %s"
                      % (m, len(who), os.path.basename(who[0])))
        else:
            print("  ✓ 所有被引用的本地模块都在包里")
    else:
        # selective 模式：只检查「包内文件引用包内文件」是否闭合，
        # 以及包内文件引用了「已知的缺失但必需的」模块
        intra = {}          # 包内文件 -> 它引用的**也在包里**的模块
        for m, who in need.items():
            if m in provided:
                intra[m] = who
        print()
        print("  模式：selective（评审包，不要求全部模块）")
        print("  包内互相引用 %d 个模块，全部存在" % len(intra))

        # 关键：**包内文件引用了包外模块**时，检查是不是「已知应包含」
        outbound = {}
        for m, who in need.items():
            if m in provided:
                continue
            # 只关心「包里文件引用包外模块」的情况
            outbound[m] = who
        if outbound:
            print("  包内文件还引用了 %d 个包外模块（评审包允许，"
                  "但它们的功能无法在包内验证）" % len(outbound))
            # 这些正是「看代码时发现依赖缺失」的信号
            shown = sorted(outbound)[:12]
            print("     例如: %s%s"
                  % (", ".join(shown),
                     " ..." if len(outbound) > 12 else ""))
        bad = []
        # ★ selective 模式真正的断言：**必需模块必须在包里**
        #
        # 这是这次事故的教训：`effect_verify.py` 被 8 处引用、342 行，
        # 但打包脚本手写白名单漏了它。对「评审包」而言，它是必读文件
        # （Agent 自证能力是评审重点），不能在包外。
        #
        # 清单放这里而不是打包脚本里 —— 打包脚本漏了，门禁来兜。
        REQUIRED_FOR_REVIEW = {
            "effect_verify": "写命令效果自证（评审重点）",
            "command_effects": "副作用声明表（P0-2）",
            "edit_txn": "编辑事务与 revision（P0-1/P0-3）",
            "project_validate": "工程体检",
            "project_repair": "自动修复",
            "video_model": "工程数据模型",
            "video_export": "导出链",
            "remote_control": "DSH 命令入口",
            "webgal_preview": "实时预览",
            "easing": "缓动曲线",
            "filter_kinds": "三类滤镜",
            "film_filters": "滤镜预设",
        }
        miss_req = []
        for mod, why in sorted(REQUIRED_FOR_REVIEW.items()):
            if mod in lm and mod not in provided:
                miss_req.append((mod, why))
        print()
        if miss_req:
            print("  ✗ 评审必需模块缺失 %d 个：" % len(miss_req))
            for mod, why in miss_req:
                refs = len(need.get(mod) or [])
                print("     %-22s %-24s 被 %d 处引用"
                      % (mod, why, refs))
            bad = [m for m, _w in miss_req]
        else:
            print("  ✓ 评审必需模块全部在包里（%d 个）"
                  % len(REQUIRED_FOR_REVIEW))

    # 反向：包里提供了但没人用（不一定是问题）
    unused = sorted(provided - set(need))
    if unused:
        print()
        print("  （包里提供但未被 src/tests 引用的 %d 个：%s）"
              % (len(unused), ", ".join(unused[:8])
                 + (" ..." if len(unused) > 8 else "")))

    # ---------- 第二层：ZIP 隔离测试 ----------
    iso_ok = None
    if do_isolation:
        print()
        print("第二层：ZIP 隔离测试（只依赖解压目录，不碰开发仓库）")
        tmpd = tempfile.mkdtemp(prefix="deps_iso_")
        try:
            z.extractall(tmpd)
            src = os.path.join(tmpd, "src")
            if not os.path.isdir(src):
                print("  ✗ 包里没有 src/ 目录")
                iso_ok = False
            else:
                # 在隔离目录里 import 核心模块
                probe = (
                    "import sys, os, json, io\n"
                    "HERE = os.path.dirname(os.path.abspath(%r))\n"
                    "sys.path.insert(0, HERE)\n"
                    "import video_model\n"
                    "import remote_control\n"
                    "import project_validate\n"
                    "import project_repair\n"
                    "import edit_txn\n"
                    "import effect_verify\n"
                    "import webgal_preview\n"
                    "import command_effects\n"
                    "import easing\n"
                    "import filter_kinds\n"
                    "print('ISOLATED_IMPORT_OK', "
                    "len(getattr(remote_control,'_HANDLERS',{})))\n"
                ) % src
                env = dict(os.environ)
                env["PYTHONIOENCODING"] = "utf-8"
                env.pop("QT_QPA_PLATFORM", None)
                p = subprocess.run([sys.executable, "-c", probe],
                                   cwd=src, capture_output=True,
                                   text=True, encoding="utf-8",
                                   errors="replace", env=env, timeout=180)
                out = (p.stdout or "") + (p.stderr or "")
                if "ISOLATED_IMPORT_OK" in out:
                    print("  ✓ 隔离环境能导入全部核心模块")
                    iso_ok = True
                else:
                    print("  ✗ 隔离导入失败：")
                    for ln in out.strip().splitlines()[-12:]:
                        print("     " + ln)
                    iso_ok = False
        finally:
            import shutil
            shutil.rmtree(tmpd, ignore_errors=True)

    # ---------- 结论 ----------
    print()
    print("=" * 74)
    # ★ 统计口径必须按模式分开
    #
    # 第一版这里写 `ok = not missing`，但 selective 模式下 `missing`
    # 包含 58 个「包外引用」——那是评审包的正常形态，不是缺陷。
    # 结果门禁永远红，最后没人看。
    #
    # 正确口径：
    #   full       -> 缺任何模块都算失败
    #   selective  -> 只有 bad（评审必需模块缺失）算失败
    fails = bad if not full_mode else missing
    ok = (not fails) and (iso_ok is not False)
    if ok:
        print("✓ 依赖完整性检查通过")
        if full_mode:
            print("   模式=full：%d 个本地模块全部齐备" % len(provided))
        else:
            print("   模式=selective：%d 个评审必需模块齐备"
                  % len(provided))
    else:
        print("✗ 依赖完整性检查失败")
        if fails:
            print("   缺: %s" % ", ".join(sorted(fails)[:20]))
        if iso_ok is False:
            print("   ZIP 隔离测试未通过")
    print("=" * 74)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
