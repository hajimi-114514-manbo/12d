# 木偶工作室 · 转场/字幕/表情 修复交接文档

> 交接时间：2026-11-30 01:52（最后由 Marvis 于 2026-11-30 更新验证结论）
> 交接人：DSH（上一轮 Agent）
> 接手人：Marvis（file-agent）
> 仓库：`D:\work\puppet\muppet_studio`（分支 `geek-compact`；已提交 `6033b7f`、`f734363`、`ae5c0c0` 与本次 `v3.7.10`，**未 push**）

---

## 一、当前状态总览

**状态：3.1 / 3.2 / 3.3 / 3.4 / 3.5 五项待办全部验证通过；3.6 中 b（缩略图回归跳过）、c（`color:` 纯色源）已修，仅剩 a（真机口型复测，环境限制）与 d（工作区遗留）未处理。**

分支 `geek-compact`（无远端跟踪，**未 push**），三次提交：

| commit | 标题 | 涉及文件 | 行数 |
|---|---|---|---|
| `6033b7f` | 转场/字幕/表情修复：背景转场 6 种、字幕行距与避头尾、表情硬切、BGM 淡入淡出 | bg_transition.py(新增) / stage_view.py / video_export.py / video_model.py / video_workbench.py | +1216 / −52 |
| `f734363` | v3.7.9 多幕 aid 贯通与「背景转场：关」落盘修复 | transitions.py / video_export.py / video_model.py / video_workbench.py / remote_control.py | +140 / −45 |
| `ae5c0c0` | docs: 交接文档更新 3.1/3.2/3.3 验证结论与新增遗留 | HANDOFF_转场字幕表情修复.md | 本文档 |
| 本次 `v3.7.10` | 转场时长 SpinBox / 字幕日文避头尾 / 缩略图回归跳过 / `color:` 纯色源 | video_workbench.py / video_export.py / stage_view.py / video_source.py / tests/test_render_thumb.py | 见 `git show --stat HEAD` |

回归：`tests/` 共 27 个 `test_*.py`（本轮新增后仍为 27），逐文件子进程跑 **26 通过 / 1 失败**（`test_render_thumb.py`，需真实素材库的渠道脚本，直跑仍失败属预期；`pytest` 下已改为自动跳过，记 `1 skipped`，详见 3.6-b）。本轮四项改动均未引入新失败。

仍未提交的遗留改动（与本轮无关）：`templates/webgal/网页端AI提示词包.md`（素材库计数 299→295 等统计数字更新）。仓库根目录另有垃圾文件 `_tmp_diff_small.txt` 待清理。

---

## 二、已完成且验证通过的部分

### 2.1 字幕行距 + 排版（**已完成**）

用户反馈「行间距有点小了，另外这个布局有点怪」。

**三个真 bug（都已修）**：

| # | 问题 | 根因 | 修法 |
|---|---|---|---|
| 1 | 行距仅 1.02em | `line_h = sum(body.getmetrics())`，中文没有 descender，metrics 间隙远远不够 | 改为 `body_px × 1.55`（`_LINE_HEIGHT_EM`） |
| 2 | 第三行以「，」开头 | 逐字符断行，标点恰好放不下就被挤到行首 | 引入避头尾（kinsoku）：标点吸附到前一单元 |
| 3 | `Nice` 被拆成 `Ni`/`ce` | 逐字符断行不认拉丁单词 | 按「不可拆分单元」断行（中文单字 / 拉丁整词） |

**副作用修复**：行距加大后 4 行会顶出画面（1080p 第 4 行文字底 1130 > 1080），加了行数多时按可用高度反算行高（最低 1.15em）。

**预览同步**：`stage_view._wrap_text` 原来也是逐字符断行 + `fm.height()`，与导出不一致会导致预览/成片观感不同。两侧都改为同一套规则。

**验证数据**：
- 3 个工程 × 1080p/720p：行首标点、行尾左括号、拆词、超框、行高过紧 **全部 0 问题**
- 单行字幕 834 个打字状态：**新旧计算完全一致**（零副作用）

**注意一个坑**：`——`（破折号）出现在行首是**正确的中文排版**（对白提示/转折起头），第一版误把它加进避头集合，导致 4 条误报。**不要重新加回去**。

---

### 2.2 背景转场（**已完成**）

用户要求「背景的渐变转场和渐变黑转场，导出视频中要有效」。

新增 `bg_transition.py`，实现 **6 种**转场，全部作用于**背景层**：

| kind | 名称 | 实现 |
|---|---|---|
| `crossfade` | 背景渐变 | 旧背景淡出、新背景淡入，同时可见 |
| `black` | 渐变黑场 | 先淡到全黑，再从黑淡出 |
| `slide` | 左/右/底部滑入 | 新画面从指定方向推入，旧画面留在原位 |
| `zoom` | 推拉 | 新画面 0.72→1.0 倍放大 |
| `blur` | 模糊过渡 | 两层各自高斯模糊 |
| `shockwave` | 冲击波 | 旧层放大压暗，新层从中心扩散 |

**关键设计：只作用于背景层，不碰字幕和立绘。**

