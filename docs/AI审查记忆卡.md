# 木偶工作室 · AI 审查记忆卡

> **用途**：给新会话 / 上下文被压缩的自己 / 失忆的审查者一次性建立上下文。一页读完。
> 配套的极简版：[`AI-30秒上下文.md`](AI-30秒上下文.md)（4.5 KB，可直接粘贴）。
>
> **当前状态**：代码 v3.11.1（已发版，2026-12-14 深夜），commit 见 git log 最新。
> **发版状态**：`version.json` 已是 **v3.11.1**（27 条 patch，含 3.11.0->3.11.1 一跳）。
> **代码规模**：核心 11 个文件 39,346 行（`video_workbench.py` 9500 最大、
> `remote_control.py` 8573、`l2d_rig_qt.py` 6898、`video_export.py` 6557）。
> 2026-12-17 更新：r8→r9 这段累计进 P0 加固（revision 一致性 / 副作用白名单 /
> 事务所有权 / 依赖门禁 / 五阶段验证）、P1 视觉能力（preview.frame/compare/range、
> figure.curves）、P2 长任务与审计（job.* / op.*）、跟随语义重构、camera.move
> 与 6 个组合运镜模板，以及 r9 外部审计清单的 6 项修复。命令 128 条、测试 97 个。
> 此前记的 37,301 是 v3.11.1 发版时的口径。
> **版本号已于 2026-12-14 定档 v3.11.0**（发版时一次性 bump）。

---

## 〇、怎么维护这份文档（**读之前先看这段**）

这份文档的**核心价值在第三、六节**（已走死的路 / 会得到假数据的测法），
不在性能数字 —— 数字会过时，证伪结论不会。

**更新规矩：**

| 什么时候改 | 改哪一节 |
|---|---|
| 实测出一个新方案更慢/无效 | **第三节「已走死的路」** 追加一行（带数字） |
| 修了一个会影响正确性的 bug | 第四节加一行（标明版本） |
| 发现一种测法会得假数据 | **第六节** 追加（这是最贵的一节） |
| 性能基线变了 | 第二节整体替换 |
| 版本/commit 变了 | 头部 + 第十一节 |

**不要做的事：**

- 不要把「待验证的猜想」写进第三节 —— 第三节只放**实测过**的
- 不要只写结论不写数字（「WebP 更慢」没用，「慢 1.9 倍，73.0 vs 39.3 ms」才有用）
- 不要在这份文档里记 TODO / 进度 —— 那是 `需求池.md` 的事

**验证完一条新结论时，先问自己**：这个结论五年后还成立吗？
成立 → 写进来；不成立（比如具体帧率）→ 只更新第二节的基线。

**自动自检**（防止本文档悄悄过期）：

```bat
python tools\check_memory_card.py            :: 只核数字（秒级）
python tools\check_memory_card.py --with-tests  :: 顺带跑回归（约 3 分钟）
```

它核对 5 项：VERSION / commit / version.json 的 version 与 patches / 核心行数（±5% 容差）。
**已挂进回归**（`tests/test_memory_card.py`），改完代码跑一次就不会忘。

数字过时的记忆卡比没有更危险 —— 它会让下一个会话基于错误基线做判断。

---

## 一、项目是什么

**Muppet Studio（木偶工作室）** —— PySide6 + QtWebEngine 的 Live2D 木偶/视频工作台。

- 位置：`D:\work\puppet\muppet_studio`
- 核心链路：剧本 → 轨道/立绘/口型/特效 → 逐帧合成（Pillow+numpy+cv2）→ mp4
- Live2D 渲染靠 QtWebEngine 装 PIXI + pixi-live2d-display，Python 侧通过 `runJavaScript(toDataURL)` 抓图
- 用户主要在做一个 4 话 / 5 话的动画项目，导出速度是首要需求

---

## 二、当前性能数据（这是所有讨论的基线）

**单帧合成 205.31 ms**（4话 单立绘 1080p，2026-12-09 实测）：

```
阶段                        每帧 ms   占比
L2D 取帧                     113.84   55.4%    <- 最大
  └ _grab_ready（抓图）        38.4    18.7%
  └ seek 等非 grab             75.4    36.7%
滤镜 _fx_chain_rgba           54.90   26.7%
贴图 _paste_rgba               7.94    3.9%    <- 已优化到地板
字幕 compose.sub               4.60    1.8%
背景 compose.bg                1.60    0.6%
未归因                        29.03   14.1%
```

**导出吞吐（多进程，55 秒区间 = 1650 帧，1080p，双人同框 + 字幕 + 滤镜）：**

```
单进程 workers=4    289.3s    5.70 fps   1.00x
2 进程 × 4 线程     265.3s    6.22 fps   1.09x
4 进程 × 4 线程     132.1s   12.49 fps   2.19x   <- 推荐
```

---

## 三、⭐ 已经走死的路（**最重要的一节，别再建议这些**）

历史上好几轮审查都提过这些方案，全部实测过并**证伪**。除非你有全新证据，不要再提。

### 3.1 抓图通道 —— 试过四种，全更慢

| 方案 | 实测结果 |
|---|---|
| WebP 编码 | **慢 1.9 倍**（73.0 vs 39.3 ms）；WebP-lossless 234 KB 比 PNG 220 KB 还大 |
| Web Worker 里 deflate | Worker 内约 20 ms/帧（deflate 比 PNG 慢），整片从 116s 变 159s |
| Worker + convertToBlob('image/png') | 约 15 ms/帧，且 OffscreenCanvas 颜色空间有损（3 像素差 1，破坏逐位复现） |
| 原始 RGBA 字符串直传 | 20.6 ms（更慢） |
| JPEG | 无 alpha（画面 70.2% 像素透明），不可用 |

**结论：`toDataURL('image/png')` 放主线程已经是最快的。** 这条路的瓶颈是 QWebChannel 往返本身（空 JS 往返就要 10.56 ms），QtWebEngine 没有 SharedArrayBuffer 等价物。

### 3.2 `_pump_until` 的 slice_ms —— 改过又回滚

有人会想「5ms 切片太粗，改 1ms 快一点」。实测：

```
微基准（单次 JS 往返）  slice=5 17.16ms -> slice=1 10.22ms  (-40%)
完整导出（75 帧）       18.25s -> 17.55s                     (只快 4%)
单独去掉 sleep（slice=5）18.25s -> 31.80s                    (**慢 25%**)
```

**`time.sleep` 是让出 CPU 给 WebEngine 渲染线程的必要手段。** slice=5 时去掉就饿死 WebEngine。已回滚，`_pump_until` 的 docstring 里写了「不要动这里的 sleep」。

### 3.3 `_tmp` 局部化 —— 零收益

`_fig_pass` 里每帧 `np.zeros((1080,1920,4))`（7.91 MB），看着像浪费。实测：

