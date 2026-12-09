# -*- coding: utf-8 -*-
"""回归测试 + 记忆卡自检。

为什么合并：记忆卡过期的风险比 bug 更隐蔽 ——
数字不对的记忆卡会让下一个会话基于错误基线做判断。
所以把自检挂进回归，改完代码跑一次就不会忘。

用法：
    python tests/test_memory_card.py
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
CHECK = os.path.join(APP, "tools", "check_memory_card.py")


def main():
    print("=== 记忆卡自检 ===")
    if not os.path.isfile(CHECK):
        print("  SKIP：tools/check_memory_card.py 不存在")
        return 0
    r = subprocess.run([sys.executable, CHECK], cwd=APP,
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    for line in (r.stdout or "").splitlines():
        print("  " + line)
    if r.returncode != 0:
        print()
        print("  ⚠ 记忆卡与实际不一致 —— 按 docs/AI审查记忆卡.md 第〇节的表更新")
        return 1
    print()
    print("  PASS 记忆卡与实际一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