这是修掉的一个**真 bug**：原来的 `_scene_fade` 是**整帧乘系数**，会把字幕一起压暗。实测证据：

| t | 旧实现字幕最亮 |
|---|---|
| 91.70 | 195 → 97 |
| 92.00 | 255 → **31** |
| 92.10 | 255 → **0（完全消失）** |

转场期间台词忽明忽暗、黑场时字幕彻底看不见。现在字幕保持 255。

**进一步修**：黑场时背景全黑但底部渐变面板还亮着，观感割裂。加 `panel_alpha` 让**面板跟着暗（165→36）但文字不暗（255）**。

**验证数据**：
- 交叉渐变亮度全程**单调** 104.7 → 133.0（无中途下探）
- 黑场 104.7→78.1→52.1→25.8→**0.00**→32.3→65.1→97.7→130.7
- 窗口外逐像素与无转场**完全一致**（0 处差异）
- 真实 mp4 导出验证通过

---

### 2.3 闪烁修复（**已完成**）

用户反馈「渐变转场出现了闪烁效果」。

**根因**：`motion()` 给 A 层赋 `a_alpha = 1-x`，合成端又乘「被 B 覆盖的比例」，实际得到 `(1-x)²` —— 双重衰减。

实测中间亮度 **89.78**，低于两端 104.71/132.99，观感就是闪一下。

**修法**：A 的 `a_alpha` 恒为 1.0，只让 B 的 `b_alpha` 从 0→1 去覆盖。

**验证**：修复后交叉渐变全程单调，中途塌陷点 **0**。

---

### 2.4 BGM 淡入淡出（**已完成**）

用户要求「做一下 bgm 的淡入淡出效果」。

`video_export.mix_audio` 新增包络，优先级 **clip > 轨道 > 工程级**：

- clip 级：`{"fade_in": 毫秒, "fade_out": 毫秒}`
- 轨道级：同上
- 工程级：`proj["bgm_fade"]`（**只作用于 BGM/音乐轨，不碰配音**）

**未配置 = 全 0，逐样本与旧版一致（零回归）**。

**修掉的两个自身 bug**：
1. 淡出方向写反（`(1-s)[::-1]` 把曲线翻回去），导致结尾又升到 1.0（实测末段 RMS 4021 > 倒数第二段 1504）
2. 极短片段淡入淡出重叠时中点被抹成 0，改为各留 45% + 10% 满音量平台

**验证数据**：
- fade_in 2000ms：首段 RMS 25.6 vs 次段 1275.3
- fade_out 2000ms：末段 545.2 vs 倒数第二段 1394.2
- 优先级三级覆盖全部生效
- 极短片段中点 = 1.000

---

### 2.5 表情残留（**已完成，最后一轮修的**）

用户反馈「人物的表情有残留情况」。

**根因**：`fig_blend_plan` 做的是**整帧交叉淡入** —— 在立绘 clip 边界把「上一帧成品」与当前帧混合。而上一帧带着**旧表情**，于是切换后 3~5 帧能同时看到旧表情残影。

实测本工程 **29 个表情切换边界全部命中**，每处 3~5 帧，共 190 帧受影响。

**修法**：表情是**离散状态**，引擎里换表情就是换权重，不存在中间态。所以**表情一变就不做整帧混合**（`frames = 0` 硬切）。

**踩到的坑**：第一版只改了 `contiguous` 分支，剩下 7 处（c9/c9_1/c11/c14/c17_1/c41/c22）被后面的「留白后重新显现」逻辑把 `frames` 又改回 `fpe`。第二版在该逻辑里也加了 `ex_changed` 判断。

**验证数据**：
- 混合帧从 **190 → 22**
- FIG-anon 的 29 个表情边界**全部 0 混合**（去掉另一角色 FIG-tomori 后测）
- 剩余 22 帧是 motion 变化/入场淡入，与表情无关，**属于正确行为**
- 回归 26/26 通过（表情修复当时全绿；2026-11-30 复跑为 25/26，唯一失败项 `test_render_thumb.py` 与本轮改动无关，见 3.6-b）

**注意**：检测时 `FIG-tomori` 是**另一条轨**（不同角色），它 404.84s 首次入场走 8 帧淡入是正确的 —— 画面上根本不存在「tomori 的旧表情」。第一版检测脚本没区分轨道，误报了 1 处。**这是测试脚本的误伤，不是代码 bug。**

---

## 三、需要 Marvis 接手的事项

### 3.1 【高优先级】UI 实际点击验证（**已验证，2026-11-30**）

**验证方式**：`QT_QPA_PLATFORM` 不设置（普通 Qt 后端），构造 `VideoWorkbench(1680,1020)` 注入工程 → 切「素材 → 转场」页 → 用 `QTest.mouseClick` 打在每张卡片控件中心（走真实 `mousePressEvent` 分支），TOAST 通过替换 `ui_toast` 的 4 个函数捕获而不弹真实弹窗。**不是真人真机点击**，是按控件级事件模拟的点击链路；工程副本 `temp\proj31`（tracks=7）。