```
np.zeros（分配+清零）    0.01 ms    <- 借操作系统零页，几乎免费
np.empty（只分配）       0.01 ms
np.full（分配+填充）     1.89 ms
复用 buffer + fill(0)   0.17 ms    <- 反而更慢（真要写 8 MB）
```

占每帧 256 ms 的 **0.008%**。不做。

### 3.4 内层 `_FX_POOL` 线程数 —— 不是瓶颈

```
fx_workers=1（完全串行）  62.0 ms/帧
fx_workers=2（现状）      61.1 ms/帧
fx_workers=4             60.1 ms/帧
```

2→4 只差 2%，噪声范围内。

### 3.5 预渲染帧缓存 —— 前提不成立，**别再做**

曾经很看好（4话 97.7% 的帧无口型、只有 25 种动作×表情组合、抓图占 L2D 的 56%），但编码前 RGB 哈希对比证明**做不了**：

```
同一 k + 同一动作 + 同一表情，在不同物理历史下画面不同
连 ROI 尺寸都不一样（779x508 vs 773x494）
```

因为 Live2D 的呼吸/眨眼/发丝物理是**状态累积**的，而 ROI 是「k=0 定框、整段沿用」。缓存键必须是「动作+表情+k+物理状态」，而物理状态无法枚举。段内又每个 k 只出现一次，没有复用机会。

### 3.6 Chromium 参数 —— 无效或更慢

```
--disable-gpu-vsync        1.04x（噪声）
--disable-frame-rate-limit 慢一倍（47.0 vs 24.7 ms）
```

### 3.7 抓图链路的「优化」（**2026-12-11 实测全部证伪**）

**背景**：`pump.serve` 76.67 ms 里 78.7% 是 PNG 抓图链路，所以试了很多方案。

```
readPixels + fetch 传裸 RGBA      110.6 ms  vs toDataURL 43.2 ms  慢 156%
                                  原因：PNG 压缩 160:1（8 MB -> 51 KB）
                                  传 51 KB 远快于传 8 MB

WebP / Worker 压缩                更慢（见 3.1）

ROI 裁剪到不透明 bbox             像素减半（410555 -> 200178）但
                                  PNG 只小 5.8%（透明区压缩率极高）
                                  收益约 3.2%，不值得

一次渲染抓两块                    立绘 ROI 实测重叠 15.6%（150x875 px）
                                  stage_preview.html:897 注释写明
                                  「多道并存时 canvas 是叠加结果，
                                   抓 A 道会带上 B 道的像素（实测 maxdiff 64）」
                                  -> `_solo()` 是正确性必需，不是可选优化

立绘整层缓存（_FIG_FX_CACHE）      从不命中：`all(st)` 要求全静态，
                                  L2D 立绘不满足（实测查询 0 次）

seek 一次到位                      已是一次到位：needReload 0/301，
                                  steps==0 0/301，seek 仅 1.74 ms/次
                                  注：之前报 63.68 ms 是**埋点口径错误**
                                  （_seek_ms 包住了 seek_and_grab 整趟，
                                   把抓图+解码也算进去了）

换 NVENC / hevc_nvenc 编码         编码已 138 fps（cv2 mp4v），
                                  NVENC 实测 125.7 fps **反而更慢**
```

**结论：QtWebEngine 内部已经没有可挤的空间。
唯一出路是跳出框架（见六点八：Live2D 原生化）。**

---

## 四、已经修掉的真 bug（**别当新问题重新报告**）

