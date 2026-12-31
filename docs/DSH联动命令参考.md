# 木偶制作 · DSH 联动命令参考

> **给 AI 看的接口文档。** 你可以通过 HTTP 命令通道直接操作木偶制作的
> 大部分功能——建工程、上素材、剪辑、加立绘、写台词、套滤镜、做运镜、
> 打光、加投影、批量处理、导出视频/音轨/字幕。
>
> 不需要模拟鼠标点按钮。所有命令都是**幂等可重试**的，失败会返回明确原因。
>
> 端点：`POST http://127.0.0.1:8765/command`
>
> `/cmd` 与 `/command` **等价**（两个都收，内部同一套处理）。文档统一用
> `/command`；`D:\scripts` 下的既有脚本连的是 `/cmd`，同样可用。
>
> 只读 GET：`/ping`（存活 + 版本 + 端口）、`/state`（等价 `state.get`）。
> 请求体：`{"cmd": "<命令名>", "args": {...}}`
> 响应体：`{"ok": true/false, "msg": "人类可读说明", "data": {...}}`
>
> 通道需在应用内「DSH 联动」菜单里打开。

---

## 目录

1. [快速上手](#1-快速上手)
2. [工程与存档](#2-工程与存档)（含 [**欢迎页模式**](#-欢迎页模式v3113很重要) / [app.new_project](#appnew_project在欢迎页也能用) / [**语义命令**](#25-工程语义命令v3117agent-理解工程的核心)）
3. [轨道与剪辑](#3-轨道与剪辑)（含 [clip 字段速查 / 跟随](#39-clip-字段速查哪些字段能直接写)）
4. [场景 / 幕 / 分支](#4-场景--幕--分支)
5. [立绘与角色](#5-立绘与角色)（含 [不透明度 alpha.*](#54-不透明度alpha) / [**音量声道 audio.***](#545-音量与声道audio) / [**跟随 follow.***](#546-跟随前一个片段follow) / [口型 lip.*](#55-口型lip) / [语音 voice.*](#56-语音voice) / [滤镜（场景/角色）](#565-滤镜filter--filmfilter--场景与角色滤镜))
6. [台词](#6-台词)
7. [运镜（多段路径）](#7-运镜多段路径)
8. [氛围光效](#8-氛围光效)
9. [人物投影](#9-人物投影)
10. [滤镜 / 特效 / 转场](#10-滤镜--特效--转场)
11. [批量操作](#11-批量操作)
12. [导出](#12-导出)
13. [素材查询](#13-素材查询)
14. [历史与播放](#14-历史与播放)
15. [完整示例：从零做一段带运镜和光效的戏](#15-完整示例从零做一段带运镜和光效的戏)
16. [AI 使用时必须知道的限制](#16-ai-使用时必须知道的限制)

---

## 1. 快速上手

最小可用流程：

```json
{"cmd": "project.new", "args": {"width": 1920, "height": 1080, "fps": 30}}
{"cmd": "clip.add", "args": {"path": "D:/素材/教室.png", "start": 0, "dur": 5}}
{"cmd": "figure.add", "args": {"path": "D:/素材/素世.model", "x": 0.5, "y": 0.7}}
{"cmd": "say", "args": {"who": "素世", "text": "……", "dur": 2.5, "t": 0.5}}
{"cmd": "export.run", "args": {"kind": "video"}}
```

**通用约定**
- 时间单位一律是**秒**（浮点）
- 坐标 `x`/`y` 是**相对舞台的 0~1 比例**（0.5 = 正中）
- `scale` 是倍数（1.0 = 原始尺寸）
- **改工程的命令**在主线程执行，成功会自动压一条撤销历史（`history.do undo` 可回退）
- 例外：`voice.*`、`assets.query`、`runtime.status/import`、`script.import` 的
  解析段在 **HTTP 线程直跑**（纯文件/网络 I/O，不碰界面）。好处是探测等
  TCP 超时不会卡住应用；代价是 **`voice.*` 不改工程、不进撤销栈**
- 返回 `ok: false` 时 `msg` 里一定有可行动的说明
- **走主线程的命令**回包超时是 **10 秒**（`_REPLY_TIMEOUT`），超时返回
  `ok:false`「主线程处理超时」。上面那些 HTTP 直跑的命令不受此限。
  视频导出是异步的（立即返回 `async: true`），不会有超时问题

### ⚠ 欢迎页模式（v3.11.3，**很重要**）

联动服务**在欢迎页就已经开启**（不需要先打开工程）。所以你要先判断当前在哪：

```json
{"cmd": "app.state", "args": {}}
// 欢迎页: {"ok":true,"data":{"welcome":true,"bound":false,"port":8765}}
// 工作台: {"ok":true,"data":{"welcome":false,"bound":true,"port":8765}}
```

**欢迎页阶段可用的命令**（只有这几条）：

| 命令 | 作用 |
|---|---|
| `app.state` | 查在欢迎页还是工作台 |
| `app.ping` | 连通性探针（回 `pong（欢迎页模式）`） |
| **`app.new_project`** | **新建工程并进工作台** |
| **`app.open_project`** | **打开已有工程并进工作台** |
| `app.welcome` | 从工作台回到欢迎页 |
| `runtime.status` | Python / 端口 / 绑定状态 |

其余命令一律回 **503**，`msg` 里会列出可用命令，`data.welcome=true`：

```json
{"ok": false, "msg": "未绑定工作台（当前在欢迎页）。可用命令：app.open_project / app.state / app.welcome / runtime.status", "data": {"welcome": true}}
```

> **典型 AI 流程**：连上 8765 → `app.state` 看在哪 → 欢迎页就
> `app.open_project` 进工程（或 `app.new_project` 从零开始）→ 之后
> 所有命令照常用。**不需要人工先点开工程。**

> **注意 `app.open_project` 有两套实现**（自动选，你无需关心）：
> 工作台模式下它带**未保存改动守卫**（有脏改动默认拒绝，要 `save:true`
> 或 `force:true`）；欢迎页模式下就是单纯的「打开并进工作台」。

---

## 2. 工程与存档

### `app.new_project`（**在欢迎页也能用**）

新建一个空视频工程并进入工作台。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| width | int | 1920 | 画布宽（16~8192） |
| height | int | 1080 | 画布高（16~8192） |
| fps | number | 30 | 帧率（1~240） |
| name | string | 空 | 窗口标题里显示的名字（不给就用「未命名视频工程」） |

```json
{"cmd": "app.new_project", "args": {"width": 1920, "height": 1080, "fps": 30}}
{"cmd": "app.new_project", "args": {"width": 1280, "height": 720, "fps": 24,
                                    "name": "第9话"}}
```

返回 `data`：`width` / `height` / `fps` / `name`。

> **两条新建命令的区别**：
>
> | 命令 | 在哪能用 | 作用 |
> |---|---|---|
> | `app.new_project` | **欢迎页 + 工作台**（任何阶段） | 建窗 → 建空工程 → 进工作台 |
> | `project.new` | 只在**已打开工作台**时 | 把**当前**工程的画布/帧率重置成新的空白 |
>
> 两者都能「从零开始」。要**新开一个工作室窗口**用 `app.new_project`；
> 想**就地清空当前工程**用 `project.new`。
>
> **参数校验是严格的**：`width=0` / `fps=0` / `width="abc"` 一律**报错**，
> 不会悄悄换成默认值。这类静默降级最难查 —— 你以为传了 720p，
> 实际建了 1080p。
>
> ⚠️ 范围：`width/height` 16~8192、`fps` 1~240，越界明确报错并回显收到的值。

### `project.new`
新建空白工程。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| width | int | 1920 | 画布宽 |
| height | int | 1080 | 画布高 |
| fps | number | 30 | 帧率（1~120） |

```json
{"cmd": "project.new", "args": {"width": 1920, "height": 1080, "fps": 30}}
```

> ⚠️ 与 `app.new_project` 不同，这条**只在已打开工作台时可用**。
> 在欢迎页调用会得到 503「未绑定工作台」。要「新开一个」用 `app.new_project`。

### `app.open_project`
在当前进程里**打开/切换**视频工程。**不重启、不关窗口。**

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| dir | string | — | **必填**，工程目录（需含 `video_project.json`） |
| save | bool | false | 有未保存改动时先保存再切 |
| force | bool | false | 丢弃未保存改动直接切 |

```json
{"cmd": "app.open_project", "args": {"dir": "D:/work/番剧/第二话"}}
```

返回 `dir` / `tracks` / `clips` / `restarted:false`。

> **未保存改动守卫**：当前工程有未保存改动时**默认拒绝**并返回
> `ok:false` + `data.dirty:true`。要切就给 `save:true`（先存）或
> `force:true`（丢弃）。这条是防止 AI 静默把用户的改动弄丢。
>
> **切换工程优先用它，不要用 `app.restart`** —— 不用重启、不留残留窗口、
> 不打断别的东西。`app.restart` 只在「需要重载代码/运行时」时才用。

### `app.restart`
**重启木偶制作进程**（可选：重启后直接打开某个工程）。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| dir | string | — | 重启后要打开的工程目录；给了就跳过欢迎页直接进 |
| delay | number | 0.5 | 延迟几秒再退（给 HTTP 回包留时间），0~30 |
| save | bool | false | 重启前先保存当前工程 |
| force | bool | false | 有未保存改动也重启 |

```json
{"cmd": "app.restart", "args": {"dir": "D:/work/番剧/第二话"}}
{"cmd": "app.restart", "args": {"force": true}}
```

返回 `restarted:true` / `pid`（新进程）/ `next_project` / `async:true`。

> ⚠️ **这条会让当前进程退出。** 回包先发出去，`delay` 秒后才真正退出，
> 所以调用方拿到 `ok:true` 是正常的，随后命令通道会短暂断开、稍后重连。
>
> ⚠️ **它会打断正在进行的视频导出。** 如果别的会话正在导出，先跟它确认。
> 需要「停导出但别关软件」请用 `export.stop`。
>
> 实现：写「待打开工程」记录（`%APPDATA%\MuppetStudio\_next_project.json`，
> 一次性 + 120 秒有效期）→ `QProcess.startDetached` 起新进程 → 当前进程走
> 正常退出序列（会停联动服务、销毁 WebEngine）。
> **不用 `os.execl`**：Windows 上替换镜像时 Qt 退出清理来不及跑，实测崩溃。

### `project.save`
保存当前工程。

| 参数 | 类型 | 说明 |
|---|---|---|
| path | string | 可选，给了就「另存为」 |
| force | bool | 强制覆盖磁盘上更新的文件（默认 `false`） |

> ⚠️ **默认不会覆盖比内存新的磁盘文件**。若工程在外部被改过（别的工具、
> 另开的工作台、`project.load` 之前的状态），保存会被**拒绝**并返回
> `ok: false`，说明「磁盘文件比内存新」。这是保护，不是 bug——确认要以内存
> 为准再传 `force: true`。
>
> 典型踩坑：`project.load` 载入 A 工程 → 又 load 了 B → `undo` 回到 A 的内容
> → 保存。此时 `proj_dir` 还指着 B，且 B 的磁盘文件可能更新，于是保存被拒。
> 换工程后请立刻保存一次，别隔着 undo 操作。

### `project.dof_blur`
景深模糊**总开关**（2026-12-25 新增）。

| 参数 | 类型 | 说明 |
|---|---|---|
| on | bool | 可选。不给 = 只查询；`true` 开启 / `false` 关闭 |

```json
{"cmd": "project.dof_blur", "args": {"on": false}}
```

返回 `data.dof_blur`（当前状态 bool）。

> - **关闭**时合成短路全部三类景深模糊：① setFocus 聚焦离焦、
>   ② setBlur 槽位附加虚化、③ 相机自动景深；**景深视差**（近大远小）
>   和**运镜**不受影响——开关只管「糊不糊」，不管「近大远小/镜头动不动」。
> - **开启**时移除 `proj["dof_blur"]` 字段（JSON 回到老工程形态）。
>   没有该字段的老工程缺省 = 开启，逐像素不变。
> - 只改内存工程；要落盘请接着 `project.save`。
> - 典型用法：布置/审片阶段嫌模糊糊脸看不清 → 关掉看帧；导出前再开回来。

### `preview.frame_errors`
读取**取帧失败**累计表（只读诊断，2026-12-25 新增）。

| 参数 | 类型 | 说明 |
|---|---|---|
| limit | int | 可选，最多返回条数（默认 50） |

```json
{"cmd": "preview.frame_errors", "args": {}}
```

返回 `data.rows`：`[{n, clip, kind, path, err, where}]`（按次数降序）、`data.total`。

> `compose_frame` 每轨取帧失败会被 try/except 吞掉继续合成（导出/预览
> 不中断），明细只记在 `video_export._FRAME_ERRS` 内存表里——**进程内
> 累计，进程重启清零**。「某条立绘轨突然不渲染」类问题先跑这条命令，
> `where` 会标明 `compose/plain`（无滤镜路径）还是 `compose/layered`
> （分层路径），`err` 是真实异常文本（`类型: 消息`）。

### `project.load`
从磁盘**加载**一个视频工程（`script.import` 之后、或要接管别人做好的工程时用）。

| 参数 | 类型 | 说明 |
|---|---|---|
| dir | string | **必填**，工程目录（里面要有 `video_project.json`） |
| path | string | `dir` 的别名，二选一 |

```json
{"cmd": "project.load", "args": {"dir": "D:/work/番剧/第一话"}}
```

返回 `data`：`dir` / `tracks` / `clips` / `dialogue` / `voice` / `lip`。

> 与 `script.import` 的区别：`script.import` 是**从 WebGAL 脚本反向**建工程，
> `project.load` 是直接读**已有的工程存档**。两者都不弹文件框。
>
> ⚠️ 载入会**无条件覆盖内存里的工程**（它本来就是「我要这份」）。载入前后各
> 压一条历史；但注意 `undo` 只会还原 `proj` 内容，**`proj_dir` 不会被还原**——
> 撤销到别的工程之后，后续 `project.save` 仍然写新目录。要换工程就在换完
> 之后立刻保存一次，别指望靠 undo 退回旧工程再存。

### `state.get`
查当前工程状态（**每次操作前先查一次是个好习惯**）。

无参数。返回 `data`（实测字段，**旧文档里写的 `duration` / `track_count` /
`clip_count` / `dialogue_count` / `act_id` / `playhead` 都不存在**）：

| 字段 | 类型 | 说明 |
|---|---|---|
| tracks | int | 轨道数 |
| clips | int | 所有轨道上的 clip 总数 |
| dialogue | int | 台词条数 |
| t | number | 当前播放头（秒） |
| playing | bool | 是否在播 |
| port | int | 联动端口 |
| proj_w / proj_h | int | 画布宽高 |
| proj_fps | number | 帧率 |

```json
{"cmd": "state.get", "args": {}}
```

> 想要工程总时长用 `track.list` 返回的 `data.duration`，`state.get` 里没有。
> 想要当前幕信息用 `act.list`。**字段名以本表为准**——按旧文档写
> `data.dialogue_count` 会拿到 `undefined` 而不是报错，很容易误判成「工程是空的」。

---

## 2.5 工程语义命令（v3.11.7，**Agent 理解工程的核心**）

`state.get` 只给「4 条轨 / 86 个片段 / 147 句台词」这种**数量**。
它不知道画面里有什么、角色在什么位置、这一刻有没有台词。

下面 4 条命令补上「语义」。它们**不新写采样逻辑** —— 全部复用
`video_model` 里导出/预览已在用的同一套函数（`layout_at_abs` / `alpha_at` /
`gain_at` / `pan_at` / `inherited_of` / `_active_fx`），所以**与成片口径一致**。

> **推荐阅读顺序**：`project.summary`（我该从哪下手）
> → `timeline.sample`（这一刻发生了什么）→ `clip.inspect`（这个片段存了什么）

### `timeline.sample` ★ 最关键

某一时刻的**完整画面语义**——角色在哪、多大、多透明、有什么滤镜、
有没有台词、什么 BGM。**关键帧、跟随、alpha、滤镜全部已合并成最终值。**

| 参数 | 类型 | 说明 |
|---|---|---|
| `time` | number | 绝对时刻（秒）。缺省 = 当前播放头 |
| `clip_id` | string | 只采样这一个片段 |
| `time_in_clip` | bool | true 时把 `time` 解释为「该 clip 内相对秒」（需给 `clip_id`） |
| `detail` | string | `full`（默认）/ `brief`（省掉 filter 明细） |

```json
{"cmd": "timeline.sample", "args": {"time": 35.5}}
```

实测返回（真实 8话 工程，`msg` 就是一句话摘要）：

```jsonc
{
  "time": 35.5, "duration": 394.32,
  "canvas": {"w": 1920, "h": 1080, "fps": 30.0},
  "background": {
    "clip_id": "c2", "track": "BG", "file": "羽丘走廊（文化祭）.png",
    "layout": {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0},
    "filter": {"bloom": 0.6, ...}          // 11 个键
  },
  "figures": [
    {
      "clip_id": "c4_n2_x2_n1", "track": "FIG-爱音", "who": "爱音",
      "layout": {"x": 0.055, "y": 0.72, "scale": 0.85, "rot": 0.0},
      "alpha": 1.0,
      "follow": {"enabled": true, "from_clip": "c4_n2_x1",
                 "inherited_layout": {"x": 0.055, ...}},
      "slot": "fig-left",
      "filter": {...}
    }
  ],
  "audio": {
    "tracks": [{"track": "BGM", "gain": 1.0, "pan": 0.0, ...}],
    "dialogue": [{"who": "爱音", "text": "那就停一下。停完了再念。我在这儿。",
                  "t": 33.8, "dur": 3.2, "progress": 0.53,
                  "voice": {"file": "vc_0007.wav", "dur": 3.1}}]
  },
  "effects": {},          // 幕级 effects（按 target）
  "notes": ["画面人物 2 位：爱音、灯", "1 句台词正在播放"]
}
```

**关键点**：

- `layout` 是**合并后**的值（自己的关键帧 + 跟随继承，与导出一致）
- `follow.inherited_layout` 单独给出「继承来的那部分」，
  便于判断「这个位置是它自己设的，还是跟前面片段来的」
- `layout_keyframes.channels` 告诉你哪些通道有动画
- 每个立绘带 `slot`（`fig-left` / `fig-center` / `fig-right`）和 `camera`（若有运镜）

> 为什么需要它：木偶现在有 keyframes、`follow_prev`、clip 级滤镜、
> 多层音频。**原始字段 ≠ 最终呈现**。Agent 想知道「某一刻画面长什么样」，
> 只能靠这个命令。

### `project.summary`

全片视角的概览：时长、轨数、**各角色出场统计**、台词/配音覆盖、
滤镜/关键帧/跟随的使用量，以及**已能看出来的问题**。

```json
{"cmd": "project.summary", "args": {}}
```

实测返回（8话）：

```jsonc
{
  "duration": 394.32, "duration_text": "6分34秒",
  "canvas": {"w": 1920, "h": 1080, "fps": 30.0},
  "tracks": {"video": 3, "audio": 1, "total": 4},
  "clips": 86,
  "characters": [
    {"who": "爱音", "track": "FIG-爱音", "clips": 45, "total_sec": 394.3, "with_kf": 21},
    {"who": "灯",   "track": "FIG-灯",   "clips": 27, "total_sec": 228.4, "with_kf": 8}
  ],
  "effects": {"filters": 79, "layout_keyframes": 29, "follow_on": 72,
              "alpha_animated": 0, "fades": 0, "gain_changed": 0, "pan_changed": 0},
  "dialogue": {"total": 147, "voiced": 38,
               "by_who": {"": 109, "爱音": 23, "灯": 15}},
  "missing_assets": 0,
  "notes": ["109/147 句台词没有配音", "79 个片段带滤镜"]
}
```

**`dialogue.by_who` 里的空串是关键信号**：那是**没标角色**的台词
（旁白或漏填）。这类台词 `lip.auto` 无法按角色匹配，只能退回时间重叠
——同屏多人时会串台。上面 8话 有 109 句属于这种情况。

### `dialogue.inspect`

台词 ↔ 角色 ↔ 配音 ↔ 口型 的对应关系。

| 参数 | 类型 | 说明 |
|---|---|---|
| `who` | string | 只看某角色的台词 |
| `only` | string | `unvoiced` 只看没配音的 / `voiced` 只看有配音的 |
| `limit` | int | 最多返回多少条（默认全部） |

```json
{"cmd": "dialogue.inspect", "args": {"only": "unvoiced", "limit": 20}}
{"cmd": "dialogue.inspect", "args": {"who": "爱音"}}
```

每条含 `index` / `t` / `dur` / `who` / `text` / `has_voice`；
有配音时附 `voice.file` / `voice.dur` / `voice.exists`；
若该 voice 被某个立绘 clip 绑了口型，还会给 `lip_bound_by`（clip id 列表）。

### `clip.inspect`

单个片段的**完整原始属性**（含 keyframes 全量）。

```json
{"cmd": "clip.inspect", "args": {"clip_id": "c4_n1"}}
```

| 字段 | 说明 |
|---|---|
| `start` / `dur` / `end` / `src_in` / `speed` | 时间与速度 |
| `source.kind` / `.file` / `.path` / `.exists` | 素材（`exists=false` 表示文件丢了） |
| `layout` | **原始** layout，含 `keyframes` 全量数组 |
| `has_layout_keyframes` | 有没有 ≥2 帧 |
| `filter` | clip 级滤镜全部键 |
| `follow_prev` / `follow_explicit` | 是否跟随 / 是否显式设置过 |
| `follow_result` | 跟随的**实际继承结果**（含 from_clip） |
| `alpha` | 三层：`static` / `keyframes` / `fade_in_ms` / `fade_out_ms` / `enabled` |
| `audio` | 两层：`gain`+`gain_keyframes` / `pan`+`pan_keyframes`（仅音频源） |
| `performance` | `motion` / `expression` / `lip` |

> **`clip.inspect` vs `timeline.sample` 的区别**：
> `inspect` 给「这个片段自己存了什么」（原始）；`sample` 给「某时刻最终
> 呈现什么」（合并后）。**改之前 inspect 看原貌，改之后 sample 验结果。**


### `project.validate` ★ 导出前必跑

工程自动体检，**六类检查统一出口**。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `cats` | string/array | 全部 | 只跑某几类：`素材` / `时间轴` / `动画` / `画面` / `音频` / `导出` |
| `samples` | int | 8 | 画面抽样点数（1~60） |
| `render` | bool | true | 是否做渲染检查（`false` 更快，但查不出黑帧） |
| `out_dir` | string | 用户主目录 | 检查磁盘空间用哪个目录 |

```json
{"cmd": "project.validate", "args": {}}
{"cmd": "project.validate", "args": {"cats": "素材,导出", "render": false}}
```

返回统一格式：

```jsonc
{
  "status": "ok" | "warning" | "error",
  "errors": [...], "warnings": [...], "infos": [...],
  "repairable_count": 16,
  "checks": {
    "素材":   {"checked": 86, "errors": 0, "warnings": 0, "infos": 0},
    "时间轴": {"checked": 86, "errors": 0, "warnings": 0, "infos": 0},
    "动画":   {"checked": 116, "errors": 0, "warnings": 14, "infos": 0},
    "画面":   {"checked": 9, "errors": 0, "warnings": 0, "infos": 0},
    "音频":   {"checked": 148, "errors": 0, "warnings": 2, "infos": 0},
    "导出":   {"checked": 1, "errors": 0, "warnings": 0, "infos": 0}
  },
  "duration": 394.32,
  "summary": "16 个警告；16 项可修（首要：表情 'anon/nf02' 不在已知表情表里 @ FIG-爱音 / c31）"
}
```

每条 issue：

```jsonc
{
  "code": "EXPR_UNKNOWN", "severity": "warning", "category": "动画",
  "location": "FIG-爱音 / c31",
  "message": "表情 'anon/nf02' 不在已知表情表里",
  "suggested_fix": "用 catalog.get kind=expression 查可用键"
}
```

### 六类各自的检查项（issue code 速查）

| 类 | code | 严重度 | 含义 |
|---|---|---|---|
| 素材 | `SOURCE_MISSING` | error | 文件/目录不存在 |
| | `SOURCE_EMPTY` | error | 0 字节 |
| | `MODEL_INCOMPLETE` | warn | 模型目录缺 `model.json` |
| 时间轴 | `TIMELINE_OVERLAP` | warn | 同轨视频片段重叠 |
| | `CLIP_ZERO_DUR` | error | 片段时长为 0 |
| | `CLIP_OVERFLOW` | warn | 超出工程时长（尾部会被截） |
| 动画 | `MOTION_UNKNOWN` | warn | 动作不在已知表 |
| | `EXPR_UNKNOWN` | warn | 表情不在已知表 ★ **最常见** |
| | `KF_MALFORMED` | error | `layout.keyframes` 不是数组 |
| | `KF_SINGLE` | info | 只有 1 帧（等于静态，不会动） |
| | `LIP_ORPHAN` | warn | 口型绑定的语音已被删 |
| 画面 | `NO_BACKGROUND` | warn | 该时刻没有背景层 |
| | `FIGURE_OUT_OF_BOUND` | warn | 人物中心在画面外 |
| | `FIGURE_TOO_SMALL` | info | `scale < 0.15` |
| | `FIGURE_TRANSPARENT` | info | `alpha < 0.02` |
| | `FRAME_BLACK` | error | 渲染出来几乎全黑 |
| 音频 | `VOICE_MISSING` | warn | N/M 句台词没配音（**汇总成 1 条**） |
| | `VOICE_FILE_MISSING` | error | 配音文件不存在 |
| | `AUDIO_CLIPPING` | warn | 混音削波 |
| | `AUDIO_SILENT` | warn | 整条混音几乎静音 |
| | `AUDIO_OVERFLOW` | warn | 语音超出工程时长 |
| | `VOICE_MIX_FAILED` | error | 有配音混音失败（已从成片消失） |
| 导出 | `EXPORT_NO_FFMPEG` | error | 找不到 ffmpeg |
| | `EXPORT_RESOLUTION` | error | 画布尺寸异常 |
| | `EXPORT_NO_MULTIPLE` | warn | 宽高不是偶数（h264 要求） |
| | `EXPORT_FPS` | warn | 帧率异常 |
| | `EXPORT_DISK_LOW` | error | 输出盘 < 1 GB |
| | `EXPORT_DISK_TIGHT` | warn | 空间不足估计量的 2 倍 |

### 实测：在真实 8话 上查出 14 个真问题

```
warning  EXPR_UNKNOWN × 14
  表情 'anon/nf02' 不在已知表情表里 @ FIG-爱音 / c31
  表情 'anon/nf01' 不在已知表情表里 @ FIG-爱音 / c35
  表情 'tomori/nf02' 不在已知表情表里 @ FIG-灯 / c16
  ...（爱音 7 个 + 灯 7 个）
```

**这是真问题，不是误报**（已核实）：

1. `motion_table.expression_ids()` 有 258 个表情，`anon/` 开头 28 个，
   **没有 nf 系列**
2. 把 `asset_library/figure/{anon,tomori}/**/model.json` 全扫一遍 ——
   **所有模型目录的 `Expressions` 都是空的（0 个）**
3. 所以 `anon/nf01` 既不在表里、也不在模型里 → **永远不生效**

`set_preset()` 遇到无效 ID 不崩，只是静默不生效 ——
典型的「看着设了、其实没效果」。以前没有任何地方能发现。

> **`render=false` 的语义**：不做渲染检查时，`infos` 里会有一条
> `VISUAL_SKIPPED` 明确说明「画面检查跳过了」。
> **不会假装检查过** —— 没检查就是没检查。

### `filter.keyframe` —— 镜内滤镜渐变（v3.11.10）

**为什么加这个**：参考片实测有 **5 段镜头内部的明度渐变**
（例如「68.1s 起 −90.6/1.63s 渐暗进黑场」）。在此之前 Muppet 的滤镜是
「整段一个静态值」，做不出这种手法。

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | 必填 |
| `t` | number | **clip 内相对**秒。缺省 = 当前播放头 |
| `params` | object | 这一帧的**整组**滤镜参数（与 `filter.set` 同格式） |
| `remove` | bool | `true` 删除该处的关键帧 |

```json
// 6 秒片段：从暗（35%）平滑变到亮（180%）——即"渐亮出场"
{"cmd": "filter.keyframe", "args": {"clip_id": "bg1", "t": 0.0,
  "params": {"brightness": 0.35}}}
{"cmd": "filter.keyframe", "args": {"clip_id": "bg1", "t": 6.0,
  "params": {"brightness": 1.8}}}

// 反向：渐暗进黑场（参考片那 5 段就是这个手法）
{"cmd": "filter.keyframe", "args": {"clip_id": "c68", "t": 0.0,
  "params": {"brightness": 1.0}}}
{"cmd": "filter.keyframe", "args": {"clip_id": "c68", "t": 5.0,
  "params": {"brightness": 0.0}}}
```

**数据形状**：

```jsonc
clip["filter_keyframes"] = [
  {"t": 0,    "v": {"brightness": 0.35}},
  {"t": 6000, "v": {"brightness": 1.8}}
]
```

**关键语义**：

- **值是一整套滤镜参数**（不是单个数值）。两个关键帧之间**逐键插值**：
  缺的键用相邻帧补齐；布尔键（`glitchFilm` 等）不做插值，按 p<0.5 取前半帧。
- **≥2 帧才生效**；1 帧等于静态值（同一套规则，见 §alpha 优先级）
- **有关键帧时忽略静态 `clip["filter"]`** —— 否则「改了静态值看不到效果」
- 删到不足 2 帧时**整组清空**（而不是留 1 帧）。留 1 帧只会让人困惑
  「有帧为什么没效果」

**实测（6 秒 bg，0.35 → 1.8）**：

```
数据层:  t=0.0  0.350    t=3.0  1.075    t=6.0  1.800
画面均值: t=0.2  71.0    t=3.0  193.0    t=5.8  255.0
```

**这是 `filter.set` 的补充，不是替代**：

| 命令 | 用途 |
|---|---|
| `filter.set` | 改**静态**值（整段一个滤镜） |
| `filter.keyframe` | 改**某个时刻**的值（做渐变） |

> UI 上对应属性面板滤镜组右侧的 ◇ 按钮：在播放头处加/删关键帧，
> 值取当前滑块/预设那套参数。加了关键帧后面板回填**播放头处的采样值**，
> 拖播放头能看到数字连续变化。

> ⚠ **顺手修的一个量纲 bug**：面板回填滑块原来把倍率当百分数显示
> （`0.4` 显示成 `1%`、`1.8` 显示成 `2%`），因为读回时少乘了 100
> （写回时是对的 `/100.0`）。以前滤镜值大多在 1.0 附近所以不明显，
> 一有关键帧插值就露馅了。

### `effect` 字段：写命令的「效果自证」（v3.11.8）

**背景**：曾经修过 5 个**静默失效** bug，全都是「命令返回 ok:true、
数据写进工程了、但导出/预览里没生效」：

| bug | Agent 会看到 |
|---|---|
| 滤镜白名单缺 5 个键 | `filter.set` 成功，参数被校验丢掉 |
| `dotFilm` 未实现 | 键存进去了，渲染侧从没实现 |
| `bevel` 恒被跳过 | 参数生效了，但两条 bg 配方被 `if bevel<=0` 跳过 |
| `follow` 吞掉 keyframes | `follow.set` 成功，本片段位移动画被覆盖 |
| 立体声吞掉配音 | `audio.set pan` 成功，所有配音从成片消失 |

**Agent 无法自证** —— 只能看 `ok:true` 然后继续，直到成片错了才发现。

现在 `filter.set` / `follow.set` 的返回里带 `effect`，三层探针：

| 层 | 代价 | 抓什么 |
|---|---|---|
| `data` | 微秒 | 字段真的变了吗（含 **sanitize 丢键**） |
| `sample` | 亚毫秒 | **最终生效值**变了吗（调导出同一套采样函数） |
| `pixel` | ~26 ms | 画面真的变了吗（小尺寸渲染 diff，**需要显式开**） |

```json
// 默认只跑 data + sample
{"cmd": "filter.set", "args": {"clip_id": "c2", "params": {"brightness": 0.3}}}

// 要像素级验证就显式开
{"cmd": "filter.set", "args": {"clip_id": "c2", "params": {"brightness": 1.8},
                               "verify": "pixel"}}
```

返回示例（**参数被丢弃**的场景，最重要的一个）：

```jsonc
{
  "ok": true,
  "msg": "已设 c2 的滤镜（1 个键）；忽略无效键：__nonsense__",
  "data": {
    "dropped": ["__nonsense__"],
    "effect": {
      "level": "sample", "changed": true, "verified": true,
      "notes": ["数据层：filter 变了",
                "★ 这些键没存进工程：['__nonsense__']"],
      "sanitize": {"ok": false, "dropped": ["__nonsense__"],
                   "note": "这些键请求写入但没有存进工程（被校验丢弃或夹值了）"},
      "data": {"changed": true, "changed_keys": ["filter"]},
      "sample": {"changed": false, "changed_keys": []}
    }
  }
}
```

`verify: "pixel"` 时多一个：

```jsonc
"pixel": {"ok": true, "changed": true,
          "mean_diff": 180.13, "changed_pct": 100.0}
```

**怎么读它**：

| 你看到 | 含义 |
|---|---|
| `effect.changed: true` + `sample.changed: true` | 确实生效了 |
| `sanitize.dropped` 非空 | ★ **请求的键被丢了**，改参数或换命令 |
| `effect.changed: true` 但 `sample.changed: false` | 只改了数据，最终呈现没变（可能被关键帧/跟随覆盖） |
| `pixel.changed: false`（显式开 pixel 时） | ★ **画面没变** —— 这个改动没进渲染 |

> **`follow.set` 的特殊提示**：开跟随但 `sample.changed=false` 时，`msg`
> 会明确说「本片段的通道都有关键帧，跟随实际未改变画面」。
> 这不是错误 —— 跟随只在**没有关键帧的通道**上起作用（见 §3.4.1 按通道合并）。

> ⚠ **pixel 层为什么需要「预热」**：Live2D 源的 `frame()` 是有状态的，
> 每调一次推进内部状态。中间插一次渲染会导致后续帧不同。所以
> `render_probe` 会连续渲染 2 次取最后一次（settle），把状态推到稳定。
> 实测不做这一步会得到 mean 4.08 / 6.5% 的**假差异**。

---

## 2.6 画幅预设（v3.11.11）

参考片是 **854x360（21:9 宽银幕）**。以前只能用 `width`/`height` 手算像素，
还容易算错（21:9 在 1080 高时是 **2520** 宽，不是 2560）。

### `aspect.list`

列出所有画幅预设，含每个的宽高、实际比例、说明，以及**当前工程**的画幅。

```json
{"cmd": "aspect.list", "args": {}}
```

```jsonc
{
  "presets": [
    {"name": "16:9", "width": 1920, "height": 1080, "ratio": 1.778,
     "desc": "标准宽屏（B站/YouTube 默认）"},
    {"name": "21:9", "width": 2520, "height": 1080, "ratio": 2.333,
     "desc": "宽银幕（参考片用的这个比例）"},
    ...
  ],
  "current": {"width": 1280, "height": 720, "ratio": 1.778,
              "closest": "16:9"}
}
```

**可用画幅**（10 种）：

| 名字 | 默认宽高 | 比例 | 说明 |
|---|---|---|---|
| `16:9` | 1920x1080 | 1.778 | 标准宽屏（B站/YouTube） |
| `9:16` | 1080x1920 | 0.562 | 竖屏（短视频） |
| `4:3` | 1440x1080 | 1.333 | 传统电视 |
| `1:1` | 1080x1080 | 1.000 | 方形 |
| `21:9` | 2520x1080 | 2.333 | **宽银幕（参考片）** |
| `2.39:1` | 2520x1054 | 2.391 | 变形宽银幕 Anamorphic |
| `2.35:1` | 2520x1072 | 2.351 | 经典宽银幕 |
| `1.85:1` | 1920x1038 | 1.850 | 北美院线 Flat |
| `2:1` | 2160x1080 | 2.000 | Univisium |
| `854:360` | 854x360 | 2.372 | 参考片原始尺寸 |

**别名**：`宽银幕`/`cinema`/`widescreen` → 21:9；`竖屏`/`vertical`/`shorts` →
9:16；`1080p`/`hd` → 16:9；`方形`/`square` → 1:1；`21x9`（用 x 代替 :）也行。

### `project.new` 支持 `aspect`

| 参数 | 说明 |
|---|---|
| `aspect` | 画幅名（见上表，也认别名） |
| `height_hint` | 配 `aspect` 用：指定高度，宽度按比例算 |
| `width` / `height` | 不用 aspect 时直接给（老写法不变） |

```jsonc
// 21:9 全尺寸 -> 2520x1080
{"cmd": "project.new", "args": {"aspect": "21:9"}}

// 21:9 但只做 720p 高度 -> 1680x720（省渲染）
{"cmd": "project.new", "args": {"aspect": "21:9", "height_hint": 720}}

// 竖屏短视频
{"cmd": "project.new", "args": {"aspect": "9:16"}}
```

> **宽高自动取偶数** —— h264 要求宽高是 2 的倍数。预设值已经都是偶数，
> 按 `height_hint` 缩放时也会向上取到偶数。
>
> **`app.new_project` 同样支持 `aspect`**（欢迎页也能直接建 21:9 工程）。

---

## 2.7 滤镜键支持度（v3.11.11）

`stage_effects` 有 206 条预置特效，其中一部分用了**视频导出链不认识的键**
（WebGAL 引擎特有效果）。这类最坑：命令返回成功、数据也存进去了，
**导出画面却没有那个效果**，而且不报错。

### 实测分类（206 条）

| 分类 | 数量 | 占比 | 说明 |
|---|---|---|---|
| ✓ 完全生效 | 47 | 23% | 纯滤镜键，导出全认 |
| ~ 走运镜通道 | 149 | 72% | `setTempAnimation`，**导出支持**（运镜模块） |
| △ 部分降级 | 8 | 4% | 一部分键没人读 |
| ✗ 完全空操作 | 2 | 1% | 滤镜键全不认 |

**有效率 95%**。

> ⚠ 这个数字我算了**三遍**才对：
> ① 只解析 `setTransform` → 把 149 条 `setTempAnimation` 全判死（得 155 条空操作）
> ② 又把 `position`/`scale`/`x`/`y` 当滤镜键 → 镜头动画也判死
> ③ 才搞清 `video_export` **支持** `setTempAnimation`（1345 行起有专门模块）
>
> 教训：判定「空操作」必须同时知道 **(a) 指令类型 (b) 该类型走哪条消费通道**。

### 完全不生效的键（13 个）

| 键 | 含义 | 出现次数 |
|---|---|---|
| `reflectionFilm` | 倒影/水面滤镜 | 3 |
| `godrayFilm` | 丁达尔体积光 | 2 |
| `vignettingBlur` | 暗角模糊量 | 2 |
| `shockwaveFilter` | 冲击波 | 1 |
| `shakePower` / `shakeSpeed` | 镜头震动强度/频率 | 各 1 |
| `radiusAlphaFilter` | 圆形遮罩 | 1 |
| `lightX` / `lightY` / `lightAngle` / `lightIntensity` | 打光参数 | 各 1 |
| `red` / `blue` | 用了 `red`/`blue`，导出认 `colorRed`/`colorBlue` | 各 1 |

**完全空操作的两条**：

- `水下/波光粼粼` —— 全靠 `reflectionFilm`
- `黑化·深渊模式` —— 全靠 `radiusAlphaFilter`

### 怎么被发现的

两条路径，分工明确：

| 场景 | 拦截方式 |
|---|---|
| **新写入**死键 | `filter.set` 直接**丢弃**（不在白名单），回包 `dropped` 列表里有 |
| **老工程**里已有死键 | `project.validate` 报 `FILTER_KEY_DEAD` |

```jsonc
// filter.set 写 dead key 的返回
{"ok": true,
 "msg": "已设 bg1 的滤镜（1 个键）；忽略无效键：reflectionFilm",
 "data": {"dropped": ["reflectionFilm"], "dead_keys": []}}

// project.validate 报的（老工程）
{"code": "FILTER_KEY_DEAD", "severity": "warning", "category": "导出",
 "location": "BG / bg1",
 "message": "滤镜键 'godrayFilm' 在视频导出里不生效（丁达尔体积光（引擎特有））",
 "suggested_fix": "换用 colorRed/colorBlue 等导出认识的键"}
```

> **为什么老工程能存下死键**：白名单是 v3.11.1 才补齐的，更早的工程
> （或用 `filter.set` 之外的方式写的）可能带着这些键。所以两个入口都要查。

---

## 2.8 编辑事务与计划（v3.11.14）

### 为什么需要

Agent 完成「一个镜头调整」通常要调 5~8 条命令：

```
人物布局 + 运镜关键帧 + 背景滤镜 + 淡入淡出 + 音乐衔接
```

如果第 5 条失败，前 4 条**已经写进工程了** —— Agent 要么手工反向调用
撤销（它需要记住所有原值），要么留个半成品。

### 五条命令

| 命令 | 作用 |
|---|---|
| `edit.begin` | 开事务（拍快照 + 记 revision） |
| `edit.plan` | **只读预演**，报将改什么，不写工程 |
| `edit.commit` | 提交（进历史栈，人工 Ctrl+Z 也能退） |
| `edit.rollback` | 回滚（恢复快照） |
| `edit.status` | 查在不在事务里、几层、版本号 |

### 标准用法

```jsonc
// 1) 先预演（不写工程）
{"cmd": "edit.plan", "args": {"steps": [
  {"cmd": "filter.set", "args": {"clip_id": "bg1", "params": {"brightness": 0.5}}},
  {"cmd": "clip.rapidcut", "args": {"clip_id": "bg1", "count": 3}}
]}}
// -> {"ok": true, "msg": "预演 2 步全部可行：新增 2 个片段、修改 1 个片段",
//     "diff": {"added": ["c1","c2"], "tracks": [{"clip_id":"bg1", ...}]}}

// 2) 确认后开事务、执行、提交
{"cmd": "edit.begin", "args": {"label": "背景快切", "expected_revision": 3}}
{"cmd": "filter.set", "args": {"clip_id": "bg1", "params": {"brightness": 0.5}}}
{"cmd": "clip.rapidcut", "args": {"clip_id": "bg1", "count": 3}}
{"cmd": "edit.commit", "args": {"idempotency_key": "job-42-step-1"}}

// 3) 中途失败就回滚
{"cmd": "edit.rollback", "args": {"operation_id": "0bec06a3a325"}}
```

### `edit.plan` 的实现：**在深拷贝上真跑一遍**

不是靠静态分析猜。所以：

- 预演结果**与真实执行完全一致**（同一个 handler、同一份逻辑）
- 原工程**一点没动**（跑完 `finally` 里恢复）
- 任何一步失败都能准确报出是第几步、什么原因

实测：

```
预演 2 步全部可行：新增 2 个片段、修改 1 个片段
steps: [0] filter.set    ok=True  已设 bg1 的滤镜（1 个键）
       [1] clip.rapidcut ok=True  已切成 3 段（2 刀）；均分 3 段
diff:  added=['c1','c2']  tracks=[{clip_id:"bg1"}]
原工程: 未被修改 ✓
```

默认 `stop_on_error: true` —— 遇到第一个会失败的步骤就停，不继续
（继续执行基于错误状态的后续步骤没有意义）。

**计划里不能包含** `edit.*` 自身、`project.save`、`project.load`
（嵌套事务和存盘在预演里没有意义）。

### 三个 ID

| 字段 | 谁给 | 用途 |
|---|---|---|
| `project_revision` | 系统自增 | 每次 commit/rollback +1。让 Agent 发现「我读到的是旧版」 |
| `operation_id` | `edit.begin` 返回 | commit/rollback 时带上，防串事务 |
| `idempotency_key` | **调用方**给 | 网络重试不重复执行；同 key 返回首次结果 |

**`expected_revision` 是乐观锁**：

```jsonc
{"cmd": "edit.begin", "args": {"expected_revision": 3}}
// 若当前 rev 已是 5 -> 拒绝
// {"ok": false, "msg": "工程已变化（当前 rev=5，你读到的是 3）；请重新读取后再改"}
```

两个 Agent 同时改一个工程时，后到的会发现并停手，而不是互相覆盖。

### 嵌套

支持嵌套（`begin` 两次、`rollback` 一次只退最内层）。理由：Agent 可能
先开外层事务，调用子流程时子流程自己又开一层。

`rollback` 的 `to_depth` 可以一次退到指定层（0 = 全退）。

### 与 undo 的关系

`commit` 时**仍会 `push_history`** —— 所以人工 `Ctrl+Z` 也能一步退回
事务前。事务不是替代撤销，是补上「一组改动的原子性」。

---

## 2.9 语音合成（v3.11.15）

### 为什么需要

8话 有 **147 句台词，只有 38 句有配音**（109 句没配音）。

UI 早就能一句一句合成（剧本编辑器双击语音列），但联动命令一直**故意
不暴露** —— `voice_commands.py` 里原先写着「不暴露 voice.map / synth /
batch，那是 V2/V3 的事」。

结果：Agent 能把画面剪得很好，但没法把「让角色说话」这件事做完 ——
这是它独立交付成片的最后一道坎。

### 三条命令的分工

| 命令 | 作用 | 会写工程吗 |
|---|---|---|
| `voice.map` | 给角色**分配**参考音频 | 写"参考音频记忆"（不写 proj） |
| `voice.synth` | 合成**一句** | 写 `dialogue[i].voice` |
| `voice.batch` | **批量**合成 | 写多个 `dialogue[i].voice` |

### `voice.map` —— 先理清映射

合成时**必须**有该角色的参考音频，否则会串音色。所以先把映射理清、
确认过，再批量合成。

```jsonc
// 预演（不写记忆）
{"cmd": "voice.map", "args": {"dry_run": true}}
// -> {"mapped": [{"who":"爱音","ref":"19ギター拠本….flac",
//                 "lib_role":"千早爱音","note":"部分匹配"}], ...}
```

**★ 短名自动匹配全名**（这是本条命令最容易漏的地方）

工程里常写短名（`爱音` / `灯`），而参考音频库用全名（`千早爱音` / `高松灯`）。

`voice_refs.match_role(["千早爱音",...], "爱音")` 返回 **`None`** —— 它只做
精确+规范化匹配，**做不到**「短名是全名后缀」。实测：

```
pick_ref("爱音")     -> ""            （8722 段参考音频一段都找不到）
pick_ref("千早爱音") -> 有 8722 段可用
```

所以 `voice.map` 内部做四级解析：精确 → `match_role` → 部分匹配 →
反向部分匹配。返回的 `lib_role` 字段告诉实际用的是哪个全名。

> 不加这层的话，`voice.map` 会对所有短名角色报「库里没有」，
> 而库里其实满载 —— 这种「数据在但找不到」最难查。

`voice.map` 参数：

| 参数 | 说明 |
|---|---|
| `who` | 只处理这个角色（缺省 = 全部有台词的角色） |
| `ref` | 显式指定参考音频路径（缺省 = 自动挑） |
| `dry_run` | 只报告，不写记忆 |

**跳过的都记原因**（`skipped[].why`），常见三种：
「库里没有该角色」「配不出 prompt_text」「参考音频不存在」。

### `voice.synth` —— 合成一句

```jsonc
{"cmd": "voice.synth", "args": {"index": 18}}
{"cmd": "voice.synth", "args": {"t": 35.5}}
// -> {"ok": true, "msg": "已合成第 18 句（爱音，3.21s）",
//     "data": {"index": 18, "voice": {"path": "...", "dur": 3.21},
//              "elapsed_sec": 4.8}}
```

| 参数 | 说明 |
|---|---|
| `index` | 第几句（0 基）。与 `t` 二选一 |
| `t` | 按时刻就近定位（±1.5s 内） |
| `text` / `who` | 覆盖台词文本/角色（缺省用台词自身） |
| `timeout` | 超时秒数（默认 180，范围 10~600） |

**三条硬规则**：

1. **必须先有该角色的参考音频** —— 没有就**直接报错**，不回落引擎默认
   `ref.wav`（那是别的角色的声音，会串音色）
2. **时长为 0 视为失败** —— 不出声的配音比没配音更坑（以为有了）
3. **先校验参数，再探活** —— 反过来的话「index 越界」会被「服务不通」
   掩盖，用户看到"语音服务未就绪"而真实原因是参数错，白折腾一轮

### `voice.batch` —— 批量

```jsonc
// 先预演，看会做哪些
{"cmd": "voice.batch", "args": {"dry_run": true, "limit": 5}}
// -> {"planned": 5, "items": [{"index":0,"who":"爱音","text":"…"}]}

// 真做（建议先 limit 小量试）
{"cmd": "voice.batch", "args": {"who": "爱音", "limit": 20}}
// -> {"done": 19, "failed": 1, "elapsed_sec": 132.5,
//     "items": [{"index":18,"ok":true,"dur":3.21},
//               {"index":22,"ok":false,"msg":"找不到参考音频"}]}
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `who` | 全部 | 只做这个角色 |
| `only_missing` | **true** | 只做没配音的 |
| `limit` | 0（不限） | 最多做几句 |
| `dry_run` | false | 只列会做哪些 |
| `timeout` | 120 | 单句超时 |
| `stop_on_error` | false | 一句失败就停 |

**为什么逐句而不是一次性并发**：

- GPT-SoVITS 是**单实例**，并发会互相踩（结果串音/超时）
- 一句失败不该拖累其余（109 句里可能有几句参考音频缺失）
- 每句独立回报，Agent 能知道「哪几句没做成、为什么」

> **合成是同步阻塞的**。109 句 × 约 5 秒 ≈ 9 分钟，期间命令不返回。
> 建议先 `dry_run` 看规模，再 `limit: 5` 试跑，确认音色对了再放开。
>
> **必须 `project.save` 过**：`proj_dir` 不存在时合成无处落盘，命令会
> 直接报错（不会静默写到临时目录）。

### 完整工作流

```jsonc
// 1) 确认映射（不写状态）
{"cmd":"voice.map","args":{"dry_run":true}}

// 2) 确认后写映射
{"cmd":"voice.map","args":{}}

// 3) 试跑 5 句，听一下音色对不对
{"cmd":"voice.batch","args":{"limit":5}}

// 4) 没问题就放开
{"cmd":"voice.batch","args":{"limit":0}}

// 5) 补口型
{"cmd":"lip.auto","args":{}}

// 6) 体检
{"cmd":"project.validate","args":{"cats":"音频"}}
```

### 参考音频语种（v3.11.22）

#### 修掉的一个静默错误

`voice_refs` 的候选排序是 `(lang, name)`，而字符串排序里 **`"ja" < "zh"`**，
所以：

```
pick_ref("千早爱音")  ->  永远返回**日文**参考音频
（她有 ja 521 段、zh 5 段）
```

后果：**中文台词会用日文参考音频合成**，带日式口音。
不崩溃、不报错，只是效果不对 —— 这类最难发现。

> 这条是子代理做性能优化时顺手查出来的，不是这次引入的。
> 我没直接改排序，因为改了会让所有已有工程选中的文件变（静默行为变更）。

#### 修法：可选 `lang`，默认行为不变

| 用法 | 行为 |
|---|---|
| `pick_ref(role)` | **与旧版完全一致**（ja 优先） |
| `pick_ref(role, lang="zh")` | 只在该语种里挑 |
| 该语种没有 | **回退到全部**，并用 `pick_ref_ex` 的 `note="no_lang"` 说明 |

`voice_refs` 新增两个函数：

```python
pick_ref_ex(role, name="", root=None, lang=None)
#   -> (path, used_lang, note)
#      note == ""        正常
#      note == "no_lang" 该角色没这个语种，已回退

detect_text_lang(text)
#   -> "ja" / "zh" / ""
#      有假名 -> ja；有汉字或中文标点 -> zh；其余 ""
```

#### `voice.map`：按**该角色台词**的语种自动选

```jsonc
// 自动（推荐）：中文台词自动配中文参考
{"cmd":"voice.map","args":{"dry_run":true}}
// -> {"mapped":[{"who":"爱音","lang":"zh","want_lang":"zh",
//                "note":"部分匹配"}]}

// 显式覆盖
{"cmd":"voice.map","args":{"dry_run":true,"lang":"ja"}}

// 非法值
{"cmd":"voice.map","args":{"lang":"fr"}}
// -> {"ok": false, "msg": "lang 只能是 ja / zh（收到 'fr'）"}
```

**回退时不静默** —— `note` 会写明：

```
羽泽鸫  lang="ja"  note="精确匹配（★ 该角色没有 zh 参考音频，已回退 ja）"
```

#### `voice.synth` / `voice.batch`：逐句自动判

```jsonc
// 不传 lang -> 按这句台词自动判（中文台词用中文参考）
{"cmd":"voice.synth","args":{"index":0}}

// 强制
{"cmd":"voice.synth","args":{"index":0,"lang":"ja"}}
```

`voice.batch` 是**每句各自判**——一次批量里可能有中文也有日文台词。

`voice.synth` 回包带 `ref_lang` 说明实际用了什么：

```jsonc
{"index": 0, "who": "爱音", "text": "那就停一下…",
 "ref_lang": "zh", "voice": {"file": "…", "dur": 3.21}}
```

#### 实测

```
中文台词 → 爱音 lang='zh'   灯 lang='zh'     ← 修前永远是 ja
日文台词 → 爱音 lang='ja'
羽泽鸫（只有 ja）+ 中文台词 → 回退 ja，note 明确说明
pick_ref(lang='zh') 耗时 0.004s（性能没退化）
```

---

## 2.10 运动缓动（速度曲线，v3.11.16）

### 为什么需要

布局关键帧原本是**纯线性插值**：

```python
out[ch] = a * (1.0 - p) + b * p
```

人物平移看起来是「匀速滑动」，机械、没有重量感。真实动画几乎不用线性：
起步要加速、停之前要减速（ease in/out），或者带一点回弹。

### 数据形状

**每帧一个 `ease` 字段**，描述「从这一帧到下一帧」用什么曲线：

```jsonc
"layout": {
  "x": 0.1, "y": 0.5, "scale": 0.5, "rot": 0.0,
  "keyframes": [
    {"duration": 0,    "x": 0.1, "y": 0.5, "ease": "easeInOut"},  // 段0
    {"duration": 1500, "x": 0.5, "y": 0.5, "ease": "easeOut"},    // 段1
    {"duration": 1500, "x": 0.9, "y": 0.5}                        // 末帧无段
  ]
}
```

**为什么挂在起点帧**：直觉上「我这一段用 easeOut」指的是从这一帧出发的
那段，与 CSS `transition-timing-function` 挂在前一个状态同理；也符合
「我要人物缓入到这个位置」的说法。

### `ease.list` —— 查可用曲线

```jsonc
{"cmd": "ease.list", "args": {}}
// -> {"curves": [{"name":"backOut","cn":"惯性过冲","overshoot":true,
//                 "peak_min":0.0,"peak_max":1.1}, ...]}
```

`peak_min` / `peak_max` 是实际采样出的极值 —— **能直接看出哪些会过冲**。

### `figure.ease` —— 设曲线

| 参数 | 说明 |
|---|---|
| `clip_id` | 片段（缺省 = 当前选中） |
| `index` | 第几段（0 基）。段 i = 「第 i 帧 → 第 i+1 帧」 |
| `all` | 给**所有段**设同一条曲线 |
| `ease` | 曲线名（见下表，也认别名） |
| `reset` | `true` = 清掉缓动（回到线性） |

```jsonc
// 所有段统一用 easeInOut（最常用）
{"cmd": "figure.ease", "args": {"clip_id": "fig1", "ease": "easeInOut", "all": true}}

// 只改第一段，用惯性过冲
{"cmd": "figure.ease", "args": {"clip_id": "fig1", "index": 0, "ease": "backOut"}}

// 清除
{"cmd": "figure.ease", "args": {"clip_id": "fig1", "reset": true}}
```

### 14 条曲线

| 名字 | 中文 | 峰值范围 | 用途 |
|---|---|---|---|
| `linear` | 线性 | 0 ~ 1 | 匀速（缺省） |
| `easeIn` | 缓入 | 0 ~ 1 | 慢起快收 |
| `easeOut` | 缓出 | 0 ~ 1 | 快起慢停 |
| `easeInOut` | 缓入缓出 | 0 ~ 1 | **最常用**的平滑位移 |
| `easeInCubic` | 强缓入 | 0 ~ 1 | 起步更慢 |
| `easeOutCubic` | 强缓出 | 0 ~ 1 | 停下来更柔 |
| `easeInOutCubic` | 强缓入缓出 | 0 ~ 1 | 长距离移动 |
| `backOut` | 惯性过冲 | 0 ~ **1.1** | 冲过目标再回来，有重量感 |
| `backIn` | 起势后退 | **−0.1** ~ 1 | 先退一点再冲 |
| `backInOut` | 双向过冲 | **−0.1** ~ **1.1** | 两头都有惯性 |
| `bounceOut` | 落地弹跳 | 0 ~ 1 | 到位置后弹两下 |
| `elasticOut` | 弹性 | 0 ~ **1.37** | 来回振荡 |
| `stepStart` | 阶跃（起点跳） | 0 ~ 1 | 开局直接到终值 |
| `stepEnd` | 阶跃（终点跳） | 0 ~ 1 | 段末才跳 |

**别名**：`in` / `out` / `inOut` / `smooth`（= easeInOut）/ `back`（= backOut）/
`bounce` / `elastic` / `step` / `none`（= linear）。

### 实测：缓动真的改变画面

同一组关键帧（x 从 0.1 到 0.9，3 秒），在**段中点 t=1.5s** 采样：

```
linear    x=0.5000
easeIn    x=0.3000      ← 慢起：走得少
easeOut   x=0.7000      ← 快起：走得多
backOut   x=0.9702      ← 过冲：超过终点了
```

**导出像素验证**（linear vs easeIn @ t=1.5s）：

```
mean=18.600   差异像素=20.00%       ← 画面确实不同
终点 t=3.0s   mean=0.0000            ← 曲线只影响过程，终点一致
```

### ⚠ 两个必须注意的点

**① 过冲类是故意的，不是 bug**

`backOut` 峰值 **1.1**、`elasticOut` 峰值 **1.37**、`backIn` 谷值 **−0.1**。
插值层**不能把进度夹到 [0,1]**，否则「惯性」直接消失。
`easing.lerp` 的注释里专门标了这一点 —— 这是最容易写错的一处。

后果：过冲类会让画面**短暂超出目标位置**。如果目标位置靠画面边缘，
人物会短暂出画。此时应减小移动幅度或换曲线。

**② 向后兼容是硬要求**

`ease` 缺省 = `linear` = **现有行为逐像素不变**。实测：

```
无 ease vs ease=linear: mean=0.000000
```

老工程没有 `ease` 字段 -> 走线性 -> 与 v3.11.15 完全一致。

### UI

属性面板「运动缓动」下拉（滤镜组下方）：选一条曲线 -> 当前片段**所有段**
统一套用；「清除」按钮回到线性。

> 布局关键帧原本没有独立 UI（只能通过 `figure.move` 命令传），
> 所以缓动只做了「整片统一」这个最小接入。要逐段精细控制请用
> `figure.ease` 的 `index` 参数。

---

## 2.11 自定义贝塞尔缓动（v3.11.17）

### 为什么 14 条固定曲线不够

固定曲线是**离散枚举**，表达不了「先快后慢但结尾不要完全停」这种中间态。
真实剪辑常需要这种微调。

标准答案是 CSS 的 `cubic-bezier(x1, y1, x2, y2)`：

```
控制点 P0=(0,0)、P1=(x1,y1)、P2=(x2,y2)、P3=(1,1)
曲线参数 t ∈ [0,1]；x(t) 是时间、y(t) 是进度
```

`ease` 字段直接写这个字符串：

```jsonc
"keyframes": [
  {"duration": 0,    "x": 0.1, "ease": "bezier(0.4,0,0.2,1)"},
  {"duration": 1500, "x": 0.9}
]
```

### `figure.ease` 的三种写法

```jsonc
// ① 固定曲线名
{"cmd":"figure.ease","args":{"clip_id":"fig1","ease":"easeInOut","all":true}}

// ② 自定义贝塞尔（CSS 语法）
{"cmd":"figure.ease","args":{"clip_id":"fig1","ease":"bezier(0.4,0,0.2,1)"}}

// ③ 内置贝塞尔预设（省得记数字）
{"cmd":"figure.ease","args":{"clip_id":"fig1","preset":"strongBack"}}
```

**预设名**（`ease.list` 会返回全部 + 实测峰值）：

| preset | 曲线 | 峰值 | 用途 |
|---|---|---|---|
| `ease` | `bezier(0.25,0.1,0.25,1)` | 0 ~ 1 | CSS 默认，通用 |
| `easeIn` | `bezier(0.42,0,1,1)` | 0 ~ 1 | 慢起，离场 |
| `easeOut` | `bezier(0,0,0.58,1)` | 0 ~ 1 | 慢停，入场 |
| `easeInOut` | `bezier(0.42,0,0.58,1)` | 0 ~ 1 | 两头慢 |
| `backOut` | `bezier(0.34,1.56,0.64,1)` | 0 ~ **1.098** | 过冲约 10% |
| `strongBack` | `bezier(0.68,-0.55,0.27,1.55)` | **−0.093** ~ **1.093** | 两头都过冲 |
| `snap` | `bezier(0.16,1,0.3,1)` | 0 ~ 1 | 起步极快，末尾漫长 |
| `strongInOut` | `bezier(0.87,0,0.13,1)` | 0 ~ 1 | 中段极快 |

### 关键规则

**① x 会被夹到 [0,1]，y 不夹**

x1/x2 是**时间轴**上的控制点。CSS 强制它们在 [0,1] —— 否则 x(t) 不单调，
就无法由时间反解参数 t。所以 `bezier(-1,0,2,1)` 等价于 `bezier(0,0,1,1)`。

y1/y2 是**进度轴**上的控制点，**不夹** —— 过冲正是靠 y > 1 实现的：

```
bezier(0.2,0.5,0.8,2)   峰值 1.3364    ← y2=2 产生 34% 过冲
```

**② 字符串会规范化**

同一条曲线只有一种写法，否则 UI 回填和缓存会反复 miss：

```
"bezier(0.40, 0, .2, 1)"  ->  "bezier(0.4,0,0.2,1)"
"BEZIER(0.4,0,0.2,1)"     ->  "bezier(0.4,0,0.2,1)"
```

### 实现：这是**反解**问题

参数方程只能**先由 x 反解 t，再算 y**：

```
x(t) = 3(1-t)²t·x1 + 3(1-t)t²·x2 + t³
y(t) = 3(1-t)²t·y1 + 3(1-t)t²·y2 + t³
```

解法：**Newton-Raphson + 二分兜底**

- Newton 快（3~4 次收敛），但在 x(t) 导数接近 0 时会震荡
- 导数太小就转二分（区间必收敛）

实测精度：

```
反解回代最坏误差   3.2e-8         （20×4 组参数 × 19 个采样点）
bezier(0,0,1,1) vs linear   1.55e-10
```

**7 条极端曲线全部无异常**：`(0,0,1,1)` / `(1,1,1,1)` / `(0,1,1,0)` /
`(1,0,0,1)` / `(0.5,0,0.5,1)` / `(0,0,0,0)` / `(1,1,0,0)`。

> 为什么不用查表：查表要么精度不够（影响肉眼可辨的加速度），要么占内存。
> 这里只在**真正用贝塞尔**时才走迭代（14 条固定曲线仍走闭式函数，零额外开销）。

### 与 CSS 标准值对照（验证正确性）

`cubic-bezier(0.25, 0.1, 0.25, 1)`（即 CSS `ease`）：

| 时间进度 x | 本实现 | CSS 标准值 | 差 |
|---|---|---|---|
| 0.25 | 0.4085 | 0.4085 | <0.0001 |
| 0.50 | 0.8024 | 0.8024 | <0.0001 |
| 0.75 | 0.9599 | 0.9599 | <0.0001 |

---

### 运镜也能缓动（v3.11.18）

`camera.apply` 加三个参数：

| 参数 | 说明 |
|---|---|
| `ease` | 曲线名（14 条固定曲线 或 `bezier(...)`） |
| `ease_all` | `true`（默认）= 所有段同一曲线 |
| `index` | 只给第几段设缓动（配 `ease_all:false` 用） |

```jsonc
// 缓慢推进 + 缓入缓出（最常用）
{"cmd":"camera.apply","args":{"preset":"缓慢推进","target":"fig-center",
                              "ease":"easeInOut"}}

// 自定义曲线（CSS 语法）
{"cmd":"camera.apply","args":{"preset":"缓慢推进","target":"fig-center",
                              "ease":"bezier(0.4,0,0.2,1)"}}

// 多段里只改第 2 段
{"cmd":"camera.apply","args":{"keyframes":[...],"target":"fig-center",
                              "ease":"backOut","ease_all":false,"index":1}}
```

### ★ 这里发现一个「注释骗了自己三年」的 bug

`camera_path.sample_at` 的旧注释写着：

> 线性插值——引擎 setTempAnimation 的 ease 由引擎负责，这里的采样只
> 用于编辑器预览与校验，不需要实现缓动曲线。

**这句话在 WebGAL 引擎里是对的，但我们的视频导出没有引擎。**

`video_export.camera_at()` 直接调这个函数采样 —— 所以成片里的运镜
**从头到尾都是匀速的**，从来没有任何缓动。

> 教训：注释里写「这个函数只用于 X」时，要确认没有第二个调用方。
> 一旦有人拿它做 Y，那句注释就从「说明」变成了「陷阱」。
> 这类 bug **不会报错**，只是效果一直不对 —— 与本文档 §2.7 的
> 静默失效是同一族。

### 实测：成片里真的变了

**① 立绘位移动画**（320×180，亮块从 x=0.15 移到 0.85，1 秒）

导出两个 mp4，解码后量亮块质心：

```
帧    linear_x   easeIn_x   差
0     0.1578     0.1578     0.0000
5     0.2641     0.1672     0.0969
10    0.3828     0.2266     0.1562
15    0.4984     0.3234     0.1750     ← 最大差
20    0.6141     0.4609     0.1531
25    0.7328     0.6359     0.0969
30    0.8391     0.8391     0.0000     ← 到位后一致

位置差：最大 0.1750（归一化），平均 0.0565
末帧差：0.0000（曲线只影响过程）
```

**② 运镜（scale 推进）**

同样导出两个 mp4，量亮块面积占比：

```
帧    linear面积%   easeIn面积%
12    30.71         19.88
20    45.56         33.06
30    61.88         61.88        ← 到位后一致

面积差最大 12.50 个百分点
```

### 数据形状（与 layout 缓动同一口径）

`ease` 挂在**起点帧**上，会写进 `setTempAnimation` 的 JSON 里：

```jsonc
setTempAnimation:[
  {"duration":0,    "scale":{"x":1,"y":1}, "ease":"easeInOut"},
  {"duration":1000, "scale":{"x":2,"y":2}}
] -target=fig-center;
```

**向后兼容**：没有 `ease` 的指令**逐字段不变**（实测 `"ease" not in cmd`，
采样仍线性）。

---

## 2.12 工程自动修复（v3.11.19）

### 为什么需要

`project.validate` 能查出 33 类问题，但只给一句 `suggested_fix` 文本。
Agent 还得自己读工程、自己改、自己再验一遍 —— 这是「闭环验收」缺的最后
一环：**发现问题的能力有了，修复能力没有。**

### 两条命令

| 命令 | 改工程吗 | 用途 |
|---|---|---|
| `project.repair_plan` | **否** | 算出能修什么、会怎么修 |
| `project.repair_apply` | **是** | 执行自动修复 |

```jsonc
// 1) 先看方案（不改工程）
{"cmd":"project.repair_plan","args":{"render":false}}
// -> {"repairable":[{"code":"EXPORT_NO_MULTIPLE","count":1,
//                    "action":"宽高改成偶数（+1 像素）"}],
//     "need_confirm":[...], "no_fix":[...],
//     "summary":"可自动修 8 项，需确认 0 项，不可修 1 项"}

// 2) 执行（建议包事务，失败可回滚）
{"cmd":"project.repair_apply","args":{"in_transaction":true}}
// -> {"applied":[{"code":"EXPORT_NO_MULTIPLE","ok":true,
//                 "detail":"641x361 -> 642x362"}],
//     "status_before":"error", "status_after":"ok",
//     "remaining":"工程体检通过（6 类检查）"}
```

### ★ 分档原则：**有没有艺术判断**

自动修复绝不能改坏工程。所以严格分三档：

**✅ 可自动修（8 项）** —— 共同特征：**这些东西本来就没生效**，删了画面不变

| code | 修法 | 为什么安全 |
|---|---|---|
| `EXPORT_NO_MULTIPLE` | 宽高 +1 变偶数 | h264 硬要求，1 像素无观感影响 |
| `EXPORT_FPS` | 夹到 24/25/30/50/60 最近值 | 非法值本来就是错的 |
| `CLIP_ZERO_DUR` | 删零时长片段 | 零时长**永远不会被渲染** |
| `KF_MALFORMED` | 删损坏的 keyframes | 已经坏了，回退静态值 |
| `KF_SINGLE` | 删单帧 keyframes | 单帧等价静态值 |
| `FILTER_KEY_DEAD` | 删不生效的滤镜键 | 那些键**从来就不生效** |
| `EXPR_UNKNOWN` / `MOTION_UNKNOWN` | 删未知引用 | 无效引用 = 从未生效 |
| `LIP_ORPHAN` | 解绑失效口型 | 绑着也没用 |

**⚠️ 需确认（8 项）** —— 涉及用户意图，只报不动

`TIMELINE_OVERLAP`（该裁谁？）/ `CLIP_OVERFLOW`（缩片段还是拉长工程？）/
`VOICE_MISSING`（补配音要选音色）/ `VOICE_FILE_MISSING` /
`NO_BACKGROUND`（补什么背景是创作决定）/ `FIGURE_OUT_OF_BOUND`
（挪回来还是本来就想要出画？）/ `SOURCE_MISSING` / `SOURCE_EMPTY`
（素材丢了，程序无法凭空造）

**❌ 不修（15 项）** —— 环境问题或需人工判断

`FRAME_BLACK` / `AUDIO_CLIPPING` / `AUDIO_SILENT` / `AUDIO_NO_MIX` /
`AUDIO_OVERFLOW` / `VOICE_MIX_FAILED` / `MODEL_INCOMPLETE` /
`EXPORT_NO_FFMPEG` / `EXPORT_DISK_LOW` / `EXPORT_DISK_TIGHT` /
`EXPORT_RESOLUTION` / `FIGURE_TOO_SMALL` / `FIGURE_TRANSPARENT` /
`VISUAL_SKIPPED` / `MOTION_TABLE_UNAVAILABLE`

### ★ 核心安全标准：修复不能改变成片画面

所有「可自动修」项的判定依据就是这条。实测（一个同时有 8 类问题的工程）：

```
修复前渲染 -> 修复 -> 修复后渲染
尺寸 (361,641) -> (362,642)      ← 仅因取偶，符合预期
其他项：画面逐像素一致（mean diff < 1e-6）
```

修复前后**复检**：

```
status_before = "error"
status_after  = "ok"
remaining     = "工程体检通过（6 类检查）"
可自动修的项已清零 []
```

### 幂等

第二次调用返回「没有可自动修复的问题」，**不再改动**工程（逐字节比对）。

### `in_transaction`

`repair_apply` 支持 `in_transaction: true` —— 自动包一个事务，
失败可 `edit.rollback`。**有改动才 commit，无改动自动 rollback**。

### ⚠ 一个测试用例的坑（值得记）

第一版测试用 `"lip": {"voice": "__no_such_voice__"}` 造孤儿口型，
结果 `LIP_ORPHAN` 永远检不出来，看起来像「检测坏了」。

真实原因：`_sanitize_lip` 只收 `^vc:\d+$` 格式的 id，
非法格式**在 sanitize 层就被滤掉了**，`lip_bindings` 返回空。

真实孤儿场景必须是**合法格式 + 不存在的索引**（如 `vc:99` 而 dialogue
只有 1 条）。改成 `vc:99` 后立刻检出并修复。

> 教训：造测试数据时，非法输入可能被前面的校验层拦掉，
> 导致测的根本不是想测的那条路径。

---

## 2.13 整片缩略图总览（v3.11.20）

### 为什么需要

Agent 想「看懂整片结构」，原来的办法只有反复调 `snapshot` 或
`timeline.sample` —— 5 分钟的片子按 2 秒一个点就是 **150 次调用**，
每次都取一张全尺寸图。

参考方案里说得很准：

> Agent 读取 5 分钟视频，不必取 9000 张图片，而是每隔 2～5 秒生成
> 缩略图，先观察整体结构，再针对异常位置读取原分辨率画面。

### `preview.contact_sheet`

| 参数 | 默认 | 说明 |
|---|---|---|
| `samples` | 24 | 取几格（2~240） |
| `cols` | 6 | 每行几格（1~20） |
| `cell_w` | 自动 | 每格像素宽（总宽控制在 ~1600） |
| `span` | 整片 | `[s0, s1]` 只做这个区间 |
| `label` | true | 每格左上角画时间戳 |

```jsonc
{"cmd":"preview.contact_sheet","args":{"samples":24,"cols":6}}
// -> {"grid":[{"i":0,"t":8.21,"row":0,"col":0,
//              "stats":{"mean":160.3,"black_pct":0.0},
//              "has_bg":true,"figures":1,"diff_prev":null}, ...],
//     "image_path":".../muppet_sheet_20261215_161246_287_60dbc0f1.png",
//     "image_size":{"w":1596,"h":600},
//     "cols":6,"rows":4,"samples":24,
//     "span":[0.0,394.3],"step_sec":16.43,
//     "summary":"24 格（6×4），0.0~394.3s，亮度 75~160",
//     "warnings":["5 处画面大跳变（可能是硬切）：[41.08, 106.79, ...]"]}
```

**实测（8话，394 秒）：24 格只用 0.34 秒**，拼图 1596×600。

### ★ 为什么同时给图和数字

**Agent 绝大多数时候看不到图** —— `read_image` 只返回元数据
（2026-12-15 实测确认：`image/png image, 427x180 px, N bytes`，无像素内容）。

所以光给拼图没用，必须同时给可读的量化信息：

| 字段 | 用途 |
|---|---|
| `stats.mean` | 判断亮暗（黑场/白闪） |
| `stats.black_pct` | 该格有多少比例是纯黑 |
| `has_bg` | `false` = 掉背景，会是黑底 |
| `figures` | 在场人物数 |
| `diff_prev` | 与**上一格**的画面差异（判断硬切/慢变） |

实测输出（8话片段）：

```
t=8.21    mean=160.3  bg=True  figs=1  diff=None
t=24.64   mean=157.4  bg=True  figs=2  diff=6.24     ← 慢变
t=41.08   mean=85.6   bg=True  figs=2  diff=82.8     ← 硬切
t=73.93   mean=85.8   bg=True  figs=2  diff=0.0      ← 静止
t=106.79  mean=120.7  bg=True  figs=2  diff=58.77    ← 硬切

warnings: 5 处画面大跳变（可能是硬切）：[41.08, 106.79, 139.65, 287.52, 369.67]
```

**不看图也能判断全片结构。**

### 采样取「每格中心」

不从 `t=0` 开始 —— 否则第一张永远是片头（常是黑帧）。取中心更能代表该段：

```
span=0~9s，6 格 -> 时刻 [0.75, 2.25, 3.75, 5.25, 6.75, 8.25]
```

### ⚠ 每格至少 0.1 秒

若请求的格数使每格不足 0.1 秒，**自动降格**并在 `warnings` 说明：

```
请求 4 格，区间 0.3s -> 降为 3 格
warnings: "4 格在 0.300s 区间内每格不足 0.1s，已降为 3 格"

请求 4 格，区间 0.1s -> 报错
"区间 0.100s 太短：至少要 0.2s 才能分出 2 格（当前每格仅 0.050s）"
```

> 为什么必须有这条：0.05s 的区间分 4 格，每格渲染的是**同一帧**，
> 既没用又浪费。降格比报错友好，但连 2 格都放不下时只能报错。

### 文件名不撞（照 snapshot 的教训）

`snapshot` 曾因文件名只精确到秒，同一秒连拍两次覆盖同一文件、
两次拿到同一个 md5（实测踩过）。

`contact_sheet` 用 **秒 + 毫秒 + 4 字节随机 + 存在性重试**。
实测连续 5 次生成，5 个不同文件名。

### 典型工作流

```jsonc
// 1) 先看全片骨架（24 格，0.34 秒）
{"cmd":"preview.contact_sheet","args":{"samples":24}}

// 2) 发现 41s 附近有大跳变 -> 放大那一段
{"cmd":"preview.contact_sheet","args":{"span":[38,45],"samples":12}}

// 3) 对可疑时刻拿精确语义
{"cmd":"timeline.sample","args":{"time":41.08}}

// 4) 需要原分辨率某帧
{"cmd":"snapshot","args":{}}
```

---

## 2.14 三类滤镜 + 高斯模糊（v3.11.21）

### 分类改成三类

原来是两类（场景 13 / 人物 19），现在补上第三类：

| 类别 | 条数 | 作用层 | 典型用途 |
|---|---|---|---|
| **场景滤镜** | 13 | 只作用背景 | 背景压暗、环境色调 |
| **人物滤镜** | 19 | 只作用立绘 | 边缘光、人物调色 |
| **通用滤镜** | 19 | **任何层** | 高斯模糊、暗角、胶片、故障、柔光 |

**「通用」不是凑数** —— 它装的是与作用层无关的效果。强行归到场景/人物
会误导用户以为「模糊只能给背景用」。

### 通用滤镜的 5 个小组

| 组 | 条数 | 内容 |
|---|---|---|
| **模糊** | 6 | 轻微(2px) / 轻度(4) / 中度(8) / 重度(16) / 极致(32) / 失焦组合 |
| 暗角 | 3 | 轻暗角 / 重暗角 / 聚光 |
| 胶片 | 4 | 黑白 / 棕褐 / 老电影 / 颗粒感 |
| 电子 | 4 | 故障(RGB错位) / 故障(强) / 网点 / 像素化 |
| 柔光 | 2 | 柔光 / 强泛光(梦幻) |

### 高斯模糊：程度可调

**5 档预设**（`blur` = 高斯核半径，单位像素）：

| 预设 | blur | 效果 | 用途 |
|---|---|---|---|
| 轻微虚化 | 2 | 几乎看不出，柔化边缘 | 「镜头不太锐」 |
| 轻度虚化 | 4 | 柔焦，能看清表情 | 立绘常用的柔焦 |
| 中度虚化 | 8 | 看不清细节，能辨认人形 | **景深/失焦背景最常用** |
| 重度虚化 | 16 | 只剩色块轮廓 | 闪回、回忆 |
| 极致虚化 | 32 | 几乎纯色 | 转场过渡、梦幻 |

**实测模糊程度单调递增**（同一画面、不同 blur 的像素差异）：

```
轻微(2px)   diff=0.83
轻度(4px)   diff=1.84
中度(8px)   diff=2.93
重度(16px)  diff=4.88
极致(32px)  diff=8.57     ← 是轻微的 10 倍
```

**也可以直接给任意数值**：

```jsonc
// 只改模糊，保留其它滤镜键（增量语义）
{"cmd":"filter.set","args":{"clip_id":"bg1","blur":8}}

// 设为 0 = 移除模糊
{"cmd":"filter.set","args":{"clip_id":"bg1","blur":0}}

// 与其它参数组合（blur 是增量，可以和 set 一起给）
{"cmd":"filter.set","args":{"clip_id":"bg1",
  "set":{"brightness":0.9},"blur":12}}
```

范围 **0~64**（超出自动钳制）。`blur_label(N)` 会把数值翻译成人话
（`8 -> "中度"`、`12 -> "自定义 12px"`）。

> **为什么半径用像素而不是画布百分比**：`blur` 在导出链里就是
> `cv2.GaussianBlur` 的核半径。改成相对值会与既有工程/预览不一致。
> 1080p 下 `blur=8` 约等于「看不清脸但仍能辨认人」，这是最常用的档。

### `filter.catalog` —— 查三类目录

| 参数 | 说明 |
|---|---|
| `kind` | `role` / `scene` / `common` / `both` / `all`（缺省 `all`） |
| `group` | 只对 common 生效：模糊 / 暗角 / 胶片 / 电子 / 柔光 |
| `q` | 按名字/描述搜索 |

```jsonc
{"cmd":"filter.catalog","args":{}}
// -> {"kinds":[{"kind":"role","label":"人物滤镜","count":19}, ...],
//     "items":[{"kind":"common","name":"中度虚化",
//               "params":{"blur":8},"group":"模糊"}, ...],
//     "count":51,
//     "common_groups":[{"group":"模糊","count":6,"items":[...]}],
//     "blur_steps":[{"px":0,"label":"无模糊"},{"px":2,"label":"轻微"}, ...]}

{"cmd":"filter.catalog","args":{"kind":"common","group":"模糊"}}  // 6 条
{"cmd":"filter.catalog","args":{"q":"模糊"}}                      // 搜索
```

> ⚠ **`kind='both'` 的语义故意保持老含义**（人物 + 场景 = 32 条），
> **不改成三类** —— 既有调用方按这个语义写，改了一起静默变。
> 要三类全给请用 `kind='all'`（51 条）。

### UI

左侧滤镜页从两项变三项：**场景滤镜 / 人物滤镜 / 通用滤镜**。
通用滤镜内部再按 5 个小组分标题。

拖拽规则：

| 卡片类型 | 可拖到 |
|---|---|
| 场景滤镜 | 只能背景片段（拖错有明确提示） |
| 人物滤镜 | 只能立绘片段 |
| **通用滤镜** | **任何片段**（背景、立绘都行） |

> 通用滤镜的 payload kind 是 `filter_common`，时间轴据此**跳过层校验**。
> 场景/人物仍严格校验 —— 拖错会明确提示，不做静默降级（滤镜改的是
> 画面观感，静默不生效最难查）。

---

## 3. 轨道与剪辑

### `track.list`
列出当前幕所有轨道与 clip。**编排前必查。**

返回 `data.tracks[]`，每条含 `id` / `name` / `kind` / `hidden` / `clips[]`；
每个 clip 含 `id` / `start` / `dur` / `src_in` / `kind` / `path` /
`motion` / `expression` / `filter` / `layout`。

### `track.add`
新建轨道。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| kind | string | video | `video` 或 `audio` |
| name | string | 自动 | 轨道名（**立绘轨请用 `FIG-<角色名>`**） |
| act | string | 当前幕 | 目标幕 id |

### `clip.add`
往轨道加 clip。**这是最常用的命令。**

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| path | string | — | **必填**，素材绝对路径 |
| track | string | 自动 | 轨道名或 id。不给则按素材类型自动选 |
| start | number | 0 | 起点（秒） |
| dur | number | 素材长度 | 时长（秒） |
| src_in | number | 0 | 素材内入点（秒） |
| kind | string | 按扩展名推断 | `image`/`video`/`audio`/`puppet` |
| x, y, scale | number | — | 可选，直接设布局 |

```json
{"cmd": "clip.add", "args": {"path": "D:/素材/夜空.mp4", "start": 2.0, "dur": 6.0}}
{"cmd": "clip.add", "args": {"path": "D:/素材/bgm.mp3", "start": 0, "dur": 30}}
{"cmd": "clip.add", "args": {"path": "D:/素材/素世.png", "track": "FIG-素世",
                            "start": 0, "dur": 5, "x": 0.5, "y": 0.7, "scale": 1.0}}
```

### `clip.move`
| 参数 | 说明 |
|---|---|
| id | clip id |
| start | 新起点（秒）**或** |
| delta | 相对偏移（秒） |
| track | 可选，消歧用 |

### `clip.trim`
| 参数 | 说明 |
|---|---|
| id | clip id |
| dur | 新时长 |
| src_in | 新入点 |
| track | 可选，消歧用 |


### `clip.rapidcut` —— 批量快切（v3.11.13）

**为什么加这个**：参考片高潮段（110.5~122.3s）有 **24 个镜头，平均 0.603 秒、
最短 6 帧**。手工切 24 刀极麻烦；`clip.split` 一次只能切一刀，连调 24 次还有坑：

- 每次切完 id 会变（右段是新 id），下一刀的目标要重新定位
- 重复 id 时 `split_clip` 会切错轨道

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | 必填 |
| `durations` | array | 每段时长（秒）。最后一段吃剩余部分 |
| `frames` | array | 每段帧数（按工程 fps 换算） |
| `count` | int | 均分成 N 段（2~240） |
| `span` | [s0, s1] | 可选：只在片段这个区间内切 |

**四种给法一次只用一种**（`durations` / `frames` / `count`）。

```jsonc
// 均分 5 段
{"cmd": "clip.rapidcut", "args": {"clip_id": "c68", "count": 5}}

// 参考片高潮段的实际节奏（5 秒切成 8 镜）
{"cmd": "clip.rapidcut", "args": {"clip_id": "c68",
  "durations": [1.0, 0.6, 0.6, 0.3, 0.3, 0.4, 0.8, 1.0]}}

// 按帧数（30fps 下 15 帧 = 0.5 秒）
{"cmd": "clip.rapidcut", "args": {"clip_id": "c68", "frames": [15, 15, 30]}}

// 只切片段的后半段
{"cmd": "clip.rapidcut", "args": {"clip_id": "c68", "count": 6, "span": [5.0, 8.0]}}
```

**实测**（5 秒片段，请求 `[1.0, 0.6, 0.6, 0.3, 0.3, 0.4, 0.8, 1.0]`）：

```
切成 8 段：
  0.000 ~ 1.000  (1.000s)      2.800 ~ 3.200  (0.400s)
  1.000 ~ 1.600  (0.600s)      3.200 ~ 4.000  (0.800s)
  1.600 ~ 2.200  (0.600s)      4.000 ~ 5.000  (1.000s)
  2.200 ~ 2.500  (0.300s)
  2.500 ~ 2.800  (0.300s)
总长 5.000（与切前一致）
```

### 实现要点：**倒序切分**

正序切第一刀后，右段起点变了，后续切点坐标全要重算；
**倒序切则所有切点坐标始终有效**（后面的刀不影响前面的）。

这是本命令与「连续调 24 次 split」最本质的区别，也是它必须做成
一个命令、而不是让 Agent 自己循环的原因。

### 边界处理

| 情况 | 行为 |
|---|---|
| 时长和 **小于** 片段长度 | 末段**吃掉剩余**，`msg` 里说明补了多久 |
| 时长和 **大于** 片段长度 | **截断**到区间末尾，`msg` 里明确告警（不静默） |
| 某段短于 2 帧 | **报错**（快切没意义，肉眼看不到） |
| `count` 不在 2~240 | 报错 |
| 片段短于 0.05s | 报错 |
| `durations` 有 ≤0 | 报错 |

> **为什么最少 2 帧**：1 帧的镜头在 30fps 下是 0.033 秒，播放时
> 只是闪烁，不是"快切"。参考片最短 0.200s = 6 帧，是有意义的节奏。
>
> **不建议给 Live2D 立绘做 0.2s 快切**：同一张脸闪 6 次观感更差。
> 参考片是实拍/插画素材 + 柔焦/bloom 掩盖切换。立绘快切应配合
> 变化景别或表情，而不是纯切。

返回 `data`：

```jsonc
{
  "clip_id": "c68",
  "cuts": [4.0, 3.2, 2.8, 2.5, 2.2, 1.6, 1.0],   // 实际切点（倒序执行）
  "segments": [
    {"id": "c68", "start": 0.0, "dur": 1.0},
    {"id": "c68_x1", "start": 1.0, "dur": 0.6}
  ],
  "count": 8,
  "fps": 30.0,
  "span": [0.0, 5.0],
  "durations": [1.0, 0.6, 0.6, 0.3, 0.3, 0.4, 0.8, 1.0],
  "note": ""
}
```


### `clip.split`
在 t 处切两段。

| 参数 | 说明 |
|---|---|
| id | clip id |
| t | 切点（秒），必须在 clip 内部 |
| track | 可选，消歧用 |

### `clip.remove`
| 参数 | 说明 |
|---|---|
| id | clip id |
| track | 可选，消歧用 |

> ⚠️ **关于 clip id 重复**：导入的旧工程里 id 可能重复（不同轨上同 id）。
> 此时 `clip.move/trim/split/remove` **不带 `track` 会明确拒绝**并告诉你
> 重复出现在哪些轨——这是防止静默改错。两个解法：
> ① 传 `track` 指定；② 先跑 `batch.run action=fix_ids` 统一修唯一。

### 3.9 clip 字段速查（哪些字段能直接写）

`clip.add` 之后可以用 `filter.set` 等命令改参数，但有些字段**没有专门的
命令**，只能通过改工程数据或 UI 设置。这张表说明每个字段的归属、
默认值、以及「用哪个命令改」。

#### 画面类（video / image / puppet clip）

| 字段 | 默认 | 含义 | 改它的方式 |
|---|---|---|---|
| `layout` | 居中 1.0 | `{x, y, scale, rot, cover}`，x/y 是 0~1 相对坐标 | `figure.move` / `clip.add` 的 x/y/scale |
| `layout.keyframes` | 无 | 位置/缩放/旋转关键帧 | `figure.move {keyframes}`（见 [§5.3](#53-移动立绘figuremove)） |
| `alpha` | 1.0 | 静态不透明度 0~1 | `alpha.set {v: 0.5}` |
| `alpha_keyframes` | 无 | `[{t:毫秒, v:0~1}]`，**≥2 帧才生效** | `alpha.keyframe {t, v}` 单帧 / `alpha.set {keyframes:[...]}` 整组 |
| `fade_in_ms` / `fade_out_ms` | 0 | 淡入淡出时长（毫秒，>=16 才有效） | `alpha.set {fade_in: 500, fade_out: 300}` |

> `alpha.set` 一次只能做一件事（`keyframes` / `v` / `fade_*` / `clear`
> 四选一，混给会报错）—— 因为「既有关键帧又要静态值」意图不明确。
> `alpha.keyframe` 的 `t` 是 **clip 内相对秒数**（数据里存毫秒）。
| `filter` | 无 | 滤镜参数，26 个键 | `filter.set` / `film.filter` |
| **`follow_prev`** | **`true`** | **跟随前一个片段**（见 [5.46](#546-跟随前一个片段follow)） | `follow.set` |
| `motion` / `expression` | 空 | Live2D 动作/表情预设 | `motion.set` / `expression.set` |
| `lip` | 无 | `{voice: "vc:N", gain: 0.5~2.5}` 口型绑定 | `lip.bind` / `lip.auto` |

#### 音频类（audio / video clip，能出声的源才有）

| 字段 | 默认 | 含义 | 改它的方式 |
|---|---|---|---|
| `gain` | 1.0 | 静态线性增益 0~2.0 | `audio.set {gain}` |
| **`gain_keyframes`** | 无 | `[{t:毫秒, v:0~2.0}]` 音量关键帧 | `audio.set {gain_keyframes}` |
| **`pan`** | 0.0 | 声道 **-1 全左 ~ 0 居中 ~ +1 全右** | `audio.set {pan}` |
| **`pan_keyframes`** | 无 | `[{t:毫秒, v:-1~+1}]` 声道关键帧 | `audio.set {pan_keyframes}` |

> **这四个字段都已有专用命令**（`audio.set` / `audio.get`），
> 完整说明见 [5.45 音量与声道](#545-音量与声道audio)。
> 表格里的 `[{t:毫秒, ...}]` 是**数据层**的存储形态；
> 命令对外统一用「clip 内相对**秒数**」，自己转毫秒，你不用换算。

#### 「跟随」语义（`follow_prev`）

**缺键 = 开启**（用户要求「默认开启」）。开启时本片段自动继承
**同一轨道上前一个片段最后一帧**的属性：

- 位置 / 缩放 / 旋转（`layout`）
- 不透明度（`alpha`）
- `filter`

规则细节：

- 前驱有**关键帧动画**时，取它**末帧的采样值**（不是它的静态 layout）
- **不继承前驱的 `keyframes` 本身** —— 否则会重播一遍动画，
  而不是「从那个位置开始」
- 前驱会自己按 `start` 排序取，不要求时间上严丝合缝
- **无前驱时保持本片段自己的属性**（不强制重置成默认值）
- 只对**人物轨**（轨名 `FIG` 开头）生效

```json
// 关掉某片段的跟随（显式写 false；只删键会变回开启）
{"cmd": "project.load", "args": {"path": "..."}}
// 当前没有命令可改，用 UI：属性面板 ->「跟随前一个片段」取消勾选
```

> ⚠️ **注意与「不透明度关键帧」的交互**：本片段自己若有
> `alpha_keyframes` / `fade_in_ms`，则**自己的动画优先**，
> 不再用继承来的 alpha。位置/缩放/滤镜仍然继承。

---

## 4. 场景 / 幕 / 分支

| 命令 | 参数 | 说明 |
|---|---|---|
| `scene.set_bg` | `path` 或 `name` | 设置背景（自动建/找 BG 轨） |
| `act.list` | — | 列出所有幕 |
| `act.add` | `name` | 新增一幕（工程自动升级为多幕 v2） |
| `act.switch` | `act` | 切换当前幕 |
| `act.rename` | `act`, `name` | 改幕名 |
| `act.duplicate` | `act` | 复制一幕 |
| `act.remove` | `act` | 删除一幕（级联清引用） |
| `act.next` | `act`, `next` | 设幕尾续接目标 |
| `act.script` | `act` | 内存预览该幕脚本（不落盘） |
| `choice.set` | `act`, `cid`, `prompt`, `options[]` | 设置选择点 |
| `choice.remove` | `act`, `cid` | 删选择点 |
| `jump.set` | `act`, `t`, `when`, `target` | 条件跳转 |
| `jump.remove` | `act`, `index` | 按下标删条件跳转（**不是 `t`**） |
| `var.set` | `name`, `default` | 声明/更新工程级变量（**不是 `value`**） |
| `var.list` | — | 列出变量 |

---

## 5. 立绘与角色

### `figure.add`
加一条立绘 clip。

| 参数 | 类型 | 说明 |
|---|---|---|
| path | string | **必填**，图片/木偶工程目录/Cubism2 模型目录 |
| x, y | number | 0~1 相对坐标。**不给会按同屏人数自动分位** |
| scale | number | 缩放 |
| dur | number | 时长（默认 3600） |
| start | number | 起点 |
| motion | string | 动作键名 |
| expression | string | 表情键名 |

```json
{"cmd": "figure.add", "args": {"path": "D:/素材/素世", "x": 0.35, "y": 0.7}}
```

### `figure.move`
移动立绘。**静态定位**与**关键帧动画**两种用法，可同时给。

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | **必填**，目标立绘 clip |
| `start` | number | 时间轴起点（秒），可选 |
| `x` / `y` | number | 0~1 相对坐标 |
| `scale` | number | 缩放 |
| `rot` | number | 旋转角度（度） |
| `keyframes` | array | 布局动画关键帧（见下） |
| `clear_keyframes` | bool | `true` = 清掉动画，回到纯静态 |

**关键帧语义**（`kf[0].duration` 不参与，`kf[i].duration` = 从上一帧过渡到
这里的**毫秒数**；段内线性插值，超出总时长保持末帧）：

```json
{"cmd": "figure.move", "args": {
  "clip_id": "c21",
  "keyframes": [
    {"duration": 0,    "x": 0.32, "y": 0.70, "scale": 0.85},
    {"duration": 2000, "x": 0.50},
    {"duration": 1500, "y": 0.60, "scale": 1.10}
  ]}}
```

只写给出的通道，未写的通道沿用静态值。`kf[0]` 的通道值会回填到 `layout`
的静态字段，所以属性面板/`state.get` 看到的是动画起点。

回包里的 `_anim` 给出 `keyframes` / `channels` / `total_ms`，便于校验：

```json
{"ok": true, "msg": "已移动 c21（含 3 帧布局动画，共 3.50 秒）",
 "data": {"...layout...": "...",
          "_anim": {"keyframes": 3, "channels": ["scale","x","y"],
                    "total_ms": 3500.0}}}
```

> 非法 `keyframes`（非数组 / 少于 2 帧 / 没有任何 x/y/scale/rot 数值 /
> 通道不是数字）会**被拒绝且不写工程**，回包 `ok=false` 并说明原因。

> ★ **v3.11.1 修复：布局关键帧此前在成片里完全不生效。**
> 插值机制本身一直是对的（`layout_at(clip, t)` 能正确采样），但导出链
> 的四处调用全写成 `layout_at(clip)` —— **不传 t**，于是永远拿到静态
> 布局。表现：工程里能看到关键帧、属性面板也能改，导出不报错、帧数
> 正确，只是那个动画没动。
> 现在导出/舞台预览/WebGAL 预览统一走 `layout_at_abs(clip, t_abs)`
> （内部减 `clip.start`），大小/位置/旋转动画都会进成片。

### `figure.remove`
`clip_id`（目标 clip id）。

### `motion.set` / `motion.play` / `expression.set`
**三者都只认 `clip_id`**（不是 `id`，也不是 `who`）：

| 命令 | 参数 | 说明 |
|---|---|---|
| `motion.set` | `clip_id`, `name` | 设动作键名，写 `clip["motion"]` |
| `motion.play` | `clip_id`, `name` | 设动作并把播放头跳到该 clip 起点 |
| `expression.set` | `clip_id`, `name` | 设表情键名，写 `clip["expression"]` |

> ⚠️ 传 `id` 或 `who` 会报「找不到片段: 」（空串），因为代码只读
> `args["clip_id"]`。要按角色定位请先 `figure.add` 拿回 `clip_id`。

### 可用角色清单（slug → 中文名）

`figure.add` / `motion.set` / `lip.bind` 的 `who` 参数，以及素材库左侧的角色分类，
都用这一套 slug。**中文名和 slug 都认**（`tsugumi` / `羽泽鸫` / `鸫` 等价）。

| slug | 中文名 | 所属 | 现有模型数 |
|---|---|---|---|
| `tomori` | 高松灯 | MyGO | 91 |
| `anon` | 千早爱音 | MyGO | 84 |
| `soyo` | 长崎素世 | MyGO | 31 |
| `taki` | 椎名立希 | MyGO | 35 |
| `rana` | 要乐奈 | MyGO | 18 |
| `sakiko` | 丰川祥子 | Ave Mujica | 88 |
| `mutsumi` | 若叶睦 | Ave Mujica | 11 |
| `uika` | 三角初华 | Ave Mujica | 17 |
| `umiri` | 八幡海铃 | Ave Mujica | 14 |
| `nyamu` | 祐天寺若麦 | Ave Mujica | 3 |
| `mana` | 纯田真奈 | 其他 | 1 |
| `tsugumi` | 羽泽鸫 | Afterglow | 1 |
| `lib` | 其他 | — | 4 |

> 合计 402 个模型（2026-12-06 实测）。

> **v3.8.2 新增 `tsugumi`（羽泽鸫）**：Afterglow 鼓手，角色号 010。
> 现有模型 `school_winter-2023`（冬季校服），
> 40 个动作 / 12 个表情，与 MyGO 五人共用同一动作池
> （`PARAM_IMPORT__37`，跨角色通用）。
>
> 角色表定义在 `character_library.py` 的 `ROLE_INFO`（顺序 = UI 展示顺序）。
> 新角色要同时改三处才完整可用：
> 1. `character_library.py` 的 `ROLE_INFO`（决定 UI 分组，不改会归到「未命名」）
> 2. `bestdori_import.py` 的 `ROLE_IDS`（决定能否按中文名/slug 拉取）
> 3. 重建 `asset_index.json`（`character_library.items()` 读的是索引文件，
>    不是实时扫盘 —— 光有磁盘目录不刷新索引，素材库里看不到）

### `catalog.get`
| 参数 | 说明 |
|---|---|
| kind | `motion` / `expression` / `bg` / `bgm` / `model` |

---

## 5.4 不透明度（alpha.*）

给任意 clip（立绘 / 背景 / 图片 / 视频）设不透明度。**三层**，各有独立入口：

| 层 | 字段 | 效果 |
|---|---|---|
| **关键帧** | `clip["alpha_keyframes"]` | 逐帧变化（时间轴上有空心小圆点） |
| **淡入淡出** | `clip["fade_in_ms"]` / `fade_out_ms` | 两端线性过渡 |
| **静态** | `clip["alpha"]` | 整段恒定不透明度 |

### ⚠ 优先级（**必读，这是最容易错的地方**）

```
关键帧(>=2帧)  >  淡入淡出  >  静态
```

`video_model.alpha_at` 是**提前返回**：有 ≥2 帧关键帧就直接插值返回，
**根本不看** fade 和静态值。所以：

- 已有关键帧时再设 `v`（静态），画面**不会有任何变化**
  → 所以 `alpha.set v` 会**主动清掉**关键帧和 fade（否则你以为设了却没反应）
- 已有关键帧时再设 `fade_in`，两者**数据可以共存**，但生效的仍是关键帧
  → 回包的 `effective_source` 会告诉你当前真正生效的是哪一层

### `alpha.get`
读状态。**改之前先调它**。

```json
{"cmd": "alpha.get", "args": {"clip_id": "c21"}}
```

回包 `data`：

| 字段 | 说明 |
|---|---|
| `keyframes` | `[{"t": 毫秒, "v": 0~1}]`，按 t 升序 |
| `keyframe_count` | 帧数（< 2 等于静态，不生效） |
| `static` | 静态不透明度 |
| `fade_in_ms` / `fade_out_ms` | 淡入淡出时长 |
| `effective_source` | **当前真正生效的层**：`keyframes` / `fade` / `static` / `none` |
| `at_playhead` | 播放头处的采样值（播放头在片段内时才有） |

### `alpha.keyframe`
增 / 改 / 删**单个**关键帧。

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | **必填** |
| `t` | number | **clip 内相对**秒数；缺省 = 当前播放头 |
| `v` | number | `0~1` 或 `0~100`（> 1.5 视为百分数） |
| `remove` | bool | `true` = 删除该处的帧 |

```json
{"cmd": "alpha.keyframe", "args": {"clip_id": "c21", "t": 1.5, "v": 30}}
{"cmd": "alpha.keyframe", "args": {"clip_id": "c21", "t": 1.5, "remove": true}}
```

> `t` 对外是「clip 内秒数」，存进数据会自动换成**毫秒**。
> 这与 `figure.move` 的 layout keyframes 口径一致（都相对 clip 起点）。

### `alpha.set`
批量设置。**一次只能设一种**，混给会报错。

| 参数 | 说明 |
|---|---|
| `keyframes` | `[{"t": 秒, "v": 0~1或0~100}, ...]`，**整组替换**，需 ≥ 2 帧 |
| `v` | 静态不透明度（会清掉关键帧与 fade） |
| `fade_in` | 毫秒；`< 16` 视为清除 |
| `fade_out` | 毫秒；同上 |
| `clear` | `true` = 清掉全部 alpha 设置（回到 100%） |

```json
{"cmd": "alpha.set", "args": {"clip_id": "c21", "keyframes": [
  {"t": 0, "v": 0}, {"t": 2, "v": 100}, {"t": 5, "v": 40}]}}
{"cmd": "alpha.set", "args": {"clip_id": "c21", "fade_in": 800, "fade_out": 800}}
{"cmd": "alpha.set", "args": {"clip_id": "c21", "v": 55}}
{"cmd": "alpha.set", "args": {"clip_id": "c21", "clear": true}}
```

> `fade_in` + `fade_out` 是**同一次调用**给的（它们不冲突，属于同一层）；
> 但 `v` 不能和 `keyframes` / `fade_*` 混给。

### 典型用法：让一个人物淡入
```json
{"cmd": "alpha.set", "args": {"clip_id": "c21", "fade_in": 1200}}
```
### 典型用法：整段半透明（回忆闪回效果）
```json
{"cmd": "alpha.set", "args": {"clip_id": "c21", "v": 45}}
```
### 典型用法：先淡入再变暗（组合）
```json
// ① 先做关键帧动画
{"cmd": "alpha.set", "args": {"clip_id": "c21", "keyframes": [
  {"t": 0, "v": 0}, {"t": 1, "v": 100}, {"t": 4, "v": 35}]}}
// ② 确认生效层
{"cmd": "alpha.get", "args": {"clip_id": "c21"}}
//    -> effective_source 应为 "keyframes"
```

> 时间轴上有关键帧的 clip 会在底部显示小圆点：**空心**=未选中，
> **实心**=已选中（属性面板正在编辑该帧，可以通过 UI 继续微调）。

---

## 5.45 音量与声道（audio.*）

给**能出声的片段**（`source.kind` 是 `audio` 或 `video`）设音量和声道。
图片 / 立绘没有音轨，调这些命令会明确报错，不会静默无效。

| 层 | 字段 | 效果 |
|---|---|---|
| **音量关键帧** | `clip["gain_keyframes"]` | 逐帧变化（时间轴 ◇） |
| **音量静态** | `clip["gain"]` | 整段恒定增益 0.0~2.0 |
| **声道关键帧** | `clip["pan_keyframes"]` | 声音平滑地从左移右 |
| **声道静态** | `clip["pan"]` | 整段固定声像 |

### 声道取值范围（**必读**）

```
-1.0 = 全左      0 = 居中      +1.0 = 全右
```

不是「左声道/右声道」二选一，而是**连续的声像位置**。

> 工程里只要有任何 clip 的 `pan != 0` 或 `pan_keyframes` ≥ 2 帧，
> 导出就会自动切成**立体声**（`proj_uses_pan` 判定）；
> 全居中的工程仍输出单声道，体积和以前一样。

### ⚠ 优先级（与 alpha 完全一致）

```
关键帧(>=2帧)  >  静态值
```

所以 `audio.set gain`（静态）会**主动清掉** `gain_keyframes`，
反之设关键帧会清掉静态值 —— 否则你会「设了却没变化」。
回包的 `effective_source` 告诉你当前真正生效的是哪一层。

### `audio.get`

```json
{"cmd": "audio.get", "args": {"clip_id": "bgm_01"}}
```

回包 `data`：

```jsonc
{
  "mixable": true,
  "gain": {
    "keyframes": [{"t": 0, "v": 0.2}, {"t": 4000, "v": 1.8}],
    "keyframe_count": 2,
    "static": 1.0,
    "effective_source": "keyframes"      // keyframes / static / none
  },
  "pan": {
    "keyframes": [], "keyframe_count": 0,
    "static": 0.0, "effective_source": "none",
    "hint": "-1.0 = 全左，0 = 居中，+1.0 = 全右…"
  },
  "at_playhead": {"gain": 1.0, "pan": 0.0, "in_clip": 2.0}   // 播放头在片段内时才有
}
```

### `audio.set`

**一次只设一个字段**（与 `alpha.set` 同风格），混给会报错。

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | 必填 |
| `gain` | number | 0.0~2.0 静态音量（**0 = 静音**，1.0 = 原始） |
| `gain_keyframes` | array | `[{"t": clip内秒, "v": 0.0~2.0}]`，**≥2 帧**，整组替换 |
| `pan` | number | -1.0 ~ +1.0 静态声像 |
| `pan_keyframes` | array | `[{"t": clip内秒, "v": -1.0~+1.0}]`，**≥2 帧**，整组替换 |
| `clear` | string | `"gain"` / `"pan"` / `"all"` |

> **`t` 用「clip 内相对秒数」**（与 `alpha.set`、`figure.move` 一致），
> 数据层存毫秒。这是为了避免「你说第 3 秒，它其实指时间轴第 3 秒」。

### 典型用法

```jsonc
// ① 把 BGM 压低到 40%（配台词时垫底）
{"cmd": "audio.set", "args": {"clip_id": "bgm_01", "gain": 0.4}}

// ② 淡出：音量从 100% 平滑降到 0（4 秒片段）
{"cmd": "audio.set", "args": {"clip_id": "bgm_01",
  "gain_keyframes": [{"t": 0, "v": 1.0}, {"t": 4.0, "v": 0.0}]}}

// ③ 声音从左边移到右边（3 秒）
{"cmd": "audio.set", "args": {"clip_id": "sfx_03",
  "pan_keyframes": [{"t": 0, "v": -0.9}, {"t": 3.0, "v": 0.9}]}}

// ④ 语声偏左一点（对话者在画面左侧）
{"cmd": "audio.set", "args": {"clip_id": "vc:12", "pan": -0.35}}

// ⑤ 全部还原
{"cmd": "audio.set", "args": {"clip_id": "bgm_01", "clear": "all"}}
```

### 常见错误

| 现象 | 原因 |
|---|---|
| `该片段没有音轨（source.kind=image）` | 图片/立绘没有音轨，音量声道无意义 |
| `一次只能设一种（收到: gain, pan）` | 混给了多个字段，分多次调用 |
| `keyframes 至少要 2 帧` | 1 帧等于静态值，没有动画意义 |

---

## 5.46 跟随前一个片段（follow.*）

人物换表情/换动作常被切成多个 clip。手工把每段的位置/大小调一致很麻烦，
而且**前一段若有关键帧动画**，末帧位置往往不等于它的静态 layout。

**跟随**开启时，本片段自动继承同一轨道上**前一个片段在它结束时刻**的：

- 位置 / 缩放 / 旋转（`layout`）
- 不透明度（`alpha`）
- 滤镜（`filter`）

### 默认值（**必读**）

```
clip["follow_prev"] 缺键 = 开启
```

**默认开启**，显式写 `false` 才关闭。所以：

- 想知道当前状态，读 `follow.get` 的 `follow_prev`
- 想确保关闭，必须显式 `{"enabled": false}`（只是删键会变回开启）

### 规则细节

- 前驱会自己按 `start` 排序取，**不要求时间上严丝合缝**
- 前驱有关键帧时取它**末帧的采样值**（不是它的静态 layout）
- **不继承前驱的 `keyframes` 本身** —— 否则会重播一遍动画，
  而不是「从那个位置开始」
- **无前驱时保持本片段自己的属性**（不强制重置成默认值）
- 只对**人物轨**（轨名 `FIG` 开头）生效
- 本片段自己若有 `alpha_keyframes` / `fade_in_ms`，则**自己的动画优先**，
  不再用继承来的 alpha（位置/缩放/滤镜仍继承）

### `follow.get`

```json
{"cmd": "follow.get", "args": {"clip_id": "fig_灯_02"}}
```

回包 `data`：

```jsonc
{
  "follow_prev": true,          // 当前是否开启
  "explicit": false,            // false = 用的是默认值（没显式写过字段）
  "field": "follow_prev",
  "track": "FIG-灯",
  "is_figure_track": true,
  "prev_clip_id": "fig_灯_01",
  "inherited": {                // **当前真实继承到的值**（null 表示没继承）
    "layout": {"x": 0.25, "y": 0.5, "scale": 0.5, "rot": 0.0},
    "alpha": 0.35,
    "filter_keys": ["bevel", "brightness"]
  },
  "why_none": "…"               // inherited 为 null 时说明原因
}
```

### `follow.set`

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | 必填 |
| `enabled` | bool | true 开启 / false 关闭 |
| `clear` | bool | true 时删掉字段回到默认（= 开启） |

```jsonc
// 关掉某片段的跟随（让它用自己的 layout）
{"cmd": "follow.set", "args": {"clip_id": "fig_灯_02", "enabled": false}}

// 恢复默认（跟随开启）
{"cmd": "follow.set", "args": {"clip_id": "fig_灯_02", "clear": true}}
```

### 常见错误

| 现象 | 原因 |
|---|---|
| `只有人物轨（轨名 FIG 开头）的片段支持跟随` | 背景/音频轨没有「上一段接上去」的语义 |

---

## 5.5 口型（lip.*）

口型只对 **Live2D 立绘**有效（定格图 / PNG 没有 `PARAM_MOUTH_OPEN_Y`）。
一条链路三个环节：**立绘 clip 有 `lip` 绑定** → **语音落在片段区间内** →
**导出时按重叠语音逐帧 max 合并开口度**。任一环节断了，画面就是「嘴不动」。

> v3.7.0 起导出的口型是**多句合并**的：一个片段里只要时间上有几句语音重叠，
> 会各按 offset 烘焙包络再逐帧取 max，所以「一个片段绑一句」不再漏嘴；
> `lip` 为空时也会**按时间重叠自动匹配**，不再整段静止。
> 覆盖率 = 语音窗口内非零开口帧 / 语音窗口总帧，导出覆盖率 < 20% 会打
> `LIPWARN` 日志（每个片段一条），可用 `lip.cover` 提前查。

### `lip.status`
口型能力总览，AI 判断「这里能不能用口型」的第一入口。

| 参数 | 类型 | 说明 |
|---|---|---|
| role | string | 可选，只看这个角色的语音 |

返回 `figures` / `figures_live2d` / `voices` / `bound` / `usable` / `note`。

> **`figures_live2d` 判定口径（2026-12-01 修正）**：按**模型实际内容**判定
> ——目录里有 `model.json` 或 `*.model3.json` 即算 Live2D，同时兼容
> 「模型目录」「model.json 文件路径」「相对素材库路径」三种存法。
> 旧版只看路径是否以 `model.json` 结尾，而 `script.import` 存的是**目录**，
> 于是永远报「当前幕立绘都不是 Live2D」。若模型路径暂时失效（素材库搬迁），
> 会退回按路径形态判定，不会误报。

### `lip.list`
列出当前幕的**已绑定 / 未绑定**立绘与可绑语音候选。编排前先查它拿
`clip_id`、`voice_id`。绑定指向的语音被删后，该项带 `broken: true`。

### `lip.bind`
手动把立绘绑到某句语音。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| clip_id | string | — | **必填**，立绘 clip id |
| voice_id | string | — | 语音 id，形如 `vc:0`；也可给 `voice_index`（整数） |
| gain | number | 1.0 | 开口度倍率 0.3~2.5 |
| auto_pick | bool | false | 没给 voice_id 时自动挑「时间重叠的第一句同角色语音」，**必须显式开启** |

```json
{"cmd": "lip.bind", "args": {"clip_id": "c9", "voice_id": "vc:27", "gain": 1.2}}
```

### `lip.unbind`
给 `clip_id` 解一条；不给 `clip_id` = 清掉当前幕**全部**绑定（返回 `cleared`）。

### `lip.auto`
为**未绑定**的立绘按「时间重叠 + 说话人/角色」自动挂上主语音。
只写 `lip`（一句主语音），片段内其余句子由导出侧重叠合并自动补上。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| overwrite | bool | false | true = 连已绑定的也按重叠重挑 |
| gain | number | 1.0 | 统一增益（overwrite 时保留原 gain） |
| who | string | — | 只处理某角色（slug 或中文名都认：`anon` / `爱音`） |
| dry_run | bool | false | 只出计划、不改工程 |

返回 `applied` / `planned`（含 clip_id、voice、文本前 40 字、cover_pct）/
`skipped`（含 `why`：片段内没有重叠语音 / 语音不可用）。

```json
{"cmd": "lip.auto", "args": {"dry_run": true}}
```

> **同屏多人的配对规则（2026-12-01 修正，重要）**：
> 旧版只要有**一条**重叠语音的角色不明（台词没填 who），就退回「纯时间重叠」
> ——同屏场景里几乎总有这种语音，于是角色过滤形同虚设，**谁先重叠就绑谁**，
> 两人同屏必串台（实测 50 条绑定全错）。
>
> 现在按三层判定：
> 1. **有同角色语音 → 只留同角色的**（哪怕还有别人角色不明，不再被拖回全量）；
> 2. 全部重叠语音都能判角色、却没有一个属于该立绘 → **不绑**（宁可不绑也不错绑）；
> 3. 角色信息全缺失（该工程没填 who）→ 退回纯时间重叠（单角色工程的正确行为）。
>
> 角色匹配同时认 **slug 与中文名**（`FIG-anon` ≡ `千早爱音` ≡ `爱音`），
> 因为立绘轨名用 slug、台词 who 用中文名，直接比字符串永远不相等。

### `lip.split`
把**跨多句**的立绘片段按语音句边界切段，每段只覆盖自己那句。
用 `clip.split` 同款切分（新建 clip、不动 source），motion/expression 与
layout 原样继承，动作与构图在切点前后连续。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| clip_id | string | — | 只处理这个片段；留空 = 当前幕全部跨句立绘 |
| min_dur | number | 0.8 | 最短段长，切点离两端不足它的不切 |
| max_parts | number | 6 | 单片段最多切几段（2~12） |
| dry_run | bool | false | 只出计划 |

```json
{"cmd": "lip.split", "args": {"clip_id": "c21", "dry_run": true}}
```

### `lip.recalc`
**一键重算**：切段治跨句 + 自动匹配补未绑 + 报前后覆盖率（先用 `dry_run` 看方案）。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| split | bool | true | 是否按句边界切分跨句片段 |
| overwrite | bool | true | 是否重挑已绑定的主语音 |
| min_dur / max_parts / gain / dry_run | — | — | 透传给 split / auto |

返回 `before` / `split` / `auto` / `after`（均为覆盖率统计）。
`msg` 形如「口型重算完成：覆盖率 53.1% -> 54.2%，嘴动帧 442 -> 451」。

### `lip.cover`
口型覆盖率查询（与导出 `LIPWARN` 同口径）。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| clip_id | string | — | 只查这个片段；留空 = 当前幕全部立绘 |
| min_pct | number | 0 | 只列覆盖率低于此值的问题片段 |

逐片段返回 `frames` / `nonzero` / `voice_frames` / `cover_pct` / `mode`
（`bound` 显式绑定、`auto` 时间重叠自动），`total` 里另有
`cover_of_all_pct`（占该片段总帧数的比例）。

```json
{"cmd": "lip.cover", "args": {"min_pct": 50}}
```

> **典型排障顺序**：`lip.status`（能不能用口型）→ `lip.cover`（哪段不动）→
> `lip.recalc` 带 `dry_run`（看方案）→ `lip.recalc`（落地）→ 重导出复测。
> 片段内**根本没有语音**时嘴不动是正常现象，`lip.auto` 会明确跳过并说明原因。

---

## 5.6 语音（voice.*）

配音靠 **GPT-SoVITS** 引擎跑在本机（默认 `127.0.0.1:9880`）。这一组命令管的是
**音色库**和**参考音频库**，不负责合成（见下方限制）。

> **这组命令全部在 HTTP 线程直跑**（纯文件/网络 I/O，不碰界面），所以
> `voice.probe` 那种要等 TCP 超时的命令也不会卡住应用。反过来说：它们
> **不改工程**，不会进撤销栈。

### 两个概念先分清

| | 是什么 | 存在哪 | 怎么用 |
|---|---|---|---|
| **音色**（voice） | 训练好的 `*.ckpt` + `*.pth` 一对 | 引擎的 `voices/` | 合成时选它决定「像谁」 |
| **参考音频**（ref） | 几秒的 wav + 它说的那句话 | 引擎的 `refs/<角色>/` | 合成时喂给引擎决定「这句的语气」 |

**`prompt_text` 是硬门槛**：它就是「这段参考音频里说了什么」。GPT-SoVITS 靠它
对齐音素，配不出来就会吞字、口齿不清。联动命令里凡是**选定/使用**参考音频的
地方都要求 `prompt_text` 必须有，配不出会**明确拒绝**而不是静默降级——因为
AI 听不见声音，静默降级后你只会觉得「输出有点怪」，查不出原因。

`voice.refs` 返回的每条参考音频都带 `prompt_text` / `prompt_ok`，**先看
`prompt_ok` 再选**。命名建议用「说话内容」当文件名（`今天天气真好.wav`），
系统就从文件名推 `prompt_text`。

### `voice.status`
**判断「这里能不能配音」的第一入口。**

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| timeout | number | 2.0 | 连服务端的超时（秒） |

返回 `engine_ready` / `engine_dir` / `python` / `api` / `service_ok` /
`service_msg` / `candidates[]`。

> ⚠️ **`ok: true` 只代表「引擎目录在」，不代表服务在跑**。真正能不能合成看
> `service_ok`。`ok:true` + `service_ok:false` = 引擎装好了但服务没启动
> （`service_msg` 里说明原因）。`candidates[]` 是引擎的候选安装位置，方便
> 告诉用户「去哪装」。

### `voice.probe`
探测**任意**地址上有没有 GPT-SoVITS 服务。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| host | string | 127.0.0.1 | 主机 |
| port | int | 9880 | 端口 |
| timeout | number | 4.0 | 单步超时（秒） |

返回 `ok` / `tcp`（通不通）/ `is_api`（是不是 GPT-SoVITS）/ `chatty`（推理
链路活着）/ `msg` / `detail`（各步原始响应，排障用）。

> `ok` 要求 `is_api && chatty`。`tcp:true` 但 `ok:false` 说明端口被别的程序
> 占了，`msg` 里会带对方返回的片段。

### `voice.list`
列出引擎里已导入的**音色**（`stem` 同名 ckpt+pth 成对才算 `ok`）。

无参数。返回 `voices[]`（`stem` / `ok` / `size` / `ckpt` / `pth`）、`total`、`complete`。

### `voice.stats`
音色概览：`total` / `ok` / `incomplete` / `size`（字节）/ `dir` / `engine_ready`。

### `voice.validate`
**只校验不落盘**：一对 ckpt+pth 能不能用。

| 参数 | 说明 |
|---|---|
| ckpt | GPT 侧 `.ckpt` 路径 |
| pth | SoVITS 侧 `.pth` 路径 |

返回 `valid`。批量导入前先跑它，避免导一半失败。

### `voice.import`
导入一对音色到引擎的 `voices/`。

| 参数 | 说明 |
|---|---|
| ckpt | `.ckpt` 路径 |
| pth | `.pth` 路径 |
| name | 显示名（留空用文件名；重名自动加序号） |

### `voice.remove`
删一个音色（两个文件一起删）。

| 参数 | 说明 |
|---|---|
| stem | 音色名（`voice.list` 里的 `stem`） |

### `voice.refs`
参考音频库，按角色列出。**挑素材前先查这个。**

| 参数 | 说明 |
|---|---|
| role | 只看某角色；留空列全部（空角色不列，免得一堆空条目） |
| lang | 只看某语种：`zh` / `ja` / `en`；留空列全部 |

返回：
- `roles[]`：`role` / `refs[]` / `selected`（该角色已选定哪段，空 = 没选）
- `refs[]` 每条：`name` / `path` / `dur` / `size` / `sr` / `ch` / `bits` /
  **`lang`** / **`prompt_text`** / **`prompt_ok`**
- `selected`：全部角色的选定表
- `stats`：`roles` / `count` / `dur` / `size` / `langs{}`
- `by_lang`：语种 → {角色: 段数}，先看它知道库里有哪些语种

```json
{"cmd": "voice.refs", "args": {"role": "素世", "lang": "ja"}}
```

### `voice.refs.add`
导入一段参考音频。

| 参数 | 说明 |
|---|---|
| path | 源 wav 路径 |
| role | **必填**，角色名 |
| name | 显示名（留空用源文件名；文件名通常就是说话内容） |

返回里带 `prompt_text` / `prompt_ok`。**`prompt_ok: false` 的段在联动里不可用**
（`msg` 也会提醒改用「说话内容」命名）。

### `voice.refs.rm`
| 参数 | 说明 |
|---|---|
| role | 角色名 |
| name | 参考音频文件名（`voice.refs` 里的 `name`） |

### `voice.refs.pick`
**只查询**：这个角色现在会用到哪一段？（不改任何状态）

| 参数 | 说明 |
|---|---|
| role | 角色名 |
| name | 指定段；留空 = 取「已选定的」，没选过则取第一段 |

返回 `path` / `name` / `selected` / `is_selected`（是选定的还是兜底取的）/
`prompt_text` / `prompt_ok` / `usable` / `lang`。

找不到素材时返回**失败**，并给出 `fallback`（会退回的引擎自带 `ref.wav`）
和 `hint`——那条 `ref.wav` 是别人（凑友希娜）的声音，用它会**音色串台**。

> **`lang` 是参考音频的语种，不是台词的语种**。合成时 `prompt_lang` 用它。

### `voice.refs.sel`
**选定**某角色用哪段参考音频（写进 `refs/_selected.json`，跨会话保持）。

| 参数 | 说明 |
|---|---|
| role | **必填** |
| name | **必填**，须是该角色已有的段 |

⚠️ **配不出 `prompt_text` 会直接拒绝选定**（宁可让你换个段，也不要拿到会吞字的
结果）。选定成功后返回 `pick`（实际会用的路径）、`lang`、`prompt_text`。

```json
{"cmd": "voice.refs.sel", "args": {"role": "素世", "name": "为什么要演奏春日影.wav"}}
```

### `voice.refs.unsel`
清掉某角色的已选（回到「取第一段」的兜底行为）。`role` 留空 = 清掉全部。
返回 `cleared[]`。

### 没有的能力（别调，会报未知命令）

`voice.map` / `voice.synth` / `voice.batch` —— **合成与批量合成都还没做成联动
命令**。配音的产生路径只有两条：
1. 应用内「语音合成」面板（人点）；
2. `script.import` 导入的 WebGAL 脚本里自带的 `voice` 字段。

所以 AI 的正确姿势是：**管好音色与参考音频 → 让用户去点合成 → 回来用
`lip.recalc` 挂口型 → 导出**。不要试图用 `say` 或 `clip.add` 造配音。

> 反过来说：**配音一旦存在 `dialogue[i].voice`，导出就一定会混进去**
> （v3.8.2 修的，之前完全没读）。详见 [`export.run`](#12-导出) 的混音说明。

---

## 5.65 滤镜（filter.* / film.filter / 场景与角色滤镜）

### ★ 场景滤镜 vs 角色滤镜（v3.11.1 新增，先看这一节）

滤镜库按**作用层**拆成两个独立目录，参数完全同源（都从同一份
《webgal电影感滤镜1.21》抽取），只是拆开以便**只调一层**：

| 目录 | 条数 | 只应用于 | 典型用途 |
|---|---|---|---|
| **场景滤镜** | 13 | 背景 clip（BG 轨 / `layout.cover`） | 背景压暗、加暗角、虚化，人物保持原色 |
| **角色滤镜** | 21 | 角色 clip（FIG 轨 / `puppet` 源） | 给某个角色加边缘光/调色，背景不动 |

**为什么要拆**：原先是「成套」预设（背景+人物参数一起套），只能整场
统一观感。真实需求常常是「只给背景加暗角」或「两个角色只调其中一个」。

**UI 用法**：滤镜页卡片分两组，**按住任一张卡片拖到时间轴的目标片段上**
即可只作用于那一段。

- 场景滤镜拖到角色片段 → **拒绝**并提示「请拖到背景片段」（不静默降级）
- 角色滤镜拖到背景片段 → **拒绝**并提示「请拖到立绘片段」
- 点击卡片（不拖）= 套到选中 clip（类型匹配时）或整幕所有同类片段

> 拖错类型之所以明确拒绝而不是「拖哪都套」：滤镜改的是画面观感，
> 悄悄生效/悄悄不生效都会让人对着不对的画面找不到原因。

### 实时预览也会显示滤镜（v3.11.1）

之前预览写死 `fx=False`，理由是「滤镜 ~330ms/帧卡爆预览」。实测那个数字
是早期未优化实现的，现在：

| 渲染尺寸 | 简单滤镜 | 典型滤镜 | 最重滤镜 |
|---|---|---|---|
| 1920×1080 | 19.8ms | 51.0ms | 44.1ms ← 确实卡 |
| 960×540 | 4.6ms | 12.2ms | 13.0ms |
| 640×360 | 1.3ms | 4.2ms | 4.5ms |

所以改成：**有滤镜时按 ≤800 宽渲染**（`proj` 宽高临时缩小，layout 是
0~1 相对坐标，构图不变），实测与 1080p 相比 **mean diff 0.07**，
内容占比完全一致。无滤镜时仍走原路径，零行为变化。

### 三个命令的分工（**先看这张表再选**）

| 命令 | 用途 | 参数形态 |
|---|---|---|
| `film.filter` | 套**成套预设**（21 条，bg/fig 成对自动取） | `name` |
| `filter.get` | 读某个 clip **当前**的滤镜参数 | `clip_id`（可省，用选中） |
| `filter.set` | 写**任意参数**（整体替换 / 增量合并 / 清除） | `clip_id`, `params` \| `set` \| `clear` |

> 想把「场景滤镜」或「角色滤镜」通过命令套用到单个 clip，直接用
> `filter.set` 写它的 `params` 即可 —— 分层只是 UI/拖拽的便利分类，
> 数据上都是写 `clip["filter"]`。

### `film.filter`
`name`（预设名），或 `list: true` 列出全部预设。

```json
{"cmd": "film.filter", "args": {"list": true}}
{"cmd": "film.filter", "args": {"name": "面光·黄昏"}}
```

**有选中 clip 就只作用于它；没有选中才作用于整幕所有可见视频 clip。**
背景层自动取预设的 `bg` 参数、立绘取 `fig` 参数（电影感靠两层配合）。

### `filter.get`
`clip_id`（可省，省略时用当前选中）。

```json
{"cmd": "filter.get", "args": {"clip_id": "c21"}}
```

回包：

```json
{"ok": true, "msg": "有滤镜（2 个键）",
 "data": {"clip_id": "c21",
          "params": {"brightness": 0.68, "gamma": 1.2},
          "keys": ["brightness", "gamma"]}}
```

无滤镜时 `params` 为 `null`、`keys` 为空数组。

### `filter.set`
**一次只能给一种**，混给直接报错（不猜你想干什么）：

| 参数 | 类型 | 说明 |
|---|---|---|
| `clip_id` | string | 目标 clip（可省，用选中） |
| `params` | object | **整体替换**为这个参数表 |
| `set` | object | **增量合并**：只改给出的键，其余保留 |
| `clear` | bool | `true` = 删掉滤镜，回到原片观感 |

```json
// 整体替换
{"cmd": "filter.set", "args": {"clip_id": "c21",
  "params": {"brightness": 0.6, "contrast": 1.15}}}

// 增量：只改 gamma，brightness 保留
{"cmd": "filter.set", "args": {"clip_id": "c21", "set": {"gamma": 1.8}}}

// 清除
{"cmd": "filter.set", "args": {"clip_id": "c21", "clear": true}}
```

写入前走 `video_model._sanitize_filter` 的同一套校验：**非法键被丢弃**
（不是整个拒绝），回包 `data.dropped` 里列出被丢的键：

```json
{"ok": true, "msg": "已设 c21 的滤镜（2 个键）；忽略无效键：notARealKey",
 "data": {"clip_id": "c21",
          "params": {"brightness": 0.6, "gamma": 1.8},
          "dropped": ["notARealKey"]}}
```

参数全无效时 `ok=false` 且不写工程。

### 可用参数键

`film.filter list` 的 `fig` 就是完整清单。常用：

| 键 | 范围 | 含义 |
|---|---|---|
| `brightness` | 0~2（1=原样） | 亮度倍率 |
| `contrast` | 0~3（1=原样） | 对比度 |
| `saturation` | 0~3（1=原样） | 饱和度 |
| `gamma` | 0.1~5（1=原样） | 伽马 |
| `sepia` | 0~1 | 褐色调 |
| `colorRed` / `colorGreen` / `colorBlue` | 0~255（255=原样） | 逐通道色偏 |
| `blur` | 0~40 | 高斯模糊半径 |
| `bloom` / `bloomBrightness` / `bloomBlur` | 0~2 / 0.2~2 / 0~40 | 泛光 |
| `vignetting` / `vignette` | bool / 0~2 | 暗角 |
| `noise` | 0~1 | 噪点 |
| `pixelSize` | 1~64 | 像素化 |
| `bevel` / `bevelThickness` / `bevelRotation` | 0~2 / 0~20 / 0~360 | 边缘光 |
| `glitchFilm` / `rgbFilm` / `oldFilm` / `dotFilm` | bool | 故障/色散/老电影/点阵 |

> ★ **v3.11.1 修复：滤镜此前在成片里完全不生效。**
> 数据层（`clip["filter"]`）、UI（套预设）、预览（WebGAL）三处都有，
> 唯独**导出链从不读它** —— `_active_fx()` 只读 `proj["effects"]`
> （WebGAL 的 setTransform 时间轴），`clip["filter"]` 从来没被消费。
> 实测：`{"brightness":0.35}` 导出后逐像素差 **0**。
> 现在只要本帧任一可见 clip 带 filter 就走分层合成路径（它有完整滤镜链），
> 背景/立绘/main 三层都会应用；缓存键也带上了滤镜签名（否则换滤镜会被
> 旧缓存复用）。

### 典型用法：给单个立绘压暗（回忆闪回）

```json
{"cmd": "filter.set", "args": {"clip_id": "c21",
  "params": {"brightness": 0.7, "saturation": 0.6}}}
```

### 典型用法：只让背景有暗角（人物不暗）

```json
// 先查背景 clip 的 id，再只给它设
{"cmd": "filter.get", "args": {"clip_id": "bg_01"}}
{"cmd": "filter.set", "args": {"clip_id": "bg_01",
  "params": {"vignetting": true, "vignette": 0.8}}}
```

### 典型用法：两个角色只调其中一个

```json
// 只给「灯」加边缘光，「爱音」保持原色
{"cmd": "filter.set", "args": {"clip_id": "fig_灯_01",
  "params": {"colorRed": 209, "colorGreen": 224, "colorBlue": 255,
             "bevel": 1, "bevelThickness": 10, "bevelRotation": 30,
             "bevelSoftness": 0, "bevelRed": 119, "bevelGreen": 168,
             "bevelBlue": 252}}}
```

### 滤镜预设清单（19 条成套；场景 13 / 角色 19）

| 名称 | 来源 | 说明 |
|---|---|---|
| 火光/爆炸 | 北风的猫5306 | 暖橙强光，背景压暗突出轮廓光 |
| 黑暗（有灯光） | 北风的猫5306 | 夜戏有光源，人物 brightness 0.6 / bevel 1 |
| 黑暗（无灯光） | 北风的猫5306 | 纯夜景，brightness 0.4 / bevel 0.2（**与上一条是两条不同滤镜**） |
| 清晨/黄昏（轻） | 北风的猫5306 | 淡暖色日光，日常对话首选 |
| 白天 | 北风的猫5306 | 中性日光，安全默认 |
| 黄昏（重）·室外 | 北风的猫5306 | 强烈夕照，暖橙压全场 |
| 黄昏（重）·室内 | 北风的猫5306 | 室内夕照，比室外版略亮 |
| 黄昏重·室外 | 北风的猫5306 | 浓重黄昏户外（与「（重）·室外」参数不同） |
| 黄昏重·室内 | 北风的猫5306 | 浓重黄昏室内 |
| 面光·黄昏 | 北风的猫5306 | 脸被打亮（`bloomBrightness` 1.8 是关键） |
| 面光·白天 | 北风的猫5306 | 冷白轮廓光 |
| 面光·清晨黄昏 | 北风的猫5306 | 暖调柔光 |
| 淡色黄昏 | KanameVZ | 高饱和淡暖色（只有角色层；背景按景别手工模糊） |
| 淡色黄昏变体 | KanameVZ | 多了 blur 1 / gamma 1.1 |
| 黑夜微光 | KanameVZ | 纯靠边缘光塑形的夜景人像 |
| 室内暖光 | 北风的猫5306 | 室内暖色，bevel 5 |
| 清爽室内白天 | 北风的猫5306 | 清爽室内，低模糊 |
| 夜晚室内白光 | 北风的猫5306 | 冷白室内夜景 |
| 白天室外晴天 | 北风的猫5306 | 晴朗户外，高亮高饱和 |

> **注意几个名字相近但不同的条目**，别当成重复：
> · `黑暗（有灯光）` vs `黑暗（无灯光）` —— 有光源/无光源，参数不同
> · `黄昏（重）·室外` vs `黄昏重·室外` —— 两批配方，参数不同
> · `淡色黄昏` vs `淡色黄昏变体` —— 后者多 blur/gamma
>
> 完整参数用 `film.filter` 传 `list: true` 查，或直接看
> `film_filters.py` 的 `FILM_FILTERS` / `SCENE_FILTERS` / `ROLE_FILTERS`。

> 动作/表情键名跨角色通用（664 个 Cubism 动作共享）。
> 传 `catalog.get` 带 `kind=motion` 可列出可用键名。


## 6. 台词

### `say`
| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| who | string | "" | 角色名，空 = 旁白 |
| text | string | — | **必填**，台词正文 |
| dur | number | 2.0 | 显示时长（秒） |
| t | number | 播放头 | 出现时刻 |
| motion | string | — | 本句触发的动作 |
| expression | string | — | 本句触发的表情 |

```json
{"cmd": "say", "args": {"who": "素世", "text": "为什么要演奏春日影！",
                        "dur": 2.5, "t": 3.0, "expression": "exp_angry02"}}
```

> 台词正文里如果要用 WebGAL 参数（如 `-next`），直接写在 `text` 里即可，
> 导出时会原样保留。

> ⚠️ **`say` 不能给台词挂配音**。配音存在 `dialogue[i].voice` 里，只能由
> **语音合成流程**（应用内「语音合成」面板，或 `script.import` 带来的脚本）
> 写入；联动命令里**没有**合成命令（`voice.synth` / `voice.batch` 尚未实现，
> 不要调用）。你能做的是：`voice.*` 管音色与参考音频、`lip.*` 把立绘绑到
> **已有**的配音上。见 [5.6 语音](#56-语音voice)。

---

## 7. 运镜（多段路径）

### `camera.apply`
应用一段多段运镜。背景与立绘可**各录一套**（独立构图）或整体联动。

| 参数 | 类型 | 说明 |
|---|---|---|
| preset | string | 模板名（见下） |
| keyframes | array | 直接给关键帧（**优先于 preset**） |
| target | string | `both`（默认）/ `bg-main` / `fig-center` |
| t | number | 生效时刻，默认播放头 |

**可用模板**：`缓慢推进` `缓慢拉远` `向左取景` `向右取景` `向上取景`
`向下取景` `向左移动` `人物特写` `恢复全部运镜`

**关键帧格式**（引擎 v1 语义）：
```json
[
  {"duration": 0,   "scale": {"x": 1.0, "y": 1.0}},
  {"duration": 800, "scale": {"x": 1.15, "y": 1.15}},
  {"duration": 700, "scale": {"x": 1.3, "y": 1.3}}
]
```
- **第 1 帧是起点**，它的 `duration` **不计入总时长**
- 后续每帧的 `duration` 是「从上一帧过渡过来耗时（毫秒）」
- 结束后保持末帧（不回弹）
- 可用通道：`scale{x,y}` / `position{x,y}` / `rotation` / `alpha` / `blur`

```json
{"cmd": "camera.apply", "args": {"preset": "缓慢推进", "target": "both", "t": 1.0}}

{"cmd": "camera.apply", "args": {
  "target": "bg-main",
  "keyframes": [{"duration":0,"scale":{"x":1,"y":1}},
                {"duration":1200,"scale":{"x":1.25,"y":1.25},
                 "position":{"x":-80,"y":0}}]}}
```

**独立构图的写法**：分别调两次，一次 `target=bg-main`（背景路径），
一次 `target=fig-center`（人物路径）。两层互不干扰，这就是「背景推近
同时人物平移」那种效果。

返回 `data.paths[]` 里有每条生成的指令，便于你校验。

### 演出指令 `setLayer` / `setBlur`（v4.0.2）

与 `setFocus` / `setTempAnimation` 同族，写在工程 `proj["effects"]`（`[{t, cmd}]`）里，
由预览 / 导出共用 `compose_frame` 解析；**没有单独的 DSH 写命令**，随工程 JSON 一起读写。

| 指令 | 作用 | 例子 |
|---|---|---|
| `setLayer:{"z":1} -target=fig-left` | 图层前后：z 大的后画（盖在上面）。只对 `FIG-*` 轨生效，缺省 z=0（列表序）；同 target 后一条覆盖前一条 | 特写时把被特写的人提到最前，不改轨道顺序、不拆 clip |
| `setBlur:{"blur":9.0} -target=fig-right` | 槽位附加虚化（像素半径，0=关闭）。与 setFocus 景深**叠加**（合成半径 = `hypot(景深, 附加)`），不动 camera scale/position | 聚焦一人、同框另一人退成虚化背景 |
| `setLayer:{"auto":1} -target=stage` | **自动图层**：未被显式 z 指定的 FIG 槽位，z 取 `layout.scale.x × 当前运镜 scale.x`（视在越大 = 越近 = 越靠上）。只在有活跃 fig 运镜的帧生效 | 推进/推近谁，谁就在前 |
| `setFocus:{...,"auto":1}` | **相机自动景深**（粘滞开关，`"auto":0` 关闭；普通 setFocus 不改状态）：焦点落到视在最大的人，其余按相对深度差 `1 - s/Smax` 得离焦 `aperture × gap × 12px`；`focus` 在 0.30~0.75 与固定焦点平滑混合 | 镜头自动按人物远近虚化 |

> 没写这些指令的工程逐像素不变（零开销：先粗筛子串）。`setLayer` / `setBlur` 已在
> `video_model._sanitize_effects` 白名单里，save/load 往返不丢。
> `project.dof_blur {"on":false}` 会同时关掉 setFocus 离焦、setBlur 附加虚化、自动景深三类模糊。

---

## 8. 氛围光效

### `light.list`
**选预设前先查这个。** 返回 13 条预设 + **能力边界**。

返回 `data`：
- `presets[]`：`name` / `desc` / `target` / `note`
- `supported[]`：能做什么
- `unsupported[]`：**不能做什么（务必读）**
- `reason`：为什么不能

### `light.apply`
| 参数 | 类型 | 说明 |
|---|---|---|
| preset | string | 预设名（**必填**） |
| t | number | 生效时刻，默认播放头 |
| layer | string | `both`（默认）/ `bg` / `fig` |

**13 条预设**

| 名称 | 效果 | 层 |
|---|---|---|
| 黄昏长影 | 低角度暖光斜照，长影与暖调 | 两层 |
| 晨曦斜照 | 清晨金色低强度光，通透 | 两层 |
| 烛火暖光 | 强烈橙红暖光，室内夜戏 | 两层 |
| 月夜银蓝 | 低饱和冷蓝，安静月光 | 两层 |
| 雨夜钴蓝 | 深冷蓝，湿冷雨夜 | 两层 |
| 舞台双束聚光 | 开体积光 + 强泛光 | 两层 |
| 舞台侧逆光 | 侧后方轮廓光，人物边缘发亮 | 两层 |
| 探照窄束 | 高对比硬光，戏剧化 | 两层 |
| 柔光箱日常 | 均匀柔和室内光 | 两层 |
| 窗边百叶光 | 窗格明暗节奏，午后 | 两层 |
| 霓虹紫光 | 赛博感紫粉光源 | 两层 |
| 灵体逆光 | 人物半透明 + 强轮廓光 | **仅立绘** |
| 恢复默认光 | 清掉所有光效 | 两层 |

```json
{"cmd": "light.list", "args": {}}
{"cmd": "light.apply", "args": {"preset": "黄昏长影", "t": 2.0}}
```

> 光效是**成对写入**的（背景一条 + 立绘一条），因为打光要让两层协调。
> 返回 `data.cmds[]` 是实际写入的指令。

---

## 9. 人物投影

### `shadow.add`
给角色加地面投影。

| 参数 | 类型 | 说明 |
|---|---|---|
| who | string | 角色名（对应 `FIG-<角色>` 轨）；不给取第一条立绘 |
| concentration | number | 影子浓度 0~1，默认按当前光效自动定 |
| softness | number | 边缘柔度 0.01~0.99，默认 0.55 |

```json
{"cmd": "shadow.add", "args": {"who": "素世", "concentration": 0.45}}
```

会做的事：
1. 生成一张柔边椭圆阴影 PNG（存到工程目录 `_shadow_<角色>.png`）
2. 建 `SHADOW-<角色>` 轨，clip 覆盖人物的时间范围
3. **把投影轨移到人物轨下面**（保证影子在人物之下）

返回 `data`：`who` / `track` / `png` / `concentration` / `softness` / `layout`

> 浓度会自动跟随最近应用的光效（暗场景影子淡、亮场景浓）。
> 先 `light.apply` 再 `shadow.add` 效果更协调。

### `shadow.remove`
| 参数 | 说明 |
|---|---|
| who | 只删这个角色的投影；不给则删全部 `SHADOW-*` 轨 |

---

## 10. 滤镜 / 特效 / 转场

### `film.filter`
电影感滤镜（16 个，成对的 bg+fig 参数）。

| 参数 | 说明 |
|---|---|
| list | `true` 列出全部（含说明） |
| name | 要套用的滤镜名 |

```json
{"cmd": "film.filter", "args": {"list": true}}
{"cmd": "film.filter", "args": {"name": "火光/爆炸"}}
```

作用范围：有选中 clip 就只作用它，否则整幕所有可见视频 clip。

### `stage.effect`
206 个演出特效（推近/震动/故障/樱花/暗角…）。

| 参数 | 说明 |
|---|---|
| list | `true` 列出分类与数量 |
| name | 特效名 |
| code | 直接给指令原文（如 `setTransform:{...} -target=bg-main;`） |

```json
{"cmd": "stage.effect", "args": {"list": true}}
{"cmd": "stage.effect", "args": {"name": "赛博朋克/电子故障风格"}}
```

### `transition.set`
全片转场（8 个引擎原生转场）。

| 参数 | 说明 |
|---|---|
| list | `true` 列出全部 |
| name | 转场名（如「淡入淡出」「左侧滑入」，**同时写 WebGAL 与视频导出两侧**） |
| kind | 直接设视频侧背景转场：`crossfade`（渐变）/ `black`（渐变黑场）/ `none`（关） |

> v3.7.12 修复：原来本命令只写 `proj["transition"]`（WebGAL 侧），视频导出
> 读的 `proj["bg_transition"]` 没动 —— 于是「联动设了转场，导出的视频没变」。
> 现在 `name` 走工作台同款 `_apply_transition_effect`（两侧一起写）；只想改
> 视频侧场景转场时用 `kind`，例如把场景改成渐变：
> `{"cmd":"transition.set","args":{"kind":"crossfade"}}`

### `bgm.fade`
设置 BGM 淡入淡出（导出视频与「仅音轨」都生效；只作用于 BGM/音乐轨，不碰配音）。

| 参数 | 说明 |
|---|---|
| fade_in | 淡入毫秒（默认 2000，0~10000） |
| fade_out | 淡出毫秒（默认 2000，0~10000） |
| enable | `false` 关闭（删掉配置，回到直接切入切出） |

例：`{"cmd":"bgm.fade","args":{"fade_in":2000,"fade_out":2000}}`

> **BGM 循环（2026-12-01 新增行为）**：混音时若 **clip 时长 > 素材本身时长**，
> 会自动把素材**循环铺满**（听感等同单曲循环），不再出现「放完一遍就静音」。
> 只对 **BGM / 音乐轨**生效——语音/音效轨不循环（同一句话重复播没有意义，
> 且配音有 `voice.dur` 实时长校正）。
>
> 所以「想让一首 60 秒的曲子铺满 3 分钟」时，**不必再手工拆成多段首尾相接**，
> 直接一个 `dur` 很长的 clip 即可。

---

## 11. 批量操作

### `batch.run`
一次改一批东西。

| action | 作用 | 额外参数 |
|---|---|---|
| `fix_ids` | 修 clip/轨道 id 重复或缺失 | — |
| `add_next` | 连续台词加 `-next`（播完自动继续） | `max_gap`（默认 2.5 秒） |
| `auto_exit` | 角色说完最后一句自动收尾立绘 | — |
| `retime` | 按字数（约 5.5 字/秒）重算台词时长 | `chars_per_sec` / `min_dur` / `keep_longer` |
| `apply_filter` | 批量套滤镜 | `filter`（参数字典）/ `scope`（all/fig/bg） |
| `clear_filter` | 批量清滤镜 | `scope` |

```json
{"cmd": "batch.run", "args": {"action": "fix_ids"}}
{"cmd": "batch.run", "args": {"action": "add_next"}}
{"cmd": "batch.run", "args": {"action": "retime", "keep_longer": true}}
{"cmd": "batch.run", "args": {"action": "apply_filter",
                              "filter": {"brightness": 0.85, "contrast": 1.1},
                              "scope": "fig"}}
```

返回 `data.stats` 是各动作的统计（改了几处），`data.changed` 表示是否真有改动。

> 全部是**幂等**的：跑两遍不会叠两层 `-next`、不会重复加后缀。
> 传入的工程数据不会被原地修改（内部用副本），失败不留半成品。

---

## 12. 导出

### `export.run`
| 参数 | 类型 | 说明 |
|---|---|---|
| kind | string | `video`（mp4）/ `audio`（音轨）/ `srt`（字幕）/ `webgal`（WebGAL 工程） |
| path | string | 可选，默认存到工程目录 |
| **from_sec** | number | **可选，时间段起点（秒）**。与 `to_sec` 同时给才生效（v3.8.7） |
| **to_sec** | number | **可选，时间段终点（秒）**。必须 `> from_sec`，否则忽略 |
| **with_audio** | bool | **可选，默认 `true`**。`false` = 只导画面，跳过混音（v3.8.7） |
| scale | number | 可选，0.1~1.0（1.0 = 跟工程分辨率）。**注意：只影响输出尺寸，不影响 L2D 渲染分辨率** |
| **width / height** | number | **可选（v4.0.1）**，按工程宽高等比换算成 `scale`；可只给一边（另一边按比例补）。只支持等比且 0.1~1.0 范围；非等比、越界或与显式 `scale` 冲突会明确报错（要任意尺寸用 `export.parallel`） |
| segment_sec | number | 可选，分段导出（≥10 秒才生效），崩溃后续传 |
| animate | bool | 默认 `true`。关掉会得到定格立绘 |
| workers / fps | number | 可选，帧级并行线程数 / 覆盖帧率 |

```json
{"cmd": "export.run", "args": {"kind": "srt"}}
{"cmd": "export.run", "args": {"kind": "audio", "path": "D:/out/bgm.wav"}}
{"cmd": "export.run", "args": {"kind": "video", "path": "D:/out/成片.mp4"}}
```

**时间段导出（v3.8.7）** —— 改了一小段不用重导全片：

```json
{"cmd": "export.run", "args": {
    "kind": "video", "path": "D:/out/片段.mp4",
    "from_sec": 300, "to_sec": 360, "with_audio": false
}}
```
帧数 = `(to_sec - from_sec) × fps`。回包 `data.time_range` / `data.with_audio`
会回显实际生效的值，便于核对（传了非法区间会被忽略并回落全片，
回包里 `time_range: null` 就是没生效）。

**不含音轨** —— 只要画面时用，跳过混音 + ffmpeg 合流，省几秒到几十秒：

```json
{"cmd": "export.run", "args": {"kind": "video", "with_audio": false}}
```
成品没有音频流（用 `ffprobe` 查不到 `Audio:` 那行）。

### `export.stop`
**强制停止**正在跑的视频导出。`export.run` 的 `kind=video` 是异步的，
启了长片导出后要叫停就用这条（2026-12-02 新增 —— 此前联动只能启动、无法停止）。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| wait | bool | false | `true` = 等导出线程真的退出再回包 |
| timeout | number | 5 | `wait=true` 的等待上限（秒），钳到 0~60 |

```json
{"cmd": "export.stop", "args": {}}
{"cmd": "export.stop", "args": {"wait": true, "timeout": 10}}
```

返回 `stopped` / `requested` / `path` / `reason`：

| reason | 含义 | `stopped` |
|---|---|---|
| `no_worker` | 还没发起过导出 | false |
| `not_running` | 导出已经跑完了 | false |
| `timeout` | 取消已发出，但线程在 timeout 内没退出 | false（`requested: true`） |
| 无（正常停住） | 已停止 | **true** |

> **默认 `wait=false` 是刻意的**：立即返回，不必等线程收尾。要确认「真的停了、
> 文件句柄已释放」再传 `wait: true`。
>
> **停止是协作式的，不是硬杀线程**：置取消标志 + 中止渲染泵，工作线程在下一片
> 帧的循环头看到标志后收尾（关线程池、释放编码器、发 `done(False,"已取消")`），
> 界面走既有的 `_export_done` 清理（收泵、恢复导出按钮）。所以不会留下卡死的
> 按钮或半关闭的编码器。
>
> **半成品文件不会自动删**。`export.stop` 只停任务，输出的 `.mp4` 仍是中断时的
> 半截文件 —— 确认不要了请自己删，别把它当成片。
>
> `kind=audio` / `kind=srt` 是**同步**的，在主线程队列里当场跑完，不存在「运行中被
> 取消」的状态；对它们调 `export.stop` 会返回 `no_worker`，属正常。
>
> **并行导出也能停（v4.0.1）**：`export.parallel` 没有 `wb._export_worker`，`export.stop` 现在无 worker 时
> 自动对正在跑的并行任务置取消标志（`export_parallel.cancel_active()`），主循环杀掉子进程退出、不再补位。
> 返回里 `parallel: true`、`paths: [...]`；`wait: true` 时会等到 `active_paths()` 清空或 `timeout` 超时。
> 已完成的段保留在 manifest / 段目录里，可用同一区间 `export.resume` 续传。

- `video` 是**异步**的（后台线程），返回 `data.async: true`；进度看应用界面
- `audio`/`srt` 是同步的，返回时文件已就绪
- `audio` 在当前 ffmpeg 不支持目标编码时会**自动回落 WAV**，`data.path` 是实际产出路径
- **长片不再截断（2026-12-01 修复）**：旧版超过约 6.6 分钟会在 ~397 秒处静默
  截断（1036 秒工程只出 11920 帧且不报错）。现在编码队列有背压、失败会明确
  上报，并在落盘后回读帧数核对——实测 1036 秒工程 31082 帧完整输出。
  若帧数不符会返回**失败**而不是交半截片。
- **配音一定会进成品（2026-12-01 修复，重要）**：音轨由两部分混成——
  ① 各音频轨的 clip（BGM / 音效）；② `dialogue[i].voice` 里的配音。
  旧版**只遍历轨道 clip，从不读 dialogue**，于是只在 `dialogue` 里挂配音的
  工程导出后**只有 BGM、一句话都没有**（实测第一话 17 条、第二话 50 条配音
  全部丢失，混音结果与「清空 voice」逐样本完全相同）。
  现在两处都混，并按 `(规范化路径, 起点)` **去重**：同一段配音既挂在
  `dialogue` 又手工放到音频轨上，**不会叠成双份**；同一文件在不同时间点
  摆放仍会各混一次（那是在复用素材，不是重复）。
  配音时长以 `voice.dur`（合成后实测）为准，不照 clip.dur 切——否则每句话
  的尾巴会被切掉（实测 clip.dur 只有真实时长的 75%~91%）。
- **相对 `voice.path` 也能读到（v4.0.1）**：`dialogue[].voice.path` 写 `vocal/xxx.wav` 这类相对路径时
  按工程目录解析（旧版直接 `isfile` 判 False 并**静默跳过**，整片只剩 BGM）；解析后仍找不到的记入
  `video_export.voice_mix_errors()`，不再无声无息。仍推荐写绝对路径。
- **⚠️ 配音撑不长时间轴（真实陷阱）**：时间轴总长 `project_duration` 只由
  **视频/音频轨的 clip** 决定，`dialogue[].voice` 完全不参与。所以如果最后
  一句配音的结束时刻**超出**所有轨道 clip 的末尾，那部分配音会被直接截掉；
  极端情况下（配音全在轨道末尾之后）`mix_audio` 会返回 `None`——**成品
  一点声音都没有**，而且不报错。
  实测：轨道 4 秒 + 配音在 5.0 秒 → 混音返回 `None`；把轨道拉到 8 秒后同
  一句配音正常响。
  **做法**：让背景/立绘轨的最后一个 clip 覆盖到**最后一句配音结束**之后，
  或用 `clip.trim` 把轨道尾部拉长。这条对「只有配音、没有 BGM」的工程尤其
  容易踩。
- **ffmpeg 路径统一**：外部脚本需要合流时调 `video_export.ffmpeg_path()`
  取路径（解析顺序：`MUPPET_FFMPEG` 环境变量 > 随程序分发 > PATH > 常见位置），
  不要自己硬编码；输出 mp4 请用 `video_export.ffmpeg_mux_args(path)` 拼参数
  （精简版 ffmpeg 的 mov muxer 必须显式 `-f mov`）。

### `project.audit_timeline`
检查**时间轴与背景切换是否对得上**。纯只读，不改工程。

```json
{"cmd": "project.audit_timeline", "args": {}}
```

| 参数 | 说明 |
|---|---|
| tol_b | 规则 B 容差秒（默认 3.0） |
| tol_a | 规则 A 容差秒（默认 2.0） |
| words | 词表 JSON 路径；留空用内置 22 词 |
| limit | 每类最多报几条（默认 20） |

返回 `data.b` / `data.a`，各含 `issues`（`t` / `word` / `why` / `off` 等）。

**两条规则**：

| 规则 | 抓什么 | 判据 |
|---|---|---|
| **B** | **该切没切** | 台词含「走出/走进/来到/回到家…」，但 t±3s 内无背景切换 |
| **A** | **切了但时机错** | 背景切换点不在任何台词边界（t 与 t+dur）±2s 内 |

> **为什么加这个**（2026-12-02，剧本创作会话实测痛点）：它改台词时间轴后
> 背景 clip 没跟着改，成片「背景已到河滩、台词还在店里」，**人工核对
> 160 句台词**才找出 38 秒累积错位。
>
> **定位是「缩小人工检查范围」，不是替人判断。** 程序不知道「走出店门」
> 该配哪张图 —— 那是语义。它的原话：「只要能把我需要人工看的从 160 句
> 缩到 5 句，就够用了。」
>
> 实测（它的真实案例）：
> ```
> B: 台词含「走进」但 ±3s 内无背景切换（最近 6.0s 外）
>    台词 t=240.9「她把琴装进琴包，背在肩上，走进了那家店。」
> A: 背景在 246.9s 切换，但离最近的台词边界 3.5s（超过 2s 容差）
> ```
> 而重排后（背景移到台词附近）不误报 —— 对已修好的安静，对真错的开口。

### `export.parallel`
**多进程并行导出**（按时间分段，段间真并行）。

```json
{"cmd": "export.parallel", "args": {"parallel": 4, "segment_sec": 60,
                                    "from_sec": 200, "to_sec": 255}}
```

> ## ✅ 实测结论：4 进程 1.91x（**段数必须 = 进程数**）
>
> **2026-12-10 晚重测**（4话 200~255s = 1650 帧 = 55 秒，1080p，
> 双人同框 + 字幕 + 滤镜，两条路径都烧录字幕，2 轮随机，产物全部校验）：
>
> `
> 配置                 中位       fps      加速     范围
> 单进程 4 线程       316.0s    5.22    1.00x   285.6~346.3
> 2 进程             268.9s    6.14    1.17x   248.7~289.2
> 4 进程             165.6s    9.96    1.91x   147.3~184.0
> 4 进程 x 8 段       178.2s    9.26    1.77x   167.0~189.4
> `
>
> ### ⚠️ 关键：段数必须等于进程数
>
> segment_sec 是「**每段秒数**」，不是段数。而 plan_segments **不知道
> 有几个进程** —— 用户设「每段 60 秒」导 55 秒区间时只切出 **1 段**，
> 4 个进程里 3 个起来就退出，一点并行都没有。
>
> v3.10.3 加了 it_segment_frames() 自动把段长夹到「至少切出 parallel 段」，
> 现在不用手动算：
>
> `
> 1650帧 段1800 4进程 -> 413帧 4段
> 1650帧 段450  4进程 -> 450帧 4段（已够，不动）
> `
>
> ### 段数不是越多越好
>
> - **段数 = 进程数 最佳**（4 进程 4 段 = 1.91x）
> - 段数 > 进程数 反而慢（8 段 = 1.77x）：要跑 2 轮调度，
>   每轮都付「子进程冷启动 + loadModel + 合并」，实测多花 12.6 秒
> - 段数 < 进程数 = 有进程闲置（2 进程 2 段 = 1.17x）
>
> ### 仍然存在的代价
>
> 分段边界画质差异（PSNR 28.4 dB）：每段独立 H.264，段头是 I 帧；
> 整片该帧本是 P 帧。GOP 结构固有代价。要逐位复现用 parallel=1。
>
> ### 历史数据全是测量缺陷
>
> | 曾报告 | 缺陷 |
> |---|---|
> | 2.41x（640×360） | 分辨率 1/9，GPU 没吃满 |
> | 1.09x（2 进程 32270 帧） | 只测 2 进程，段太长 |
> | 2.19x（12-09 单轮） | 单轮 + 字幕配置不一致 + frame_base 缺陷 |
> | 0.67x（12-10 上轮） | **段长 60s > 区间 55s，只切 1 段** |
> | **1.91x（12-10 本轮）** | ✅ 段数 = 进程数，2 轮随机，校验通过 |
>
> ### 🚫 不要用 8 段以上
>
> 实测 8 段比 4 段慢 7.6%（178.2 vs 165.6），因为多一轮调度开销。
> 保持「段数 = 进程数」就对了。

### 早期为什么测出「1.09x = 没收益」
>
> | 测试条件 | 结果 | 问题 |
> |---|---|---|
> | 640×360 合成工程 | 2.41x | 分辨率仅 1/9，GPU 没吃满（**虚高**） |
> | 1080p 从第 0 帧起 | 0.49x | 前 2.7 秒**没有立绘**，测的是背景（**虚低**） |
> | 1080p 从第 600 帧起 | 2.00x | 每进程只跑 55 帧，预热占大头（**虚高**） |
> | 1080p 真实段 2 进程 | 1.09x | 段太长（32270 帧 / 5 段），并行度不够 |
> | 1080p 真实段 4 进程 | 2.19x（单轮） | 12-10 晚重测为 **1.91x**（段数=进程数） |
>
> 规律：**段长和进程数要匹配**。32270 帧切成 5 段只用 2 进程 = 大量时间在串行。
>
> ### 已知缺陷（仍然存在）
>
> 1. ~~`export.stop` **管不到它**（只认 VideoExportWorker）—— 用完停不下来，只能杀进程~~
>    **v4.0.1 已修**：`export.stop` 可取消并行导出（见上 `export.stop` 说明）；已完成段保留可续传
> 2. 子进程会变**孤儿**（父进程死后继续空转）
> 3. 子进程没调 `cv2.setNumThreads(1)`（与主进程不一致）
> 4. **画质**：分段边界重新编码（每段独立 H.264，段头是 I 帧），
>    与单片导出有极细微差异（实测 PSNR 28.4 dB）。要逐位复现用 `parallel=1`。
>    （这是 GOP 结构决定的，不是 bug；合并环节已用流复制，不额外损失。）
>
> ### 该用什么
>
> **只要一段（想逐位复现 / 排错）** → `export.run`
>
> ```json
> {"cmd":"export.run","args":{
>     "path":"D:/下载/成片.mp4",
>     "animate":true,
>     "workers":4,
>     "segment_sec":300
> }}
> ```
>
> **要速度（长片子，不追求逐位一致）** → `export.parallel` + 4 进程
>
> ```json
> {"cmd":"export.parallel","args":{
>     "path":"D:/下载/成片.mp4",
>     "parallel":4, "segment_sec":60, "animate":true, "workers":4
> }}
> ```

**参数**：

| 参数 | 说明 |
|---|---|
| path | 成品路径；留空按工程目录推 |
| segment_sec | 每段秒数（默认 300 = 5 分钟）。<20 会被抬到 20 |
| parallel | 并行进程数 1~4（默认 2）。**段数=进程数时有 1.91x**（4 进程最快）。段长会自动夹到够切 parallel 段 |
| workers | 每进程的合成线程数（默认 4） |
| animate | 默认 `true`（要口型必须有它） |
| scale | 1.0 = 跟工程分辨率 |
| aid | 多幕工程的幕 id |
| **from_sec** | 只导该秒数之后（与 `to_sec` 配对，缺一忽略） |
| **to_sec** | 只导到该秒数（须 > `from_sec`） |
| wait | 默认 `false`（异步返回）；`true` 会阻塞到导完 |

> **与 `export.run` 的区别**：
> `export.run` 单进程、帧级并行（4 线程争一个渲染泵）；
> `export.parallel` 多进程，每段一个独立进程（各自独立 GIL + 独立渲染泵）。
>
> **速度对比见本节开头：4 进程 1.91x（段数必须 = 进程数）。**
>
> **段长怎么选**：子进程冷启动 1~3 秒。`segment_sec=60` + `parallel=4` 是**待验证的候选项**（尚无这两个参数组合的实测数据）。
> 段太短（<30 秒）启动开销占比高；段太长（>5 分钟）并行度不够。
>
> **断点续传**：本命令复用 `export_segments` 的 manifest，
> 所以中断后重新调本命令会自动跳过已完成段。
> （这条本身是对的，单进程 `export.run` + `segment_sec` 也具备同样的能力。）

### `export.resume`
**从上次中断处继续导出**。进程崩溃/手动取消后，不用从头重导。

```json
{"cmd": "export.resume", "args": {}}
```

| 参数 | 说明 |
|---|---|
| dir | 找 manifest 的目录；留空用当前工程目录（会自动搜子目录） |
| path | 上次的成品路径；直接用这个定位最准 |
| segment_sec | 分段长度；留空沿用 manifest 原值 |
| animate | 默认 `true` |
| workers | 线程数 |

返回 `data`：`skipped`（跳过的段数）/ `pending`（还要导的段数）/ `total` / `next_parts` / `time_range`。

> **区间导出也能续传（v4.0.1）**：校验改传 manifest 自己的 `range_sig`/`render_sig`（不再把区间段误判成
> 「不是全片」而拒绝），并按 `range_sig` 还原 `time_range` 传给导出；`data.time_range` 回显生效区间。

**前提**：先用 `export.run` 带 `segment_sec` 导过一次。分段导出会在
`<成品目录>\_segments\export_manifest.json` 记录每段状态。

> **为什么加这个**（2026-12-02 用户要求）：剧本创作会话导 78 分钟的片子，
> 中途崩溃只能从头再来 —— 它当天已因崩溃/改需求废掉 5 次。
>
> 典型流程：
> ```python
> # 第一次：带分段启动
> post("export.run", {"path": "D:/out/成片.mp4", "segment_sec": 300,
>                     "animate": True, "workers": 4})
>
> # 崩溃后重启，续传：
> r = post("export.resume", {"path": "D:/out/成片.mp4"})
> print(r["data"]["skipped"], "段跳过，", r["data"]["pending"], "段待导")
> ```
>
> **实测**（600 帧 / 每段 100 帧，跑到 480 帧取消）：
> ```
> 中断时   5/6 段完成
> 续传     跳过 5 段，只补第 6 段（跳过前 500 帧）
> 成品     600 帧完整
> ```
>
> 注意：**没有分段记录的导出无法续传**。要能续传，第一次就必须带
> `segment_sec`。

### `export.stop`
强制停止正在跑的视频导出。

```json
{"cmd": "export.stop", "args": {"wait": true, "timeout": 10}}
```

| 参数 | 说明 |
|---|---|
| wait | 是否等导出线程真正退出（默认 false，只发请求） |
| timeout | wait 模式下最多等几秒（0~60，默认 5） |

返回 `data`：`stopped` / `requested` / `path` / `reason`
（`no_worker` 未导出过 / `not_running` 已结束 / `timeout` 超时未退）。
取消的是并行导出（`export.parallel`）时另有 `parallel: true`、`paths: [...]`（超时还有 `remaining`）。

> ⚠️ **半成品 mp4 不会自动删除**，需要自己清。

### `export.progress`
查**当前/最近一次**视频导出的进度（帧数、速度、ETA）。纯内存读取，秒回。

无参数。

```json
{"cmd": "export.progress", "args": {}}
```

返回 `data`：

| 字段 | 说明 |
|---|---|
| active | 是否正在导出 |
| completed | 最近一次是否已结束（区分「没跑过」与「跑完了」） |
| ok | 完成的成败（`null` = 还没结束） |
| msg | 完成消息（成功含音轨说明，失败含原因） |
| path | 输出路径 |
| frames_done / frames_total | 已写帧数 / 总帧数 |
| pct | 百分比（按帧算） |
| speed_fps | 实测编码速度（帧/秒） |
| **eta_sec** | **预计剩余秒**（-1 = 不可估算） |
| elapsed | 已耗时秒 |
| stage | `composing`（合成编码中）/ `muxing`（合流音轨）/ `done` |

`msg` 已经是可以直接读的人话，例如：

```
导出中 12345/32270 帧（38.3%），10.7 帧/秒，预计还需 31 分 2 秒
合流音轨中（画面 32270/32270 帧已完成）
导出已结束：成功（D:/out/成片.mp4 已导出（含音轨））
```

> **为什么加这个**（2026-12-02，剧本创作会话实测需求）：以前 `export.run`
> 只回 `{path, async:true}`，之后完全不知道进度，只能靠「文件大小反推」——
> 而 mp4 的 mux 在**末尾**才写索引，反推很不准。有了 `eta_sec` 就能准确
> 回答「还要多久」。
>
> 典型轮询循环：
> ```python
> while True:
>     d = post("export.progress")["data"]
>     if not d["active"]:
>         break            # 结束了，看 d["ok"] 与 d["msg"]
>     print(d["pct"], d["eta_sec"])
>     time.sleep(10)
> ```
>
> 注意：进度快照是**进程级**的，只保留最近一次。导出结束后仍可查询
> （`completed:true`），但下一次导出开始时会被覆盖。

### `webgal.export`
导出完整 WebGAL 工程（可玩包）。

| 参数 | 说明 |
|---|---|
| dir | 输出目录 |
| playable | `true` 导出可直接双击运行的包 |

---

## 13. 素材查询

### `assets.query`
查素材库。

| 参数 | 说明 |
|---|---|
| kind | `bg` / `bgm` / `sfx` / `model` |
| q | 关键词 |
| limit | 最多返回几条 |

```json
{"cmd": "assets.query", "args": {"kind": "bg", "q": "教室", "limit": 10}}
```

### `assets.check`
体检当前工程引用到的素材是否齐全（缺几个、占位符几个）。

> **角色模型 / 动作 / 表情的批量获取没有联动命令**，走应用内
> 角色页右上角的「**从 Bestdori 导入**」按钮（邦邦 Live2D 素材的非官方来源，
> 需联网）：选角色 + 服装，会先拉该角色 `_general` 共享包里的**全部动作与
> 表情**（实测多惠 34 动作 + 21 表情），再下服装模型，最后自动调
> `character_library.add_model` 装进素材库。
> 只想给已导入的角色补动作集时，服装下拉选「只拉动作/表情，不下模型」。
> 装好之后用 `catalog.get` / `motion.set` 就能看到新键名。

### `runtime.status`
查 WebGAL 引擎运行时状态（是否已导入运行时包、版本、路径）。
导出可玩包前可先查一次。

### `runtime.import`
导入 WebGAL 运行时包。

| 参数 | 说明 |
|---|---|
| path | 运行时 zip 路径 |
| url | 或给下载地址 |

---

## 14. 历史与播放

### `history.do`
| 参数 | 说明 |
|---|---|
| action | `undo` / `redo` |

**所有改动类命令都会进撤销栈**，改错了直接 undo。

### `timeline.seek`
| 参数 | 说明 |
|---|---|
| t | 跳到第几秒 |

### `timeline.play`
| 参数 | 说明 |
|---|---|
| action | `play` / `pause` / `stop` / `toggle` |
| t | 给了就直接 seek 到该时刻 |

### `snapshot`
截当前预览帧为 PNG，返回路径。**做完效果后自查用。**

---

## 15. 完整示例：从零做一段带运镜和光效的戏

```json
[
  {"cmd": "project.new", "args": {"width": 1920, "height": 1080, "fps": 30}},

  {"cmd": "clip.add", "args": {"path": "D:/素材/教室_黄昏.png",
                               "start": 0, "dur": 8}},

  {"cmd": "figure.add", "args": {"path": "D:/素材/素世", "x": 0.5, "y": 0.68,
                                 "scale": 1.0, "dur": 8}},

  {"cmd": "light.apply", "args": {"preset": "黄昏长影", "t": 0}},

  {"cmd": "shadow.add", "args": {"who": "素世"}},

  {"cmd": "camera.apply", "args": {"preset": "缓慢推进", "target": "both", "t": 0}},

  {"cmd": "say", "args": {"who": "素世", "text": "……为什么。",
                          "dur": 2.5, "t": 0.5,
                          "expression": "exp_sad01"}},

  {"cmd": "say", "args": {"who": "", "text": "（夕阳把教室染成橘色）",
                          "dur": 2.0, "t": 3.2}},

  {"cmd": "batch.run", "args": {"action": "auto_exit"}},

  {"cmd": "export.run", "args": {"kind": "srt"}},
  {"cmd": "export.run", "args": {"kind": "video"}}
]
```

---

## 16. AI 使用时必须知道的限制

### ⚠️ 灯光：不是完整布光系统

教学视频里那种「点光源/柔光箱/聚光分别调光强光色角度」**做不到**。
原因：那套功能属于 `webgal-terre` 二改引擎，而我们打包的官方 WebGAL 4.6.6
滤镜注册表只有 12 个（blur / oldFilm / dotFilm / reflectionFilm /
glitchFilm / rgbFilm / godrayFilm / shockwave / adjustment / radiusAlpha /
bevel / bloom），**不含布光与投影**。

`light.apply` 是用这四个真滤镜（bevel 边缘光 / bloom 泛光 / godrayFilm
体积光 / adjustment 调色）**拼出**的氛围效果——导出后引擎真会渲染，
但它不是可调光源。

**做不到的**（`light.list` 返回的 `unsupported` 字段里也有）：
- 多光源独立布光、光源位置 X/Y、照射范围
- 体积光束的强弱与角度（`godrayFilm` 只能开或关，参数写死 30°/0.5）
- 人物投影的**光影物理**（`shadow.add` 是贴图，不是真光照）

### ⚠️ 投影是贴图

`shadow.add` 铺的是一张柔边椭圆 PNG，不是按光照计算的影子。
好处是官方引擎真能渲染；代价是它不会随立绘动作每帧变化。

### ⚠️ 台词时长

`retime` 用「约 5.5 字/秒」估算，默认**只延长不缩短**（已有的长句可能
是故意留白）。要强制缩短传 `keep_longer: false`。

### ⚠️ AI 造不出配音

联动命令里**没有合成命令**（`voice.synth` 未实现）。`say` 也不接收配音参数。
配音只能由人点「语音合成」面板，或由 `script.import` 从现成脚本带进来。
你能做的是选音色/参考音频（`voice.*`）和绑口型（`lip.*`），见
[5.6 语音](#56-语音voice)。

### ⚠️ 配音撑不长时间轴

时间轴总长只由轨道 clip 决定，配音不参与。**最后一句配音若超出轨道末尾
就会被截掉**，极端情况下成品完全没有声音。导出前用 `track.list` 的
`duration` 和最后一句配音的 `t + dur` 比一下。

### ⚠️ `voice.status` 的 ok 不等于能用

`ok: true` 只说明引擎目录在。能不能合成看 `service_ok`。判断「现在能配音吗」
要把两个合起来看。

### ⚠️ clip id 可能重复

旧工程导入后 `clip id` 可能跨轨重复。此时改 clip 的命令**不带 `track`
会明确拒绝**（这是保护，不是 bug）。解法：先 `batch.run action=fix_ids`。

### ✅ 建议的操作顺序

1. `state.get` / `track.list` —— 先看现状
2. 内容（clip / figure / say）
3. 氛围（`light.apply` → `shadow.add` → `camera.apply`）
4. 收尾（`batch.run` 各 action）
5. 自查（`snapshot` 看画面）
6. 导出

### ✅ 出错了怎么办

- 任何命令 `ok: false` 时读 `msg`，里面一定有原因和可行动建议
- 改错了 `history.do undo`
- 拿不准就 `track.list` / `state.get` 再查一次现状