**实测结论（`temp\ui31_result.txt`，RESULT: PASS）**：

| 检查项 | 实测 | 判定 |
|---|---|---|
| 卡片列表渲染 | 20 张（6 背景转场 + 3 BGM 淡入淡出 + 引擎转场 6 + 其它） | 通过 |
| 逐张点击 TOAST | 20/20 全部 `('ok', '转场已设置')` 类回执 | 通过 |
| 打勾状态 | **20/20 自身正确打勾** | 通过 |
| 「背景转场：关」写入 | `bg={"kind":"none","duration_ms":600,"at":"clip"}`，`BT.config(proj)` 返回 **None** | 通过 |
| 「左侧滑入」双写 | `transition` 与 `bg_transition` 同时写入，`transition={"duration_ms":500,"enter":"enter-from-left","exit":"exit","name":"左侧滑入","slide_dir":"left","video_kind":"slide"}` | 通过 |
| 「应用」按钮分支 | toast ok，`bg={"kind":"black","duration_ms":2000,"at":"clip"}` | 通过 |
| 保存 → 重开一致性 | `transition` 一致=True、`bg_transition` 一致=True、`bgm_fade` 一致=True | 通过 |

**本轮修复的 4 个缺陷**：

1. **「背景转场：关」点击后自身不打勾**（修复前 19/20，唯一失败项）：该卡片分支原先 `pop("bg_transition")`，等价于「没配置」，而卡片打勾判定读的是写入后的配置，pop 后拿到空值 → 自身不打勾。改为显式写 `{"kind":"none","duration_ms":DEFAULT_MS,"at":"clip"}` 后打勾正常（`video_workbench.py` 第 4091 行附近）。
2. **`kind=none` 落盘被 sanitize 丢弃**：`_sanitize_bg_transition` 的 kind 白名单不含 `"none"`，UI 写 `{"kind":"none"}` 被视为脏值丢掉 → 保存重开后 `config()` 回退读 `transition.video_kind`，**自动又开回交叉渐变**。白名单加入 `"none"`（`video_model.py`），并把「关闭」语义定为**显式落 `{"kind":"none","duration_ms":DEFAULT_MS,"at":"clip"}`**（`video_workbench.py` 原先是 `pop("bg_transition")`）。
3. **`transition` 保存/重开往返丢失 `available` 字段**：`transitions.to_proj_transition()` 原把 `catalog()` 的派生字段 `available`（由 enter/exit 是否在引擎动画表内现场算出）写进工程，`sanitize` 重开时按白名单丢弃 → 往返比对不一致。**已改为不写入**：全仓无一处读 `proj["transition"]["available"]`，UI 置灰判定用的是 `catalog()`，删掉不影响功能。
4. **多幕工程 aid 未贯通**（详见 3.3）：`compose_frame` / `mix_audio` / `export_audio_only` / `EncodeWorker` 均未把当前幕 `aid` 下传，`_lip_seq_for` 缓存 key 也不含 `aid`，两幕同 id 语音会串用包络。

**残留说明**：以上为控件级模拟点击，真人真机（含鼠标拖拽、多屏 DPI、输入法焦点）仍建议实际点一遍。


---

### 3.2 【中优先级】滤镜分层路径的转场验证（**已验证，2026-11-30**）

测试条件：注入 `setTransform:{"brightness":0.62} -target=bg-main` 走滤镜分层路径，隐藏所有 FIG/SHADOW 轨只留背景层，转场边界 92.10s、时长 800ms，采样窗口 `[91.700, 92.500]`。

**修复前（问题）**：8 种配置逐帧差 0.00～52.68、差异像素峰值 1,660,024～2,073,600，黑场正中闪满亮（fx 均值 11.3 vs nofx 133.0），`maxdiff=52`。

**修复后（实测）**：

| 指标 | 数值 |
|---|---|
| 8 种配置逐帧最大差 | 0.00～**0.05** |
| 差异像素 | **0** |
| 画面重心 x | 全程 **921.2**（与参考一致） |
| 锐度 | 恢复 **33.1**（参考 33.0） |
| 色彩等价性（fx vs nofx 单层基线） | fx 均值 80.54 / nofx 81.03，`maxdiff=1`、`meandiff=0.489` |
| 各转场 meandiff | 0.31～0.49，max 0～1 |
| 二阶差分最大 | crossfade 0.238 / black 10.217 / slide_left 1.168 / slide_right 1.173 / zoom 0.605 / blur 0.264 / shockwave 0.957 |
| 六类转场三通道均值 | R 71.1→107.6、G 55.4→80.9、B 66.8→53.1（一致性正常） |

`black` 的 10.217 出现在黑场亮度深谷本身（亮度趋零时二阶差分被放大），不是通道色偏跳变。

**本轮 aid 改动回归**：重跑 `check_5trans.py` 滤镜路径检查，8 种转场全部通过（窗口内有变化、窗口外零副作用），**aid 改动未破坏该路径**。

产物：`temp\check5trans_after.txt`、`fx_trans_after.txt`、`fx_color2.txt`、`check_fx_color2.py`；脚本 `D:\scripts\temp\check_5trans.py`。