| # | bug | 后果 | 状态 |
|---|---|---|---|
| 1 | `stage_preview.html` 里 `motion(g, undefined, FORCE)` | 第二个参数是动作索引，undefined → `startRandomMotion` → **每次进程启动随机挑动作文件** → 同一工程导两次画面不同 | v3.9.6 修（传 0）。实测 0/150 → 150/150 帧一致 |
| 2 | `export_parallel` 的 canvas 尺寸 | 用缩放后尺寸建 canvas，`compose_frame` 往里贴原始尺寸 → `scale<1` 时 `ValueError: could not broadcast (1080,1920,3) into (540,960,3)` | v3.9.6 修。**720p/540p/480p 三档原本全都产出 0 字节** |
| 3 | `_paste_over` 的 `astype(uint8)` | 是**截断不是四舍五入**，穷举 9435 个组合有 534 个偏低 1 级（5.7%） | v3.9.9 改 `np.rint` |
| 4 | `render_animated` 老缓存页 fallback 的 `if full` | `full` 是 numpy 数组 → `ValueError: truth value is ambiguous` | v3.9.7 改 `is not None` |
| 5 | `export.parallel` 不收 `time_range` | 只能导全片，「只导一段 + 多进程」用不上 | v3.10.2 修 |
| 6 | 合并分段用 cv2 逐帧重编码 | 二次编码；注释说「本机 ffmpeg 没编解码器」**已过时**（实测 ffmpeg 15.9.0 有 concat demuxer + 490 解码器 + 185 编码器） | v3.10.0 改 `-f concat -c copy` 流复制（speed=560x） |
| **7** | **子进程不用 `frame_base`** | `f = start + k` 漏了区间起点 → **任何 `time_range` 导出渲染的都是片头**（v3.9.2~v3.10.2 一直坏）。实测：导 100~101s 与 200~201s 画面完全相同，都只花 3.7s | **v3.10.2 修**：`f = frame_base + start + k`。修后两区间画面不同、耗时 11.4s / 10.8s |
| **8** | **manifest 不区分导出区间** | 只比对 `proj_hash`；两个不同区间的 `total_frames` 可能相同（55 秒区间都是 1650 帧）→ **复用另一时段的分段** | **v3.10.2 修**：加 `range_sig`（形如 `"6000:+1650"`），`check_project(sig, range_sig)` 一起校验 |
| **9** | **`time_range` 边界不校验** | ① `from_sec ≥ 片尾` → total=1 但渲染越界帧 ② `to_sec=Infinity` → **`OverflowError` 直接崩** ③ `from_sec=Infinity` → 静默导全片 | **v3.10.2 修**：`_parse_time_range()` 统一校验（finite / 越界裁剪 / 缺一报错），13 个边界用例全过 |
| **10** | **`_clash(exclude_id=...)` 按 id 排除** | clip id 可能重复（手改工程 / 旧版本 / 绕过 `add_clip` 直接 append；实测 `VM.new_clip()` 默认 id 都是 `"c1"`）。重名时 exclude_id 把**别的 clip 一起排除** → 重叠检查恒通过 → **磁吸钳制静默失效，往前拖直接穿过前方 clip** | **v3.11.13 修**：`find_clip/move_clip/trim_clip/_clash` 增加 `obj=` 参数按**对象身份**优先定位；时间轴拖拽传 `d["c"]`。重名回归用例已覆盖 |
| **11** | **背景轨 alpha 预览/导出不对称** | alpha 只在 `elif is_fig` 分支注入 → cover（背景）轨调不透明度时**预览看得见、导出完全丢失**。且 `_bg_cache_key` 不含 alpha → 淡入过程复用第一帧半透明层 | **v3.11.14 修**：alpha 注入提前到 cover/fig 分流之前；`_bg_cache_key` 键里带 `_fa_key`。实测两侧逐位一致（0/33/67/100/133/166/200） |
| **12** | **`crop_png_bytes` 缩略图不是精确 3:4** | 每步 `int(round(...))` 漂 ±1~3px，`abs(have-want)>0.02` 门槛又导致「接近 3:4」的输入根本不补画幅 → 实测 360x481（`1440 != 1443`），卡片画幅不齐 | **v3.11.14 修**：末尾强制取 `k = max(ceil(w/tw), ceil(h/th))` -> `(tw*k, th*k)` 只补透明边、不拉伸内容。扫描 1116 个尺寸 100% 精确 |
| **13** | **`sanitize_project` 的 clip id 去重从未生效** | `_sanitize_tracks` 把 `seen_ids`（实为**轨道 id** 集合）当 clip id 集合传给 `_sanitize_clip`，却**从不把 clip id 加进去**。于是：① 两条 clip 都叫 `c1` 时原样保留（实测 `['c1','c1']`）② clip id 与轨道 id 撞名时被**清成空串**（实测 `['']`）——比重名更糟，空 id 无法按 id 定位。`_sanitize_clip` 里「让调用方后面重排」的注释指向调用方，但调用方没做 | **v3.11.15 修**：轨道 id / clip id 分两个集合；缺失或重复时按 `c<最小可用编号>` 重排；v2 由调用方传**跨幕共享**集合（`next_clip_id` 要求 clip id 全工程唯一）。反证脚本确认新测试能区分修复前后 |
| **14** | **静态不透明度 `clip["alpha"]` 从来没被消费** | `alpha_at` 只认关键帧和 `fade_*`，**代码里根本没有 `clip["alpha"]` 分支**；`alpha_enabled` 也不认它。实测 `clip["alpha"]=0.0` 时合成画面亮度仍是 200.00（完全不透明）—— 用户在任何 clip 上拖不透明度滑块到 50%（不建关键帧），**预览和导出都看不到任何变化** | **v3.11.18 修**：`alpha_at` 在 fade 未生效时返回 `_static_alpha(clip)`；`alpha_enabled` 也把静态值算进去。修后实测 0.5→100.00、0.2→40.00、0.0→0.00。**坑中坑**：第一版写成 `clip.get("alpha") or 1.0`，`0.0` 是 falsy 被当成「没设」→ alpha=0 无效；必须显式判 `None` |
| **15** | **布局关键帧在导出里完全不生效** | 插值机制本身一直正确（`layout_at(clip, t)` 实测 0.5→2.0 采样精确），但导出链**四处调用全写成 `layout_at(clip)`——不传 t**（`video_export.py` 的 `_bg_layer`/`_bg_layer_xform`/`compose/plain`/`compose/分层`），于是永远拿静态布局。表现：工程里看到关键帧、属性面板能改，导出不报错、帧数正确，**只是动画没动**。大小/位置/旋转全中 | **v3.11.1 修**：新增 `layout_at_abs(clip, t_abs)`（内部减 `clip.start`，唯一入口，避免每个调用点各写一遍再漏），导出 4 处 + `stage_view._rect_widget` + `webgal_preview` 全改用。**实测**：有 keyframes 立绘宽 81→169→256→344→432 像素，无 keyframes 恒定 270 |
| **16** | **`clip["filter"]` 从来没被导出消费** | 数据层（`clip["filter"]` + `_sanitize_filter` 校验 17 个预设键）、UI（`_apply_film_filter`，有选中只作用选中 clip）、预览（`webgal_preview` 读它发 `setFilter`）三处都有，**唯独导出链从不读**。`_active_fx()` 只读 `proj["effects"]`（WebGAL 的 setTransform 时间轴）。实测 `{"brightness":0.35}` 导出后**逐像素差 0** | **v3.11.1 修**：① `_clip_filter_params` / `_clip_fx_applier` 两个辅助；② `compose_frame` 里 `clip["filter"]` 也触发分层路径（原来只判 `if not fx_map` 就走旧逐轨路径，而旧路径**没有任何滤镜逻辑**）；③ bg/fig/main 三层都应用（顺序：clip 滤镜 → 时间轴 effects 覆盖）；④ `_bg_cache_key` 加滤镜签名（否则换滤镜会被旧缓存复用）；⑤ 新增联动命令 `filter.get` / `filter.set`。**坑**：源帧是 4 通道 RGBA 而 `_fx_chain` 只支持 3 通道，直接喂会抛异常；第一版用 `contextlib.suppress` 吞掉异常 → 「代码看着对、画面没变」，极其难查。**静默 except 是这类 bug 的温床** |

> **第 15/16 条是同一类 bug 的两个实例**：机制写好了、数据/UI 都有，
> **但消费方没接上**。特征完全一致 —— 不报错、帧数正确、画面里有东西，
> 只是那个效果没发生。排查思路：**先确认「消费方是否真的读了这个字段」**，
> 再怀疑算法。用「造一个必变的结果 + 量像素」两分钟能定位，
> 光读代码会一直觉得「看着没问题」。
>
> **第 17 条补记**：同一天我做滤镜拆分时，把「黑暗（有灯光）」和
> 「黑暗（无灯光）」当成重名删掉了一条 —— 它们名字去掉括号后相同，
> 但参数完全不同（brightness 0.6/0.4、bevel 1/0.2），是**两条不同的
> 滤镜**。教训：**去重只能按「数据签名」比，不能按「名字归一化」比**。
> 同理还有「黄昏（重）·室外」vs「黄昏重·室外」两批配方。

> **第 7 条值得记住的教训**：v3.9.2 就给 payload 加了 `frame_base`，
> **注释也写着「子进程用 (frame_base + start + k)/fps」，但代码从来没读过这个字段**。
> 我 v3.10.2「修了」参数传递，实际只是把它从「导全片」变成「导片头」——
> 因为没有验证过**产物画面是否正确**，只验证了「调用不报错」。
>
> **验证区间导出必须比画面**，不能只看 `ok=True` 和帧数对不对。

---

## 五、不是 bug，是取舍（别当缺陷修）

**分段导出的画质差异 PSNR 28.4 dB**：每段独立 H.264 编码，段头是 I 帧；整片的段头帧本来是 P 帧（参考前一帧）。**这是 GOP 结构的固有代价，任何「分段编码再拼接」都躲不掉。**

- 第 1 段与整片**逐位相同**（同一份编码产物）
- 第 2 段起与整片不同（独立编码）
- 已核实：编码前 RGB 哈希一致 → 渲染层没问题，差异纯属编码
- 要逐位复现就选 `parallel=1`

