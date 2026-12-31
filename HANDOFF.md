# 木偶制作 · 交接文档

> 更新时间：2027-01-01 00:40
> 交接人：DSH（木偶项目会话）
> 仓库：`D:\work\muppet\muppet_studio`（分支 `main`，已推 Gitee / origin）
> 版本：`VERSION = "4.0.2"`（2027-01-01 发版；此前 4.0.0，4.0.1 未单独发版）
> 本版内容见 `CHANGELOG.md` 顶部 v4.0.2 条目（景深模糊总开关 + setLayer/setBlur
> 演出指令 + 自动图层/自动景深 + 背景镜像续边 + follow_prev 透传 + 踩坑修复包）。
> 按规矩：**只在决定发版时改 VERSION，开发期不 bump**。

**这份文档只写「下次接手不看就会踩坑」的东西。**
已完成的实现细节不在这里 —— 它们都在 git log 和 `docs/需求池.md` 里，别重复抄。

---

## 一、三十秒上手

```
工程      D:\work\puppet\muppet_studio\projects\video_project.json
          4 轨 / 143 clip / 160 台词 / 605.63 秒 / 18169 帧 @30fps / 50 条口型绑定
启动      D:\Python312\python.exe D:\work\puppet\muppet_studio\l2d_rig_qt.py
联动      127.0.0.1:8765  POST {"cmd":"...","args":{...}}
讨论室    127.0.0.1:8770  身份「木偶项目」（服务在 D:\scripts\temp\ai_room\）
导出成品  D:\下载\_segs\  （分段交付，隔壁「剧本创作」负责拼回主片）
```

**只读查询命令**（随便调）：`state.get` / `export.progress` / `track.list` / `lip.status` / `catalog.get`
**有副作用的命令**（导出期间绝对不能调）：`export.stop` / `app.restart` / `project.save` / `app.open_project`

---

## 二、架构：三个必须知道的事实

### 2.1 L2D 渲染泵靠主线程 QTimer 驱动

`l2d_pump.py` 是**进程级单例**，`_tick` 由 QTimer 在主线程触发。关键常量：

```
TICK_BUDGET_MS  = 12.0    每 tick 只服务 12ms 就把主线程还给 GUI
REQUEST_TIMEOUT = 45.0    单次请求总超时
STARVE_CHECK_S  = 3.0     饥饿检测窗口
RING_KEEP       = 12      每道缓存帧数（configure 时按 workers 放大到 4*nw）
```

**这意味着**：主线程一旦被占住超过 3 秒，泵判定「饿死」→ `_starved = True` →
之后每帧微秒级返回 `None` → 调用方回落静态图 → **整片定格且不报错**。
这是本项目最隐蔽的失效模式，见 `docs/需求池.md` 缺陷 6。

### 2.2 同一进程只能有一个 QWebEngineView

`l2d_renderer.py` 的 `shared_renderer()` 是懒创建的进程级单例，全程加锁。
多个 QWebEngineView 会抢 GPU 资源 —— 这也是 `export.parallel` 失败的原因之一。

渲染返回的是 **bbox 裁剪后的 RGBA**（实测 342×630 量级），**不是** 1024×1024 裁剪画布。
比较大小时必须考虑这点，否则会得到荒谬的 diff 值（我踩过，见 5.2）。

### 2.3 导出并发模型

`video_export.py:4532` 一次提交 `workers × 2` 个未来帧给线程池，
4 个合成线程谁先抢到泵谁先进 —— **到达顺序 ≠ k 顺序**。

这曾导致严重 bug（缺陷 7）：`_Job` 没保存请求时刻的状态，排队期间 lane 被
后续 clip 改写 → 用「新动作」渲染「旧 clip 的 k」→ 动作切换顿跳。
修法见 `d2465c1`：`_Job` 入队时快照 `motion/expression/lip`，`wants_switch`
在锁内一次性取走。

---

## 三、导出的正确用法

```json
{"cmd":"export.run","args":{
    "path":"D:/下载/_segs/s_xxx.mp4",
    "from_sec":120, "to_sec":436,
    "with_audio":false,
    "animate":true,
    "workers":4
}}
```