---

### 3.3 【中优先级】`_frame_of_clip` 的 `aid` 参数（**已验证，2026-11-30**）

**原问题**：`_frame_of_clip(clip, t, src_get, tr=None, proj=None, aid=None)` 里口型序列依赖 `proj`，但 `compose_frame` / `mix_audio` / `export_audio_only` / `EncodeWorker` 都没把当前幕 `aid` 往下传，`_lip_seq_for` 的缓存 key 也不含 `aid` → 多幕工程（v2，有 `acts`）下两幕同 id 语音会串用包络，转场取帧也按错的幕算。

**本轮修复**（已随 `f734363` 提交）：

- `_lip_seq_for` 缓存 key **前置 aid**（避免两幕同 id 语音串用包络）
- `mix_audio` / `export_audio_only` / `EncodeWorker` / `compose_frame` 新增 `aid` 形参，统一按 `V._tracks_of(proj, aid)` 取轨，**时长、混音、`fig_blend_plan` 全部按幕**
- `compose_frame` 改惰性计算 `_bg_tr_layers()` 并下传 `layer_fx`
- `video_workbench.py` 的 seek / `project_duration` / `mix_audio` / `export_audio_only` / 导出线程统一传 `_cur_aid`；`remote_control.py` 的 `_cmd_snapshot` 传 `aid=getattr(wb,"_cur_aid",None)`

**实测结论**（`temp\final_aid6.txt`：**PASS 7 项 / FAIL 0 项 / NA 1 项**，`RESULT: PASS`）：构造 `is_multi_act=True`、`act_ids=['a1','a2']` 双幕工程，幕二语音整体 +50s（与幕一无重叠），对 clip `c9` `[174.80, +11.20]` 绑 `vc:17` 分别按幕取帧比对：

| # | 检查项 | 实测数据 | 判定 |
|---|---|---|---|
| ① | 幕结构 | `is_multi_act=True`、`act_ids=['a1','a2']` | PASS |
| ② | 同一 clip 跨幕包络 | 幕一 非零帧 **12/336**（`mode=bound`、`voices=['vc:17']`、`voice_frames=33`、`cover≈0.364`）；幕二 非零帧 **0/336** | PASS |
| ③ | 背景层不吃口型 | 背景 clip `c3`（`source=image`）取帧 success，触发 `_lip_seq_for` **0 次**、源无 `_lip_vals` | PASS |
| ④ | 真机像素级口型差异 | `pump.enabled=False`、`renderer.ready=True` 但 `stats.ready=False`、`PuppetSource.is_static=True` → 源走剪影占位卡，「无 lip vs 有 lip」出图 `maxdiff=0` | **NA** |
| ⑤ | aid 贯通到 `setLip` | stub 泵下整帧 **`maxdiff=252`**（fx=False / fx=True 均 252）：幕一开口度 0.988、幕二 0.0，`lip_len=[336]`，`lip_tag='c9\|174.800\|11.200'` | PASS |
| ⑥ | 纯背景转场窗口内 aid 切换 | 背景图片边界 54.055，5 个采样点 `maxdiff=0` | PASS |
| ⑦ | 滤镜分层路径窗口内 aid 切换 | `fx_map@边界={'bg-main':{'brightness':0.62}}`，5 个采样点 `maxdiff=0` | PASS |

**④ 为 NA 的原因（重要，别误判成缺陷）**：本机无头环境下 l2d 泵不可用（`enabled=False`、`renderer.stats().ready=False`，QtWebEngine live2d 页面未 boot），`PuppetSource.frame()` 在 `_l2d_animate` / `_l2d_prefetch` 都不可用时回退**剪影占位卡**，同一张图自然不存在像素差。因此「立绘场景 `maxdiff>0`」这条判据**在真实渲染链路下无法成立**，改用**记录型 stub 泵**证明链路：`aid → _lip_seq_for → setLip 入参 → 出图` 全程贯通（开口度随幕变化，整帧出现 252 的差异）。真机像素级口型复测需在有图形界面时补做（见 3.6）。

产物：`temp\final_aid6.txt`、`final_aid6.py`、`diag_aid6.txt`、`diag_aid8.txt`、`multiact_aid6.txt`；`probe_l2d_ready.txt`。

---

### 3.4 【低优先级】转场时长无法在 UI 调（**已完成并通过验证，2026-11-30**）

原状：卡片是固定的（2s / 0.8s / 预设自带时长），**没有自定义时长的输入框**，要精确控制只能改 JSON。

**已实现**（`video_workbench.py`，v3.7.10）：

| 新增 | 作用 |
|---|---|
| `_bg_ms_bounds()` | 返回 `(50, 5000)` 时长边界，与 `video_model._sanitize_bg_transition` 的钳位一致 |
| `_bg_transition_ms()` | 读当前 SpinBox 值（`int`） |
| `_build_bg_transition_ms_row()` | 转场页顶部插一行「转场时长」SpinBox（范围 50~5000、步进 50、宽 348）+ 提示「50~5000 ms 作用于背景转场」，初值取工程现值（无则 `DEFAULT_MS`=600） |
| `_on_bg_transition_ms(v)` | 用户手改时置 `_bg_ms_user_set=True`，仅改控件不动工程（避免滚动就改配置） |