---

## 六、测过的错误方法（**照着做会得到假数据**）

这些是我自己踩过的坑，如果新审查建议的测法命中这些特征，先质疑测法本身。

| 错误测法 | 会得到什么假结果 |
|---|---|
| 只跑一次、不打乱顺序 | `_FX_POOL` 冷启动让 fx=2 偏慢 57%，误判「2 线程最差」 |
| 在主线程调 `compose_frame` 测吞吐 | 泵饿死，343 ms vs 真实 93 ms（差 3.7 倍） |
| 用 `while not all(done)` 阻塞主线程 | 泵饿死，得出假 19 倍加速 |
| 手写"旧实现"做对照 | 默认值逻辑不同，报「最大差 64」，实际原版逐位相同。**正确做法：`git show HEAD:file` 取原版源码 exec 后对比** |
| 只比编码后的 mp4 | 分不清编码差异 vs 渲染差异。**必须先比编码前 RGB**（`MUPPET_SEG_RGBHASH` 环境变量可开） |
| 统计脚本除法写错 | `n/1800` 该是 `n/300`，得出「每帧 0.33 次」的荒谬结论 |
| 用手写模拟验证交互逻辑，不走真实 Qt 事件 | 磁吸钳制在隔离模拟里 6 个场景全对，但真发 `QMouseEvent` 时**完全没生效**（`pv` 恒等于 `raw`）。原因见第四节 bug #10（重名 id）。**交互逻辑必须真发事件验证** |
| 断言写成精确相等但没核算取整 | `im.width*4 == im.height*3` 对 3:4 意味着宽必须是 3 的倍数；只单边 `ceil` 会得到 361x481（`1444 != 1443`）。**改完要拿大范围输入扫一遍**（本次扫 1116 个尺寸才发现） |
| 用 `set_size()` 想改 `compose_frame` 出的帧尺寸 | 它只影响素材内部解码；合成画布尺寸由**工程分辨率**决定。断言写成 480x270 会误报失败 |
| 认为 `os._exit(0)` 能跳过所有清理 | Windows 上仍走 `ExitProcess` → 跑 `DllMain(PROCESS_DETACH)` → QtWebEngine 死锁。必须 `TerminateProcess` |

**另一个反复踩的坑：计时口径。**

- `compose.fig` 曾经测成「bg 完成后 fig 还剩多少」（在 `f1.result()` 之后才开始计时），据此算的「401−204=非 L2D 197ms」完全错误
- 正确做法：计时包进**任务体内**（`_timed_pass`），并用 `wait_both - fig_exec` 看排队
- `compose.fig` **不含 L2D 取帧** —— `src.frame()` 在 `_fig_pass()` 之前

---

## 六点五、多进程导出：**1.91x**（2026-12-10 晚重测，推翻上一轮结论）

### 结论

`
配置                 中位       fps      加速     范围（2 轮）
单进程 4 线程       316.0s    5.22    1.00x   285.6~346.3
2 进程             268.9s    6.14    1.17x   248.7~289.2
4 进程             165.6s    9.96    1.91x   147.3~184.0   <- 最快
4 进程 x 8 段       178.2s    9.26    1.77x   167.0~189.4
`

条件：4话 200~255s = 1650 帧，1080p，双人同框 + 字幕，
两条路径都烧录字幕，2 轮随机顺序，产物全部校验通过。

### 上一轮为什么测出「0.67x 负收益」（**那组数据是错的**）

三轮基准全用 segment_sec=60 配 55 秒区间，而
plan_segments(1650, 1800) **只切出 1 段** —— 测的是
「1 个进程渲染 + 3 个起来就退出」，根本没测到并行。

根因：plan_segments 只看 segment_frames，**不知道有几个进程**，
而 
un_parallel 也没拿 parallel 去修正它。

### 修法：
it_segment_frames(total, seg, parallel)

只在「会导致段数 < parallel」时才缩段长，正常配置不受影响。

`
1650帧 段1800 4进程 -> 413帧 4段     1650帧 段450 4进程 -> 450帧 4段（不动）
150帧 段1800 4进程  -> 38帧 4段      35944帧 段1800 4进程 -> 1800帧 20段（不动）
`

### 段数怎么选

- **段数 = 进程数 最佳**（4 进程 4 段 = 1.91x）
- 段数 > 进程数 反而慢（8 段 1.77x）：要跑 2 轮调度，
  每轮都付一次「子进程冷启动 + loadModel + 合并」，实测多花 12.6 秒
- 段数 < 进程数 = 有进程闲置（2 进程 2 段 1.17x，因为并行度就只有 2）

### 仍然存在的代价

**分段边界画质差异 PSNR 28.4 dB**：每段独立 H.264，段头是 I 帧；
整片该帧本是 P 帧。GOP 结构固有代价，任何「分段编码再拼接」都躲不掉。
要逐位复现用 parallel=1。

### 历史那些「加速比」全是测量缺陷

| 曾报告的数据 | 缺陷 |
|---|---|
| 2.41x（640×360） | 分辨率 1/9，GPU 没吃满 |
| 1.09x（2 进程 32270 帧） | 只测 2 进程，段太长 |
| 2.19x（2026-12-09 单轮） | 单轮、字幕配置两条路径不一致、且当时 
rame_base 缺陷还在（渲染的是片头） |
| **0.67x（2026-12-10 上轮）** | **段长 60s > 区间 55s，只切 1 段，没测到并行** |
| **1.91x（2026-12-10 本轮）** | ✅ 段数 = 进程数，2 轮随机，产物校验通过 |

---

## 六点六、已做的三项优化（2026-12-10 晚，实测 -20.2%）

### ① seek + 抓图合并成一次 JS 往返（**已做，已验证**）

`_cmd(seek)` 和 `_grab_ready(roi)` 各自是一次 `page.runJavaScript`
（`_cmd` 内部就是 `_js` 的包装）。页面侧加 `window.__muppetSeekAndGrab`，
一次调用里做 `clockAPI.seek` + 条件满足时顺手 `__muppetGrab(roi)`。

**只在安全时合并**（`clockAPI.seek` 的三种结果）：

| steps | reached | 能否同趟抓 |
|---|---|---|
| 0 | true | **不能** —— 一步没走时 render 出的是空画布（v2 SDK 的 draw 依赖「本模型刚 update 过」） |
| >0 | true | **能** |
| >0 | false | 不能（还要继续 seek） |

Python 侧 `L2DRenderer.seek_and_grab()` 在 `render_animated` 首轮 seek
时用它；返回空 url 就照原路走 `_grab_ready`，老页面返回 `no_func` 自动回退。

**实测**：60 帧导出 10.0s → 8.3s，产物哈希完全一致
（`013fc222102a7ab5d646`）。

### ② placeholder 逐 clip 缓存（**已做，已验证**）

