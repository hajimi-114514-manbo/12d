# -*- coding: utf-8 -*-
"""command_effects.py —— 命令副作用声明表（P0-2）。

## 为什么需要这个模块

`edit.plan` 在一个**深拷贝**上真实执行命令，然后恢复原工程。
这对「只改内存」的命令是安全的，但对**有外部副作用**的命令不是：

    voice.synth          生成 .wav 文件
    export.run           启动导出任务
    preview.contact_sheet 生成 PNG
    project.repair_apply  可能写工程文件

这些操作即使恢复了 `wb.proj` 也撤不回。原实现只排除了
`edit.*` / `project.save` / `project.load` 三类，**其余全放行** ——
默认放行，所以每加一条带副作用的命令都要记得回来补一笔。

这正是本轮反复踩的同一个坑的另一形态：**机制对了、边界没画**。
黑白名单的差别不是风格问题，是**默认值**问题：
默认放行意味着「新的东西自动获得危险权限」。

## 设计：白名单 + 强制声明

    _HANDLERS 注册时**必须**给出 side_effect
    未声明 -> "unknown" -> edit.plan 拒绝

新增命令时必须显式选一个类型，否则不能预演。**不会静默获得权限。**

## 分类

| 类型 | 含义 | 允许进 edit.plan |
|---|---|---|
| none | 纯查询，连内存都不改 | 是 |
| memory | 只改隔离的工程内存 | 是 |
| filesystem | 写/删/移动文件 | 否 |
| process | 启动/停止任务或进程 | 否 |
| network | 网络请求或远程操作 | 否 |
| project_io | 工程加载/保存/替换 | 否 |
| unknown | 未声明或无法确认 | 否 |

## 「memory」的可信度问题

`memory` 的命令**理论上**可能间接写文件（比如某个 helper 里偷偷落盘）。
这一点靠声明无法证明，只能靠：

    · 声明时逐个看过实现（本表每条都有据）
    · `test_command_effects.py` 的门禁：预演前后比对文件系统 mtime

后者是机械保证，前者是人的责任。两者都要有。
"""
import sys

SIDE_NONE = "none"
SIDE_MEMORY = "memory"
SIDE_FS = "filesystem"
SIDE_PROCESS = "process"
SIDE_NETWORK = "network"
SIDE_PROJECT_IO = "project_io"
SIDE_UNKNOWN = "unknown"

ALL_KINDS = (SIDE_NONE, SIDE_MEMORY, SIDE_FS, SIDE_PROCESS,
             SIDE_NETWORK, SIDE_PROJECT_IO, SIDE_UNKNOWN)

# 允许进 edit.plan 的类型（白名单）
PLAN_SAFE = (SIDE_NONE, SIDE_MEMORY)

LABELS = {
    SIDE_NONE: "纯查询（无副作用）",
    SIDE_MEMORY: "只改工程内存",
    SIDE_FS: "写/删文件",
    SIDE_PROCESS: "起停任务或进程",
    SIDE_NETWORK: "网络请求",
    SIDE_PROJECT_IO: "工程加载/保存/替换",
    SIDE_UNKNOWN: "未声明或无法确认",
}


# ══════════════════════════════════════════════════════════════════
#  命令声明表
# ══════════════════════════════════════════════════════════════════
#
# 声明依据（逐类说明，便于将来复核）：
#
#   none         只读 wb.proj / 全局表，不写入任何东西
#   memory       改 wb.proj 的内存结构（tracks/clips/dialogue/effects）
#   filesystem   写文件（音频、图片、工程文件、WebGAL 目录、运行时包）
#   process      起线程/子进程/HTTP 服务
#   network      发 HTTP 到外部（语音服务探测等）
#   project_io   换整份工程（新建/加载/欢迎页切换）
#
# ⚠ 新增命令**必须**在这里加一行，否则默认 unknown 且不能预演。

