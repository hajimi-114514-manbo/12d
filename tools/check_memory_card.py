# -*- coding: utf-8 -*-
"""AI 记忆卡自检：核对文档里写的「当前状态」与实际是否一致。

用途：每次开工前跑一次，或者改完代码后跑一次，
防止记忆卡悄悄过期（数字过时的记忆卡比没有更危险）。

检查项：
  · VERSION 与文档头部一致
  · version.json 的 version / patches 数与文档一致
  · git commit 与文档头部一致
  · 核心文件行数与文档「代码规模」一致（容差 5%）
  · 回归是否通过（可选，--with-tests）

用法：
    python check_memory_card.py
    python check_memory_card.py --with-tests
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = r"D:\work\puppet\muppet_studio"
CARD = os.path.join(APP, "docs", "AI审查记忆卡.md")
SHORT = os.path.join(APP, "docs", "AI-30秒上下文.md")
CORE_FILES = [
    "video_export.py", "l2d_renderer.py", "l2d_pump.py",
    "export_parallel.py", "export_segments.py", "export_profiler.py",
    "video_workbench.py", "remote_control.py", "l2d_rig_qt.py",
    "motion_table.py", "video_source.py",
]


def read(p):
    return io.open(p, encoding="utf8").read()


def actual():
    """读实际状态。"""
    out = {}
    # VERSION
    for line in read(os.path.join(APP, "l2d_rig_qt.py")).splitlines():
        if line.startswith("VERSION"):
            out["version"] = line.split("=")[1].strip().strip('"')
            break
    # version.json
    try:
        d = json.loads(read(os.path.join(APP, "version.json")))
        out["vj_version"] = d.get("version")
        out["vj_patches"] = len(d.get("patches") or [])
    except Exception:
        out["vj_version"] = out["vj_patches"] = None
    # git commit
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                           cwd=APP, capture_output=True, text=True, timeout=20)
        out["commit"] = (r.stdout or "").strip()
    except Exception:
        out["commit"] = None
    # 行数
    total = 0
    per = {}
    for f in CORE_FILES:
        p = os.path.join(APP, f)
        if os.path.isfile(p):
            n = sum(1 for _ in io.open(p, encoding="utf8", errors="replace"))
            per[f] = n
            total += n
    out["lines_total"] = total
    out["lines_per"] = per
    return out


def declared():
    """从记忆卡里抠出声明值。"""
    out = {}
    t = read(CARD) if os.path.isfile(CARD) else ""
    # 代码版本：头部「代码 vX.Y.Z」或「当前状态**：vX.Y.Z」
    m = re.search(r"代码 v([\d.]+)", t) or re.search(
        r"当前状态\*\*：v([\d.]+)", t)
    if m:
        out["version"] = m.group(1)
    # 发版版本：「发版状态**：`version.json` 仍是 **vX.Y.Z**」
    m = re.search(r"发版状态\*\*：[^\n]*?v([\d.]+)", t)
    if m:
        out["vj_version_doc"] = m.group(1)
    m = re.search(r"commit `([0-9a-f]{7,})`", t)
    if m:
        out["commit"] = m.group(1)
    m = re.search(r"(\d[\d,]+)\s*行", t)
    if m:
        out["lines_total"] = int(m.group(1).replace(",", ""))
    # patches 条数：「24 patches」
    m = re.search(r"v([\d.]+)[\s,]+/?\s*(\d+)\s*patches", t)
    if m:
        out["vj_patches"] = int(m.group(2))
    return out


def _commit_lag(doc_sha, cur_sha):
    """cur_sha 比 doc_sha 领先几个 commit（0 = 同一个）。

    数不出来就返回 999（当作不一致，宁可报错也不假装通过）。
    """
    if not doc_sha or not cur_sha:
        return 999
    if doc_sha == cur_sha:
        return 0
    try:
        r = subprocess.run(
            ["git", "rev-list", "--count", doc_sha + ".." + cur_sha],
            cwd=APP, capture_output=True, text=True, timeout=20)
        return int((r.stdout or "").strip() or 999)
    except Exception:
        return 999


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-tests", action="store_true",
                    help="顺带跑回归（26 个 test_*.py，约 3 分钟）")
    a = ap.parse_args()

    act = actual()
    dec = declared()

    print("=" * 70)
    print("AI 记忆卡自检")
    print("=" * 70)
    print("  文档: %s" % (CARD if os.path.isfile(CARD) else "**缺失**"))
    print()

    checks = []

    def add(name, d, x, ok_msg, bad_msg):
        checks.append((name, d, x, ok_msg, bad_msg))

    add("VERSION", dec.get("version"), act["version"],
        "一致", "文档写 v%s，实际 v%s")
    add("commit", dec.get("commit"), act["commit"],
        "一致", "文档写 %s，实际 %s")
    add("version.json version",
        dec.get("vj_version_doc") or dec.get("vj_version"), act["vj_version"],
        "一致", "文档写 v%s，实际 v%s")
    add("version.json patches", dec.get("vj_patches"), act["vj_patches"],
        "一致", "文档写 %s 条，实际 %s 条")
    add("核心行数", dec.get("lines_total"), act["lines_total"],
        "一致", "文档写 %s 行，实际 %s 行")

    allok = True
    print("  %-22s %-14s %-14s %s" % ("项", "文档", "实际", "结果"))
    print("  " + "-" * 62)
    for name, d, x, ok_msg, bad_msg in checks:
        if d is None:
            print("  %-22s %-14s %-14s %s" % (name, "(未找到)", x, "？无法核对"))
            continue
        # 行数允许 5% 容差（改动几行不算过期）
        if name == "核心行数" and isinstance(d, int) and isinstance(x, int):
            ok = abs(d - x) / max(1, x) <= 0.05
        elif name == "commit":
            # v3.10.3：**commit 允许落后 2 个**。
            #
            # 为什么：更新文档 commit 会产生一个新 commit，于是文档
            # 永远落后 1 个 —— 这是循环依赖，严格相等永远过不了。
            # 用 git rev-list 数一下落后几个，<= 2 视为「刚改过，正常」。
            ok = (_commit_lag(str(d), str(x)) <= 2)
        else:
            ok = (str(d) == str(x))
        if ok:
            print("  %-22s %-14s %-14s ✓ %s" % (name, d, x, ok_msg))
        else:
            print("  %-22s %-14s %-14s ✗ %s" % (name, d, x, bad_msg % (d, x)))
            allok = False

    # 短版文档也核一下版本
    if os.path.isfile(SHORT):
        st = read(SHORT)
        m = re.search(r"v([\d.]+)", st)
        if m and m.group(1) != act["version"]:
            print()
            print("  ⚠ 30秒上下文.md 写的是 v%s，实际 v%s"
                  % (m.group(1), act["version"]))
            allok = False

    print()
    if allok:
        print("  ★ 记忆卡与实际一致")
    else:
        print("  记忆卡需要更新（第一节的表说明了改哪节）")

    if a.with_tests:
        print()
        print("=" * 70)
        print("回归测试")
        print("=" * 70)
        td = os.path.join(APP, "tests")
        names = sorted(f for f in os.listdir(td)
                       if f.startswith("test_") and f.endswith(".py")
                       and f != "test_render_thumb.py")
        p = f = 0
        bad = []
        for n in names:
            r = subprocess.run([sys.executable, os.path.join(td, n)],
                               cwd=APP, capture_output=True, timeout=300)
            if r.returncode == 0:
                p += 1
            else:
                f += 1
                bad.append(n)
        print("  通过 %d / 失败 %d" % (p, f))
        for n in bad:
            print("    FAIL %s" % n)
        if f:
            allok = False

    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