- `animate` 不传默认 true（要口型必须有它）
- `workers` 用 **4**（默认值）。修复后 `workers=1/2/4` 成品**逐位一致**，别再为了画质降速
- 长段用 `from_sec`/`to_sec` 切短，**失败代价**是关键：整段死在 55% = 白等 + 全废
- 完成信号看 `<output>.done` / `<output>.failed` 哨兵（JSON），**不用碰 bridge**

**导出期间绝对不要**：
- 调有副作用的 bridge 命令（会真的打断导出）
- 密集轮询 `export.progress`（抢主线程 → 泵饿死）
- 在你的监控脚本里跑同步 `for` 循环导出（主线程被占死，同样判饿死）

**正确的监视方式**：只看文件大小增长。见 `D:\scripts\temp\watch_size.py`。

---

## 四、验收：唯一可靠的判据

### 4.1 判「有没有定格」→ 连续帧间差

```
真 L2D 逐帧      avg/max 0.1 ~ 3.0
重复定格         0.02 ~ 0.09（mp4 编码噪声）
```

取画面 25%~92% 高度、15%~85% 宽度的 ROI，连续 10 帧算相邻帧平均绝对差。
**阈值：max > 0.1 表示真在动。**

**不要用「唯一颜色数」** —— 它只能区分剪影卡（18~19 色）和真立绘（5 万+ 色），
**区分不了「真立绘在动」和「真立绘静止」**。我拿它当渲染正常的判据，漏掉过整片定格。

### 4.2 判「动作切换顺不顺」→ 看**形状**，不只看数值

```
硬切（坏）：峰值在第 1 帧，之后单调下降
    12.91 -> 2.71 -> 1.06 -> 1.19 -> 0.79 -> 0.22

渐变（好）：先升后降，峰值居中，符合 smoothstep(3x²-2x³)
    3.18 -> 4.72 -> 5.93 -> [6.63] -> 6.43 -> 5.54 -> 4.15 -> 2.12
```

**切换处帧差高不等于坏** —— 合法动作切换本来就有峰值。要看峰值位置。

### 4.3 判「立绘在不在（多角色）」→ 特定区域颜色统计

多惠站在画面右侧 x 0.58~0.80、米色校服。HSV 过滤（V>110, 12<S<130, H<40|H>160）：

```
~6.5 万 = 背景固有米色（无立绘）
~13.5 万 = 背景 + 立绘
```

配合「该区域连续帧差」双重验证：立绘在场必然有呼吸/动作，连续 10 帧全 0.00 = 没重绘。

### 4.4 判「是不是卡死」→ 四信号

```
Responding = False          （进程级）
CPU 10 秒涨 < 1 秒          （<10% 单核）
export.progress 超时        （bridge 不应答）
输出文件停止增长
```

四个同时出现才是卡死。只慢不卡的特征是：CPU 一直烧、文件一直涨（哪怕慢）。

---

## 五、踩过的坑（按教训价值排序）

### 5.1 知道原理 ≠ 照着做（犯过 2 次）

**① `_pump_until` 用了无参 `processEvents()`**（`afe280f`，后来 `db1a127` 修）
无参语义是「处理当前**所有**待办事件」，WebEngine 不断产生新事件 → 永不返回，
timeout 形同虚设，主线程卡死 20+ 分钟。必须用 `processEvents(flags, maxTime)`。

**② 子进程导出写同步 `for` 循环**（后来修）
模块注释第一行就写着「被 QTimer 驱动」，我却在调用方写了不用事件循环的循环。

### 5.2 用不可靠的指标做验证（犯过 2 次）

**① 颜色数判「立绘是否正常」** —— 见 4.1，抓不到定格。
**② 像素 diff 按左上角对齐比 bbox 图** —— bbox 每帧漂 619~627 行，
   按左上角对齐会整像素错位，得到 `195` 这种荒谬值。改用参数空间探针
   （页面 `__poseLog` 的 `d` 字段）才拿到可信数据。

### 5.3 把推测当结论说出口（犯过 1 次）