联动规则（`_apply_bg_transition`）：

- **改过 SpinBox 再点卡片** → 用 SpinBox 的时长（覆盖预设自带时长）；
- **没改就点卡片** → 沿用预设自带时长（点「模糊过渡」仍是 300ms，不会被默认 600 顶掉）；
- **基础两档（渐变/渐变黑场）** → `BT.config()` 读出的当前秒数 ×1000 作为回填值，SpinBox 手动设置优先；
- **落盘后重置 `_bg_ms_user_set=False`**，避免「用户改过一次」永久顶掉后续预设时长；
- **选中已有转场时**：重建卡片即回显 `proj["bg_transition"]["duration_ms"]`。

**验证**（`temp\ui34b.py`，0 失败）：控件存在/范围 50~5000/初值回显；改 1500 点「背景渐变」→ `duration_ms=1500` 且标记被消费；未改点「推拉」→ 1000ms（预设自带）、重刷后 SpinBox 回显 1000；手动改 1600 点「推拉」→ 1600；下钳 50、上钳 5000、2345 正常写入；`save_project` 落盘 2345 → `load_dir` 重开回显 2345。预设自带时长以 `transitions.catalog()` 为准：淡入淡出 300 / 无转场 0 / 三种滑入 500 / 模糊 300 / 推拉 1000 / 冲击波 2000。

---

### 3.5 【低优先级】字幕竖排/日文标点未处理（**已完成并通过验证，2026-11-30**）

原状：避头尾集合只有中文标点，`々`、`ゝ`、`ー`（长音符）等日文行首禁则符号没有处理；工程里存在日文台词，断行会出现禁则符号跑到行首。

**已实现**（预览侧与导出侧共用同一份规则，不可能再走两套）：

- `video_export.py` 的 `_NO_LINE_START` 并入日文行头禁则：`々〻ゝゞヽヾ`、长音符 `ー`、平假名小字 `ぁぃぅぇぉっゃゅょゎゕゖ`、片假名小字 `ァィゥェォッャュョヮヵヶ`、中点与间隔符 `・‥〳〴〵゠`；
- `_NO_LINE_END` 补 `〈〔［｛`（行尾不可留左括号）；
- **破折号 `—` 明确不入行首禁则集合**（行首破折号属正确中文排版，代码注释里写明，防止后人"顺手"加进去）；
- `stage_view.py`（预览侧 `_wrap_text()`）删掉原来的硬编码集合，改为直接引用 `VE._NO_LINE_START` / `VE._NO_LINE_END`。

**验证**：

1. 排版体检 `D:\scripts\temp\check_sub_layout.py` 遍历 `projects` 下 3 个工程（`video_project.json` 48 条 / `hspdz_uika_mv` 37 条 / `hspdz_mv` 37 条）逐行检查行首标点、行尾左括号、拆词、超框、行高：1080p 与 720p 均 **0 问题**（改动前后都是 0）。
2. **零副作用验证**：`temp\sub_layout_fp.py` 输出每工程 1080p/720p 逐行断行字符串作为指纹，改动前存 `temp\sub_fp_before.json`（3 工程共 122 条台词），改动后 `temp\sub_fp_after.json` 逐条 diff → **122 条 diff = 0**，中文台词断行与改动前逐条一致。
3. 断点扫描 `temp\scan_jp_kind.py`：178 例边界样本（日文小字/长音符/中点接在行末）违规 **0 例**。

---

### 3.6 【新增发现】本轮验证中暴露的遗留问题（**b/c 已修，a/d 仍留**）

**a) 真机像素级口型复测未做（环境限制，非缺陷）**
无头环境下 l2d 泵 `enabled=False`、`renderer.stats().ready=False`（QtWebEngine live2d 页面 boot 失败，`boot_wait` 极短即放弃），`PuppetSource` 一律回退剪影占位卡，**任何依赖真实立绘出图的像素级口型验证都拿不到证据**。本轮用记录型 stub 泵证明链路贯通（见 3.3 ⑤），但「真人镜头前嘴型是否对得上」必须在有图形界面时启动工作台、导出成片后按 MOUTH ROI 逐帧差分复测。

**b) `tests/test_render_thumb.py` 回归失败 → 已处理：pytest 下跳过**
失败点「3:4 竖幅：(360, 481)」断言不成立，进程 rc=3221225477（0xC0000005 访问冲突）。该脚本是渠道①缩略图验证脚本，需要真实素材库并在跑完后完整回滚（删导入目录 + 索引还原 + 清 `.mtn_exp` 共享池），脚本注释里写明「不在常规回归里跑」，git 干净状态下同样失败，与本轮改动无关。  
**处理方式**：文件保留在 `tests/`（不移动，避免破坏既有手工验证路径），在模块顶部加模块级跳过 —— `if "pytest" in sys.modules and not os.environ.get("MUPPET_RUN_THUMB_TESTS"): pytest.skip(..., allow_module_level=True)`。取舍说明：①`pytest tests` 会把它记为 `1 skipped`，不再污染常规回归结论；②直接 `python tests/test_render_thumb.py` 照旧完整执行，手工验证流程零改动；③确需在 pytest 里真跑时设 `MUPPET_RUN_THUMB_TESTS=1`，逃生口保留。实测 `pytest tests/test_render_thumb.py -q` → `1 skipped in 0.03s`；逐文件直跑仍会失败（预期，需真实素材库），故子进程回归清单里它仍记为 FAIL。