EFFECTS = {
    # ---------- 查询类（none）----------
    "app.ping": SIDE_NONE,
    "app.state": SIDE_NONE,
    "state.get": SIDE_NONE,
    "project.summary": SIDE_NONE,
    "project.revision": SIDE_NONE,
    "project.validate": SIDE_NONE,
    "project.repair_plan": SIDE_NONE,
    "project.audit_timeline": SIDE_NONE,
    "clip.inspect": SIDE_NONE,
    "dialogue.inspect": SIDE_NONE,
    "timeline.sample": SIDE_NONE,
    "filter.catalog": SIDE_NONE,
    "filter.get": SIDE_NONE,
    "aspect.list": SIDE_NONE,
    "ease.list": SIDE_NONE,
    "catalog.get": SIDE_NONE,
    "assets.query": SIDE_NONE,
    "assets.check": SIDE_NONE,
    "act.list": SIDE_NONE,
    "track.list": SIDE_NONE,
    "var.list": SIDE_NONE,
    "light.list": SIDE_NONE,
    "lip.list": SIDE_NONE,
    "lip.status": SIDE_NONE,
    "follow.get": SIDE_NONE,
    "alpha.get": SIDE_NONE,
    "audio.get": SIDE_NONE,
    "edit.status": SIDE_NONE,
    # job.* 纯查询（读内存里的登记表）
    "job.list": SIDE_NONE,
    "job.logs": SIDE_NONE,
    "job.get": SIDE_NONE,
    # op.* ：审计查询（纯内存）；dump 那条写文件
    "op.audit": SIDE_NONE,
    "op.log": SIDE_NONE,
    "op.clear": SIDE_MEMORY,
    "runtime.status": SIDE_NONE,
    "export.progress": SIDE_NONE,
    "voice.status": SIDE_NONE,
    "voice.list": SIDE_NONE,
    "voice.stats": SIDE_NONE,
    "voice.validate": SIDE_NONE,
    "voice.refs": SIDE_NONE,
    "voice.refs.pick": SIDE_NONE,
    "assets.scan": SIDE_FS,          # 会写索引文件

    # ---------- 只改内存（memory）----------
    # 幕
    "act.add": SIDE_MEMORY,
    "act.duplicate": SIDE_MEMORY,
    "act.remove": SIDE_MEMORY,
    "act.rename": SIDE_MEMORY,
    "act.script": SIDE_MEMORY,
    "act.switch": SIDE_MEMORY,
    "act.next": SIDE_MEMORY,
    # 轨道
    "track.add": SIDE_MEMORY,
    # clip
    "clip.add": SIDE_MEMORY,
    "clip.move": SIDE_MEMORY,
    "clip.remove": SIDE_MEMORY,
    "clip.split": SIDE_MEMORY,
    "clip.trim": SIDE_MEMORY,
    "clip.rapidcut": SIDE_MEMORY,
    # 立绘
    "figure.add": SIDE_MEMORY,
    "figure.move": SIDE_MEMORY,
    "figure.remove": SIDE_MEMORY,
    "figure.ease": SIDE_MEMORY,
    # figure.curves 可能写 SVG 文件（svg=true 时）
    "figure.curves": SIDE_FS,
    "motion.set": SIDE_MEMORY,
    "motion.play": SIDE_MEMORY,
    "expression.set": SIDE_MEMORY,
    # 外观
    "alpha.set": SIDE_MEMORY,
    "alpha.keyframe": SIDE_MEMORY,
    "filter.set": SIDE_MEMORY,
    "filter.keyframe": SIDE_MEMORY,
    "follow.set": SIDE_MEMORY,
    "film.filter": SIDE_MEMORY,
    "light.apply": SIDE_MEMORY,
    "shadow.add": SIDE_MEMORY,
    "shadow.remove": SIDE_MEMORY,
    "stage.effect": SIDE_MEMORY,
    "transition.set": SIDE_MEMORY,
    "camera.apply": SIDE_MEMORY,
    # camera.move 是 camera.apply 的便捷入口（只生成 keyframes 后
    # 调 camera.apply 写 proj["effects"]），副作用同 memory
    "camera.move": SIDE_MEMORY,
    # layout.inspect 纯查；simplify 改工程内存
    "layout.inspect": SIDE_NONE,
    "layout.simplify": SIDE_MEMORY,
    # focus.set / track.depth 只改工程内存
    "focus.set": SIDE_MEMORY,
    "track.depth": SIDE_MEMORY,
    "bgm.fade": SIDE_MEMORY,
    "audio.set": SIDE_MEMORY,
    # 场景/镜头
    "scene.set_bg": SIDE_MEMORY,
    # 台词/分支
    "say": SIDE_MEMORY,
    "choice.set": SIDE_MEMORY,
    "choice.remove": SIDE_MEMORY,
    "jump.set": SIDE_MEMORY,
    "jump.remove": SIDE_MEMORY,
    "var.set": SIDE_MEMORY,
    # 口型
    "lip.auto": SIDE_MEMORY,
    "lip.bind": SIDE_MEMORY,
    "lip.unbind": SIDE_MEMORY,
    "lip.cover": SIDE_MEMORY,
    "lip.recalc": SIDE_MEMORY,
    "lip.split": SIDE_MEMORY,
    "batch.run": SIDE_MEMORY,
    "history.do": SIDE_MEMORY,
    "timeline.seek": SIDE_MEMORY,
    "timeline.play": SIDE_MEMORY,
    # 事务（只动内存快照栈）
    "edit.begin": SIDE_MEMORY,
    "edit.commit": SIDE_MEMORY,
    "edit.rollback": SIDE_MEMORY,
    # edit.plan 本身声明为 memory（它确实只动内存副本），
    # 但 NEVER_PLAN 会额外禁止它预演自己 —— 两道保险。
    "edit.plan": SIDE_MEMORY,
    # voice.map 只把映射写进工程，不产音频
    "voice.map": SIDE_MEMORY,

    # ---------- 写文件（filesystem）----------
    "snapshot": SIDE_FS,
    "preview.contact_sheet": SIDE_FS,
    # P1 视觉能力：三个都**产文件**（PNG），不能进预演
    "preview.frame": SIDE_FS,
    "preview.compare": SIDE_FS,
    "preview.range": SIDE_FS,
    "project.repair_apply": SIDE_FS,
    "webgal.export": SIDE_FS,
    "runtime.import": SIDE_FS,
    "voice.synth": SIDE_FS,
    "voice.batch": SIDE_FS,
    "voice.import": SIDE_FS,
    "voice.remove": SIDE_FS,
    "voice.refs.add": SIDE_FS,
    "voice.refs.rm": SIDE_FS,
    "voice.refs.sel": SIDE_FS,
    "voice.refs.unsel": SIDE_FS,

    # ---------- 起停任务/进程（process）----------
    "export.run": SIDE_PROCESS,
    "export.parallel": SIDE_PROCESS,
    "export.stop": SIDE_PROCESS,
    "export.resume": SIDE_PROCESS,
    "app.restart": SIDE_PROCESS,

    # ---------- 网络（network）----------
    "voice.probe": SIDE_NETWORK,

    # ---------- 工程 IO（project_io）----------
    "project.save": SIDE_PROJECT_IO,
    "project.load": SIDE_PROJECT_IO,
    "project.new": SIDE_PROJECT_IO,
    "app.open_project": SIDE_PROJECT_IO,
    "app.new_project": SIDE_PROJECT_IO,
    "app.welcome": SIDE_PROJECT_IO,
}

# edit.plan 自己不能被预演（递归）
NEVER_PLAN = frozenset({"edit.plan"})


def kind_of(cmd):
    """某命令的副作用类型。**未声明 = unknown**（不是 memory）。"""
    return EFFECTS.get(str(cmd or ""), SIDE_UNKNOWN)


def is_declared(cmd):
    return str(cmd or "") in EFFECTS


def can_plan(cmd):
    """该命令能否进 edit.plan 预演。"""
    c = str(cmd or "")
    if c in NEVER_PLAN:
        return False, "edit.plan 不能预演自己"
    if not is_declared(c):
        return False, ("命令 %r 未声明副作用类型（默认 unknown），"
                       "不能进预演" % c)
    k = EFFECTS[c]
    if k in PLAN_SAFE:
        return True, ""
    return False, ("命令 %r 的副作用是 %s（%s），预演无法撤销，"
                   "已拒绝" % (c, k, LABELS.get(k, k)))


def stats():
    """统计（验收用）。"""
    out = {}
    for k in ALL_KINDS:
        out[k] = sum(1 for v in EFFECTS.values() if v == k)
    return out