`placeholder_note` 只对**告警**去重，而喂给它的
`_looks_like_placeholder(img)` 每帧都在跑（实测 3.69 ms/次，
双人同框 7.38 ms/帧 = 3.60%）。

加 `_PH_OK_CLIPS` 集合：某 clip 被确认「不是占位卡」后，后续帧跳过
全图扫描。`placeholder_reset()` 每次导出清空（素材换了不带病）。

缓存命中成本 0.00019 ms vs 无缓存 1.52 ms（7853x）。

### ③ 顺手清的死代码

`clockAPI.seek` 结尾两个连着的 `return`（第二个不可达），删掉。

---

## 六点七、三个 P1 + BGM 拖放（2026-12-10 深夜）

### 用户报的 bug：BGM 过渡把所有曲目都应用了

`proj["bgm_fade"]` 是**工程级**，设一次所有 BGM 曲目都吃它。
4话实测 6 段 BGM 分属 3 首不同曲子，全被加同一个淡入。

导出侧 `_fade_of`（video_export.py:4204）的取值链**早就支持三级**
（clip → track → proj），只是**没有任何 UI 往 clip 级写**。

修法：过渡卡片可拖拽，拖到某个 clip 上只作用于那一段。
`_TemplateCard` 加 `drag_payload` + MIME `application/x-muppet-fx`；
`ClipTimelinePanel` 加 `setAcceptDrops(True)` + `dragEnterEvent/dropEvent`，
落点用已有的 `clip_at_point()`。点「应用」仍是工程级（老行为），拖才是精确控制。

**验证 4/4**：拖入生效 / 拖淡出生效 / 非 BGM 轨被拒 / ms=0 删键。

### P1-A：锁在 atexit 才释放（我写的，真 bug）

初版把 `acquire_lock` 写在 `run_parallel` 主体里、释放只靠
`atexit.register()`。理由当时写的是「6 个 return 出口，逐个加 finally
容易漏」—— **那是偷懒，引入了真 bug**：

同一应用连续导两次到同一目录时，第二次 `acquire_lock` 看到
`.export_lock` 还在、pid 还是自己（活着）→ **拒绝**，报
「另一个导出任务正在使用这个分段目录（PID = 自己）」。
批量导出会立刻踩到。

修法：主体改名 `_run_parallel_impl`，外面包一层 `run_parallel`，
一处 `try/finally` 释放。同时删掉主体内的 acquire（否则自己和自己抢）。

**教训**：「finally 容易漏」不是用 atexit 的理由 ——
包一层 wrapper 只需一处 try/finally，且不动主体。

### P1-B：抢锁的 TOCTOU 竞态

旧代码 `os.remove(lp)` 后 `os.open(O_CREAT|O_EXCL)` ——
`O_EXCL` 只保证「创建」原子，**不保证「删了再建」整体原子**。
A/B 同时发现锁持有者已死时会：B 的 remove 删掉 A 刚建的新锁，
然后 B 也建成功 → 两个都以为持有。

修法：不 remove，改成 `os.replace(lp, lp + ".stale.<pid>")`（NTFS 原子），
竞争失败方得 `FileNotFoundError` 后重试读取。

### P1-C：manifest 缺渲染配置指纹

原来只有 `proj_hash`（工程内容）+ `range_sig`（区间）+ `fps`。
**没有 scale / animate / codec**，于是：
先导 1080p，再导 720p 到同目录 → 放行 → **复用 1080p 的段**。

修法：新增 `render_sig(scale, animate, codec, fps)` → `"s0.6667|a0|f30.0000"`，
`check_project(sig, range, render)` 一起比。无 render_sig 的老 manifest
在有 render 时**判否**。

### 验证

```
[A] 连续两次同目录      OK   两次都成功（旧代码第 2 次被拒）
[B] 换分辨率不复用       OK   480p 后再导 720p，产物 1280x720
[C] 无锁残留            OK   无 .export_lock / .stale
```

### P2-A：cancel() 立刻上报「结束」，线程还在收尾

VideoExportWorker.cancel() 只置标志 + abort 泵，线程要用几帧时间
收尾（关 writer、存 manifest、释放 cv2）。初版立刻 _finish()，
于是界面显示「全部结束」时线程还在写文件 —— 用户可能立刻再点导出
（两个撞同一目录），程序退出还会 QThread: Destroyed while running。

修法：_wait_worker_stop() 每 50ms 让出事件循环再检查，
最多等 CANCEL_WAIT = 8.0 秒。**实测 cancel() 耗时 1.82 秒**。

### P2-B：产物校验只看「文件非空」

初版 ok = sig[1] > 0。但崩溃/取消时写出的 mp4 **没有 moov atom**
（实测 32.69 MB 的文件 cv2.VideoCapture 报 moov atom not found），
播放器打不开却被报成「成功」。

修法：_verify_media() 真打开、读帧数、读首帧。

### 一条通用的教训（值得记住）

这三个 P1 全是**我在 v3.10.3 新加的代码**里的问题：
- 锁定得太久（atexit）
- 抢锁逻辑想当然（remove + O_EXCL 不是原子的）
- 指纹漏了关键维度（只想到「工程变了」「区间变了」，忘了「配置变了」）

都是「**新加的保护机制本身没被充分审视**」。
四个 P1/P2 加起来的共同的教训：加锁/校验这类基础设施，要专门问三句：
① 谁释放、什么时候释放、异常时呢？
② 我的「原子」假设真的原子吗？
③ 这个指纹覆盖了所有会影响产物的输入吗？

---

## 六点八、Live2D 原生化：**渲染管线可行，端到端待验**（2026-12-11）

⚠️ **这不是「已走死的路」，是唯一突破 113.84 ms 天花板的方案。**
完整实施细节见 `docs/Live2D原生化方案.md`。

### 结论（**已按同口径修正**）

⚠️ **初版写「5.3 倍」是不同口径的误比**（拿 960x1080 全画布 + 写文件的
14.35 ms，对比 ROI 910x910 的 76.67 ms）。经 GPT 评估指出后已重测：

```
同口径（910x910 = 现状实测的平均 ROI 面积 828783）：
  Node 纯渲染（update+draw+readPixels）  5.36 ms（中位）12.51（p95）
  现状 seek + sag_all（渲染 + 抓图）     63.82 ms
  ──────────────────────────────────────────────────────
  差 11.9x，省约 58 ms/帧

但端到端收益取决于 IPC（**未实测**）：
  IPC 1 ms  -> 省 57.5 ms/帧
  IPC 10 ms -> 省 48.5 ms/帧
  IPC 30 ms -> 省 28.5 ms/帧（仍值得）
```

**必须传裸 RGBA，不能传 PNG** —— pngjs 是纯 JS，960x1080 下编码要 80.6 ms，
比现状还慢。