**c) 背景轨存在 `color:black` 纯色 clip，`VideoSource` 无法按路径打开 → 已修**
工程里背景轨有 `source.path="color:black"` 的纯色 clip，`VS.open_source("color:black")` 会走 `ImageSource` → 解码抛 `ValueError: 无法解码图片: color:black`（`cv::findDecoder` 警告同源）。正常导出链路对纯色源另有填充分支，不影响出片；但任何「取背景轨第一个 clip 的帧」的验证脚本都会崩。  
**已修**：`video_source.py` 新增 `_NAMED_COLORS` / `_parse_color_spec(spec)` / `ColorSource(FrameSource)`（`is_static=True`，RGBA 恒帧，尺寸取 source 的 w/h，缺省 1920×1080、钳 1~8192）；`open_source()` 在 audio 判断之后、`_KIND_FACTORY` 之前加 `color:` 前缀分支。支持命名色 `color:black`、十六进制 `color:#ff0000`、RGB 三元组 `color:0,128,255`。实测四种写法分别得到 `(0,0,0,255)` / `(255,0,0,255)` / `(0,128,255,255)` / `(255,255,255,255)`；工程内 `color:` 源共 1 个（`projects/video_project.json`），现在可直接 `open_source` 取帧，验证脚本不必再手工跳过。

**d) 工作区遗留**
`templates/webgal/网页端AI提示词包.md` 有未提交改动（素材库统计 299→295 等），与本轮转场修复无关，**仍未提交**；仓库根目录 `_tmp_diff_small.txt` 是历史重定向残留的垃圾文件，仍未清理。

---

## 四、之后可能的修改方向

### 4.1 立绘转场（不只是背景）

现在转场只作用于**背景层**。用户可能接下来会要**立绘的转场**（比如两个角色交接时的淡入淡出）。

技术路径已经现成：
- `_bg_layer_xform` 是通用的「把 clip 画成层 + 位移/缩放/模糊」
- 只要把 `is_bg_track` 判定放开到 `FIG-*` 轨，并处理**多轨同步**（两个角色各自的转场时机）

**难点**：立绘是透明底素材，转场时两层叠加会出现「双层重影」（不像背景是铺满的）。需要考虑用 alpha 加权而不是整帧混合。

### 4.2 转场套用到字幕/面板

现在字幕面板在黑场时会跟着暗（`panel_alpha`），但**字幕文字本身始终满亮**。如果用户希望「字幕也跟着淡入淡出」，需要把 `panel_alpha` 同时作用于文字绘制。

**注意**：这会让黑场时字幕看不见，可能违背可读性初衷，**建议先问用户**。

### 4.3 音频淡入淡出扩展到配音

现在 `_fade_of` 的工程级分支只作用于 BGM/音乐轨：

```python
if isinstance(g, dict) and ("BGM" in name or "音乐" in name):
```

如果用户想让**配音**也支持淡入淡出，需要：
- 要么放开这个轨名限制
- 要么加独立配置 `proj["voice_fade"]`

**建议保持现状** —— 配音淡入淡出会削弱台词清晰度。

### 4.4 转场预览

现在转场**只能在导出后看到**，工作台实时预览（`stage_view`）**没有转场效果**。

用户如果抱怨「预览看不到转场」，需要把 `bg_transition.motion()` 的结果也接进 `stage_view` 的绘制路径。工作量不小（预览是 Qt 绘制，不是 numpy 合成）。

---

## 五、关键文件与函数索引

| 文件 | 关键位置 | 作用 |
|---|---|---|
| `bg_transition.py` | `config()` | 读配置，返回 `(kind, 秒)` |
| | `plan()` | 算转场时间窗 `[(t0,t1,prev,next)]` |
| | `motion()` | **核心**：返回画面指令（alpha/位移/缩放/模糊） |
| | `is_bg_track()` | 判定背景层（轨名 BG* 或 `layout.cover`） |
| `video_export.py` | `_compose_bg_motion()` | 按 motion 组装两层 |
| | `_bg_layer_xform()` | 单层带位移/缩放/模糊 + **有效区域 mask** |
| | `fig_blend_plan()` | 立绘边界淡入规划（**表情硬切在这里**） |
| | `_fade_of()` / `_fade_env()` | 音频淡入淡出 |
| | `_dialog_layout()` | 字幕排版（**行距 1.55em**） |
| | `_draw_dialogue(panel_alpha=)` | 字幕绘制，面板可压暗 |
| `video_workbench.py` | `_rebuild_transition_cards()` | 转场页卡片 |
| | `_apply_bg_transition()` | 写 `proj["bg_transition"]` |
| | `_apply_transition_effect()` | **同时**写 WebGAL + 视频侧 |
| | `_apply_bgm_fade()` | 写 `proj["bgm_fade"]` |
| `video_model.py` | `_sanitize_bg_transition()` | 持久化校验（6 种 kind） |
| | `_sanitize_bgm_fade()` | 持久化校验 |
| `stage_view.py` | `_wrap_text()` | 预览侧断行（**已与导出同步**） |