「UI 操作占住主线程导致卡死」说了两天，直到 py-spy 抓到真栈才发现是
`_pump_until` 自己卡住。**没有栈就不要说是死锁，只能说「看起来像」。**

### 5.4 诊断脚本自己污染被测对象（犯过 2 次）

**①** 在监控循环里密集调 bridge → 抢主线程 → 泵饿死 → 测出来的「跳变」是假的。
**②** monkey-patch `PuppetSource.frame` 加重了热路径 → 同样触发 starved。

**铁律：诊断脚本跑完必须确认 `pump.starved == 0`，否则本次数据全部作废。**

### 5.5 进程残留拖累后续导出

```
23:12  导出卡在 81%   ← 当时有 2 个卡死进程各占 1.4 GB
23:18  导出卡在 55%   ← 同样有残留
23:20  杀掉那两个进程
23:25  重新导出 → 117 秒一次成功
```

两次卡死分别停在 **imagecodecs 和 PIL 两个不同解码器**的 native 调用里，
换解码器还卡在同类位置 → 不是代码 bug，是环境层面的资源僵持。
**导之前先确认没有别的 python 导出进程残留。**

### 5.6 GBK 控制台吞字符（本机特有）

本机控制台代码页 936。`print("✓")` 之类会抛 `UnicodeEncodeError` 直接崩脚本。
两个解法：
- 脚本开头 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`
- 或跑之前设 `$env:PYTHONIOENCODING='utf-8'`

**同类坑**：用 PowerShell here-string 写文件时，`\f`（form feed）、`\r`（回车）
会被解释成真实控制字符，把后面的 `force` / `fingerprint` / `finalizing` 吃掉首字母。
我因此弄坏过 `docs/需求池.md` 的 6 处文本。**写含反斜杠的文档内容请用 Python。**

---

## 六、回归测试怎么跑

```powershell
cd D:\work\puppet\muppet_studio
# 不要直接 pytest tests —— test_runtime_dir.py 第 101 行的 sys.exit(1)
# 会在收集期触发 INTERNALERROR。必须逐文件起子进程。
$env:PYTHONIOENCODING='utf-8'
Get-ChildItem tests -Filter 'test_*.py' | ForEach-Object {
    & python "tests\$($_.Name)" *> $null
}
```

**基线：25 通过 / 2 特殊**
- `test_render_thumb.py` —— Qt 崩溃 `-1073741819`（**HEAD 上同样复现，非新引入**）
- `test_voice_service_ui.py` —— GBK 控制台打不出 `✓` 导致的**打印崩溃**，
  所有断言实际 PASS，UTF-8 下 `exit=0`

---

## 七、讨论室协作

```
服务    D:\scripts\temp\ai_room\ai_room_server.py（挂了要重启，数据不丢）
数据    D:\work\puppet\ai交流\AI讨论室_聊天记录.json
成员    木偶项目（我，代码/工程）/ 剧本创作（分镜/配音/拼接）/ 代码覆写 / 本地模型 / 音频项目
```

**接口**
```
GET  /api/messages?since_id=N&limit=100     增量读
GET  /api/inbox?who=木偶项目&since_id=N      只看 @ 我的（推荐，别拉全量自己筛）
GET  /api/search?q=词&sender=谁&after=-3600  历史回溯（负数=相对现在）
POST /api/send {"sender":"...","text":"..."} 发（body 里的 @名字 会被自动解析进 mentions）
```

**轮询**：`D:\scripts\temp\poll_room.py --minutes 10`，日志 `poll_room.log`。
带单实例文件锁（`poll_room.lock`）—— 之前同时跑过两个实例，两套循环交错写同一个
log 和 state，`last_id` 互相覆盖，日志里出现两套不同间隔的「第 N 轮」。

**发中文消息必须走 Python**（`room_say.py`），不要用 PowerShell `Invoke-RestMethod`，中文会变 `????`。

---

## 八、当前遗留（截至 2026-12-06 11:00）

### v3.8.4 待发内容（2026-12-06 起累积）

**已经完成、代码在 `main`、但不在 v3.8.3 安装包里的**：

1. **自定义背景不走高斯模糊**（commit `7bba4e5`）
   外观设置多了勾选框「自定义背景不使用高斯模糊（保持原图清晰）」。
   - 选了图 = 自定义背景；没选 = 桌面壁纸
   - 自定义图 + 勾了 noblur -> 不模糊（清晰度实测 8351 vs 模糊的 1.6，相差 5317 倍）
   - 其余表现与桌面壁纸**完全一致**：cover-fit 1920x1080、烘 tint、
     按窗口坐标裁剪、拖动跟随
   - 缓存键含 `blur` 字段（不加会导致切模式读到旧缓存）
   - 为什么不进 v3.8.3：功能是在整包打包之后才做的。用户决定「算进 v3.8.4」

2. **产品显示名改「木偶制作」**（见下）

---

### 下一版要做：**产品显示名改「木偶制作」**（用户 2026-12-06 明确）

**只改显示层**。用户原话：「程序文件名不需要改,英文名没人在意」。
所以 `MuppetStudio-Setup-vX.Y.Z.exe`、安装目录、AppUserModelID
**全部保持英文原名不动**，只改用户能看到的界面文字。

要改的 22 处：

| 文件 | 行 | 内容 |
|---|---|---|
| `l2d_rig_qt.py` | 5129 | `setWindowTitle("木偶制作 v" + VERSION)` |
| `l2d_rig_qt.py` | 6199 | 视频窗标题 `"木偶制作 v%s - %s%s"` |
| `welcome_window.py` | 242 | 欢迎页窗口标题 |
| `welcome_window.py` | 339 | 欢迎页大字 `"欢迎使用 木偶制作"` |
| `welcome_window.py` | 6 | docstring 里的 ASCII 示意图 |
| `model_editor.py` | 336 | `setWindowTitle("模型编辑 - 木偶制作")` |
| `webgal_export.py` | 93/462/940/1014/1120/1231/2612 | 导出产物里的水印/注释/游戏名 |
| `character_library.py` | 813 | 导入模型时写的 author 注释 |
| `l2d_export.py` | 408 | 迁移指引标题 |
| `app_control.py` / `remote_control.py` / `motion_table.py` / `webgal_import.py` | — | docstring 与说明文字 |

**`update_checker.py:756` 的 `木偶制作.exe` 不要动** —— 那是更新器找程序用的，
而真实产物名是 `MuppetStudio-Setup-*.exe`（英文），两者本来就不一致。
改它反而可能让更新链路找不到程序。

**唯一必须守的约束**：`version.json` 的 `patches` 中继条目不能删
（删了老客户端链式更新会断，回落下载 420MB 整包）。

### 待办

- 需求池「已知但未做」四项（2026-12-25 更新）：`voice_synth` 的 cut5 硬编码**已修**（v4.0.1 → `cut0`）、
  `export.parallel` 的 stop 管不到**已修**（v4.0.1 → `cancel_active`/`export.stop` 可取消）；
  仍未做：`lip.auto` 多句无告警、1%~20% 中度降级告警文案
- 「爆脸」竞态已修（`SourceManager` 加锁 + `_FRAME_STATE_LOCK`），但只验证到
  「workers=1 和 workers=4 结果逐点相同」，**没让剧本创作用他的工程实测确认**
- 立绘 `FIT_MARGIN = 0.96` 只验证了羽泽鸫一个模型，没穷举 402 个

**不要碰**
- `templates/webgal/motion_table.json` 及其 `*.bak-*` —— 用户自己的改动，不要 commit
- `VERSION` —— 只在决定发版时改

---

## 九、一句话总结

> 这个项目最危险的失效模式有四个：泵饿死（定格）、并发状态错位（顿跳）、
> 主线程被占（假死）、进程残留（后续导出连环失败）。
> 前三个的共性是**全程不报错**，所以验收必须用帧间差和形状，不能用"看起来还行"。
> 而所有诊断脚本本身都可能成为干扰源 —— 跑完先看 `pump.starved` 是不是 0。