**「管道约 2~4 ms」是我的推测，不是实测，已从文档删除。**
960x1080 RGBA = 3.96 MiB/帧，4 进程 × 30fps ≈ 475 MiB/s，必须真测。

### 三个最关键的事实

**① 素材是 Cubism 2（408 个 .moc，0 个 .moc3）**

官方 Cubism Native SDK 只支持 `.moc3`，所以**不能换原生 SDK**。
但 `live2d.min.js`（129 KB，项目自带）能在 Node 里跑 —— 这是唯一的路。

**② `dp._$ZT()` 必须手动调（最隐蔽的坑）**

不调的话 `initShader` 从不执行，所有 attribute/uniform 的 location 都是
`undefined`。而 **WebGL 对 `undefined` location 是静默忽略** ——
`drawElements` 调用 163 次、`GL error = 0`、alpha 全 1.0、`drawData` 有 186 个索引，
**一切看起来正常，就是不画**。

排查：检查 `dp.a_position_Loc` / `dp.u_matrix_Loc` / `dp.s_texture0_Loc` 是否为 undefined。

**③ 顶点是「模型坐标」，不是归一化也不是 canvas 像素**

实测 4话 mashiro 模型：X[303.6, 1696.4] Y[408.6, 2957.7]，模型 canvas 2000x2500
（Y 超出是因为头发伸出画布）。矩阵用 `2*s/W` + 居中平移。

### 七个坑（代码层面）

| # | 症状 | 解法 |
|---|---|---|
| 1 | `reading 'createProgram'` | `model.drawParamWebGL.setGL(gl)`（`model.setGL` 是空操作） |
| 2 | `reading 'width'` | `gl.canvas = {width, height}` |
| 3 | `reading 'framebuffer'` | `Q.glContext` 在 loadModel **之前**设置 |
| 4 | 静默返回 undefined | `Q.getGL(canvas)` 把 canvas 当数组下标 —— 用 Proxy 兜住 |
| 5 | 矩阵 NaN | `setMatrix` 要 16 元素 4×4 |
| 6 | **静默不画** | 手动 `dp._$ZT()` |
| 7 | 只有零散色块 | 矩阵坐标系（见上） |

### 待做（2~3 周）

```
Python ↔ Node 通信        2~3 天
动作/表情/口型移植        3~5 天
多模型管理                2~3 天
与导出流程对接            3~5 天
物理/呼吸验证             1~2 天
```

### 三个风险

1. **`gl` 需要编译**：node-gyp + VS BuildTools，用户机器没有就装不上
   → 解决：预编译 `.node` 随程序分发
2. **裸 RGBA 传输成本未实测**：14.35 ms 是「写文件」的数字，管道/共享内存应更快，必须真机验
3. **逐位一致性会变**：原生 GL vs PIXI，差异比 `_over_rgba` 的 1 灰阶更大

### 建议

**先做 3~5 天最小原型**：Python 起 Node 子进程 → 渲一帧 → 裸 RGBA 走 stdout → Python 读 numpy → 量端到端。
判据：< 20 ms/帧继续，> 40 ms/帧重新评估。

### 原型结果（2026-12-11 当天完成 T1~T4）

**T1 端到端**：p50 **10.31 ms**、p95 18.15 ms（960x1080）
- 分解：Node 纯渲染 7.15 + 传输接收 3.16
- 对照现状 63.82 ms，**省 53.51 ms/帧（83.8%）**
- 判据 p50 < 20 ms，**完美达标**

**T1 管道**：10 帧 910x910（3.16 MB/帧）无死锁、CRC 全对、136 MB/s

**T2 画质**：用户肉眼确认**「完美」**（白边修复后）

**T3 10 模型适配**：**9/10 通过**（加载 79~111 ms，渲染 6~17 ms）
- 失败：Harmony_Parade_爱音 只有 0.38% 像素
- 已排除 12 种原因（纹理/着色器/alpha/parts opacity/clipManager/
  PARAM_OPACITY/强制 _ 等）
- **找到的特征：clipContextList = 14（正常 7），翻倍**
- 根因未完全定位

**T4 四进程压力**：

`
进程   fps      p50      p95    传输MB/s  p95增幅
1     86.2    11.29    14.51    340.2      —
2    141.2    13.38    18.03    557.5    1.24x
4    182.5    21.12    27.40    719.2    1.89x
`

- 4 进程加速 **2.12x**，p95 增幅 1.89x（GPT 门槛 < 2x，**达标但贴线**）
- 传输 719 MB/s，**管道不是瓶颈，不需要共享内存**

### 白边问题（用户发现，已修）

用户：「各个组块之间有白边」「整圈外轮廓都有白边」

**根因**：SDK 的 lendFuncSeparate(ONE, ONE_MINUS_SRC_ALPHA) 是**预乘模式**，
而初版用 UNPACK_PREMULTIPLY_ALPHA_WEBGL = false。

**完整修法（两步都要）**：
1. 纹理上传前**预乘 alpha**（修白边）
2. 
eadPixels 后**反预乘**（还原非预乘给 Python 的 paste_layer）

四联实验（用户判定「AD 有白边，BC 干净」）确认选 C（预乘+反预乘）。

### 两个子进程管道的坑（都会造成严重性能损失）

**① stdout 必须纯二进制**
live2d.min.js 启动时 console.log 打印 Live2D 2.1.00_1 等，
**走 stdout** 会污染帧数据。必须在 m.runInContext 前把 console 重定向到 stderr。

**② stderr 必须持续排空**

enderer.js 每帧写一行日志。管道写满（64 KB）后 Node **阻塞**：
**单进程从 86.2 fps 掉到 4.5 fps（19 倍损失）**。
必须用独立线程 or line in proc.stderr:。

### 仍未做

`
⏳ 动作/表情/口型移植（2~3 周，决定能否真正替换）
⏳ Harmony 类模型特例（401 个里可能约 40 个）
⏳ 1920x1080 的 4 进程测试（推算 p95 可能超标到 2.4x）
⏳ 授权核实（GPT 列为 P0）
⏳ 打包部署（预编译 .node）
`

---

## 七、当前可做的方向（按收益/风险）

| 方向 | 预估 | 风险 | 说明 |
|---|---|---|---|
| **Live2D 原生化** | **待定**（见下） | 中高 | 渲染管线已验证，端到端待完成状态移植。数据见六点八节 |
| `fig→canvas` 换 `_over_rgba` | **已做** | — | 见六点六节，快 4.1x |
| 滤镜再优化（54.90 ms） | 中 | 中 | 已做 bbox 裁剪（10.12x），剩下在算子内部（Sobel/GaussianBlur/bloom） |
| `seek` 一次到位 | **0** | — | **已证伪**（见六点八）：实测 needReload 0/301，seek 仅 1.74 ms/次 |
| 抓图通道突破（QtWebEngine 内部） | 0 | — | **已证伪**：readPixels+fetch 慢 156%；PNG 压缩 160:1 已是最优 |
| 预渲染缓存 | — | — | **已证伪**，见 3.5 |
| `_tmp` 局部化 | 0 | — | **已证伪**，见 3.3 |
| 多进程导出 | **1.91x** | 中 | 段数=进程数时有效（见第六点五节）。子进程仍单线程串行，加帧级并行可能更高 |
| ROI 裁剪 | **3.2%** | 低 | **已证伪**（见六点八）：像素减半但 PNG 只小 5.8%（透明区压缩率极高） |
| 合并渲染抓两块 | 0 | — | **已证伪**：立绘 ROI 实测重叠 15.6%，`_solo` 是正确性必需 |
| 换 NVENC 编码 | 0 | — | **已证伪**：编码已 138 fps，NVENC 实测反而慢 |