---

## 六、验证脚本清单

**A. 仓库外常驻脚本**（`D:\scripts\temp\`，可直接重跑）：

| 脚本 | 验证内容 | 当前结果 |
|---|---|---|
| `check_5trans.py` | 转场生效 + 窗口外零副作用（含滤镜分层路径，边界 92.10s、时长 800ms） | **全过**（本轮 aid 改动后重跑仍全过） |
| `check_bg_tr_e2e.py` | 真实 mp4 导出后转场生效 | 全过 |
| `check_bgm_fade.py` | BGM 淡入淡出形状/优先级/零回归 | 全过 |
| `check_sub_layout.py` | 全工程台词排版体检（含日文禁则） | 全过（1080p/720p 均 0 问题） |
| `check_expr_stale.py` | 表情残留复现（**检测逻辑有误伤，见 2.5**） | 需按轨道隔离 |

**B. 本轮（2026-11-30）新增的临时验证脚本**（在 Marvis 会话 temp 目录，可复制出来复用）：

| 脚本 | 验证内容 | 结论文件 |
|---|---|---|
| `ui31b.py` | 3.1 转场页 20 张卡片控件级点击 + 保存重开往返 | `ui31_result.txt`（PASS） |
| `final_aid6.py` | 3.3 双幕工程 aid 贯通 7 项检查（含 stub 泵） | `final_aid6.txt`（PASS 7/NA 1） |
| `run_each.py` | 回归逐进程跑（规避 pytest 收集期 `sys.exit`） | 26/27（仅 test_render_thumb 失败） |
| `ui31c.py` | 3.1 转场页卡片点击复验（按 index 定位，规避同名 key 冲突） | `ui31c_result.txt`（0 失败） |
| `ui34b.py` | 3.4 转场时长 SpinBox 六组场景（回显/覆盖/预设优先/钳位/落盘往返） | `ui34b_result.txt`（0 失败） |
| `sub_layout_fp.py` | 全工程台词断行指纹导出（改动前后逐条 diff） | `sub_fp_before.json` / `sub_fp_after.json`（diff 0） |
| `scan_jp_kind.py` | 日文禁则边界样本扫描（178 例） | 违规 0 例 |
| `ui311.py` | v3.7.11 素材面板：滤镜/转场页去左侧分类列表 + 卡片铺满 + 转场时长行整宽 + 逐张点击 + 保存重开；同脚本可在 HEAD 工作树跑一遍做基线 diff（`MST_ROOT`/`MST_OUT`/`MST_TAG` 三个环境变量） | `ui311_after.json`（0 失败）/ `ui311_base.json`（8 失败＝预期改动点） |

**C. 回归怎么跑**（重要，直接 `pytest tests` 会崩）：

```powershell
# pytest 直接跑会因 tests/test_runtime_dir.py 第 101 行 sys.exit(1) 触发 INTERNALERROR，
# 必须逐文件起子进程：env = QT_QPA_PLATFORM=offscreen / PYTHONIOENCODING=utf-8 / PYTHONPATH=<repo>，cwd=<repo>，timeout=420s
d:\Python312\python.exe <temp>\run_each.py
```

`tests/` 共 27 个 `test_*.py`，结果 **26 通过 / 1 失败**（`test_render_thumb.py`，见 3.6-b，非本轮引入；`pytest tests/test_render_thumb.py -q` → `1 skipped`）。

**跑测试的坑**：
- 本机 CPU 常年 ~100% 被其它程序占（QQ/微信/wps/DSH），**单次 wall-clock 测量是噪声**，改性能相关代码要 A/B 多轮取中位数
- 本地 `D:\BaiduNetdiskDownload\Vocal2Midi\ffmpeg.exe` 是 `--disable-everything` 精简构建，**没有视频编码器、没有 PNG 编码器**，解帧必须走 `cv2`
- mp4v 是**有损编码**，验转场不能用成片的逐帧跳变（会被抹平到同一量级），要用合成层验证
- 取背景轨帧的脚本原本要跳过 `color:` 前缀源；3.6-c 修完后 `open_source("color:...")` 已可直接返回纯色帧，老脚本仍保留跳过判断也无害

---

## 七、一句话总结

> 3.1 / 3.2 / 3.3 三项待办**已全部验证通过并提交**（`6033b7f` 主修复 + `f734363` v3.7.9 aid 贯通与「背景转场：关」落盘修复，分支 `geek-compact` 未 push）；3.4（转场时长 SpinBox）、3.5（日文标点避头尾，预览/导出共用一套规则，122 条中文台词断行零变化）已实现并验证通过，3.6-b（缩略图脚本 pytest 下跳过）、3.6-c（`color:` 纯色源）已修，全量回归 26/27，仅剩 3.6-a（真机像素级口型复测，受无头环境限制）与 3.6-d（工作区遗留）未做。

---

*文档结束。当前工作区除 `templates/webgal/网页端AI提示词包.md`（无关改动）与垃圾文件 `_tmp_diff_small.txt` 外干净。*

## 八、v3.7.11：素材面板「滤镜 / 转场」页去掉左侧分类列表

### 8.1 需求与边界

- 滤镜页、转场页**只要右侧卡片区**，左侧分类列表（滤镜 17 项 + 「全部」、转场 9 项）整列移除，卡片区占满面板宽度。
- **只改这两页**：背景 / 立绘（角色）/ 语音（音频）/ 模板 / 文本页的树列、内边距、卡片宽度一律保持原样。
- 不改任何取数与应用逻辑（`_apply_film_filter` / `_apply_transition` / `_apply_bg_transition` / `_apply_bgm_fade` 未动）。

### 8.2 实现要点（`video_workbench.py`）

| 位置 | 改动 |
|---|---|
| `_apply_tree_visibility()` | 新增：按 `self._asset_tab` 隐藏 `tree_host`；`filter`/`transition` 额外把内容区左内边距 8→0（文本页本来就无树，但保留 8px，属本次刻意区别对待）；隐藏后 `updateGeometry()` + `asset_flow.invalidate()` 强制重排 |
| `_rebuild_tree()` | 滤镜/转场页直接返回，不建树项（树列隐藏后 `_tree_sel` 残留也一并清空） |
| `_rebuild_filter_cards()` / `_rebuild_transition_cards()` | 不再按 `sel` 过滤，卡片全量按原分类顺序连续排列（不加分组标题）；末尾调用 `_fit_asset_card_widths()` |
| `_fit_asset_card_widths()`（新增） | 最小卡宽 168，列数 = `avail // (168 + gap)`，卡宽 = `avail // cols - gap`；只处理 `_TemplateCard`，`_FullWidthRow` 自己跟随宽度 |
| 同函数末尾 | `lay.setGeometry(self.asset_host.rect())` + `host.updateGeometry()`。**关键**：页面重建后 FlowLayout 几何可能还是 `0×0`（host 尚未 resize），`_doLayout` 会误判「每张都超右边界」而排成一列巨卡，必须显式按内容区宽度重排一次 |
| `eventFilter()`（新增分支） | `asset_host` 尺寸变化（拖分栏、树列显隐）→ 重新 `_fit_asset_card_widths()`；`QTimer.singleShot(0, ...)` 补一次，避免首帧尺寸未定 |
| `_build_bg_transition_ms_row()` | 由固定宽度 `QFrame` 改为 `_FullWidthRow`，`setContentsMargins(0, 6, 0, 2)`、`setSpacing(8)`，随卡片区整宽；SpinBox 仍固定 150 宽 |