**Live2D 原生化的口径说明**（2026-12-11 经 GPT 两轮评审后统一）：

`
不可混用的数据：
  T1 报告    910x910  40 帧  p50 11.90 / p95 28.11 ms
  原型总结   960x1080 40 帧  p50 10.31 / p95 18.15 ms
  T4         960x1080 10 秒 4 进程 182.5 fps, p95 27.40 ms

不能做的比较：
  ❌ 「76.67 → 14.35 ms 省 62 ms」—— 这是不同口径的误比，已作废
  ❌ T4 的 182.5 fps 对比 QtWebEngine 的 9.96 fps —— 工作量不同
      （T4 是单立绘纯渲染，Qt 是完整合成）

可以说的：
  ✅ 同 ROI（910x910）纯渲染 5.36 ms，vs Qt 的 seek+sag_all 63.82 ms
     （但两者工作量也不完全相同）
  ✅ Python↔Node 管道端到端 910x910 p50 11.90 ms
  ✅ 4 进程 960x1080 10 秒 182.5 fps，p95 增幅 1.89x

明确未完成：
  · 动作/表情/口型移植
  · 30 分钟长稳测试（T4 只跑了 10 秒）
  · 1920x1080 的 4 进程
  · 全库 401 模型覆盖（T3 只测 10 个，9/10 通过）
  · 授权核实
  · 打包部署（预编译 .node）
`

---

## 八、性能诊断工具（已就绪）

**`export_profiler.py`** —— 环境变量开启，默认关闭时零开销：

```bat
set MUPPET_EXPORT_PROFILE=1
:: 或指定路径
set MUPPET_EXPORT_PROFILE=D:\path\profile.jsonl
```

每 300 帧输出一行 JSONL（avg/p50/p95/max + RSS + USS），统计 20+ 项：

```
pump.wait / pump.serve / pump.qdepth      渲染泵队列
render.seek / render.grab                 抓图链路分项
render.src_fig / render.src_bg            源取帧（含 L2D 等待）
compose.fig.exec / .queue / .wait_both    贴图+滤镜（含排队）
compose.sub / compose.bg                  字幕 / 背景
frame.wait / enc.wait                     编码等待
fig.tmp_alloc / vsrc.*                    _tmp 分配 / VideoSource 统计
seek.*（8 项）                             seek 重试诊断
```

**`MUPPET_SEG_RGBHASH=<jsonl>`** —— 编码前 RGB 哈希（判「渲染差异 vs 编码差异」的唯一可靠手段）。

---

## 九、硬性规则（违反了会出事）

1. **版本号只在「决定发版」时一次性定档**，不在开发期 bump。跳号不影响用户更新（链式更新按 `version.json` 的 patches 走）。
2. **`version.json` 里旧 patch 条目不能删** —— 删了老客户端链断，会回落整包。
3. **杀进程一律按 `ExecutablePath` 精确匹配**。用 `CommandLine` 正则时必须加 `-and $_.ProcessId -ne $PID`，否则会杀掉执行命令的 shell 自己。
4. **删除/移动前必须验证解析后的绝对路径**。
5. **含引号的字符串替换不要过 pwsh here-string**（双引号会被吃），用 `edit` 工具。
6. `git commit -m` 里的 `->` 会被 PowerShell 吃掉，**一律用 `git commit -F <file>`**。
7. 回归基线：**38/38 全绿，约 65 秒跑完**。用 `D:\scripts\temp\l2d_alphakf\run_tests.bat`（cmd 外层 + 文件重定向）。
   其中 `tests/test_project_ids.py` 是发版前必跑的**数据体检**：扫 `projects/*/video_project.json`
   检查 track id（幕内）/ clip id（全工程）/ 台词 id 有无重复与空值，并验证 `sanitize_project`
   对脏 id 的重排行为（含反证：换回旧实现必须失败）。
   另有 4 条从临时脚本转正的行为回归：`test_drag_clamp`（磁吸钳制·真发 QMouseEvent）、
   `test_bg_alpha`（背景轨 alpha 两条路径一致）、`test_thumb_ratio`（缩略图精确 3:4）、
   `test_real_project`（真实工程 fx=True/False 合成，无工程时自动 SKIP）。
   不透明度关键帧圆点 3 条：`test_alpha_kf_dots`（几何/命中/点击选中/不误拖）、
   `test_alpha_kf_panel`（属性面板定位到那一帧）、`test_alpha_kf_visual`（空心 vs 实心像素级）。
   多选标识 1 条：`test_multiselect_mark`（白框 vs 蓝紫蒙层+粗边，按 RGB 断言）。
   alpha 联动命令 1 条：`test_alpha_commands`（三层优先级 / 互斥校验 / 边界拒绝）。
   8. **界面像素验证的两个坑**（2026-12-13，都浪费时间）：
   - `widget.grab()` 受 `devicePixelRatio` 影响（实测 1600x386 -> 2400x579，dpr=1.5），
     取像素**必须乘 dpr**，否则永远落在空白处 → 误报「没画出来」。
   - 小图形（半径 5 设备像素）**不要按几何公式推算它的中心**再裁窗口 ——
     稍有偏差就取到圆外。改用「选中前后差异像素的**重心**」自动定位，稳得多。
     也不要用「差异密度峰值」：装饰性光晕会让峰值落在光晕边缘。
   - 判断「某个配色/描边看不看得见」时，**不要用亮度单指标**，也**不要用
     「离底色最远」挑像素**：深色描边 C_CLIP_EDGE(20,25,33) 与橙底
     (201,123,61) 的曼哈顿距离 291，比蓝紫描边 (77,136,255) 的 236 还大，
     于是永远挑到深色 -> 误判「蓝描边没画」。要按**色相**判定
     （如 `B > R + 60`），或直接打印整条扫描带的 RGB 元组看结构。
   **两条硬坑**（2026-12-13 踩到，会浪费半小时以上）：
   - **不要 `pytest tests`**：每个 `tests/test_*.py` 都自己 `new QApplication`，同进程共存直接报 `libshiboken: Please destroy the QApplication singleton`；它们也不是 pytest 用例（`__main__` 风格自检），pytest 收集到的是 "no tests ran"。
   - **不要用管道收测试输出**（`... | Select-Object`、`subprocess.run(capture_output=True)`、`Popen(...).wait()` 全都算）。QtWebEngine 会 spawn `QtWebEngineProcess`，**孙进程继承父进程的 stdout 句柄**；`test_render_thumb.py` 为规避 WebEngine 退出阶段的段错误会硬杀自己，父进程没了但孙进程还握着管道 → **管道永不 EOF → 调用方永久挂住**（实测卡 656 秒，改文件重定向后 30 秒）。
     正确做法：`cmd.exe` 外层循环 + 每个测试 `> out.txt 2> err.txt`，跑完再读文件。