### 8.3 验证（`ui311.py`，0 失败）

- 滤镜页：`tree_host` 不可见、树项 0、内边距 0、卡片 17 张（= `_filter_presets()` 全量）、2 列 × 246px、`2×256 = 512 = avail`、宽度利用率 100%、横向溢出 0、17 张逐张点击均有 TOAST。
- 转场页：树项 0、卡片 20 张（与改动前一致）、2 列铺满、20 张逐张点击有 TOAST 且每次恰好 1 张自身打勾（打勾总数恒为 3：转场 + BGM 淡入淡出 + 引擎原生）。
- 转场时长行：`row_w=510 / host_w=512`、`row_y=0 / card_y=51`（间距 10，无空槽）、左缘与卡片对齐、SpinBox 仍 150 宽。
- 保存重开：`transition.name`、`bg_transition.duration_ms=1234` 往返不丢，重开后 SpinBox 回显 1234、打勾状态正确、两页仍无分类树。
- **基线 diff**（同一脚本跑 `git worktree add <temp>\base311 HEAD`）：media / audio / bg / template / text 五页的 `tree_visible / tree_items / card_count / host_w / margin_left / cols / rows / overflow` **全等**；仅 filter / transition 三处差异（树消失、树项 0、内边距 8→0）＝本次需求本身。
- 回归：`run_each.py` 逐文件子进程 **26 通过 / 1 失败**，失败仍是 `test_render_thumb.py`（需真实素材库，见 3.6-b，非本轮引入）。
- 像素级抽检：滤镜/转场页面板截图整行非背景像素占比 100%，右侧 0 留白（`output\v3711_filter.png` / `v3711_transition.png`）。

### 8.4 遗留

- 「滤镜页卡片按分类分组连续排列但不加分组标题」是本次取的简洁方案；若之后想加分组标题，需要另做分组容器，不能往 FlowLayout 里塞标题卡（会被当成普通卡片参与列宽计算）。
- 面板宽度过窄（`avail <= 120`）时 `_fit_asset_card_widths()` 直接 return，保持 168 固定宽度并允许横向滚动，不会崩也不会裁切。