8. 带 QtWebEngine 的脚本结束时要**硬杀进程**：`os._exit(0)` **不够**（CRT 的 `_exit` 最终仍走 `ExitProcess`，会跑已加载 DLL 的 `DllMain(PROCESS_DETACH)`，QtWebEngine 就在那一步死锁/段错误）。用 `ctypes` 调 `kernel32!TerminateProcess(GetCurrentProcess(), 0)`，它不跑任何清理。

---

## 十、发版流程

```
① 决定发版 → bump l2d_rig_qt.py VERSION + 写 CHANGELOG 新节
② 构建增量包（from 上一版）+ 整包
③ 上传：GitHub Release 附件 + Gitee 的 version.json（手动 API）
④ 校验：四源（Gitee / GitHub / ghfast / jsdelivr）版本号一致
```

**整包结构特殊**（专用打包器不在项目里）：

```
MuppetStudio-Setup-vX.exe
├─ [0 ~ 25340]           C# 启动器（launcher.cs / Uninstaller.cs）
├─ [25340 ~ ...]         ZIP #1 = 项目源码
└─ [ ... ~ 末尾]          ZIP #2 = Python 运行时（20093 条目）
```

重打用 `D:\scripts\temp\rebuild_setup_3100.py`（提取旧 exe 的源码 ZIP → 用工作区覆盖 → 重压 → 与原启动器和运行时拼接）。

**增量包内 `version.json` 不含自身那条 patch 记录** —— 否则 sha 自指，迭代 7 轮都不收敛。自身记录只在仓库根的 `version.json` 里。

---

## 十一、当前状态摘要

```
VERSION         3.11.1
commit          ccd4fde
回归            44/45（余 1 项为本卡片自身的行数核对）
更新链          Gitee / GitHub / ghfast / jsdelivr 四源一致 (v3.11.1, 27 patches)
核心行数        33378
导出吞吐        4 进程 2.19x（55 秒区间实测）
单帧合成        205.31 ms（4话 单立绘 1080p）
活跃工程        4话（511s / 15331 帧）/ 5话（1198.2s）
```

---

## 十二、v3.11.1 之后新增的三块（2026-12-14 深夜，未发版）

均为「用户提需求 -> 发现既有机制没接上或缺失 -> 补全」模式。

### 1. 音频音量/声道 + 关键帧平滑切换

```
clip["gain"]             静态线性增益 0~2.0（v3.7.0 已有）
clip["gain_keyframes"]   [{"t": 毫秒, "v": 0~2.0}]   音量关键帧
clip["pan"]              声道位置 -1 全左 ~ 0 中 ~ +1 全右
clip["pan_keyframes"]    [{"t": 毫秒, "v": -1~+1}]   声道关键帧
```

- 语义与 alpha 一致：**关键帧 >= 2 帧就忽略静态值**
- 混音逐样本插值（`_kf_curve_np` 用 `np.interp` 向量化，
  1000 万样本也不卡；逐点 Python 循环要几十秒）
- 等功率声像（`cos/sin`），扫过中间时音量不忽大忽小
- `mix_audio(..., channels=2)` 输出立体声；`proj_uses_pan()` 判定
  —— **没用到声道的工程仍输出单声道**（零回归）
- `write_wav` 支持二维；实测 ffmpeg 封装的 mp4 音轨确为 `stereo`

**关键帧写入的坑**：`_sanitize_kf_list` 一度硬编码「< 2 帧返回 None」，
导致加第 1 帧存进去、读回来被判无效、加第 2 帧时只存了它自己 ——
**第二个关键帧永远加不上**。加 `min_n` 参数区分「读取用 1」和
「生效看 2」。

### 2. 人物「跟随前一个片段」

- 字段 `clip["follow_prev"]`，**缺键 = True**（默认开启），显式 False 才关
- 继承**同轨前一个 clip 在它结束时刻**的 layout / alpha / filter
- 前驱有关键帧时取**末帧采样值**（不是它的静态 layout），且不继承
  `keyframes` 本身（否则会重播一遍动画）
- **无前驱时返回 None（保持自己的属性）**，不是套默认值 ——
  第一版按字面理解成「强制居中/100%」，把第一个 clip 用户拖好的构图
  覆盖掉了（实测 x=0.25 变 0.5），属于把需求理解反了。已与用户确认改回。
- 在 `compose_frame` 的两条路径（有/无滤镜）+ `stage_view` 三处接入
- 像素验证：跟随开启时 c2 与 c1 的中心 x 差 **0.0 px**、宽度差 **0.0 px**；
  关闭时 c2 明显更右更大

### 3. 滤镜效果修复 + clip 属性滤镜栏

见 `tests/test_filter_effects.py` 与 `tests/test_fx_panel.py`。
要点：白名单缺 5 键（`sepia`/`noise`/`pixelSize`/`vignetting`/
`vignettingAlpha`）导致**写入即丢弃**；`dotFilm` 从未实现；
`bevel` 在「只给颜色键」时恒被跳过（背景层还没有 alpha 轮廓可用，
改用亮度梯度）。

### 本轮踩的坑（给后人）

1. **`edit` 工具不要把「下一行 def」当锚点** —— 本轮又把
   `# ---- 构造 ----` 和 `def new_project(` 拼成一行，整个函数变成注释，
   17 个测试同时挂掉（`module 'video_model' has no attribute 'new_project'`）。
   一次 `edit` 误操作就能让全模块不可用。
2. **全局字符串替换要按作用域**：把 `_sel_clip_obj` 全局换成
   `_fx_current_clip`，误伤了 4 个 alpha 函数（测试替身没有新方法）。
3. **`_track_clips_sorted` 里 `for c in cs: if c is clip: return prev`
   但循环从不给 prev 赋值** —— 跟随功能等于没开（恒返回 None）。
4. **测试缓冲区末尾有 `sr//2` 静音填充**，按 `len(buf)` 切段会把填充
   算进最后一段，得出「最后一段突然很小」的假现象。
5. **`puppet` 源需要真实 Live2D 模型**，测试里用 png 冒充会渲染全黑；
   验证渲染逻辑要用 `image` 源。

