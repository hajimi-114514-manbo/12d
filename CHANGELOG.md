# 木偶制作 更新日志（CHANGELOG）

> 给后续会话/维护者快速回忆用。按时间倒序，最新在最上。
> 目录铁律：本项目一切用相对路径（以仓库根为根）。
> V1（骨架工作室）已于 2026-11-10 退役、2026-11-24 源码从仓库删除，
> 不再有「V1 冻结区」这条约束。

---

## v4.0.3（2027-01-01）：电影感滤镜对齐 WebGAL PIXI 1.21 + 预设库逐字同步 + 第六/七话旧路径修复 + 工作台与校验增强

> 本版把导出滤镜管线（CPU / CUDA 双路）与 WebGAL PIXI 真实 Shader 算法对齐，
> 逐字同步 1.21 文档 17 套配方；同时修复第六话、第七话因素材目录改名导致的全黑问题，
> 并合入 v4.0.2 之后工作区的校验、桥接与 UX 增强。增量包从 v4.0.2 升级，
> 亦可整包安装。

### 1. 电影感滤镜算法对齐 PIXI（`video_export.py` / `export_gpu.py`）

- **`gamma` 方向与调色顺序修正**：改为 PIXI `AdjustmentFilter` 同式
  `pow(rgb, 1/gamma) -> sepia -> saturation(Rec.709: 0.2125/0.7154/0.0721) -> contrast -> colorRGB -> brightness`，
  合并为单次 3×3 仿射矩阵 + 256 级 LUT；修复此前 `gamma=0.5` 把暗部提灰的方向错误。
- **Bloom 语义与立绘预乘外发光**：`bloomThreshold` 默认 0.0、`bloomBrightness` 默认 1.0 且乘底图；
  亮区提取改用 `(max+min)*0.5`；Kawase 等效高斯按 `bloomBlur` 分档降采样（`bb<3` 不降采样，
  保住低模糊预设锐度）；新增 `_fx_bloom_rgba`，在预乘空间计算光晕并抬高轮廓外 alpha；
  两处 `_PAD` 随 `bloomBlur` 动态外扩，消除外发光硬切边。
- **Bevel 算法重写**：立绘改真 alpha 偏移采样 + `clip((a-light)*bevel,0,1)` + Screen 滤色混合、
  无暗边，`bevelRotation` 默认 0°；背景全不透明时用亮度梯度正向亮边 + 温和 Screen，零暗边。
- **执行顺序统一**：`pixelSize -> color -> bevel -> bloom -> noise/oldFilm/glitch/dot/rgb -> blur -> vignetting -> alpha`，
  拆出 `_fx_chain_pre_bevel` / `_fx_chain_post_bloom`，保持 `_fx_bevel` 单次调用（单测 monkey-patch 兼容）。
- **GPU 同式镜像**：`export_gpu.py` 同步全部算子与阶段边界量化，8 组代表滤镜 CPU vs GPU PSNR
  50.81～69.54 dB，14话 1080p 真实帧 5 组 50.68～54.70 dB。

### 2. 预设库逐字同步（`film_filters.py`）

- 按《webgal电影感滤镜1.21（新增多种低模糊滤镜）》原文修正 13 处 bevel 参数与 4 套低模糊预设
  （`室内暖光` / `清爽室内白天` / `夜晚室内白光` / `白天室外晴天`），保留全部既有 `name`；
  两份黄昏配方与既有别名参数一致，按 `_pick()` 设计去重为别名（`also` 仍可查），
  同步更新 `tests/test_filter_kinds.py` 的条目数断言。

### 3. 第六话 / 第七话全黑修复

- 根因：两话 `video_project.json` 中素材路径仍指向已改名的 `D:\work\puppet\...`
  （第六话 301 处、第七话 270 处），导致背景、BGM、Live2D 模型全部取帧失败。
- 处理：备份后全量重映射到 `D:\work\muppet\...`，工作台重载后 `missing_assets` 均归零；
  两话均完整导出验证：第六话 16932 帧 / 190.33 MB，第七话 18121 帧 / 203.86 MB（含 136 个带滤镜片段），
  渲染泵零失败、成片抽帧画面正常。

### 4. 工作台与校验增强

- `project_validate.py`：新增淡入淡出越界、双重淡入淡出、组内重播淡入等alpha/淡出规则检查。
- `remote_control.py`：新增 `dialogue.edit` / `dialogue.remove` / `effects.list` / `effects.remove` / `track.move` 桥接命令。
- `l2d_native/python/node_l2d_renderer.py`：大图不透明判定加 1/16 抽样快路径。
- `clip_timeline.py`、`video_model.py`、`video_workbench.py`、`templates/webgal/motion_table.json`：
  工作台 UX 与默认后端配置同步。

### 验收

- 发版前数据体检 `tests/test_project_ids.py` 与 9 项滤镜回归全部通过。

---

## v4.0.2（2027-01-01）：景深模糊总开关 + setLayer/setBlur 演出指令 + 自动图层/自动景深 + S2 立希不渲染真根因 + 踩坑修复包

> 本版**合并原「v4.0.1 工作区补充」与「v4.0.2 未发版」两组条目**（均为 2026-12-25 工作区改动），
> 并补入同期已进工作区、但此前未写入 CHANGELOG 的改动：`setLayer` / `setBlur` 演出指令、
> 自动图层 / 相机自动景深、背景层镜像续边、Node 表情「遗留项 neutral」淡回交还、
> 区间导出配音前移（2026-12-31）。整包安装（`patches` 为空）；
> `VERSION` 由 4.0.0 → 4.0.2，跨过未单独发版的 4.0.1。

### `project.dof_blur` 景深模糊总开关

- 用户需求：「给景深模糊整个开关,不用一直开着模糊」。
- `video_export.compose_frame` 开头读 `proj["dof_blur"]`（缺省 True，
  老工程无字段 = 一切照旧）；为 False 时两条合成路径（无滤镜逐轨叠加 /
  分层）同时短路**三类**模糊：setFocus 聚焦离焦（blur_for）、setBlur
  槽位附加虚化（_fig_blur_at）、相机自动景深（_auto_depth_blur）。
- **不动**景深视差（perspective_layout 近大远小）与运镜（_camera_lift）——
  开关只管「糊不糊」，不管「近大远小/镜头动不动」。
- 桥接命令 `project.dof_blur {on}`：不给 on 只查询；on=false 写
  `proj["dof_blur"]=False`，on=true 移除字段（JSON 回老工程形态）。
  只改内存，落盘走 `project.save`。

### `setLayer` / `setBlur` 演出指令（2026-12-25，第十话高潮特写）

两条与 setFocus / setTempAnimation 同族、写进 `proj["effects"]` 的指令，
预览 / 导出共用 `compose_frame` 同一条语义（两条合成路径同时接入）：

- `setLayer:{"z":1} -target=fig-left` —— **图层前后**：数值大的后画（盖在上面）。
  只对 `FIG-*` 轨生效，缺省 z=0（= 原来的列表序：后建的轨在上）；同 target
  后一条覆盖前一条。用于「特写时把被特写的人提到最前」——不改轨道顺序、不拆 clip。
- `setBlur:{"blur":9.0} -target=fig-right` —— **槽位附加虚化**：给某个立绘槽位
  叠加额外的离焦虚化（像素半径，0=关闭）。与 setFocus 的镜头景深**叠加**
  （合成半径 = `hypot(景深模糊, 附加虚化)`），只作用于该槽位、不动 camera
  scale/position（不引入 depth 的视差副作用）。用于「聚焦到特写对象、让同框的
  另一人退成虚化背景」。
- **自动图层** `setLayer:{"auto":1} -target=stage`：没被显式 z 指定的 FIG 槽位，
  z 取「该槽位此刻的画面视在大小」= `layout.scale.x × 当前运镜 scale.x`
  （越大 = 离镜头越近 = 后画/压在上面）。只在「至少一条 FIG 轨此刻有运镜」的帧生效；
  推进/推近某个人的镜头不用逐条手写 setLayer。
- **相机自动景深** `setFocus:{...,"auto":1}`：`_auto_cam_mode` 粘滞开关
  （`"auto":0` 关闭；没提 auto 的普通 setFocus 不改变状态）。焦点落到画面里最近的
  人（视在最大），其余按相对深度差 `1 - s/Smax` 得到离焦模糊
  `aperture × gap × 12px`；`focus` 在 0.30~0.75 之间与固定焦点按平滑权重混合。
- 实现：`video_export._parse_simple_target_cmd` / `_layer_z_at` / `_fig_blur_at` /
  `_tracks_draw_order` / `_auto_cam_mode` / `_apparent_scales` / `_auto_depth_blur`。
  两条指令都没配置时零开销（先粗筛 `"setLayer"` / `"setBlur"` 子串即返回），
  老工程逐像素不变。
- **`video_model._sanitize_effects` 白名单补 `setLayer` / `setBlur`**（同 setFocus
  的坑）：不在白名单里的指令一经过 sanitize（load_dir / 重启）就被整条丢掉；
  实测 89 条里 6 条 setLayer + 10 条 setBlur 被删、只剩 73 条，预览/导出看不到
  图层与聚焦。补白名单后 save/load 往返保留。

### 背景层镜像续边（`_cover_needs_mirror`）

- 背景 cover 层在**有旋转**（角部露出素材外）、**缩放 < 铺满基准**（四边留空）、
  或**位移把素材外接框移出画布**（平移到头露边）时，角部/边缘会露出素材外空白。
  现在 `paste_layer` 先判 `_cover_needs_mirror`，需要时 `_affine_place_resized(...,
  mirror=True)` 走镜像续边。
- 不需要时仍走原 bbox 裁剪路径（老工程逐像素不变，也省一次全画布 warp）。

### `preview.frame_errors` 取帧失败诊断命令

- `compose_frame` 每轨取帧失败被 try/except 吞掉继续合成的明细
  （`video_export._FRAME_ERRS`），此前 GUI 进程里**没有任何命令能读**。
- 新增只读命令 `preview.frame_errors`（limit 可选），返回
  `{n, clip, kind, path, err, where}` 按次数降序；
  `where` 标明 `compose/plain` / `compose/layered`。进程内累计、重启清零。
- 用途：「某条立绘轨突然不渲染」类问题的第一手证据。

### ★ `_sanitize_clip` 丢 `follow_prev` —— 「S2 立希不渲染」真根因（同日修复）

- **现象**：11话 S2（121.3–504.1s）FIG-taki 轨完全不渲染，static/animated
  两种预览路径都复现，但 `frame_errors=0`（无异常）；离线用同一份
  `video_project.json` 直接跑 `compose_frame` 却完全正常。
- **根因链**：`video_model._sanitize_clip` 的 out 白名单里**没有
  FOLLOW_KEY（follow_prev）**——磁盘写好的 `follow_prev: false` 一经过
  `sanitize_project`（load_dir / open_project / 重启 Studio）就被抹掉。
  follow **缺键 = True（默认开启）**，于是全部 FIG clip 悄悄变回跟随开。
  `merge_layout_with_inherited` 第③步「**没有关键帧的通道整段用继承值**」
  把立希所有 clip 的 x 钉死在前一个 clip 末帧位置（入场 0.68），
  S2 里正好站在灯（x=0.68）身后被完全盖住 → 表现为「不渲染」。
  与 2026-12-19 修过的「fade_out_ms 被 sanitize 抹掉」同一类坑。
- **修复**：`_sanitize_clip` 末尾透传——只有显式 `False` 才写键
  （True/None 不写，缺省即 True，save/load 往返一致）。
- **诊断路径存档**（给以后同类问题）：①`preview.frame_errors` 排除取帧异常
  → ②离线 `compose_frame`（同代码、磁盘 JSON）对照，若离线正常则问题在
  GUI 进程内的数据状态 → ③`project.save` 到临时目录把 GUI 内存工程
  dump 出来 diff → ④`figure.curves` 直接看 GUI 认算的布局曲线。
  本次靠 ②③ 定位：GUI 内存里 follow_prev 全部丢失。
- 另：`_cmd_track_list` 返回的 clip 视图**不含** follow_prev / alpha_keyframes
  等字段（白名单序列化）——以后用它排查时会「看起来像丢了」，实际是视图丢字段，
  要用 `project.save` dump 才是内存真相。

### 同日：目录改名残留修复

- `puppet` → `muppet` 改名后 5 处硬编码旧路径失效，导致预览立绘全变
  灰色剪影占位卡：`node_l2d_renderer.py`（`_find_sdk` 兜底 + `ready()`
  的 SDK 存在性检查——后者是直接根因）、`l2d_renderer.py`（node_available
  兜底）、`app_control.py`（_AI_TALK_DIR）、`command_palette.py` 与
  `l2d_native/node/renderer.js`（注释）。全部改 `D:\work\muppet`，重启后
  立绘恢复。

### Node 表情「遗留项 neutral」淡回后交还动作曲线（`animator.js`，2026-12-25）

- **现象**：切到空表情（default）后，此前 `calc:"neutral"` 的遗留控制项被永久
  锁成中性值，覆盖后续动作自带的面部参数（实测 serious01 → default 后
  surprised01 的 `MOUTH_FORM_01=-0.33` 被锁成 0）。
- **修复**：`Expression` 淡出结束（`x >= 1.0`）时，把 `this._targets` 里
  `calc === 'neutral'` 的遗留项删除，控制权交还动作曲线。

### 区间导出（`time_range`）配音整体前移（2026-12-31，13话独奏段实测）

- `video_export.mix_audio` 的 `dialogue[].voice` 分支漏了区间起点偏移
  （轨道 clip 分支有、voice 分支没有）。导 `[141.57, 393.70)` 时 `t=141.06`
  的独奏人声被写进段内 141.06s 处 → 段前 141 秒只剩伴奏（电平正好等于伴奏单轨），
  且人声相对画面偏晚 0.5s、尾巴被截。
- **修复**：与轨道分支同口径——`at -= 区间起点`；配音在区间之前已开始的，
  丢掉已播部分（`samples[min(-at, len)]`，`at = 0`）。

---

### 踩坑记录 bug 集中修复包（原 v4.0.1 工作区补充，已并入 v4.0.2）

> 按《木偶工作室_踩坑记录.md》逐条修代码（2026-12-25）。
> 改动文件：`video_model.py` / `video_export.py` / `video_workbench.py` / `export_parallel.py` /
> `remote_control.py` / `webgal_import.py` / `voice_synth.py` / `stage_view.py` /
> `lip_commands.py` / `project_validate.py`（前 7 个改动前备份为 `*.bak_before_caikengfix_20261225`）。

#### 一、相对 `voice.path` 解析（踩坑 1.7，根因修复）

- `video_model.py` 新增 `set_proj_context()/get_proj_context()/resolve_asset_path(path, proj_dir=None)`：
  原样存在就原样用，相对路径拼工程目录（或当前工程上下文），仍不存在则原样返回由调用方记录。
- `video_export.mix_audio(..., proj_dir=None)` / `export_audio_only(..., proj_dir=None)` /
  `VideoExportWorker(..., proj_dir=None)`：voice 读取统一走 `resolve_asset_path`；
  解析后仍不存在的每条写入 `voice_mix_errors()`（不再静默跳过）。
- `_lip_seq_for` 的 `LS.envelope()`、`export_parallel` 子进程真实音轨混音、工作台 `_mix_*` 后台预览混音
  全部按工程目录解析；工作台 `load_dir` 等 6 处加载路径与 `project.load` 写入 `V.set_proj_context`；
  `export.parallel` 子进程 payload 带 `proj_dir` 并在子进程 `main()` 里设置上下文；
  `export_parallel.run_parallel(..., proj_dir=None)` 与 `remote_control` 的 `export.run` / `export.parallel` 透传。
- 同族读取点一并修：`lip_commands` 语音存在校验、`project_validate.check_audio`、`project.summary` 缺素材、`dialogue.inspect` 的 `exists`。

#### 二、导出命令一致性（2.4 / 2.6 / 2.7 / 3.3）

- `export.run` 现在认 `width`/`height`（等比换算成 `scale`；只给一边按比例补另一边；
  非等比 / 越界 / 与显式 `scale` 冲突时明确报错，不再静默或崩进程）。
- `export.resume` 用 manifest 自己的 `range_sig`/`render_sig` 做一致性校验（不再把区间段误判为重导），
  按 `range_sig` 还原 `time_range` 传给 `_start_export`，返回里带 `time_range`。
- `export.stop` 可取消并行导出：`export_parallel` 新增 `_ACTIVE` 登记 + `cancel_active()/active_paths()`，
  主循环轮询取消事件后杀子进程并返回 `cancelled:true`（不再被杀后立刻补位）；
  `export.stop` 在没有 worker 时自动尝试取消并行任务，`wait` 时等到退出或超时。
- `export.parallel` 开工前清掉 `_segments` 里残留的 `_prog_*.txt`（不再把上一轮帧数当本轮进度）。

#### 三、「跟随」统一入口（2.9）

- `stage_view._rect_widget` 原 `lay = dict(_inh["layout"])` 整块替换（丢本 clip 的 layout 关键帧），
  改走 `V.layout_with_follow(_tr, c, t)`，与导出 / 实时预览同一口径。

#### 四、WebGAL 导入健壮性（3.1 / 3.2）

- `webgal_import._resolve` 统一反斜杠转正斜杠，`changeBg:D:\...` 不再静默失效。
- `do_change_bg` 幂等：同一 BG 轨当前 clip 同 start 同资源（含 `color:black` 这类）时直接 return，
  重复 `changeBg` 不再破坏后续 BG 收尾。
- 背景素材不存在、`add_clip` 上轨失败（`_new_clip`）警告带上「第 N 条语句」；缺素材不再静默写空路径。

#### 五、配音合成（4.1 / 4.2）

- `voice_synth.synth_line` 请求体 `text_split_method` 由写死 `cut5` 改为 `cut0`（整句交给模型，不硬切）。
- 新增 `_gbk_safe_prompt()`：`prompt_text` 里 GBK 编不了的字符（如 `〜` U+301C）换成安全近似/删除，
  返回 `prompt_text_fixed`；HTTP 400 且详情含 gbk/codec/u301c 时给出换参考音的明确提示。

#### 六、修复落盘（1.2）

- `project.repair_apply` 有改动时默认 `wb.save_project(force=True)` 落盘（`save:false` 可关），
  回包新增 `saved` / `save_note`，修复不再只改内存。

#### 验证

- `D:/Python312/python.exe -m py_compile` 全部改动文件通过。
- 相关 pytest 建议**逐文件**跑（同进程多文件会各自 `QApplication(sys.argv)` 触发 shiboken 单例冲突，如
  `tests/test_import_edge.py`）：重点 `test_follow_semantics.py`、`test_follow_prev.py`、`test_preview_follow.py`、
  `test_kf_channel_merge.py`、`test_lip_commands.py`、`test_project_validate.py`、`test_vocal_export.py`、`test_repair.py`。


## v4.0.0（2026-12-24）主题：**品牌改名「木偶制作 / Muppet」+ 动作渐变修复 + 预览提速 + 3D 视差 + C++ 内核链路**

> 一次性定档发版。不做老版本兼容，只兼容工程文件（`video_project.json`）。

### 一、品牌改名

- 中文产品名「木偶工作室」→「木偶制作」，英文品牌名 `Muppet`（欢迎页副标题）。
- 启动器 `木偶制作.exe`、卸载器 `卸载木偶制作.exe` 重编译；安装目录、快捷方式、安装向导、进程检测标志全部同步。
- 内部标识 `MuppetStudio` 保留（路径、配置目录、包名、version.json patches 历史条目不动）。

### 二、L2D 动作与表情渐变（修「秒切」回归）

- `renderer.js`：切动作只打 `_rewindPending`，k 继续增长时只补差额（正常 1 步），不再一帧连推 k+1 步把 500ms 渐变大步跨完。
  实测（anon nf01→angry01，k=30）：切点相邻帧差 16.281（段内抖动 1.755，9.3× 巨跳）→ 2.068（1.2×），过渡跨 39 帧。
- `animator.js` / `state_controller.js`：表情参数完全交给 Expression 渐变状态机（calc mult/set/add + fade + 旧参数淡出 + `restoreBase`），修「表情硬切」。
  实测 `PARAM_EYE_L_OPEN` 1.0→0 平滑跨 24 帧。

### 三、角色前缀动作映射统一

- 新增 `cubism_keys.py`：工程用 `soyo/smile03`、素世模型用裸键 `smile03` 的统一归一化；接入 `PuppetSource`、`l2d_prefetch` 缓存键、Node `state_controller`、实时预览页 `stage_preview.html`（含 `_thumb_host.html` 生成源）。
- 修实时预览素世木桩（页面 `includes(want)` 兜底方向反了，组名比请求名短，永远不命中）。
- 修预渲染缓存键与查询键不一致导致的 miss/剪影回退。

### 四、普通预览提速

- 播放上限 15 FPS（播放头改按 `time.monotonic` 真实时间推进，画面掉帧但音画同步不破）；实时模式仍用工程原始 fps。
- 预览分辨率 ≤640×480（16:9 工程 640×360），实测合成 54.1ms → 36.2ms（-33%）。
- `_PerSourceLocks` 按源对象分派的取帧锁：不同模型可并行取帧（同一模型仍串行防爆脸），实测 30.96ms → 18.10ms（1.71×，像素 mean_diff=0）。
- 预渲染按实际输出尺寸渲染，不再出现 1920×1080 重建。

### 五、镜头 3D 视差（近处移动多、远处移动少）

- `camera.apply target=both` 写全部四个槽位（`bg-main` / `fig-center` / `fig-left` / `fig-right`），修侧位立绘完全不随镜头移动的缺陷。
- `depth=None` 按中性深度 0.55 参与视差，避免「未设深度层超车」。
- 实测 300px 横移：背景(depth 0.0) +157.5px、远景(0.2) +238.5px、近景(0.9) +522.0px（近:远:背景 ≈ 3.3:1.5:1）。
- 可选 `depth_scale=true` 实现景深近大远小（远 0.88 / 近 1.16），导出与实时预览同口径。

### 六、独立 Python 内核 + C++ 前端链路

- 新增 `kernel/kernel_main.py`：不显示窗口的 QApplication + VideoWorkbench + HTTP 联动服务，供 C++ 前端驱动（保留 Qt 事件循环，否则 L2D 渲染泵失效）。
- 新增 `project.list` 命令列出可用工程。
- 修 `mix_audio` 区间导出音轨全丢（原来永远混整片音频，视频 1s + 音频 16min 导致 ffmpeg `-shortest` 选错流）；现在按区间裁剪并补起点偏移，与全片对应区间逐样本相同。
- C++ 端 `muppet_studio_cpp` 完成内核链路 + `--kernel-self-test`（7 步全通过）+ 时间线真面板；`KernelClient` 超时按命令名分档。

### 七、共享内存文件泄漏修复

- `NodeL2DRenderer.close()` 补 `_shm_close()`；`_ensure_shm` 创建句柄后立即登记路径；模块导入时清扫 TEMP 残留。
- 实测 TEMP 曾堆 579 个 `muppet_l2d_*.shm` 共 5.58GB，已清理并修复根因。

### 八、安装包配图

- 更新 `dist/installer_banner.png` 为「安装包4.jpeg」（220×400 居中裁切，不拉伸变形）。

---


## v3.12.0 工作区补充（2026-12-23）：片段级深度 `clip["depth"]`

> 尚未进入安装包（VERSION 仍 3.12.0，发版时统一 bump）。

- `focus.depth_of_clip(track, clip)`：clip 带 `depth`（0~1）时优先用它，否则退回 `track.depth`；两边都没有仍返回 None（老工程逐像素不变）。
- `video_export.py`：无滤镜路径与分层合成路径取深度都改走 `depth_of_clip(tr, clip)`（视差 + 离焦模糊都跟着走）。
- `video_model._sanitize_clip`：透传 `clip["depth"]`（0~1 钳制；脏值/NaN 丢键不丢 clip；老工程往返不写键）。
- 回归：`tests/test_focus_depth.py`、`tests/test_focus_persist.py` 全通过；9话工程 `project.save` 往返后 48 个 clip 的 depth 保留、全部 clip 关键帧 0 变化。
- 缘起：9话拐角偷听段（163.83–676.28s）爱音要从近景退到远景（躲到拐角后偷听），只靠轨道级 depth 表达不了「同一角色分段远近」；远景段深度 0.50（素世/灯 0.78），并配 0.835× 缩放（近大远小）。

---

## v3.12.0（2026-12-15 下午 → 2026-12-21 凌晨）主题：**滤镜三类 + 景深/运镜/预览可靠性 + 事务安全**

> 本节记录的是**工作区改动，尚未进入任何安装包**。
> 发版时需按「版本号定档规则」一次性 bump + 打包。

### 〇、v3.12.0 定档补充（2026-12-16 → 12-21，本轮新增 7 个 commit）

在「滤镜三类 + 高斯模糊 + 缓动 + 工程体检 + 跟随三路径」基础上，本轮又修了：

| 提交 | 内容 |
|---|---|
| `f7f9985` | r9 源码评审 4 条 P1：owner 绕过 / 工程隔离 / 预演暴露 / 身份碰撞 |
| `d17c7a2` | 淡出失效两个 bug（`_sanitize_clip` 丢 fade/alpha + 带滤镜分支丢 alpha）；去掉预览 `fx=False` 快路径 |
| `8811695` | 工作台预览立绘出真立绘（不再灰剪影，改用 L2D 会话） |
| `3576938` | 字幕左移一点（更居中，x0 490→360） |
| `3af665a` | 镜头放大时人物/背景抖动（亚像素定位，dx 翻转 46→0） |
| `1b5ef06` | 景深配置被 sanitize 抹掉（setFocus 白名单 + 轨道 depth 透传），恢复 8话 9 节点景深 |
| `805fd81` | 分段导出指纹纳入轨道 depth（只改景深也会触发重导） |

回归 **106/106 全绿**。

本轮 22 个 commit，45 个文件，+12,777 / −243 行。
命令 94 → 116 条，测试 52 → 76 个。

---

### 一、滤镜改成三类（用户要求）

原来两类（场景 13 / 人物 19）。新增第三类**通用滤镜 19 条**：

| 类别 | 条数 | 作用层 |
|---|---|---|
| 场景滤镜 | 13 | 只作用背景 |
| 人物滤镜 | 19 | 只作用立绘 |
| 通用滤镜 | 19（新增） | 任何层 |

通用类内部再分 5 组：模糊 6 / 暗角 3 / 胶片 4 / 电子 4 / 柔光 2。

「通用」不是凑数 —— 装的是与作用层无关的效果。归到场景/人物会误导
用户以为「模糊只能给背景用」。

UI 左侧滤镜页从两项变三项，通用滤镜内部按 5 组细分标题。

**向后兼容**：`catalog("both")` 保持老语义（role+scene = 32 条）不变，
新增 `all`（51 条）。既有调用方按 `both` 写的不会被静默改变。

---

### 二、高斯模糊程度可调（用户要求）

5 档预设 + 任意数值（0~64px）：

```
轻微虚化(2px) / 轻度虚化(4) / 中度虚化(8) / 重度虚化(16) / 极致虚化(32)
```

**实测像素差异严格单调递增**：0.83 → 1.84 → 2.93 → 4.88 → 8.57

`filter.set` 新增顶层 `blur` 便捷参数（增量语义，与 `set` 可组合，
与 `params`/`clear` 互斥）；`blur=0` 移除模糊键。

**19 条通用滤镜逐条实测生效**，问题条目 0。顺手修了
`_fx_noise` / `_fx_glitch` 缺 `ctx["seed"]` 会 KeyError。

---

### 三、缓动曲线（用户要求）

**14 条命名曲线** + 8 个 CSS cubic-bezier 预设。

接在两个地方：

- 立绘平移：`layout.keyframes[i]["ease"]`，缓动写在**段起点**
  （对齐 CSS transition-timing-function 心智）
- 运镜：`camera.apply` 的 `ease` / `ease_all`

**关键设计：缓动后进度不钳制到 [0,1]** —— 否则 back/elastic 的回弹
惯性就没了（`backOut` 峰值 1.100，`elasticOut` 1.373）。

贝塞尔用 Newton-Raphson 8 次 + 二分兜底 40 次；与 CSS 实测对齐
（`cubic-bezier(0.25,0.1,0.25,1)` 在 x=0.5 处解 0.8024），
`bezier(0,0,1,1)` vs 线性最大误差 1.55e-10。

> 挖出「注释骗了自己」的 bug：`camera_path.sample_at` 注释写
> 「ease 由引擎负责，不需要实现」，但 `video_export.camera_at()` 直接调它，
> 导出侧没有引擎 —— **成片里的运镜一直是线性的**。

**向后兼容**：缺 `ease` = linear，逐像素一致（实测 mean diff 0.000000）。

---

### 四、跟随：一个需求引出三层修复

用户报「跟随属性好像没有生效」「模型大小应该和前面一致」。

**我第一轮修错了地方**：改了 `video_model._effective_state_of`
（确实有真 bug：一开跟随就整块丢弃自己 keyframes 的末帧），
验证了导出确实对了 —— 但用户开着「实时预览」，走的不是这条路径。

`webgal_preview` 里三个 bug：

| # | Bug | 后果 |
|---|---|---|
| A | `layout_at_abs` 后没有 `inherited_of` | 预览里跟随**从来没工作过** |
| B | `if not f: continue` | 自己没滤镜靠跟随继承的 clip 进不来 |
| C | `_tr_of_clip` 只在 `if _cam_any:` 里建 | 无运镜工程跟随静默失效，**且不报错** |

C 是最隐蔽的一类：**某个数据结构的构建被绑在一个不相关的条件上**。
这是当天第 5 次（前四次：缓存键漏 alpha / 漏 filter / 漏 t、
`_effective_state_of` 丢弃 own keyframes）。

修完后三条路径统一（导出 / 工作台合成 / 引擎实时预览），
实测预览输出 == 导出口径。

**为什么用户觉得没生效**：那段数据里「自己的值 == 前驱末帧值 == 实际渲染值」
三者相同，勾不勾画面一样。截图里两帧的差异是**动作切换**，跟随不管动作。

**新增**：属性面板勾选框下方显示「画面实际用什么、来自哪一段」，
并在「两者相同」时明确说明「勾不勾都一样」。

---

### 五、动作/表情校验误报（数据丢失级，外部报告）

剧本创作报：`repair_apply` 在 7话 上删掉了 `tsugumi/idle` 等 7 条**真实存在**的动作。

根因：`project_validate` 只用**全局** `motion_table` 校验，而全局表
覆盖不到次角色命名空间 —— 实测：

```
动作 104,641 条，全局表漏 19,313（18%）
表情  39,669 条，全局表漏  9,675（24%）
415 个模型里 284 个受影响
```

**两种 `model.json` 结构**：标准 `FileReferences.Motions`（数组），
和**扁平**（顶层 `motions` 是 dict）。只认前者会把后者的模型全读成 0 条
—— 我自己的验证脚本就这么错过一次。

修法（三级判定）：

```
全局表认              -> 不报
全局表不认但模型里有   -> 不报
两边都没有            -> 报 UNKNOWN（可自动删）
模型读不到            -> 报 *_UNVERIFIED（INFO），不删
```

新增 `EXPR_IS_MOTION` / `MOTION_IS_EXPR`（字段写错），
**刻意不进 AUTO_FIXABLE** —— 那种应该改字段，删了用户就不知道原来想干什么。

实测：7话 39 × EXPR_IS_MOTION（准确），MOTION_UNKNOWN = 0；
8话 完全干净（之前报的 14 条全是误报）。

---

### 六、语音链：分发 bug + 性能 9000x + 语种

**① 分发器拦截**（剧本创作报的）

```python
if cmd.startswith("voice."):
    _voice_dispatch(cmd, args)
    return                       # 提前返回，命令表查不到
```

新注册的 `voice.map/synth/batch` 永远走不到命令表。修法：先问
`voice_commands` 认不认，认才交给它，不认落到命令表。
保留「未知语音命令回 HTTP 200」（协议统一）。

**② 性能**

| 函数 | 优化前 | 优化后 |
|---|---|---|
| `pick_ref` | 39.56s | **0.004s** |
| `stats` | 452.73s | **0.15s** |
| `voice.map` 端到端 | 116.67s | **0.03s** |

根因：`fingerprint()` 读整个文件算 sha256（8722 个 / 2.38 GB），
`_audio_info()` 对每个 flac 起一次 ffmpeg 子进程。

> 之前的 504「服务不通」实际是被它拖死的。顺带发现全局 `_REPLY_TIMEOUT`
> 10 秒对慢命令必然超时，加了按命令覆盖。

**③ 语种感知**

`voice_refs` 排序 `(lang, name)`，`"ja" < "zh"`，所以
`pick_ref("千早爱音")` **永远返回日文参考音频**（她有 ja 521 / zh 5）。
中文台词配日文参考 = 带日式口音。不报错，只是效果不对。

修法：加可选 `lang`，**默认行为一个字节不变**（改排序会让所有已有工程
选中的文件变），`voice.map/synth/batch` 按台词自动判语种，回退时明确说明。

---

### 七、工程体检与自动修复

- `project.validate` 六类检查（素材/时间轴/动画/画面/音频/导出），
  **33 个 issue code**
- `project.repair_plan` / `repair_apply` 三档：
  9 个 AUTO_FIXABLE（**只修「从未生效过」的东西**，删掉画面不变）、
  8 个 NEEDS_CONFIRM、15 个 NO_FIX
- `edit.begin/commit/rollback/status/plan` 事务：
  乐观锁 + 幂等键 + 嵌套；`edit.plan` 在**深拷贝**上跑，原工程零改动

---

### 八、其它新增

| 命令/模块 | 说明 |
|---|---|
| `timeline.sample` / `project.summary` / `dialogue.inspect` / `clip.inspect` | 语义查询，Agent 不用翻工程 JSON |
| `clip.rapidcut` | 批量快切（参考片高潮段 24 镜 / 均值 0.6s） |
| `preview.contact_sheet` | 整片缩略图总览（24 格 0.34 秒） |
| `aspect_presets` | 10 种画幅（21:9 → 2520×1080） |
| `filter_support` | 滤镜键支持度审计，13 个死键告警 |
| **effect 自证** | 写命令回包带「改了有没有生效」的证据（data/sample/pixel 三级） |
| 滤镜关键帧 | 镜内滤镜渐变，值是**整组参数**而非标量 |

`effect` 自证自我纠正过两次：第一版只采样**命令执行后**（等于拿现在和
现在比，`changed` 恒 false）；`render_probe` 一开始误报 6.55%，
因为 Live2D `frame()` **有状态**，加 `settle=2` 预热后归零。

---

### 九、测试与门禁

```
回归      76/76 全绿（约 123 秒）
静态门禁  test_static_names.py（pyflakes 抓 undefined name）
```

本轮新增测试 17 个，其中几个专门防回归：

- `test_preview_follow.py` —— 实时预览的跟随（**我第一轮漏掉的路径**）
- `test_follow_kf.py` —— 跟随必须拿前驱末帧，不是静态 layout
- `test_motion_unknown.py` —— 两种 model.json 结构都要认
- `test_voice_dispatch.py` —— **真实 HTTP** 验分发，不绕过分发层
- `test_voice_lang.py` —— 中文台词得中文参考

**测试设计上踩的两个坑**：

1. 测试不该绑定真实工程的具体数值（工程随时被用户改，
   `test_follow_kf` 断言 7话 scale=1.0，用户保存成 0.85 就假失败）。
   改成验不变量。
2. 测试端口必须隔离（抢 8765 会 `PortInUseByMuppet` 崩，
   更糟是**打到用户实例**上拿到它的环境）。
   现在 `run_tests.bat` 给每个测试分配随机端口（20000~39999）。

---

### 十、留给下一轮

| 项 | 说明 |
|---|---|
| `preview.range` / `preview.compare` | 区间预览、A/B 对比 |
| `job.list` / `job.logs` | 长任务查询 |
| 动作/表情跟随 | 用户明确说**不要**，已确认不做 |
| MCP Gateway | 主动延后 |
| 8话 重导 | 工程在最后一次母版之后又改过 |

**已知未修**：属性面板 x/y/scale 显示的是 clip 自己的值，画面用继承后的值。
现在加了提示行说明，但没改面板数字（改数字会破坏编辑）。

---

## v3.11.1（2026-12-14 深夜）主题：**布局关键帧与滤镜接入导出 + 滤镜按场景/角色分层**

这一版全是「机制已就绪、但消费方没接上」的修复，外加一个功能重做。

---

### 一、clip 大小关键帧：插值一直对，导出从不传 t

用户问：「Muppet 支持 clip（除 bgm 和语音外）中的对象的大小变化的关键帧动画吗」

**支持，但此前导出里不生效。**

`layout_at(clip, t)` 的插值实现一直正确（实测 scale 0.4→2.0 线性精确、
首尾比 5.00），但导出链四处调用**全写成 `layout_at(clip)`，不传 t**：

```
video_export.py  _bg_layer / _bg_layer_xform / compose(plain) / compose(分层)
```

于是永远拿静态布局。表现：工程里看得到关键帧、属性面板也能改，
导出不报错、帧数正确、画面里有东西，**只是那个动画没动**。
大小/位置/旋转全中。

修法：新增 `layout_at_abs(clip, t_abs)` —— 传**绝对时刻**，内部减
`clip.start`，作为唯一入口（避免每个调用点各写一遍 `t - start`，漏一次
就静默失效）。导出 4 处 + 舞台预览 `stage_view._rect_widget` +
WebGAL 预览 `webgal_preview` 全部改用。

`stage_view` 的**拖拽起点**（mousePressEvent 的 start_lay）保持静态值 ——
否则一拖就把动画中间值写回 layout，把关键帧冲掉。

实测（构造工程）：有 keyframes 立绘宽 81→169→256→344→432 像素（5.33 倍），
无 keyframes 恒定 270。

**真实工程验证**：5话 有一处 `cPanB`（FIG-灯轨，1149.30s 起 5.80s），
x 从 0.68 走到 1.42。修复前 x 恒 0.68 一动不动；修复后按关键帧变化，
同一时刻画面 **maxdiff=177、变化像素 9.34%**。

---

### 二、clip 级滤镜：数据/UI/预览都有，导出从不读

用户问：「检查是否已实现对单独 clip 的滤镜编辑，并做好 UI 适配」

**UI 早就支持单 clip 应用**（`_apply_film_filter` 有选中就只作用选中），
但**导出链完全不读 `clip["filter"]`**：

| 环节 | 状态 |
|---|---|
| 数据结构 + 校验（17 个预设键） | ✓ |
| UI 套预设（单 clip 作用） | ✓ |
| 预览（WebGAL `setFilter`） | ✓ |
| **导出消费它** | **✗** |

`_active_fx()` 只读 `proj["effects"]`（WebGAL 的 setTransform 时间轴）。
实测 `{"brightness": 0.35}` 导出后**逐像素差 0**。

更深一层：`compose_frame` 只在 `fx_map` 非空时走分层路径，而**旧路径没有
任何滤镜逻辑** —— 所以只要 `proj["effects"]` 为空，滤镜永远不处理。

修法：
1. `_clip_filter_params(clip)` / `_clip_fx_applier` 两个辅助
2. `clip["filter"]` 也触发分层路径
3. bg / fig / main 三层都应用（顺序：clip 滤镜 → 时间轴 effects 覆盖）
4. `_bg_cache_key` 加滤镜签名（否则换滤镜会被旧缓存复用）

**踩到的坑**：源帧是 4 通道 RGBA，`_fx_chain` 只支持 3 通道，直接喂会抛
形状异常；第一版用 `contextlib.suppress` 吞掉 → 「代码看着对、画面没变」，
查了很久。改为显式拆 RGBA、异常走 `_frame_error_note`。

实测：无滤镜 140.00 → brightness 0.35 时 49.00（期望 220×0.35 的均值 49），
100% 像素变化。

---

### 三、滤镜按场景 / 角色拆分（新功能）

用户需求逐字：

> 「可以根据这个（《webgal电影感滤镜1.21》），更新当前滤镜，
>   可以分为场景滤镜和角色滤镜，场景滤镜只应用于背景 clip，
>   角色滤镜只应用于角色 clip」
>
> 「这些滤镜同样用拖动来对单个 clip 应用」
>
> 「另外滤镜也应当能在实时预览中表现出来」

原 `FILM_FILTERS` 是「成套」的（bg+fig 一起套），只能整场统一观感。
真实需求常常是只调一层：只给背景加暗角、只给某个角色加边缘光、
两个角色只调其中一个。

新增两个独立目录，参数**完全同源**（从同一份 docx 按层抽取）：

| 目录 | 条数 | 只应用于 |
|---|---|---|
| `SCENE_FILTERS` | 13 | 背景 clip（BG 轨 / `layout.cover`） |
| `ROLE_FILTERS` | 19 | 角色 clip（FIG 轨 / `puppet` 源） |

配套 `scene_by_name` / `role_by_name` / `catalog(kind)`。

**拖拽到单个 clip**：滤镜页卡片分两组，复用既有 `_TemplateCard` 的
`drag_payload` 机制。时间轴 `_apply_fx_to_clip` 新增两个分支并**严格校验
clip 类型**：

- 场景滤镜拖到角色 clip → 拒绝 + 提示「请拖到背景片段」
- 角色滤镜拖到背景 clip → 拒绝 + 提示「请拖到立绘片段」

不做「拖哪都套」的静默降级：滤镜改的是画面观感，悄悄生效/悄悄不生效
都会让人对着不对的画面找不到原因。

点击卡片仍保留「套到选中 clip 或整幕同类片段」行为（`_apply_layer_filter`）。

---

### 四、实时预览显示滤镜

原来 `render_frame` 写死 `fx=False`，注释理由是「滤镜 ~330ms/帧卡爆预览」。
实测那个数字是早期未优化实现的，现在（`_fx_chain` 取 6 次最小值）：

| 渲染尺寸 | 简单滤镜 | 典型滤镜 | 最重滤镜 |
|---|---|---|---|
| 1920×1080 | 19.8ms | 51.0ms | 44.1ms ← 确实卡 |
| 960×540 | 4.6ms | 12.2ms | 13.0ms |
| 640×360 | 1.3ms | 4.2ms | 4.5ms |

问题不是「滤镜太慢」而是「按 1080p 渲染太浪费」—— 预览控件只有几百
像素宽。

实现 `_render_preview_with_fx`：**把 `proj` 的 width/height 临时缩小**
（layout 是 0~1 相对坐标，构图不变）再合成。实测：

```
1920x1080  10.6ms  ->  960x540  5.5ms（1.93x）  ->  640x360  4.5ms（2.37x）
等价性：960x540 放大回 1080p 与直接 1080p 相比 mean diff 0.07，
        内容占比 42.2% 两边完全一致
```

取 ≤800 宽（1080p 工程约 0.417 倍 = 800x450），小工程不放大。
`_preview_needs_fx(t)` 每帧判定：本帧有 clip filter 或有 effects 才走
降尺寸路径，否则保持原路径（无滤镜工程零行为变化）。

**第一版写错了**：先按原尺寸 compose 再缩显示 —— 滤镜耗时发生在 compose
内部，一分没省，只是白多一次 resize。改为先缩 `proj` 尺寸才真加速。

---

### 五、补录 docx 里缺的配方

从《webgal电影感滤镜1.21》逐字补录 3 条：`黄昏重·室外` /
`黄昏重·室内` / `淡色黄昏变体`。

面光三条库里已有（未重复添加）。新增三条与旧的 `黄昏（重）·室外/室内`
**参数不同**，是两批配方，不是重复。

参数键无缺口 —— `_FILTER_KEYS` 已含 `bevelSoftness` / `bloomThreshold` 等。

---

### 六、新增/修掉的 bug

| # | bug | 后果 |
|---|---|---|
| 15 | 布局关键帧导出不生效（不传 t） | 大小/位置/旋转动画在成片里完全不动 |
| 16 | `clip["filter"]` 导出从不消费 | UI 套的滤镜导不出来（逐像素差 0） |
| 17 | 预览写死 `fx=False` | 实时预览看不到滤镜 |

> #15/#16 是同一类：**机制写好了、数据/UI 都有，但消费方没接上**。
> 特征完全一致 —— 不报错、帧数正确、画面里有东西，只是效果没发生。
> 排查思路：先确认「消费方是否真的读了这个字段」，再怀疑算法。

---

### 七、我这一轮踩的三个坑（给后人）

1. **去重按名字归一化会误删真数据**：把「黑暗（有灯光）」和
   「黑暗（无灯光）」当成重名删了一条 —— 名字去括号后相同，但参数
   完全不同（brightness 0.6/0.4、bevel 1/0.2）。改为**只按参数签名去重**。
   同类还有「黄昏（重）·室外」vs「黄昏重·室外」。

2. **`edit` 插入方法时别把「下一个方法的 def 行」当锚点**：曾用它当锚点
   插入新方法，结果原方法 `_sync_real_preview` 整段被替换掉，
   `render_frame` 抛 `AttributeError`。

3. **测锐度不能用 `INTER_AREA` 缩回**：它做区域平均，等于再模糊一次，
   往返自校准显示会吃掉 29% 锐度（`INTER_LANCZOS4` 只偏差 1.9%）。
   我第一次用 AREA 得出「锐化强度 1.05x 正好」，实际是 1.53x（过锐）。

---

### 八、测试

新增 3 个测试文件：

| 测试 | 覆盖 |
|---|---|
| `test_clip_kf_filter.py` | 布局关键帧采样与导出像素变化 + clip 滤镜生效（9 项） |
| `test_filter_layers.py` | 场景/角色目录参数同源 + 拖拽类型校验 + 预览（21 项） |

**回归基线：40/40 全绿，约 95 秒。**

---

### 九、文档

- DSH 联动表 §5.65 重写：新增「场景 vs 角色」一节（拖拽语义与类型校验）、
  「实时预览也会显示滤镜」一节（含实测数据）、19 条预设清单
  （标注三对「名字相近但不同」的条目，防止后人误删）
- 新增典型用法「两个角色只调其中一个」
- 记忆卡 bug 表补 #15~#17 + 三个教训
- §5 立绘与角色补「布局关键帧此前在成片里不生效」的说明

---

## v3.11.0（2026-12-14 凌晨）主题：**不透明度关键帧 + 时间轴交互补完 + 修掉五个静默 bug + 导出崩溃根治**

这一版有三条主线：

1. 「不透明度」做成完整功能（关键帧 / 淡入淡出 / 视觉标识 / 联动命令）
2. 时间轴上几处「看着能用其实没生效」的交互修实
3. **根治 export.run 导致整个程序消失的崩溃**（改默认渲染后端）

另外挖出并修掉五个**静默失效**的真 bug —— 共同特征是：不报错、数字看着正常、
只是结果不对。

---

### 一、不透明度：三层语义 + 时间轴圆点 + 联动命令

用户需求逐字：

> 「能否在clip中做一下关键帧alpha调整，参考剪映」
>
> 「关键帧在clip上没有表示，建议用空心小圆点标识。点击空心小圆点切换为
>   选中状态变为实心，可编辑该关键帧的属性」

**三层，优先级：关键帧(≥2帧) > 淡入淡出 > 静态值**

| 层 | 字段 | 说明 |
|---|---|---|
| 关键帧 | `clip["alpha_keyframes"]` | `[{"t": 毫秒, "v": 0~1}]`，段内线性插值 |
| 淡入淡出 | `clip["fade_in_ms"]` / `fade_out_ms` | 两端线性过渡 |
| 静态值 | `clip["alpha"]` | 整段恒定不透明度 |

**时间轴圆点**（剪映式）：

- **空心** = 该处有关键帧、未选中
- **实心 + 光晕** = 已选中，属性面板正在编辑这一帧
- 点圆点会**把播放头挪到该帧**（关键：面板滑块读的是「播放头处采样值」，
  不挪过去就会「点第 5 秒的点、改第 1 秒的值」）
- 圆点命中**优先于拖拽**，点它不会误移 clip
- 少于 2 帧不画圆点（与 `alpha_at` 语义一致：1 帧等于静态、不影响渲染）

**属性面板联动**：

```
不透明度 · 编辑关键帧          ← 标题变黄，与「整体不透明度」区分
━━━━━━━━━━━━━━━━━━━━  [100 %]
正在编辑关键帧 第 2/3 帧：5.00s = 100%（改滑块即改这一帧）
```

**联动命令**（AI 可调，3 条，命令表 81 → 84）：

| 命令 | 用途 |
|---|---|
| `alpha.get` | 读全状态，含 `effective_source`（真正生效的是哪一层） |
| `alpha.keyframe` | 增/改/删单个关键帧 |
| `alpha.set` | 批量：关键帧数组 / 静态值 / 淡入淡出 / 清空 |

防呆设计：
- 每个回包带 `effective_source` —— 避免「设了静态值但 clip 已有关键帧」的误判
- `alpha.set v` 会**主动清掉**关键帧和 fade（否则设了也不生效）
- 一次只能设一种，混给直接报错，不静默取一个

---

### 二、人物淡入淡出 + 特效卡片

用户需求：

> 「给人物clip做淡出特效和淡入特效，可以对单独clip应用而不是应用于所有clip…
>   拖动特效卡片到相应clip上应用特效」

- 8 张特效卡片（人物淡入/淡出 × 1s / 0.5s / 2s / 关），**拖到 clip 上**才生效
- 时间轴上画半透明白色三角标识
- 只在真正有 fade 字段时绘制，无 fade 的 clip 零开销

---

### 三、时间轴：单选中 / 多选中的视觉区分

用户需求：

> 「目前只有选中单个clip的白框标识，没有选中多个clip的标识，建议改进」

原实现把单选的白描边调成 `alpha=130`、宽度 1.2 当多选标识。实测**看不见**：

```
白 alpha=255 画在橙底(#c97b3d, L=139)上，理论对比 +106
但左边缘只有 1~2 物理像素宽，抗锯齿后实测峰值仅 144（对比 +5）
再乘 alpha 0.51 → 更淡
```

**结论：靠透明度区分同样粗细的线，这个思路不成立。** 改为**形态区分**：

| 状态 | 表现 |
|---|---|
| 主选中 | 白框 1.5px（保持原样） |
| **多选非主选中** | **蓝紫蒙层（25%）+ 2.4px 蓝紫粗边** |

选蓝紫是因为它与所有 clip 底色（橙/蓝/绿/紫）**色相**都不同，不依赖亮度差。

---

### 四、磁吸钳制：拖到前一个 clip 会贴住它的末尾

用户原话（**这是想要的行为，不是抱怨**）：

> 「拖动clip和前面clip重合时，会贴在前方clip的末尾，而不是拖动失败」

候选位置 = `raw` + 每个其它 clip 的「末尾」和「开头 − 本时长」，
过滤掉放不下和 < 0 的，取距 `raw` 最近的。

---

### 五、★ 根治 export.run 崩溃（本版最关键）

用户报：

> 「export.run 会让连接崩溃」「调用后主进程直接崩溃（连接被 reset，
>   Studio 进程消失）」

**用 Windows minidump 定位**（`%LOCALAPPDATA%\CrashDumps`）：

```
python.exe.7980.dmp  00:22:40  BREAKPOINT 0x80000003
python.exe.9436.dmp  00:21:37  BREAKPOINT 0x80000003
两者地址完全相同：Qt6WebEngineCore.dll + 0x492C1B3
```

同批还有两次 Qt6Gui / Qt6Quick 的 ACCESS_VIOLATION。

**崩溃在 Qt 原生层，不是 Python 异常** —— 所以「连接被 reset」而拿不到
任何错误回包，整个进程被带走。

`export.run` 走同进程渲染（`wb._start_export` → 主线程 L2D 预渲染 + 泵），
WebEngine 一崩就把 Studio 一起带走。

**修法：默认渲染后端从 twe 改成 node。**

node 后端不经 QtWebEngine（独立 `child_process` + headless-gl），
从根上避开这条崩溃路径，且实测比 TWE **快 2.68x**（画质 IoU 0.9990）。

保留回退：`set MUPPET_L2D_BACKEND=twe`。
未知值也回退到 node（回退到会崩的后端没有意义）。

**配套：把 node 后端依赖收进仓库。**

原先依赖在 `D:\scripts\temp\l2d_proto\` —— **不在 git、也不在打包范围**。
改默认后端后，打出去的包会找不到依赖。新增 `l2d_native/`：

```
l2d_native/python/node_l2d_renderer.py   46 KB
l2d_native/python/model_pool.py          17 KB
l2d_native/node/renderer.js              62 KB
l2d_native/node/animator.js              50 KB
l2d_native/node/state_controller.js      14 KB
l2d_native/node/node_modules/          10 MB（146 文件）
```

**从 191.8 MB 裁剪到 10.06 MB（省 95%）**，依据：

- 删 `gl/angle`（编译期头文件 12.4 MB）、`gl/build` 里的
  `.pdb/.lib/.exp/obj`（含 8.5 MB 调试符号）、`.pnpm`（symlink 展开后不需要）
- **必须保留** `gl/src/javascript`（144 KB JS 胶水层）——
  删了 `require('gl')` 直接报 `Cannot find module
  './src/javascript/node-index'`
- pnpm 的 `node_modules` 顶层是 **symlink**，直接 zip 会断链；
  用 robocopy 解引用复制，再按 require 报错自动补 4 个传递依赖
  （bit-twiddle / glsl-tokenizer / bindings / file-uri-to-path）

**验证**：端到端渲染 `(1080,1920,4)`、alpha>8 = 319498、0.45s；
`require('gl')` / `require('./renderer.js')` 均 OK；
打包后 exe 里 13 个关键文件全在（`l2d_native` 170 条目 8.97 MB）。

---

### 六、修掉的五个静默 bug

| # | bug | 后果 |
|---|---|---|
| 1 | **静态不透明度 `clip["alpha"]` 从来没被消费** | `alpha_at` 里根本没有这个分支。实测设 `alpha=0.0`，合成画面亮度仍是 200.00 —— 拖滑块到 50%（不建关键帧）**预览和导出都看不到任何变化** |
| 2 | **`sanitize_project` 的 clip id 去重从未生效** | `seen_ids` 实为**轨道 id** 集合，clip id 从没加进去。重名时原样保留；与轨道 id 撞名时被**清成空串**（更糟，无法按 id 定位） |
| 3 | **`crop_png_bytes` 缩略图不是精确 3:4** | 每步 `int(round())` 漂 ±1~3px。实测 360x481（`1440 != 1443`），卡片画幅不齐 |
| 4 | **多选标识不可见** | 见第三节 |
| 5 | **`ModelPool` 缺 `render()` 接口** | 默认后端切 node 后，`shared_renderer()` 返回 ModelPool，而它只有 `render_animated`（返回元组）。三处调用方全部 AttributeError，被 `except` 静默吞掉 —— 表现为「缩略图生成返回 False，但 `_thumb.png` 还在（旧文件）」 |

修法摘要：

1. `alpha_at` 在 fade 未生效时返回 `_static_alpha(clip)`；`alpha_enabled` 也认静态值。
   **坑中坑**：第一版写成 `clip.get("alpha") or 1.0`，`0.0` 是 falsy 被当成「没设」→
   alpha=0 无效。必须显式判 `None`。
2. 轨道 id / clip id 分两个集合；缺失或重复时按 `c<最小可用编号>` 重排；
   v2 由调用方传**跨幕共享**集合。
3. 末尾强制取 `k = max(ceil(w/tw), ceil(h/th))` → `(tw*k, th*k)`，
   只补透明边、不拉伸内容。扫描 1116 个尺寸 100% 精确。
4. 多选改为蓝紫蒙层 + 粗边。
5. 在 `ModelPool` 上加 `render(state, timeout)`，内部转
   `render_animated(k=0, dt_ms=默认)`，语义对齐 `L2DRenderer.render`。

---

### 七、导出系统的三个数据安全问题（用户实测报的）

用户原话：

> 「export.parallel 会重置整个 _segments 目录。我用它补导段 5（只导 480~600s），
>   结果第七章已完成的 5 段（约 136 MB）全部被清掉，manifest 的 out_path
>   被改写成新任务路径。」
>
> 「export.resume 拒绝区间导出的段。manifest 里 range_sig = "0:+18121"…
>   但 proj_hash 与 current_hash 相同，数据其实完全有效。
>   区间导出的段不该被判定为不可续传。」

**① `export.parallel` 清空整个 `_segments` → 改为归档**

原来配置变更时直接 `os.remove(part*.mp4)` + 删 manifest。
现在挪到 `_segments/_archive_<时间戳>_<原因>/` 并打印路径。
**归档失败则中止导出**，绝不静默删数据。

**② `render_sig` 不含后端 → 加上**

切后端重跑同一区间会被判「配置一致」→ 复用旧段。
实测 node 与 twe 出图**不同**（同段 6 帧比对 mean=21.8、37.8% 像素有差异），
复用等于混后端。`render_sig` 追加 `|b<backend>`（空值不加，兼容老 manifest）。

**③ `export.resume` 拒绝区间段 → 区分「不能用」和「数据坏了」**

用户说得对：那些段**数据完全有效**，只是不能当全片用。
现在：`range_sig` 是 `"0:+N"` 且 N 等于全片帧数 → 等价全片，**放行**；
否则仍拒绝，但提示改成「有效数据，未损坏，只能用于同一区间续传」
并给出两条可行路径。

---

### 八、背景轨 alpha 的预览/导出不对称

alpha 原来只在 `elif is_fig` 分支注入，**cover（背景）轨调不透明度时预览看得见、
导出完全丢失**。且 `_bg_cache_key` 不含 alpha → 淡入过程复用第一帧半透明层。

修后两侧逐位一致：

```
alpha   0.000  0.167  0.333  0.500  0.667  0.833  1.000
导出     0.0    33.0   67.0  100.0  133.0  166.0  200.0
预览     0.0    33.0   67.0  100.0  133.0  166.0  200.0   ← 差 0.000
```

---

### 九、测试：29 → 38 条，全部带反证

| 测试 | 覆盖 |
|---|---|
| `test_alpha_kf_dots` | 圆点几何/命中/点击选中/不误拖（真发 QMouseEvent） |
| `test_alpha_kf_panel` | 属性面板定位到那一帧 |
| `test_alpha_kf_visual` | 空心 vs 实心的像素级验证 |
| `test_alpha_commands` | `alpha.*` 三层优先级 / 互斥校验 / 6 种边界拒绝 |
| `test_drag_clamp` | 磁吸钳制 6 个场景 + id 重名回归 |
| `test_multiselect_mark` | 按 RGB 断言白框 vs 蓝紫蒙层 |
| `test_bg_alpha` | 背景轨 alpha 两条路径逐位一致 |
| `test_project_ids` | 扫 8 个真实工程 + `sanitize` 脏 id 重排 |
| `test_real_project` | 真实工程 fx=True/False 合成 |

**回归基线：38/38 全绿，约 60~70 秒**
（`D:\scripts\temp\l2d_alphakf\run_tests.bat`）。

新增测试都做了**反证**：把实现换回修复前，测试必须失败。例如 id 去重：

```
① 当前代码          → 3 项全 PASS
② 换回修复前实现    → 3 项全 FAIL  ['c1','c1'] / ['',''] / ['']
```

---

### 十、文档与工具链

- **DSH 联动命令参考**：新增 §5.4 不透明度（`alpha.*`），并修正 4 处
  **照文档调用会失败**的旧错误：`jump.remove`（写 `t` 实为 `index`）、
  `var.set`（写 `value` 实为 `default`）、`figure.move`/`figure.remove`
  （写 `id` 实为 `clip_id`）、`motion.*`（写 `who`/`id` 实为 `clip_id`）。
  其中 `var.set` 最危险：返回 `ok=true` 但值没生效。
- **AI 审查记忆卡**：核心行数 28885 → 31874，补 bug #10~#14，
  补三条验证方法论教训。
- **回归脚手架**：踩到两个坑并写进文档 ——
  ① `os._exit(0)` 在 Windows 上仍走 `ExitProcess` → QtWebEngine 死锁，
     必须 `TerminateProcess`
  ② 用管道收测试输出会被 QtWebEngine 孙进程继承句柄 → 永不 EOF → 卡死 656 秒

---

### 十一、给后续会话的提醒

这一版修的 6 个 bug（含磁吸、含 ModelPool 接口）有共同模式：
**不报错、数字正常、结果不对**。排查时优先怀疑「某处 `alpha`/`id`/`has_xxx`
判断漏了一个分支」，或「接口名对但后端换了」。

记忆卡新增三条方法论：

1. **判断配色可见性要按色相，不能只用亮度**，也不能用「离底色最远」挑像素 ——
   深色描边与橙底的曼哈顿距离可能比目标色还大，会永远挑到错的。
2. **小样本测吞吐会被固定开销污染**：6 帧测 ESRGAN 得到 0.316 秒/帧，
   而 100 帧实测 0.081 秒/帧（差 3.9 倍），差额是 1.5 秒的进程启动与模型加载。
3. **进程「消失」要去看 CrashDumps 的 minidump**，别在 Python 层找异常 ——
   Qt 原生层的 BREAKPOINT / ACCESS_VIOLATION 不会以 Python 异常的形式出现。

---

## v3.10.3（2026-12-10 深夜）主题：**批量导出** + 多进程结论翻转 + 五项可靠性修复

这一版把「导出系统」从「能跑」推进到「连续导出/断点续传/批量都可靠」。
用户原话：「先把导出系统的可靠性做扎实，再继续追求速度。」

---

### 一、欢迎页批量导出（新功能）

用户需求：

> 「在欢迎页右下角做一个批量导出功能，具体实现为点击按钮后，对保存的
>   工程进行勾选，勾选完成后进行导出设置，设置完成后进行排队导出，
>   先导出总时长短的」

三步：

1. **勾选** —— 工程列表带名字/总时长/帧数/体积，按**时长升序**排好，
   全选/全不选/反选，底部显示「已选 N 个 · 合计 X」
2. **设置** —— 分辨率/帧率/线程/编码/动画/音轨，默认值从联动表读
3. **排队** —— 按序 `load_dir` → `_start_export` → 等完成 → 下一个

输出路径默认 `<工程目录>/<工程名>.mp4`，重名自动加 `_2` `_3`。
也可选「统一输出到一个目录」。

**为什么先导短的**：短工程先完成，用户更早拿到可用产物；长工程放最后，
中途出问题只损失最后一个。与 OS 调度里 SJF 同理。

---

### 二、多进程结论翻转：0.67x → **1.91x**

上一版写的「多进程负收益 0.67x」**是错的**，本版纠正。

**根因**：三轮基准全用 `segment_sec=60` 配 55 秒区间，而
`plan_segments(1650, 1800)` **只切出 1 段** —— 测的是
「1 个进程渲染 + 3 个起来就退出」，根本没测到并行。

**修法**：新增 `fit_segment_frames(total, seg, parallel)`，
只在「会导致段数 < parallel」时才缩段长。

**重测**（2 轮随机，产物全部校验通过）：

```
配置                 中位       fps      加速     范围
单进程 4 线程       316.0s    5.22    1.00x   285.6~346.3
2 进程             268.9s    6.14    1.17x   248.7~289.2
4 进程             165.6s    9.96    1.91x   147.3~184.0
4 进程 × 8 段       178.2s    9.26    1.77x   167.0~189.4
```

**新发现：段数不是越多越好。**

- 段数 = 进程数 最佳（1.91x）
- 段数 > 进程数 反而慢（8 段 1.77x）：要跑 2 轮调度，
  每轮都付「子进程冷启动 + loadModel + 合并」，实测多花 12.6 秒
- 段数 < 进程数 = 有进程闲置（2 进程 1.17x）

---

### 三、两项零风险优化（-20.2%，产物哈希一致）

#### ① seek + 抓图合并成一次 JS 往返

`_cmd(seek)` 和 `_grab_ready(roi)` 各自是一次 `page.runJavaScript`
（`_cmd` 内部就是 `_js` 的包装）。页面侧新增
`window.__muppetSeekAndGrab`，一次调用里做 seek + 条件满足时顺手抓图。

**只在安全时合并**：

| steps | reached | 能否同趟抓 |
|---|---|---|
| 0 | true | **不能** —— 一步没走时 render 出的是空画布 |
| >0 | true | **能** |
| >0 | false | 不能 |

实测：60 帧导出 10.0s → 8.3s，产物哈希完全一致。

#### ② placeholder 逐 clip 缓存

`placeholder_note` 只对**告警**去重，而喂给它的
`_looks_like_placeholder(img)` 每帧都在跑（实测 3.69 ms/次，
双人同框 7.38 ms/帧）。

加 `_PH_OK_CLIPS`：某 clip 确认「不是占位卡」后，后续帧跳过全图扫描。
命令成本从 1.52 ms 降到 0.00019 ms。

---

### 四、五项可靠性修复（GPT 三次审查逐轮指出）

#### P1-A：锁在 atexit 才释放

初版把 `acquire_lock` 写在 `run_parallel` 主体里、释放只靠
`atexit.register()` —— 理由是「6 个 return 出口，逐个加 finally 容易漏」。

**那是偷懒，引入了真 bug**：同一应用连续导两次到同一目录时，
第二次被拒（报「另一个导出任务正在使用这个分段目录（PID = 自己）」）。
批量导出会立刻踩到。

修法：主体改名 `_run_parallel_impl`，外面包一层 `run_parallel`，
一处 `try/finally` 释放。

#### P1-B：抢锁的 TOCTOU 竞态

旧代码 `os.remove(lp)` 后 `os.open(O_CREAT|O_EXCL)` ——
`O_EXCL` 只保证「创建」原子，**不保证「删了再建」整体原子**。
两个进程同时发现锁持有者已死时，B 的 remove 会删掉 A 刚建的新锁。

修法：不 remove，改成 `os.replace(lp, ".stale.<pid>")`（NTFS 原子）。

#### P1-C：manifest 缺渲染配置指纹

只有 `proj_hash` + `range_sig` + `fps`，**没有 scale / animate / codec**。
于是先导 1080p、再导 720p 到同一目录会复用 1080p 的段。

修法：新增 `render_sig(scale, animate, codec, fps)` → `"s0.6667|a0|f30.0000"`。

#### P2-A：cancel() 不等线程退出

`cancel()` 只置标志 + abort 泵就立刻上报「结束」。线程还要几帧时间收尾，
这期间用户可能再点导出（两个撞同一目录），程序退出还会
`QThread: Destroyed while running`。

修法：`_wait_worker_stop()` 每 50ms 让出事件循环，最多等 8 秒。
实测 `cancel()` 耗时 1.82 秒。

#### P2-B：产物校验只看「文件非空」

崩溃/取消时写出的 mp4 **没有 moov atom**（实测 32.69 MB 的文件
`cv2.VideoCapture` 报 `moov atom not found`），播放器打不开却被报成「成功」。

修法：`_verify_media()` 真打开、读帧数、读首帧。

---

### 五、BGM 过渡可拖到单个 clip（修用户报的 bug）

用户报：「应用 bgm 过渡会将所有 bgm 都应用」→ 改为
「使过渡卡片能够拖动，拖动到 clip 上应用于这个 clip」。

**根因**：`proj["bgm_fade"]` 是**工程级**，设一次所有 BGM 曲目都吃它。
4话实测 6 段 BGM 分属 3 首不同曲子（04_Nobiri_2 / 13_Shittori_2 /
08_Sad_2），全被加同一个淡入。

而导出侧 `_fade_of` 的取值链**早就支持三级**（clip → track → proj），
只是**没有任何 UI 往 clip 级写**。

**修法**：`_TemplateCard` 加 `drag_payload` + MIME
`application/x-muppet-fx`；`ClipTimelinePanel` 加 `setAcceptDrops(True)`
+ 拖放事件，落点用已有的 `clip_at_point()`。

- **拖**卡片到某个 clip → 只作用于那一段
- **点**「应用」→ 老的工程级行为（作用于全部）

---

### 六、验证汇总

| 项 | 方法 | 结果 |
|---|---|---|
| 多进程 1.91x | `bench_parallel_v3.py` 2 轮随机 | 产物校验全过 |
| seekAndGrab | `verify_sag_export.py` 前后对比 | 哈希一致，-20.2% |
| 三个 P1 | `verify_p1_fixes.py` | 3/3 |
| 两个 P2 | `verify_p2_fixes.py` | 7/7 |
| 批量导出 | `test_batch_full.py` | 12/12 |
| 拖放 | `verify_dragdrop.py` | 4/4 |
| 回归 | `tests\*.py` 逐个 | **27/27** |

---

### 七、一条通用的教训（写进记忆卡）

这一轮五个 P1/P2 全是**新加的保护机制本身没被充分审视**：

- 锁定得太久（atexit）
- 抢锁逻辑想当然（remove + O_EXCL 不是原子的）
- 指纹漏了关键维度（只想到「工程变了」「区间变了」）
- 取消不等收尾
- 成功判定只看文件大小

加锁/校验这类基础设施，以后要专门问三句：
1. 谁释放、什么时候释放、异常时呢？
2. 我的「原子」假设真的原子吗？
3. 这个指纹/校验覆盖了所有会影响结论的输入吗？

---

## v3.10.1（2026-12-09 深夜）主题：**export.parallel 补时间段参数** + 文档校正

### 一、export.parallel 现在支持只导一段

export.run 早就支持 
`from_sec` / `to_sec`，但 **export.parallel 完全没收** ——
于是「只导 55 秒区间 + 4 进程加速」这个组合根本用不上，
调用方只能退回单进程慢慢导。

补了三处：
  · 解析 from_sec / to_sec（与 export.run 同口径，缺一忽略）
  · 传给 run_parallel(time_range=...)
  · **total / nparts 按实际区间算** —— 原来按全片，配区间时进度条分母、
    段数全错（显示「1/40 段」实际只导 2 段）

实测（4话 230~232.5s，parallel=2）：产物 75 帧 = 2.50 秒，正好是区间长度。
（修复前同样的调用会导全片 511 秒。）

返回 `data` 补 `time_range` / `frames_total` / `frames_full`。
rames_total / 
rames_full，文案也带区间。

### 二、文档：export.parallel 的「不要用」结论过时了

老文档写着「实测结论：不要用这个命令」「2 进程 1.09x = 没有加速」。

那组数据只测了 **2 进程**。今天重测（55 秒区间，双人同框 + 字幕 + 滤镜，1080p，
含 v3.9.0 滤镜 bbox / v3.9.9 贴图快路径 / v3.10.0 流复制合并）：

    单进程 workers=4    289.3s    5.70 fps   1.00x
    2 进程 × 4 线程     265.3s    6.22 fps   1.09x
    4 进程 × 4 线程     132.1s   12.49 fps   2.19x   <- 推荐

**2 进程确实没收益（与老数据一致），但 4 进程有 2.19x。**
原因是段长与进程数不匹配：32270 帧切 5 段只用 2 进程 = 大量时间在串行。

文档改动：
  · 警示框改为「✅ 4 进程 2.19x，2 进程几乎没有」
  · 保留早期四个错误测法的对照表（那些教训仍成立），
    但更正「1.09x 是唯一真实值」的说法
  · 补第 4 条已知缺陷：分段边界画质差异（PSNR 28.4 dB，
    是 H.264 GOP 结构决定的固有代价，不是 bug）
  · 「该用什么」拆两种场景：逐位复现用 export.run，
    要速度用 export.parallel + parallel=4 + segment_sec=60
  · 删掉过时尾注（「单进程 3.0~4.2 fps / 113 分钟」，现实测 5.70 fps）
  · 顺手去掉文档里重复的两张参数表

## v3.10.0（2026-12-09 晚间）主题：**贴图合成提速 20%** + 三个正确性 bug

本节承接 v3.9.0 的导出提速。v3.9.0 把滤镜从整张画布裁到 bbox（10.12 倍），
这一节继续往下挖，找到并修掉了贴图合成的浪费；同时修了三个会直接影响
成片正确性的 bug。

### 一、贴图合成提速 20%（_paste_over 快路径 + 四舍五入）

实测（4话 单立绘，1080p）：

    compose_frame（每帧合成）   256.89 -> 205.31 ms   **-20.1%**
    _paste_over（贴图累积）      43.93 ->   7.94 ms   **-81.9%**
    单次 _paste_over             21.97 ->   3.97 ms   （5.5 倍）

两个独立的原因：

**① dst 全透明时，整个 float 合成是白算的**

立绘层每帧新建（全透明），多个立绘又互不重叠，所以贴图时底层 alpha
**100% 全是 0**（实测 4话 230s 区间 60 帧、120 次调用，无一例外）。

da == 0 时公式直接退化：

    sr = (sub*sa + dst*0*(1-sa)) / (sa + 0*(1-sa)) = sub
    oa = sa

也就是说「合成」等于「直接拷贝」。原来那套 13 步 float 运算全白做。

注意一个坑：sa == 0 的像素，原实现给的是 **0**（0/1e-3 = 0），不是
sub_rgb。所以不能整块 copy，必须 where 掩码处理，否则会在这类像素上
产生 -255 级差异。

**② astype 是截断，不是四舍五入**

穷举 alpha 1~255 × rgb 抽样（9435 个组合）：

    astype(uint8)   534 个偏低 1 级（5.7%）   例：alpha=3 rgb=217 -> 216
    np.rint         0 个差异（534/534 全部修正）

原因是 float 结果常算出 216.9999 这类值，截断就掉一格。
现在是四舍五入，更接近数学正确值 —— **历史产物会有极细微差别**（更准）。

验证：810 个 (alpha, rgb) 组合的快路径等价性零异常；回归 26/26。

### 二、修了一个会让「同一工程导两次画面不同」的 bug

stage_preview.html 里切动作时写的是：

    s.model.motion(g, undefined, FORCE)

第二个参数是**动作索引**，传 undefined 时 pixi-live2d-display 内部走
startRandomMotion(group) —— **每次进程启动从该组里随机挑一个动作文件**。

实测命中：tsugumi/idle 2 个动作、tsugumi/nf 5 个动作
（anon 的 664 个动作组全部只有 1 个，不受影响）。

后果（实测同一区间单独导两次）：

    修复前：0 / 150 帧相同
    修复后：150 / 150 帧相同

这同时是分段拼接不一致的根因之一 —— 每段随机挑动作，段与段天然不同。

修法：固定传 0（取该组第一个动作）。组的顺序来自 model.json，跨进程稳定。
> 这改变了多动作组的呈现（原来随机）。随机本来就不可复现，固定是唯一选择。

### 三、修了「非跟工程分辨率导出全是 0 字节」的 bug

多进程导出时，子进程用**缩放后的尺寸**建 canvas，但 compose_frame
往里贴的是**原始尺寸**图层：

    ValueError: could not broadcast input array from shape (1080,1920,3)
                                            into shape (540,960,3)

实测 scale=0.5 时第一帧就崩，产物 0 字节。**也就是 720p / 540p / 480p
这三个档位的多进程导出全部是坏的**，只有「跟工程」能用。

修法：canvas 用工程原始尺寸接合成结果，再由既有的 resize 收缩到目标尺寸。
实测修复后 scale 1.0 / 0.75 / 0.5 / 0.25 四档全部通过（尺寸、帧数、fps、
首帧非黑、中间帧有运动、末帧可读，每档 6 项）。

### 四、合并分段改用流复制：快几百倍

原来合并各段是「逐段读帧 -> 写一个新 mp4」，等于**二次编码**。
注释给的理由是「本机 ffmpeg 没有视频编解码器，不能用 concat/copy 拼接」——
**这条已经过时了**。实测本机 ffmpeg 15.9.0 有 concat demuxer、
490 个解码器、185 个编码器。

改用 
fmpeg -f concat -c copy（纯流复制）：

    实测两份 157.8 KB / 60 帧的段 -> 314.1 KB / 120 帧（比值 0.995）
    Stream mapping: copy / copy
    speed=560x

300 秒的片子，合并从约 2 分钟降到约 16 秒。
保留回退：段编码参数不一致（某些段 avc1、某些 mp4v）时自动回退逐帧重编码，
并校验帧数，不符也回退。

### 五、导出对话框：多进程画质提示

多进程导出会在分段边界处重新编码（每段独立 H.264，段头是 I 帧），
画质与单片导出有极细微差异（实测 PSNR 28.4 dB）。

原来没有提示。现在在「并行进程」下方加一行，**只在进程数 > 1 时显示**：
「多进程会在分段边界处重新编码…要逐位复现请选 1 进程」。

顺便说明：这个差异**不是 bug**，是 H.264 的 GOP 结构决定的 ——
整片的段头帧是 P 帧（参考前一帧），分段时变成 I 帧（帧内编码）。
任何「分段编码再拼接」的方案都躲不掉。

### 六、修了一个 numpy truth value 崩溃


ender_animated 的老缓存页 fallback 路径：

    box = self._autocrop_box(full, margin=ROI_MARGIN) if full else None


ull 是 numpy 数组，if full 抛 ValueError: truth value is ambiguous。
改成 
ull is not None。这条路径只在页面缺 model_box 函数时走到，平时不暴露。

### 七、导出性能诊断：新增可选埋点（默认关闭）

新增 export_profiler.py，可用环境变量开启：

    set MUPPET_EXPORT_PROFILE=1
    set MUPPET_EXPORT_PROFILE=D:\path\profile.jsonl

每 300 帧输出一行 JSONL，含 avg/p50/p95/max + RSS + USS。统计项：

    pump.wait / pump.serve / pump.qdepth     渲染泵队列
    render.seek / render.grab                抓图链路分项
    render.src_fig / render.src_bg           源取帧（含 L2D 等待）
    compose.fig.exec / .queue / .wait_both   贴图+滤镜（含排队）
    compose.sub / compose.bg                 字幕 / 背景
    frame.wait / enc.wait                    编码等待
    fig.tmp_alloc / vsrc.*                   _tmp 分配 / VideoSource 统计
    seek.*（8 项）                            seek 重试诊断

默认关闭时零开销（一次 bool 判断），实测输出与关闭态逐位相同。

### 八、这一轮查清但**没有改**的地方

诚实记录，避免以后重复劳动：

**① _tmp 局部化 —— 零收益**

_fig_pass 里每帧分配 
p.zeros((1080,1920,4))（7.91 MB），
看起来像浪费。实测：

    np.zeros（分配+清零）    0.01 ms     <- 借操作系统零页，几乎免费
    复用 buffer + fill(0)   0.17 ms     <- 反而更慢（真要写 8 MB）

占每帧 256 ms 的 0.008%。**不做。**

**② 抓图链路 —— 找到瓶颈但改不动**

抓图 19.22 ms/次，其中 _js 往返 17.33 ms（90.2%），解码只 1.61 ms（8.4%）。
再拆：页面内 toDataURL 6.11 ms，**空 JS 往返就要 10.56 ms**。

根因是 _pump_until 的 processEvents(5ms) + 	ime.sleep(5ms) 双重等待。

试着改成 slice=1 并去掉重复 sleep：

    微基准（单次 JS 往返）    17.16 -> 10.22 ms（-40%）
    完整导出（75 帧，多轮）   18.25 -> 17.55 s（只快 4%）
    但只去掉 sleep 不改 slice  18.25 -> 31.80 s（**慢 25%**）

	time.sleep 是**让出 CPU 给 WebEngine 渲染线程**的必要手段。
slice=5 时如果去掉，WebEngine 会被 Python 轮询饿死。

4% 收益换时序敏感循环被改，不值。已回滚，并把实测数据写进
_pump_until 的 docstring，标注「不要动这里的 sleep」。

**③ 预渲染缓存 —— 结论是收益有限**

用户提议「预存闲置无口型状态的循环动画，导出时复用」。测量结果很诱人：

    4话：立绘在场 99.4%，其中**无口型占 97.7%**
        实际用到 (动作, 表情) 组合只有 25 种

但做了编码前 RGB 哈希对比后发现**不可行**：

    同一 k + 同一动作 + 同一表情，在不同物理历史下画面不同
    连 ROI 尺寸都不一样（779x508 vs 773x494）

因为 Live2D 的呼吸/眨眼/发丝物理是**状态累积**的，而 ROI 是
「k=0 定框、整段沿用」。整片的 k=0 在片头，分段的 k=0 在段起点。

所以缓存键必须是「动作+表情+k+物理状态」，而物理状态无法枚举。
段内又每个 k 只出现一次，没有复用机会。

**结论：预渲染缓存不值得做。**

### 九、验证

    · 导出画面：120 帧 / 1920x1080 / 首帧均值 130.2 / 色彩数 108557
    · scale 矩阵：1.0 / 0.75 / 0.5 / 0.25 全部 PASS（每档 6 项）
    · 确定性：同一区间导两次 150/150 帧相同
    · 快路径等价性：810 个 (alpha, rgb) 组合零异常
    · 回归测试：26/26
    · 埋点关闭：零开销，输出与关闭态逐位相同

## v3.9.0（2026-12-09 凌晨）主题：**导出提速 3.5 倍**（滤镜从整张画布裁到 bbox）

用户明确需求：「目前主要需求是加快导出视频的速度」。

这一版不做新功能，**只做提速**。还是从一个反直觉的实测开始的。

### 一、先量，别猜：瓶颈根本不在 L2D

一开始大家（包括我和外部审查）都在怀疑 L2D 渲染、PNG 抓图、编码。
实测把 compose_frame 拆开（4话 单立绘）：

```
compose 331.3 ms/帧
  ├─ 字幕 + 滤镜（默认）  331.3 ms
  ├─ 关字幕              307.6 ms   -> 字幕只占 23.8 ms (7%)
  ├─ 关滤镜               57.5 ms   -> **滤镜占 273.8 ms (83%)**
  └─ 两者都关             51.8 ms
```

cProfile 佐证（30 帧累计）：

```
_fx_bevel       3.218 s  = 107 ms/帧   <- 最大头
_fx_bloom       0.387 s  =  13 ms/帧
_fx_color       0.352 s  =  12 ms/帧
```

而 **L2D 渲染只占 34 ms（10%）**，**编码 X264 只有 2.2 ms/帧**。

所以「导出慢」既不是 L2D、也不是编码、更不是网络和磁盘 —— 是滤镜。

### 二、根因：滤镜在 88% 的空白透明区域上白算

参数来源追查（这一步很关键，因为它推翻了我最初的猜测）：

- 工程 `clip.filter` 字段：**0 个**（不是用户设的）
- 实际参数来自**剧本里每句都带的 setTransform**：
  ```
  bevel=0.3  bevelThickness=7  bevelRotation=45
  bloom=0.07 brightness=0.96 contrast=1.02 saturation=0.98 ...
  ```
- 因为 `bevel`/`bevelThickness` 都非 0，`_fx_bevel` 的早退判断
  （`if la <= 1e-4 and th <= 1e-4: return`）不生效

而 `_fig_pass` 原来的写法是：

```python
_tmp = np.zeros((H, W, 4), np.uint8)      # 1920x1080 全画布
_paste_rgba(_tmp, img, lay, static=st)
_fx_chain_rgba(_tmp, _one_fx, ctx)        # 对整张 1920x1080 跑滤镜
```

实测立绘 bbox 只有 **370x690 = 画布 12.3% 面积**。
Sobel + GaussianBlur + 多级 bloom 全在剩下 87.7% 的透明空白上白跑。

### 三、第一刀：滤镜只算 bbox（2.8 倍）

先贴到全画布（保持既有坐标语义不变），算出 alpha bbox，
只把该区域切出来过滤镜，再按 alpha-over 叠回。padding 取 12px
（Sobel ksize=3 的 1px 邻域 + GaussianBlur 支撑半径实测需 8px）。

实测（同进程同输入，逐像素）：

```
bbox 390,408 ~ 1080,778  (370x690)
RGB   均值 0.000402  最大 1
Alpha 均值 0       最大 0
RGB 完全相同的像素: 99.8935%
bbox 外最大差异:    0            <- 完全等价

滤镜单步：238.9 ms -> 23.6 ms   **10.12 倍**
真实完整导出：331.3 -> 101/76 ms
```

最大差 1/255 是 8bit 量化边界（cv2 卷积在不同尺寸上浮点累加顺序不同），
肉眼不可见。

### 四、第二刀：_fx_bevel 叠色减少临时数组（再 1.4 倍）

逐步骤计时（370x690）：

```
_fx_bevel 整体            18.74 ms
  ④b 逐通道叠色           7.76 ms  (70%)  ★
  ② dot 计算              0.97 ms  (9%)
  ④c np.clip rgb          0.83 ms  (7%)
```

原写法：

```python
rgb += light[..., None] * np.array([lr, lg, lb], np.float32) * 255.0 * strength
```

`light[...,None]` 是 (H,W,1)，乘 (3,) 会**广播出 (H,W,3) 的大临时数组**。

改成逐项原地乘（`_tmp3 = light*coef; _tmp3 *= 255; _tmp3 *= strength`）。

**这里踩了一个坑值得记下来**：第一版我为了省临时量写成

```python
base = light * (255.0 * strength)
rgb[..., c] += base * coef[c]
```

数学上等价，但 **float32 下 `(a*b)*c != a*(b*c)`**，实测最大偏差 **64 级**。
改回逐项原地乘法后偏差归零。

### 五、关于「验证等价」这件事的教训

我第一版验证用手写对照函数，报出「最大差 64」，差点以为改动有问题。
实际是**对照函数本身错了**（`_fx_num` 的默认值逻辑与原版不同）。

正确做法：用 `git show HEAD:video_export.py` 取出**真正的原版**源码，
在独立命名空间 exec 后与新实现跑同一张图逐像素比：

```
旧 vs 新: RGB 均值 0.00000000  最大 0 | alpha 最大 0
完全相同像素: 100.000000%
```

**验证代码本身也需要被验证。**

### 六、字幕：查过了，没有优化空间（不动）

用户要求连字幕一起优化。实测：

```
含字幕 26.8 ms / 不含字幕 23.0 ms  -> 字幕只占 3.8 ms
另一区间实测只占 0.5 ms
```

因为代码里已有多级缓存且全部命中：

```
_SUB_LAYOUT_CACHE  排版
_SUB_TEXT_CACHE    整句图层 / 名字图层
_sub_typing_cache  打字机增量带
_FONT_CACHE        字体
```

剩余是 PIL `ImageDraw.text` 的光栅化本身，属于必要成本。

### 七、顺带查实的三件事（写下来免得以后重复查）

**① 逐帧抓图不走 scheme handler**

给 `_SchemeHandler` 加了生命周期日志（9 类事件 + 线程身份）后实测：
真实导出 3 秒 90 帧，**scheme 请求数 = 0**。
`muppet://` 只在页面加载阶段请求静态资源。

这修正了之前的一个推断：死锁栈里出现的 `_on_request` 是页面生命周期里的
残留/异步请求，**不是每帧抓图的必经路径**。

**② `_spin_qt` 无法跨线程驱动主线程 QTimer**

实测两种场景：

```
S1 主线程正常转事件循环:  served +20  beats +186   泵正常
S2 主线程完全不转:        served +0   beats +0     3 秒后判 starved
```

说明工作线程里开的 `QEventLoop` 只转它自己那个线程的循环，
**不会让主线程的 QTimer 触发**。所以 GUI 路径上 `_spin_qt` 对渲染无效，
只起「不空转」作用；子进程路径（request 在主线程）里它才有效。

**这就是同一段代码要服务两种相反拓扑的根源，也是不能简单删掉它的原因
（会退回旧的泵饿死 bug）。**

**③ `_FIG_FX_CACHE` 在动画模式下恒不命中**

`fkey` 里含 `id(img)`，而 L2D 每帧产出新数组，id 必变；
且条件 `all(st ...)` 要求立绘是定格源，动画模式 `st=False` 直接 `fkey=None`。
所以这个缓存只对「定格导出」有效，对逐帧动画无效（不是 bug，是设计边界）。

### 八、累计效果

```
起始              331 ms/帧
bbox 裁剪后       101 / 76 ms
bevel 优化后       93 / 63 ms

13 分钟的片子：约 72 分钟 -> 约 20 分钟（3.5 倍）
```

### 九、顺手修的两个 bug（剧本创作报的）

**① `project.save` 传 path 崩**

```
remote_control.py:2644   wb.save_as(str(args["path"]))
video_workbench.py:2432  def save_as(self):        <- 不收参
-> TypeError: save_as() takes 1 positional argument but 2 were given
```

改成 `save_as(self, path=None)`：给了路径就用（不弹对话框），没给才弹。
另外换目录后必须重置 `_loaded_mtime = 0`，否则会拿上一个工程的 mtime
去比新目录，误判为「外部修改」而拒绝保存。

**② 返回值不反映实际落盘位置（静默风险）**

原来只回 `{'dir': wb.proj_dir}`。现在回
`{'dir', 'file', 'existed', 'size'}`，`file` 是绝对路径，调用方可直接校验。

**排查结论：不是「中文被 sanitize 吃掉」**。我验证了三条链路中文都完好：
Python `makedirs`/`normpath`、`json.dumps` 的 `ensure_ascii` 真/假回环、
bridge JSON 编解码。真实原因是返回值与实际落盘位置脱节。

### 十、质量

- 回归 **26/26**
- 滤镜 bbox：逐像素 99.89% 相同，最大差 1/255（量化边界）
- `_fx_bevel` 叠色：逐像素 **100% 相同**（用 git 原版源码对照）
- 真实导出：两个不同区间都实测提速（10-13s 与 200-203s）

### 十一、诚实保留

- **所有提速数字都是本机（RTX 4060 Laptop / i7）实测**，
  换机器可能不同；多进程并行那部分在别的机器上比例会变。
- **没有做真人目视核对**（我看不了图）。所有画质判据都是逐像素统计，
  需要用户实际看一眼「bevel 边缘光是否和以前一样」。
- 字幕只占 0.3~3.8 ms，我确认没有优化空间后**没有动它**，
  但这也意味着「字幕慢」这个说法本身没有依据。
- 长片（300 秒+）实测仍是 2.6~4.3 fps，与本轮的 63~93 ms/帧（10~16 fps）
  存在差距的原因**仍未完全查清**，怀疑与死锁前的「慢死」状态有关。

---

## v3.8.5（2026-12-06 深夜）总述：模型编辑加动作舞台 + 欢迎页补齐磨砂 + 设置跨窗口

这一批全是「用户看着不对，一处一处指出来」的迭代，共 6 个 commit。
共同点：**每个问题都是实机截图暴露的，不是我自查发现的**。

### 一、模型编辑器：动作列表 + 中心舞台（c92a9f2）

用户：「给模型编辑做一下动作列表,和中心舞台。选择模型后,给出相应的
动作列表并将在舞台中显示l2d组装后的模型,选择动作后,自动应用舞台」。

界面从「单卡片网格」改成三栏：模型列表 | 中心舞台 | 动作/表情列表。

新增两个模块：

**`model_motions.py`** —— 动作/表情扫描

**关键发现**：动作文件在**角色根**，不在服装目录。
`anon/school_winter-2023/` 下面没有 `.mtn_exp`，动作在
`figure/anon/.mtn_exp/motions/PARAM_IMPORT__37/anon/`（368 个 .mtn）。
4话工程用的动作名形如 `anon/nf01`（带角色前缀）。

实测：anon 368 动作 / 61 表情；tsugumi 39 动作 / 12 表情。

**`model_stage.py`** —— 中心舞台

用 `webgal_preview.WebPreviewView`（**预览链路**），不是 `l2d_renderer`
（导出链路）。后者每帧 seek+抓图 18~100ms、且是进程级单例会和导出抢
资源；前者页面里 pixi-live2d 已在跑，换动作只发一条命令、零重载。

### 二、舞台尺寸链：三个叠加的问题（0fed5e8）

用户连续三次反馈暴露了三个独立缺陷：

**① 「舞台是空的」—— 模型路径用错**

把**绝对路径**当 `modelRef` 传给页面。但页面通过
`muppet://model/<key>/<rel>` 取资源，scheme handler 只认注册过的 key，
绝对路径一律 404。

修法：`WebPreviewView.register_model_dir(dir)` 返回 `model/<key>/<rel>`。

**② 「只看到条纹布料」—— 少发 setTransform**

`l2d_renderer._apply_state` 的命令序列是 **loadModel -> setTransform**。
只发 loadModel，页面按模型原始像素尺寸贴到 (0,0)，舞台上只能看到
模型中央一块。

修法：loadModel 后紧跟
`setTransform {x:0.5, y:0.5, scale:1.0, rot:0}`。

**③ 「人很小」—— 舞台容器不是 16:9**

页面内 STAGE 是 **1280x720**，`fitOf` 按这比例算 fit。但
QWebEngineView 铺满父容器，而舞台面板是**竖高**的（实测 1083x1286，
比例 0.84）-> canvas 被非等比拉伸 -> 模型只占 40% 高。

修法：`_AspectBox` 把 view 锁进**内接 16:9 矩形**并居中。

三栏比例也从 `3:5:2` 改成 `3:7:2`（用户选 A）：

    窗口宽 1500 -> 内接 16:9 = 812x457   （原 722x406，+12%）
    窗口宽 1800 -> 内接 16:9 = 965x543   （+34%）

### 三、欢迎页的三处对齐用户预期

**① 加外观设置入口**（c92a9f2，后改图标钮 0fed5e8）
原来只有主窗口「编辑 → 设置…」能进外观设置。侧栏加按钮，后按用户
要求改成 32x32 图标钮（`FluentIcon.PALETTE`）放在「检查更新」旁边。

**② 项目类型对话框**（23c1107）
用户：「模型编辑可以放到视频编辑下面了,并标注测试功能」。
顺序调换 + 「测试功能」标记（CaptionLabel + accent_soft 底色圆角）
+ 默认选中改成 video_edit。

**③ 筛选标签「图片工程」→「其他」**（9d6fe04）
用户：「图片工程已经没了」。判定逻辑没变（`_is_video` = 有
`video_project.json`），但该类型本身已不存在 —— 剩下的非视频目录实测
全是音频相关（vocal / vocal_bak_* 等）。实测最近项目 15 条全是视频
工程，其它分类确实一条都没有。

### 四、欢迎页磨砂壁纸 + 拖动淡出（27c5f92）

用户：「桌面背景效果和拖动效果没有应用到欢迎页面」。

**三个独立原因，缺一个都不行**：

**① 欢迎页从来没挂过壁纸**
`_install_glass_backdrop` 只在 MainWindow(5224) 和视频窗(5611) 调，
`_welcome_gate` 里没有。而欢迎页是开机第一个窗口。

**② `_GLASS_BD` 是单槽 list —— 只挂第一个窗口**
`if _GLASS_BD[0] is not None: return` 意思是「整个进程只挂一层」。
但木偶有多个独立顶层窗口，先创建的挂上了，后建的全被跳过。
改成 dict（窗口 id -> 背景层）。

**③ `_GLASS_KEYS` 里没有 `wel_bg` / `wel_side`**
这两个是欢迎页根底色，不在半透明处理表里 -> 开了磨砂仍是不透明色
-> 壁纸被完全盖住。实测加进去后：
    wel_bg   '#1f2126' -> 'rgba(31, 33, 38, 150)'
    wel_side '#262932' -> 'rgba(38, 41, 50, 150)'

拖动淡出：`attach_drag_opacity` 的做法是**替换 window.nativeEvent**
（拦 WM_ENTERSIZEMOVE 0x0231 / WM_EXITSIZEMOVE 0x0232），实测
`wel.nativeEvent` 从 built-in method 变成
`attach_drag_opacity.<locals>._nativeEvent`，opacity=0.5。

### 五、设置面板 + 退出确认（bfb7cd8）

用户：「设置只有完成没有返回,可以把视频编辑的设置整个搬过来,
允许在外面设置视频快捷键」+「提示有点丑了,可以学习一下ps的布局,
但是窗口要用主题对应的(透明背景也要对应)」。

**设置面板**
  · 加「返回」按钮（原来 `hideCancelButton()` 把取消藏了）
  · scope="all" 展示**所有窗口**的键位，按 (scope, group) 分组，
    标题形如「视频工作台 · 时间轴」
  · **关键坑**：`key_of/set_key` 必须传 **item 自己的 scope**，
    传 "all" 会「找不到条目」

实测：rig=17 条 + video=11 条 = 28 条；在木偶主窗里改 video 键位 → 
QShortcut 立即同步 → 恢复默认正常。

**退出确认框**
  · 「确认退出」显示成红色裸文字的根因：`#exitButton{background:...}`
    对 qfluentwidgets 的 PushButton **无效**（它自绘背景，QSS 的
    background 被覆盖，只剩 color 生效）
  · 改成 PS 风格：标题「要保存对更改吗？」+ 说明（带对象名）+
    三枚等宽按钮「保存 | 不保存 | 取消」
  · 按钮背景交给控件自绘，只调文字色（text / text_dim），跟主题
  · 对话框底色走全局 QSS 的 `panel_bg` —— 实测磨砂开时从
    rgba(32,35,42,0.94) 变 rgba(32, 35, 42, 150)，**透明背景跟着走**

### 质量

- 回归 **26/26**
- 模型编辑：舞台非黑像素 18.2%，动作切换前后差异 6.9~9.4
- 舞台内接区比例 1.78（标准 16:9），模型占满 100%
- 设置：28 条键位全列，跨 scope 改键实测生效
- 欢迎页磨砂：5 组断言全过（含 nativeEvent 钩子替换）
- 退出确认：20 项断言全过（逻辑 6 + 布局 7 + 主题 4 + 返回值 3）

### 诚实保留

- **舞台/动作/磨砂的观感全部没做真人目视核对**（我看不了图）。
  所有判据都是像素统计与控件属性，需要用户实际看一眼。
- 舞台上下仍有黑边（面板竖高、内接 16:9）。要填满得改页面 STAGE
  为竖屏比例，影响导出链路，没做。
- 只测了 anon / tsugumi 两个有动作库的模型。素材库 402 个模型里
  只有这两个角色有 `.mtn_exp`，其余动作列表为空（界面提示「无动作库」）。
- `_AspectBox` 只针对 16:9。若以后 STAGE 改成别的比例，这里要同步。
- **我自己造了两次事故**：一处是字符串替换时连续双引号被 pwsh
  here-string 吃掉，把 `l2d_rig_qt.py` 写坏成语法错误（用 edit 工具
  修回）；另一处是测试脚本查错控件类型 / 漏传真实数据 / 查错属性名，
  误报过 4 次 FAIL。这些都已修正，但说明**测试本身也需要验证**。

---

## v3.8.4（2026-12-06 深夜）总述：修「立绘动起来被裁」+ 移除 AI 拆图 + 自定义背景

这一批四件事：一个用户反复反馈的导出缺陷（立绘被裁，两轮才定位到真凶）、
一个用户主动要求的清理（拆图）、一个外观功能（自定义背景）、
一处默认值调整（脚本导入立绘 0.85）。

### 一、修「立绘被裁」——分两轮，第一轮只修对了一半

用户先报「立绘导出时会有边框截断」，后来补关键信息「**预览正常，导出才缺**」
和「是左右手被切了,不是底部」，最后才是真凶：「**立绘是会运动的,
动起来就容易被裁**」+「指定了动作（motion.play）」。

**第一轮（5d9d61d）修了三处真 bug，但只覆盖静态帧：**

① `render_animated` 的紧框 `margin=4` -> 太窄，手臂动作摆幅远超 4px。
   改 24（与 `model_box` 的默认余量对齐）。
② `__muppetBox` 把框**硬夹进舞台**：
   `Math.min(..., STAGE_W - cx)` / `Math.max(0, ...)`。
   实测 anon `margin=24 -> [339, 0, 602, 720]`，而 y 本应 -10、
   h 本应 740 —— 顶部 10px、底部 20px 被吞。
   改成允许框越出舞台边界。
③ `__muppetGrab` 把负坐标夹成 0（`Math.max(0, roi[0])`）——
   ② 修好后框带负 y，这里又夹回去，顶部照样丢。
   改成保留负坐标（`drawImage` 源矩形允许为负）。

**第二轮（79e1636）找到真凶：margin 必须覆盖整段动作的摆幅。**

关键在于 roi 是「**k=0 定框、整段沿用**」——为保证导出逐位可复现，
不能逐帧重算框（框随帧漂移会让同一时间点两次导出像素不同）。
所以 margin 必须一次性覆盖动作最大摆幅。实测（grab 整张 canvas 逐帧量）：

    模型  动作                 左    右    上    下
    爱音  anon/nf01            +0    +6    +1    +0
    爱音  anon/surprised01    +36   +30    +1    +0
    爱音  anon/smile01        +44    +7    +4    +0
    羽泽  tsugumi/serious     +16   +15    +2    +0
    羽泽  tsugumi/surprised   +38   +15   +14    +0
    羽泽  tsugumi/smile       +71   +85   +17    +0

**最大 85px，而 margin 只有 24 —— 动作一展开就切。**
改 `ROI_MARGIN = 96`（85 + 11 余量），三处全部引用：
`model_box`、老缓存页 fallback、紧框。

### 二、两次误判（记下来，别再走）

**误判 1：以为「扩大内部渲染舞台」能让立绘更大。**

算下来没用：`fitOf` 是相对舞台算的，舞台放大 -> 模型在舞台里比例变小
-> 映射回固定 1920x1080 导出画布正好抵消。实测：

    STAGE        不裁脚上限
    1280x720     1.13
    1920x1080    1.13
    2560x1440    1.13      <- 全都一样

**误判 2：以为模型没有动作文件。**

先查的是服装目录 `anon/school_winter-2023/.mtn_exp` —— 确实没有。
但动作文件在**角色层** `figure/anon/.mtn_exp/motions/PARAM_IMPORT__37/anon/`
（**900 个 .mtn**）、`figure/tsugumi/.mtn_exp/`（39 个）。
4话 工程用的动作名是 `anon/nf01`、`tsugumi/smile` 这种带角色前缀的。

用服装目录去测，只测到 1~3px 的呼吸抖动，得出「margin 够」的错误结论。
换到角色层的真实动作才测出 85px。

### 三、移除 AI 拆图功能（301e729 + f0193bc）

用户：「目前来说拆图功能已经没有再用了，可以删，但是还是先检查一下有没有
牵一发动全身的地方」。

**检查结论：能安全删的只有 4 个独立文件 + 1 个数据目录**

    seethrough_local.py   797 行   只被 l2d_rig_qt(3处) + sam_subsplit
    sam_subsplit.py       186 行   只被 l2d_rig_qt:4171
    comfy_decompose.py    366 行   只被 l2d_rig_qt(2处)
    l2d_export.py         644 行   只被 l2d_rig_qt:4721
    see-through/          283 文件 / 9 MB   只被 seethrough_local 读

合计 287 文件 / 44196 行。

**`l2d_rig_core.py`（687 行）绝对不能删** —— 名字像拆图，实际是
木偶渲染核心：

    video_source.py:533    C.load_layers / C.build_rig   -> PuppetSource
    video_source.py:665    C.animation_for               -> 动作插值
    video_source.py:867    C.render_frame(rig, t)        -> 每帧渲染
    timeline_panel.py:484  C.animation_for               -> 时间轴打帧

删了**视频导出全废**。这是最容易误伤的地方，已确认保留。

**主程序里 67 处拆图代码保留未删**（盲删要动 6415 行，风险远大于收益）。
改为新增 `_decompose_removed()`（`importlib.util.find_spec` 探测），
在 `start_decompose()` 开头给一句人话而不是裸的 ModuleNotFoundError。

验证：视频导出链路全通（`l2d_rig_core` / `video_source` / `video_export` /
`timeline_panel` 全部可导入），真实渲染正常（帧差 12.886 在动），
4话工程可读（4 轨 / 123 clip），启动冒烟 OK。

### 四、自定义背景不走高斯模糊（7bba4e5）

用户：「外观设置里面可以再给个自定义背景设置，这个自定义背景就不走
高斯模糊了，具体表现的话还是和走桌面背景的效果一样」。

设计上**不额外加开关**：「选了图」本身就是「用自定义背景」。

    没选自定义图                    -> 模糊（桌面壁纸，原行为）
    选了图 + 勾「不使用高斯模糊」   -> 不模糊（清晰）
    选了图 + 没勾                   -> 模糊（也能让自定义图走磨砂）

除清晰度外**完全一致**：cover-fit 到 1920x1080、烘 tint、
按窗口坐标裁剪、拖动跟随、缓存。

缓存键加了 `blur` 字段 —— 不加会让同一张图在两种模式下共用缓存，
切换后看到旧效果。

验证（8px 棋盘格测试图，拉普拉斯方差作清晰度）：

    桌面壁纸模式       清晰度 1.6
    自定义 + 不模糊    清晰度 8351.6     <- 相差 5317 倍
    自定义 + 模糊      清晰度 0.0
    缓存键区分         7b13c40af1d680cd vs 117449ad257d04b1（不同）

### 五、脚本导入立绘默认 0.85（5d9d61d）

原来三处写死 0.6，分散在两个文件：

    webgal_import.py:766      changeFigure 导入
    video_workbench.py:4775   立绘添加
    video_workbench.py:4835   立绘添加（另一处）

全部改为引用 `V.FIG_LAYOUT_SCALE`（0.85），统一到单一来源。

**已知差异**：`webgal_import.py:24` 原注释写「WebGAL 的 -dec 对应 scale=0.6」，
那是引擎原生默认。改成 0.85 后，同一份脚本在 WebGAL 引擎里和木偶里
**立绘比例不同**（木偶大 42%）。这是用户明确要求的。

### 质量

- 回归 **26/26**
- 立绘动作超框量实测：最大 85px；`ROI_MARGIN=96` 后紧框余量 96px
- 拆图移除后视频导出全链路验证通过（导入 + 真实渲染 + 工程加载）
- 自定义背景 6 项断言全过（清晰度 / cover-fit / tint / 缓存键）
- 导出实测：432~442s 10 秒，300 帧，`pump served=600 failed=0 skipped=0`

### 诚实保留

- **立绘裁切修复没做真人目视核对**（我看不了图）。结论全靠像素数据：
  动作超框 85px 是实测的，margin 提到 96 是据此推算的，
  但「手/头发在成片上看起来完整了没有」需要用户确认。
- 试过自动判定「立绘突然中断的帧」，新旧两版都检不出（判据区分度不足），
  所以**没有自动化验收手段**。
- 只测了爱音 4 个动作、羽泽 3 个动作。素材库有 939 个动作文件，**没穷举**。
- `ROI_MARGIN=96` 让立绘区四周多 ~72px 透明边，成片里人物比之前
  **略小约 3~4%**（`_paste_prep` 的缩放基准来自整图尺寸）。
  若要补偿，`FIG_LAYOUT_SCALE` 从 0.85 上调到 ~0.88。
- 拆图移除后**主程序里 67 处拆图代码还在**，「拆分图片」按钮和图层右键
  「拆分此层」子菜单仍可见，点了给「功能已移除」提示，不是消失。
- 产品显示名改「木偶制作」**本版没做**（已记录在 HANDOFF，只改显示层）。

---

## v3.8.3（2026-12-06 上午）总述：修「进第四话就卡」+ 端口单实例 + 立绘 0.85 + 参考音频转 FLAC

这一批四条改动，前三条都是**实际卡住/影响使用的缺陷**，第四条是用户主动要求的
存储优化。共同点是：每条都先拿到硬数据再动手，没有一条是靠推断改的。

### 一、「木偶进第四话就卡」（用户报，py-spy 抓到栈）

用户：「木偶进第四话就卡怎么回事」。当时进程 `Responding=False`、启动 45 秒
CPU 已烧 49 秒。趁进程还在抓了两次 py-spy，栈完全一样：

    _voice_wave (clip_timeline.py:228)
    voice_clips_for_render
    ClipTimelinePanel._tracks
    ClipTimelinePanel.row_h
    ClipTimelinePanel.row_geometry
    _ClipArea._row_at
    _ClipArea._hit_clip
    _ClipArea.mouseMoveEvent        <- 根在这

**鼠标每移动一次**，时间轴就要重建轨道列表、逐个读 wav 算波形。

三个独立缺陷叠在一起：

1. `_voice_wave` 一次性 `struct.unpack` **全部采样**
   （5 秒 44.1k 立体声 = 44 万个 int），实测 **200~400ms/文件**。
   波形只需要几十~几百个峰值包络点。改成按桶跳读：
   **2.0ms/文件**（快 100~200 倍）。
2. `_VOICE_WAVE_CACHE` 超 64 条就丢最旧 32 条 —— 第 4 话 **100 个语音 > 64**，
   每轮遍历都触发淘汰，走完一轮只剩 40 条，下个 mousemove 又要重算 60 条。
   实测"热缓存"仍是 **149ms**（和冷缓存一样，等于没缓存）。
   改成容量 512、超限才丢 1/4：**160ms -> 2.2ms**。
3. `row_h` 里对每个轨道各调一次 `_tracks()`（O(n²)）。
   新增 `_tracks_cached()`：100 次全轨 row_h = **1.9ms**。

### 二、8765 端口单实例保护（用户：「8765 只能被一个木偶匹配」）

原来端口被占只报 `[WinError 10048] 通常每个套接字地址只允许使用一次`，
用户无法判断是「自己多开了一个木偶」还是「别的软件占了 8765」。
而 `MUPPET_REMOTE_PORT` 环境变量早就存在，但**没有任何地方告诉用户能用**。

改成启动前先判归属，三种情况分开报：

    · 本进程已在跑        -> 幂等返回端口（原行为）
    · 被**另一个木偶**占着 -> PortInUseByMuppet，带对方版本/工程/PID
    · 被**别的程序**占着   -> PortInUse（/ping 无响应，不是木偶）

报错文案直接给出两条出路（关掉对方 / `MUPPET_REMOTE_PORT=8865` 换端口）。
`/ping` 顺带补了 `project` 和 `pid` 字段，冲突时能说清是哪个木偶在跑。

**过程中我自己造了一个 bug**：改写 `start()` 时漏了 `_WB = wb`，
导致服务正常起来、端口正常监听，但每个 `/cmd` 都回 `503 未绑定工作台`。
`test_voice_commands` 的 HTTP 端到端抓到了（回归从 26/26 掉到 25/26）。
如果没跑回归就交付，用户会遇到「联动开着但所有命令都失败」——比端口冲突更难查。

### 三、立绘默认 0.85 + 修导出边框截断（用户要求）

**默认缩放**：`figure.add` 的默认 scale 原来是 **0.6**（明显偏小），
而实测现有片子（3 话/4 话全部 FIG clip）里立绘都是 **0.85**。
新增 `video_model.FIG_LAYOUT_SCALE = 0.85`，`default_layout(figure=True)`
和 `new_clip()` 按源类型判断 —— **只影响立绘，图片/视频仍 1.0**（不误伤）。
`webgal_import` 的 `lay["scale"] = 0.6` 没动（那是还原引擎原生 transform 的
计算结果，改它会破坏与 WebGAL 的一致性）。

**边框截断**：根因是 `fitOf()` 让模型**正好顶满**舞台，上下没有余量。
实测（羽泽鸫 school_winter-2023）：立绘内容 `y 119~705`，**距下边 0 px**。
加 `FIT_MARGIN = 0.96` 后：`距下 14 px`，四边全部有透明边。

**走了两条错路，都记在注释里了**：
① 改 `DEFAULT_SIZE` 1080x1920 -> 1920x1080 —— 比例确实不一致
   （9:16 vs 16:9），但 `_grab_canvas` 走 `canvas.toDataURL()`，
   拿到的是**页面缓冲** 1280x720，与 view 尺寸无关，改了没用。
② 按容器 clientWidth/Height 建 PIXI 缓冲 —— 更糟。舞台坐标按
   `STAGE_W/STAGE_H` 归一化，缓冲一改尺寸模型全跑到画面左侧偏外。
   **已回退**。

还有个判据错误要记：我一度用 `render()` 返回的 bbox 判断"下边 143 个
像素非零 = 被切"，那是错的 —— `render()` 是 autocrop 后的图，下边缘
非零是**模型自身内容画到 frame 底部**。正确判据是看 grab 整张 canvas
的四边是否贴边。

### 四、配音参考：多格式支持 + 批量拼接转 FLAC（用户要求，省 5.77 GB）

用户：「配音参考根据之前合并标准，把其他角色的参考也合一下，还能清理出空间」，
后续澄清「转 MP3 很对…转 flac 的话要确认 sovits 能认」。

**前置确认（用户点名）**：SoVITS **认 FLAC**。两条独立证据：
· 读参考走 ffmpeg（`tools/my_utils.py::load_audio`），不看扩展名
· 实测转 flac 后用同一条 ffmpeg 命令解码：502068 字节 = **7.84 秒**，
  与源 wav 时长完全一致

`voice_refs.py` 原来 7 处硬编码 `.wav`，扩展成支持
wav/flac/mp3/ogg/m4a/aiff：
· `AUDIO_EXTS` / `_is_audio()` / `_stem_of()`
· `_audio_info()`：wav 走原有 RIFF 解析（快、不起子进程），
  其它格式回退 ffmpeg
· `find_ref` 按 stem 比对（跨格式同名都能找到）

**又踩了一个自己造的坑**：批量替换调用点时把 `_audio_info` 函数体内部的
`_wav_info(path)` 也换成了 `_audio_info(path)` -> 自递归 ->
`RecursionError: maximum recursion depth exceeded`，四个角色的 `refs_for`
全部炸掉。验证时抓到，修好才继续。

**拼接**（沿用羽泽鸫那套标准：只拼 <5 秒、同语气簇配对、拼到 5~11 秒、
接缝 15ms 交叉淡化、文件名用「、」连接原文）：
9 个角色 **2694 条短句 -> 1283 组，全部成功**，总数 9989 -> 8704 条。
配对语气距离 0.33~1.77（多数 <1.0）。

**转码**：本项目自带 ffmpeg 是精简版，实测编码器可用性：

    libmp3lame   **未编译**（Unknown encoder）
    mp3_mf       MediaFoundation 实现，管道调用失败
                 （nb_samples != frame_size）
    flac         **可用**，无损
    aac          **可用**，有损 21.5%

用户选 FLAC。实际结果（拼接后的单声道 FLAC 压缩率比单文件更高）：

    **8176 MB -> 2265 MB，省 5910 MB（占原 27.7%）**

### 质量

- 回归 **26/26**
- 时间轴：单文件波形 200~400ms -> 2.0ms；100 条语音首次重建
  1543ms -> 162ms；每次 mousemove 1.8ms
- 端口：16 项断言全过（含真实场景：Studio 占 8765 时新进程被正确拒绝，
  且原实例不受影响）
- 立绘：距下边 0px -> 14px，四边全有透明边
- 参考音频：8707 个 flac 全量可读，`validate_ref` 返回 ok=True

### 诚实保留

- 时间轴修复只做了数值验证，**没做真人拖动目视核对**
- 立绘 `FIT_MARGIN=0.96` 只验证了羽泽鸫**一个模型**，没穷举 402 个
- 参考音频拼接是**按语气聚类自动配对**，会出现「两条不相干台词拼一起」；
  作为 TTS 参考音色不受影响，但人工挑参考时看着奇怪
- 转码后**原 wav 已删**（`os.remove`，不在回收站）。羽泽鸫有源包
  `tsugumi.zip` 可重转，其他角色的原始 wav 没有备份
- 只验证了时长/采样率/声道，**没做听感验证**（听不出有没有接缝爆音）

---

## v3.8.2（2026-12-05 深夜）总述：真磨砂壁纸背景 + 拖动淡出 + 公开版本路径修复

这一批的主线是「按 Bonsai 的 translucent-backdrop.md 改 UI」，加了两件副作用
很大的事：**公开版本的路径可移植性**、以及**磨砂壁纸的完整链路**。

### 一、公开版本的路径隐患（用户：「这个软件是公开的，要考虑到其他用户路径问题」）

之前代码一直在开发机上跑，把 `D:\work\puppet\...` 当成理所当然的环境。
装到别人机器上会出问题的地方逐条清理。

**真 bug（会让功能失效）**

- `command_palette.py` 用 `sys.path.insert` 写死开发机根目录 —— 别人机器上
  这行指向不存在的目录，所有同目录 import 会失败。
  改成 `os.path.dirname(os.path.abspath(__file__))`。
- `webgal_export.py` 的 WebGAL 整合包搜索根写死 `D:\BaiduNetdiskDownload` ——
  这条「自动发现 Live2D core」的链对公开版本等于失效。改成通用顺序：
  env `MUPPET_WEBGAL_PACK_DIR` → 用户 Downloads/下载/Desktop/桌面 → 各盘符根。
- `video_source.py` 素材库兜底候选写死开发机路径。改成程序目录旁 / 上一级。
- `tests/test_runtime_dir.py` 的 `ROOT` 写死 —— 测试只在开发机跑得起来。
  改成从 `__file__` 反推仓库根。

**会误伤用户的问题**

`app_control.py` 的权限护栏里塞了三个开发机留言板路径。这组路径是**开发机
上的协作留言板**（本会话的行为约束，不是产品功能）。硬编码在公开发布的代码
里会暴露目录结构，更要紧的是：如果某个用户恰好也有同名目录，会被**误拦**。
改成 `_guard_path()`：只在文件确实存在时才纳入护栏。

**验证**：语法 OK / 5 个模块导入 OK / 权限护栏本机仍生效 /
**换到 `C:\Windows\Temp` 跑测试**（模拟公开用户不在仓库目录）单测通过 +
全量回归 26/26 / 路径字面量 15 处降到 10 处（剩余全是系统字体、
ffmpeg 兜底候选、测试假路径这几类合理保留）。

### 二、真磨砂壁纸背景（用户：「按 translucent-backdrop.md 改改 UI」）

先做了平台能力探测，**结论和 Bonsai 文档不同**——四条「让窗口透出桌面」的
路线在木偶上全部不可用：

| 路线 | 实测结果 |
|---|---|
| `WA_TranslucentBackground` | Qt 自动加 LAYERED，透出的是系统合成色（灰 65,71,86），不是壁纸 |
| Mica / Acrylic（`SYSTEMBACKDROP_TYPE`=3） | 被 FluentWindow 自画不透明底盖住，像素**完全不变** |
| `SetWindowCompositionAttribute` | API 返回成功，像素**完全不变** |
| `WS_EX_LAYERED` + `LWA_ALPHA` | 能用，但会让 DWM 深色标题栏失效（不可兼得） |

实测环境：`exstyle=0x100`（无 LAYERED）、`FramelessWindowHint=False`、
`SYSTEMBACKDROP_TYPE` 读回 2（Mica 已设但被盖）。

所以改用 Bonsai 的另一条路：**不指望系统合成，自己在窗口内画预模糊壁纸**。

新增 `glass_backdrop.py`：
- 壁纸链路：桌面壁纸 → cover-fit 到 1920x1080 → 降采样 1/2 → 高斯模糊(sigma=14)
  → 烘 tint(16,18,24 @ 120) → 缓存 PNG。实测首次 261ms / 缓存命中 0ms / 220 KB。
- 和 Bonsai 的三处刻意差异：
  ① **不用实时截屏**。那需要 `WDA_EXCLUDEFROMCAPTURE` 排除自身，而这个标记是
     **永久**的——窗口会从所有截图/录屏里消失。木偶是工作台软件，用户经常要
     截图交流，不能让自己消失。所以用壁纸模式：零持续开销、可截屏。
  ② 壁纸路径三级兜底：`SPI_GETDESKWALLPAPER` → 注册表 → Spotlight 缓存目录
     （Win11 轮换壁纸时 SPI 有时返回空）。
  ③ 缓存键**必须含日期**——Spotlight 复用同一路径换内容。

控件 `GlassBackdrop`：自己 `paintEvent` 画（实测 `QPalette.Window` +
`autoFillBackground` **无效**，QSS `background-image` 可用但受就近覆盖影响，
`paintEvent` 最可控）；按窗口屏幕坐标裁剪壁纸；`WA_TransparentForMouseEvents`
不挡交互；壁纸未就绪时画兜底深色不闪白。

### 三、磨砂壁纸的设置入口（用户：「壁纸每台机器不同，给个选项让选目录，可以默认来个地址」）

「设置 → 外观 → 磨砂壁纸」新增一块：
- 「启用磨砂壁纸背景」勾选框（勾选/取消**立即生效**，不用重启）
- 路径显示框 + 「选目录…」/「选图片…」/「用默认地址」三个按钮
- 一行动态提示（当前来源、目录里有几张图、路径是否失效）

默认地址优先级：系统当前壁纸所在目录 → `~/Pictures` / `~/图片` /
`~/Pictures/Wallpapers` / `~/Pictures/壁纸` / `~/Downloads` / `~/下载` → 用户主目录。

目录里取**文件名最靠前**的一张而不是随机——随机会导致每次启动壁纸都不一样，
用户会以为程序出问题。

偏好存 `%APPDATA%\MuppetStudio\glass_backdrop.json`（与 ui_theme.json 同目录）。
`MUPPET_GLASS_BACKDROP` 环境变量可强制开关。

### 四、拖动淡出（用户：「另外拖动隐藏也做一下，参考 bonsai」）

**先承认一次错误**：我最初用 `mousePressEvent`/`mouseMoveEvent` 钩子做拖动检测，
这个思路是错的——窗口拖动是**系统模态循环**，Qt 的 mouseMoveEvent 在那期间
根本收不到，那段代码基本不会触发。

照 Bonsai 改成拦 **`WM_ENTERSIZEMOVE`(0x0231) / `WM_EXITSIZEMOVE`(0x0232)**
这对原生消息。它们精确包住整个拖动循环，不管拖动来自系统标题栏还是
`startSystemMove()`。

拖动开始：窗口淡到 **0.5**（16ms 定时器 + 三次缓出 `1-(1-t)³`，120ms）+
backdrop 切「轮廓模式」只画纯色 + 隐藏内容子控件（≥80×60 的）。
Bonsai 实测：裁剪背景每 move 事件 4.2ms，纯色填充 0.6ms。

拖动结束：**先恢复内容、再淡入**——顺序反了会看到「空白矩形先亮起来、
面板随后才出现」（Bonsai 踩过这个坑）。

用户实测反馈「拖动时应该纯色」后补的一条：轮廓模式下 `paintEvent` 直接
`fillRect` 就返回，跳过 `_source_rect` + `drawPixmap`。因为继续画壁纸会让
壁纸内容跟着窗口一起滑动，看起来像拖影。

验证（喂两条原生消息的 ctypes MSG，不走鼠标事件）：
`opacity 1.000 → 0.498 → 1.000`；可见大控件 `15 → 0 → 15`；
backdrop 自己**没被隐藏**；渐变中间态采样 17 次出现 7 次；连续 3 次无异常。
壁纸/纯色切换：空间 std `17.35 → 0.00 → 17.35`（松手后与拖动前差 0.00）。

### 五、三块面板半透明（用户：「这些可以做半透明」，指左素材库/右属性/底时间轴）

做法是在 `ui_theme` 加一个全局开关，而不是各处改控件。理由：这三块分别用
两种方式取色——左右面板用 `TH.t("panel_bg")`（QSS 串），时间轴用
`TH.qcolor("tl_bg")`（paintEvent 自绘），而 `timeline_panel` 的模块级 `QColor`
是 `_refresh_colors()` 整体重赋值的。只要在 `palette()` 层把大块面底色换成
带 alpha 的版本，所有调用点自动跟随。

新增 `set_glass_backdrop(on, alpha)` / `glass_backdrop_on()` / `_with_alpha()`；
磨砂开启时替换 9 个「大块面」键（panel_bg / tl_bg / tl_lane / tl_head /
tl_row_a / tl_row_b / card_bg / row_bg / canvas_bg）。**卡片/按钮/文字颜色不动**。

修了三处遮挡：
1. `VideoWorkbench.paintEvent` 整块铺满实色渐变（同主工作台那个问题）
2. `_inner_bg()` 深色下返回 `panel_bg`——内层再叠一层就是 0.70²
3. **`clear_covering_layers` 只查 `window.wb`，而视频窗口的内容根是
   `window._wb`**——整棵内容树从来没被处理过（这是主因）

验证：左侧素材库 `109.8→105.2`（差 9.21）、右侧属性 `43.9→40.4`（差 7.34）、
底部时间轴 `29.7→28.6`（差 4.98）。

### 质量

- 回归 **26/27**（`test_render_thumb.py` 是已知 Qt 崩溃 `-1073741819`，
  在 HEAD 上同样复现，非本批引入）
- 壁纸构建 261ms / 缓存 0ms / 220 KB
- 默认不启用时 `_GLASS_BD[0] is None`（老用户零感知）

### 诚实保留

- 壁纸的可读性只做了**数值判断**（留 70/255 的底色），没做真人目视核对。
  觉得文字发灰就调 `MUPPET_GLASS_TINT`（值越大越暗越清晰）。
- 亮色主题下的 tint 用的是另一组颜色，**没有实测扫描**（用户当前用深色）。
- 多显示器只做了主屏处理，副屏上壁纸裁剪可能不精确。
- 拖动的两条原生消息是**依据 Bonsai 文档和 Win32 语义**拦的，不是我实测的
  「系统真的会发」。若某天不发，行为是「不淡出」，不会出错。
- 素材库的 `CardWidget` 卡片底色是 qfluentwidgets 库内部画的，没让它半透明
  （卡片保持实色合理，里面要放文字）。

---

## v3.8.1（2026-12-05 凌晨）总述：三处「不分槽位」+ 静默失败堵漏 + 模型编辑入口

这一批几乎全部来自「做片子时踩到」和「别的会话实测报告」。核心是一条主线：
**同一个设计缺陷（不区分立绘槽位）重复出现在三个地方**，而它们都表现为
「画面看起来正常，但内容错了」。

### 一、立绘运镜不分槽位（用户指出 + 剧本创作 id=421/422 实测）

`if is_fig and _cam` 只判断「是不是立绘轨道」，完全不看 `-target` 指的是哪个
槽位。于是**一条 `-target=fig-center` 会让所有立绘一起动**。

实测（projects\3话）：用户只想让爱音左移，结果高松灯也跟着移出屏幕。

根因：`camera_at()` 只返回运镜状态、不返回 target，下游拿不到槽位信息。

修法：
- `_camera_effects` 保留 target：`(et, target, kfs)`
- `camera_at(proj, t, aid, slot=None)` —— slot=None 保持旧行为
- 新增 `_fig_slot_of_track(tr, lay)`：轨道名提示优先（左/右/中、
  left/right/center），其次按 `layout.x`（<0.40 左 / 0.40~0.60 中 / >0.60 右）
- 导出**两处**调用点（无滤镜路径 + 分层路径）都按槽位取
- 预览：去掉 `setCamera` 的 fig 路径，改成把运镜**乘进每个 slot 自己的
  `setTransform`**。每个立绘模型是独立 PIXI DisplayObject，能精确变换，
  不需要 clip-path 近似。预览与导出**共用同一套函数**，口径一致。

### 二、立绘滤镜也不分槽位（用户：「worker4 就是爆脸」）

顺着一查，同样的问题还有两处：

1. `fig_fx = None; for k,v in fx_map.items(): if k.startswith("fig"): fig_fx = v`
   —— 三个 fig-* 槽位压成一个变量，**遍历顺序决定谁最后胜出**。
   给灯单独调的滤镜会被套到爱音身上。
2. `_FIG_FX_CACHE` 的 fkey 不含槽位（`(id(img), x, y, scale, rot) + (fsig, W, H)`），
   而 `_PASTE_CACHE` 有 `ent[0] is img` 身份校验、这个**没有**。

第 2 条是「爆脸」的直接机理：某帧只有爱音(center)、某帧只有灯(right)，
两帧 `fig_jobs` 长度都是 1，多线程下 `id(img)` 被复用 → 命中另一槽位的
**整层缓存**（1920x1080 完整立绘层，位置尺寸都是别人的）→ 直接 over 进
canvas = 「一块被放大的立绘糊在画面中央」。

修法：`fig_fx_by_slot` dict / `fig_jobs` 改 4 元组带槽位 / fkey 加入
`_job_slots` / 逐 job 过滤镜（每层先过自己的滤镜链再按 alpha 叠进总层）。

**诚实保留**：爆脸没能真正复现。上面是代码层机理推断（三处不分槽位、
缓存缺身份校验都是确凿的），但「这是不是就是爆脸的原因」仍需实际导出验证。

### 三、帧有效性判据太松（剧本创作实测：885/1290 帧缺立绘而 pump 全 0）

`_grab_ready` 原来：

```python
if img is not None and img.size and int(img[..., 3].max()) > 8:
    return img        # 整帧只要有 1 个不透明像素就算成功
```

主线程被占死 / 纹理没上传完时，页面会吐出「几乎全透明、只剩边缘几个像素」
的 PNG，被当成有效帧贴进成品 —— 立绘区是空的，而 `served+1`、`skipped`
不涨，health check 一次都不报警。

修法：新增 `_frame_usable()` + `MIN_OPAQUE_RATIO = 0.005`，看**不透明像素
占比**而非最大值（正常立绘 bbox 约 44~66%，取 0.5% 比真实值低两个数量级，
不误伤窄条立绘）。`l2d_pump._serve` 用同一判据，health check 把 `failed`
计入严重度。

验证：双向判据 15/15（正常帧全判可用、全透明/1像素/0.05%/0.3% 全判坏）；
真实渲染 10/10 无误伤。

### 四、`_grab_ready` 预算算错（第 5 次卡死的根因）

py-spy 两次采样停在 `_wait → time.sleep`，即**卡在重试循环里反复转**。

根因：预算检查写在 `grab_rgba` 之前，但 `grab_rgba` 内部的
`_js(timeout=8.0)` 一次就能阻塞主线程 8 秒 —— 6 秒预算只是「不再开新一轮」，
管不住当前这一轮已进去的 8 秒。`tries=6` 最坏 48s/帧。

修法：`deadline` 绝对时刻 + 单次超时按**剩余次数均分**（保证重试机会）+
redraw 门槛动态化 + `grab_rgba` 新增 `timeout` 形参。

验收：硬预算压测 5/5（阻塞 8s + 预算 6s → 实测 5.95s，grab 6 次 redraw 5 次，
重试机制完整保留）；真实渲染 30 帧中位 46ms（改前 45.3ms，无退化）。

### 五、并发渲染状态错位（动作切换顿跳）

`_Job` 只存 `(lane, k)`，`_serve` 用 lane 的**当前** motion/expression/lip
渲染。导出侧一次提交 `workers×2` 个未来帧，排队期间 lane 已被后续 clip
改写 → 「旧 clip 的 k」被「新动作」渲染。

再加上 `ln.motion_changed` 是共享布尔量（并发时每个排队请求都看到 True）、
`ring` 命中漏动作签名 —— 三个缺陷叠在一起。

修法：`_Job` 入队时快照状态 / `wants_switch` 锁内一次性取走 /
ring 命中增加动作签名比对 / `_mswitch_done` 按 `(mid, sig)` 去重。

验收：`workers=1/2/4` 三档成品**逐位一致**；切换处帧差形状从「峰值在第 1 帧」
（硬切）变成「峰值居中」（smoothstep）。

### 六、素材路径不认相对路径（剧本创作 id=417）

`PuppetSource.__init__` 直接 `self.path = str(project_dir)` 后拼
`layers_meta.json` 判存在。相对路径按 CWD 拼 → 失败 → 抛 ValueError →
上游 `except: return None, None` → **立绘消失、字幕照常、零报错**。

但 WebGAL 脚本标准写法就是相对路径（`changeFigure:figure/anon/xxx`）。

修法：新增 `_resolve_asset_path()`，按顺序试 素材库根 / 库根上一级 /
应用目录 / CWD，**第一个真实存在的赢**；都不存在就原样返回（只做加法，
不改变既有降级语义）。接在 `PuppetSource.__init__` / `open_source` /
`probe_source` 三个入口。异常文本加「这是相对路径」提示。

**还有一处漏网**：`l2d_renderer.register()` 是另一条独立链路
（`pump.request → render_animated → register → register_model_dir`），
原来也原样传。A/B 实测：原样传得到
`ref='model/school_winter-2023-e934b9db/...'`（缺 anon/ 段），
解析后才是正确的 `model/anon-39e5b2dc/...` —— **注册不报错、只是注册错了**，
这是「静默失败」的真实机制。已一并修。

### 七、任务栏图标变成 Python 的（用户报）

根因不是图标文件丢了，而是 **Windows 任务栏的图标与分组由
AppUserModelID 决定**，不完全看 `setWindowIcon()`。从
`python.exe l2d_rig_qt.py` 启动时进程没有显式 AUMID，任务栏就归到
python.exe 名下（实测改动前 `GetCurrentProcessExplicitAppUserModelID`
返回 `0x80004005` = 未设置）。

修法：`set_app_user_model_id()` 在 **`QApplication()` 之前**调用
（窗口一旦建好，AUMID 对它的任务栏归属就定型了）+
`app.setWindowIcon()` 设全局默认图标（只给个别窗口设的话，切换窗口时会闪回）。

### 八、模型编辑入口（用户：「去除掉图片编辑功能，换成模型编辑」）

欢迎页第一张卡片 `image_edit` → `model_edit`。旧的进去是劈图/绑骨骼工作台
（把一张插画拆图层做伪 L2D），与现在的 Live2D 素材库是两套东西；而模型管理
原先只藏在视频工作台素材页的「导入模型」按钮里（还要先切到 media 页），
入口太深。

新增 `model_editor.py`：独立模型编辑窗口。素材库总览（398 个模型 / 13 个角色）、
角色筛选、导入模型、批量补缩略图（QThread 里跑不卡 UI）。

**顺带**：视频工作台加「模型」顶菜单（打开模型编辑 / 导入模型 /
清理失效缩略图），不用再关掉重开。

### 九、界面上其它两处

- 导出对话框加「只导指定时间段」+「不含音轨」（用户要求）
- 完成哨兵：`<output>.done` / `<output>.failed`（JSON），调用方可只看文件

### 十、文档

- `docs/需求池.md` 补缺陷 7（并发渲染，一栈三缺陷）的完整链条，
  并修掉早前被控制字符吞掉的 6 处文本（`force` 变 `orce` 之类）
- `HANDOFF_转场字幕表情修复.md`（1107 行）重写为 `HANDOFF.md`（266 行）：
  只留「下次接手不看就会踩坑」的事实，删掉已完成的实现细节

### 质量

- 回归 **26/27**（`test_render_thumb.py` 是已知 Qt 崩溃 `-1073741819`，
  在 HEAD 上同样复现，非本批引入）
- 三处「不分槽位」都做了定向验证：相对路径三种写法解析到同一目录、
  `camera_at(slot=)` 只取该槽位、`fig_fx_by_slot` 分开、
  `compose_frame` 冒烟 178/182/190 秒正常出图

---

## 未发布（2026-12-02）修两类静默错误 + 立绘运镜 + L2D 导出 + 重启选工程

本批全部由「做片子踩到坑」驱动，其中前两项是**别的会话实测报告**指出来的。
核心主题：**失败可以不阻断，但不能不留痕。**

### 一、立绘运镜在视频导出里完全没生效

`camera_path.py` 早能把多段路径拼成 `setTempAnimation:[关键帧]`，
`_apply_camera_path()` 也会写进 `proj["effects"]`，WebGAL 导出与实时预览
都认 —— **唯独视频导出不认**：`_parse_effect_cmd()` 只解析 `setTransform`，
其余一律返回 None。

实测（造左黑右白背景 + 1 秒右移 200px 的运镜）：
```
t=0 与 t=1 平均像素差 = 0.000     ← 一动不动
_parse_effect_cmd(setTempAnimation) -> None
_active_fx(t=1.0) -> {}
```
206 个演出特效里 **149 个是 animation 类**，全都没进视频导出。

修法：新增 `_parse_camera_cmd()` / `camera_at()` / `_camera_lift()`，
把采样结果**叠加进 layout dict**（x/y/scale/rot/opacity），再交给既有的
`_paste_rgba` 应用 —— 复用已有变换数学，不另开合成路径。
**两条合成路径都接**（无滤镜逐轨叠加 + 滤镜分层），否则大多数工程仍看不到。

验证：平移位移 100.0px、缩放 1.0→1.6 像素翻倍、`target=bg-main` 不影响立绘、
结束后保持末帧、空 effects 逐像素一致。

> 背景层运镜本轮**没做**（用户明确：先做立绘）。

### 二、实时预览的立绘运镜没有按层作用

预览把运镜无条件作用在**整个 stagebox**（背景 DOM + 立绘 PIXI canvas
一起动），而导出口径是 `-target` 决定作用层。两边不一致。

修法：页面 `setCamera` 支持 `layer`，新建 `#figcam` 包裹 PIXI canvas 独立变换；
Python 侧解析 `-target` 按层归类，`bg`/`fig` **各自取最后一条**（独立构图不能
被对方盖掉），幂等键也按层分开。真 WebEngine 端到端验证：fig 层动、stage 层
不动、reset 有效。

### 三、导出视频不渲染 L2D（用户实测：「导出没有渲染 l2d 模型」）

**渲染器本身没坏** —— 真窗口下能渲出 38163 种颜色。根因在预渲染缓存：

```python
if self._built and not force: return self.stats["states"]
```

而 `_start_export` 调的是 `build_for_project(self.proj)`，**没传 force**。
→ 整个会话只真正渲染第一次。之后改了 clip 的 motion/expression 再导出，
新状态不在缓存里 → `PuppetSource.frame()` 取不到 → **静默退回剪影占位卡**。

更糟：所有失败分支（无 keys / 渲染器未就绪）也把 `_built` 置 True 返回 0。
一旦首次导出赶上渲染器冷启动（实测 1.6s），**此后每次导出都只有剪影**。

修法：改成**增量补齐** —— 每次按当前工程重新收集，缺哪个补哪个；
渲染器未就绪**不置** `_built`，下次能重试；返回缓存可用数。

另在 `_start_export` 加明确提示：工程有立绘却一个都没渲染出来时弹
「立绘未能渲染（原因）」，不再静默。

### 四、取帧失败静默吞异常（别的会话花 1 小时才定位）

真实事故：立绘 `source.path` 写成 `.../model.json`（应是目录），
`PuppetSource` 抛 ValueError，而取帧处是 `except Exception: continue`
→ 该 clip 整条不画。数据齐全（tracks=4 clips=129 dialogue=160）、
clip 计数正常、零报错，导出的 mp4 里一个人都没有。

修法：加线程安全的失败登记表（clip id / 异常类型 / 素材路径 / 出现次数 /
哪条合成路径），导出完成时 msg 末尾带摘要：

```
｜⚠ 3 次取帧失败，画面可能缺内容；首个：clip=bad_clip ValueError: ...
```
同一 clip 多帧只累计次数，最多记 64 种。**接了三处**：主合成的无滤镜路径、
分层路径、转场取帧。

### 五、`snapshot` 返回陈旧图片（别的会话实测：两个 png md5 完全相同）

查下来**不是缓存，是文件名撞了**：

```python
"muppet_snap_%d.png" % int(time.time())    # 只精确到秒
```
同一秒内连拍两次 → 第二次覆盖第一次 → 两次拿到同一个路径同一个文件。
（报告方看到"两个文件 md5 都是 31b78093518a"就是这个原因。）

底层合成验证是干净的：A→B→A 切换 5 次，像素严格是 A,B,A,B,A，无串缓存。

修法：文件名改「日期_时分秒_毫秒_UUID8」，并保证**绝不返回已存在的路径**。
回包新增 `fingerprint`（画面内容 md5 前 12 位）和 `t`（对应时间点），
调用方据此判断「画面变了没 / 拿的是不是新图」。

### 六、补两条静默校验（采纳别的会话的建议）

**① puppet 源路径形态校验**（`video_model.puppet_path_problem`）
路径以 `.json` 结尾时登记告警（**不丢 clip**，丢数据更危险）。
报错文案直接写明「要传模型目录，不是 model.json 文件」。
告警表 `puppet_path_warnings()` 只增不改，调用方可选去读（零回归）。

**② motion/expression 存在性体检**（`video_model.audit_presets`）
为什么不能靠 sanitize 拦：`_cubism_key_ok` **故意放行**含 `/` 的前缀式键
（`anon/nf01`），因为素材库里确有这种形态，误杀会导致"人物全都不动"。
所以这类键能通过 sanitize、存进工程，然后渲染时静默无效。

修法：加**只读、不阻断**的体检 —— 拿工程实际用到的键去 catalog 比对。
接在保存之后（延迟 400ms，不拖慢反馈），有无效键就弹提示：

```
有动作/表情键无效
1 个表情键无效（anon/nf01）
（不会影响保存，但这些键渲染时会被忽略；用 catalog.get 查可用键名）
```

### 七、DSH 联动：重启与选工程（用户要求「你可以重启木偶并且选择项目打开」）

新模块 `app_control.py`：
- `app.open_project{dir}` —— 在当前进程换工程，**不重启**（首选，快、无残留窗口）
- `app.restart{dir?}` —— 真重启：写「待打开工程」记录 → `startDetached`
  起新进程 → 当前进程走正常退出序列

**为什么不用 os.execl**：Windows 上替换镜像时 Qt 退出清理来不及跑，实测崩在
`Release of profile requested but WebEnginePage still not deleted`。
`startDetached` + 正常退出才干净。

「待打开工程」走文件（`%APPDATA%\MuppetStudio\_next_project.json`）而非命令行
（安装后 argv 不一定是我们拼的）。一次性消费 + 120s TTL（防上次崩溃导致
两天后莫名打开老工程）。启动时读到它就直接进工作台、**跳过欢迎页**。

两条命令都带**未保存改动守卫**：脏工程默认拒绝，要 `save=true` 或 `force=true`。

### 八、`export.stop`（用户：「目前联动没法强杀任务」）

视频导出是异步的，以前**没有任何手段叫停**。新增：

```json
{"cmd": "export.stop", "args": {}}
{"cmd": "export.stop", "args": {"wait": true, "timeout": 10}}
```

协作式停止（置标志 + 中止渲染泵），不是硬杀线程 → 界面走既有 `_export_done`
清理，不留卡死按钮。默认不阻塞；`wait=true` 等线程真退出（钳 0~60s）。
**半成品 mp4 不会自动删**，文档已写明。

### 九、DSH 联动表全面校订（用户：「记得更新 ai 联动表」）

逐条实测对照后发现：问题不是漏写，而是**文档里的字段根本不存在**。

- **`state.get` 字段全错**：旧文档写 `width`/`duration`/`track_count`/
  `clip_count`/`dialogue_count`/`act_id`/`playhead` —— 实测一个都不存在。
  真实字段只有 `tracks`/`clips`/`dialogue`/`t`/`playing`/`port`/`proj_w`/
  `proj_h`/`proj_fps`。危害在于**不报错**：读 `data.dialogue_count` 只会拿到
  `undefined`，AI 容易判成「这工程没台词」然后瞎补。
- **`project.load` 整条命令没写**、**`voice.*` 13 条一条没写**（新增 5.6 整节）
- 端点 `/command` vs `/cmd` 不一致 → **两条都收**（`D:\scripts` 下上百个
  既有脚本全连 `/cmd`，改名会一次性打断它们）

覆盖度校订后 **74/74**，锚点全通。

### 十、权限边界落成代码

用户明确：「你不碰剧本命令，你只改代码层和开关软件」。
`app_control._FORBIDDEN_WRITE` + `is_forbidden_write()` + `assert_writable()`：
剧本留言板**禁止写入**，大小写/正斜杠/`..` 变体全拦。这不是注释约定，是运行时检查。

### 质量

- 回归 **26/27**（`test_render_thumb.py` 的 `-1073741819` 是 Qt/WebEngine 崩溃，
  `git stash` 退到 HEAD 同样复现，非本批引入）
- 每个修复都有独立验证脚本：立绘运镜 7 项、预览分层（真 WebEngine）、
  L2D 真窗口渲染、取帧留痕 6 项、snapshot 4 项、告警 7 项、权限边界 7 项

---

## v3.8.0（2026-12-01 深夜）总述：配音真的进成品 + Bestdori 一键导入 + 5 个工作流缺陷 + 边缘光落地 + 联动表校订

本版把 v3.7.1 之后积累的 5 个 commit 一次性定档。全部由用户实测反馈驱动，
其中两条是**「成品废掉」级别**的静默故障（配音全丢、长片截断），都是
「不报错但结果不对」那一类，靠用户盯着成片才发现的。

### 一、配音永远没进成品（最严重：两话成片只有 BGM）

**用户报告**：「语音没声音：是软件问题」。他自己用 ffmpeg 手工混音绕过了。

**复现**：工程里 50 条 `dialogue[].voice`、文件全部存在，但「原始混音」与
「清空全部 voice 后混音」**逐样本完全相同**（RMS 680.3 / 680.3，平均差 0.000）。

**根因**：`mix_audio()` 只遍历 `tracks[].clips`，从来没读过 `dialogue`。
用户当初把配音也放上「日语配音」轨时导出会 BGM+语音重复，他据此清空了那条轨
（理由「语音真相在 dialogue，导出器会从那里取」）—— **这个假设是错的**。

**修法**：轨道循环后补混 `V.voice_clips(proj, aid)`（这个函数早把 dialogue
投影成带 id/t/dur/path 的列表，只是从没人调用）。关键细节：
- **去重**按 `(规范路径, 起点秒)`：同一份配音两边都放**不会叠成双份**；
  同一文件在不同时间点摆放仍各混一次（那是复用素材）。
- 时长以 `voice.dur`（合成后实测）为准，不照 `clip.dur` 切 —— 否则每句话
  尾巴被切掉（实测 clip.dur 只有真实时长的 75%~91%）。

**验证**：4 组场景全过 —— 只在 dialogue RMS 3522.7；两边都放 B/A = **1.000**；
同一文件两处复用两处都响、中间空隙 RMS 0.0；无 voice 仍返回 None。
真实工程混音 RMS **680.3 → 1641.0**，清空 voice 后回落 680.3。

### 二、长片导出静默截断在 ~397 秒

**根因**：编码 future 队列 `pending` **无上限堆积**（12660 帧 = 12660 个 BGR
数组钉内存），且 `_flush_encoder` 只 `result()` **不查失败** → write 出错被
静默吞掉、出半截片还报成功。

**修法**：背压（>nw*4 先消化）+ 失败明确上报 + 导出后**回读帧数核对**，
不符就返回失败而不是交半截片。

**验证**：1036 秒工程 **31082 帧全落盘**，485.7 MB，内存峰值 1060 MB。

### 三、BGM 播完一遍就静音（静默丢音近 40%）

`seg = samples[s0:s1]` 素材用完即止。BGM 素材只有 46~87 秒，clip 常被拉成
100~400 秒 → 后半段彻底静音（实测 17 分钟片子里 154-207 / 414-673 /
881-932 秒三大段无声）。

**修法**：不足时 `np.tile` 循环铺满，**只对 BGM/音乐轨**（语音循环没意义，
且配音有 voice.dur 实时长校正）。
**验证**：素材 50.5 秒 + clip 300 秒 → 素材用尽后 RMS 2384（原 0），
第 1/2 遍 RMS 2403.0/2403.0 完全一致（是循环不是变调）。

### 四、口型两处口径错

**① `lip.status` 永远说「立绘不是 Live2D」**：只看路径是否以 `model.json`
结尾，而 `script.import` 存的是**目录**。改为按文件系统实际内容判定
（含 `*.model3.json`），兼容「目录 / model.json / 相对素材库路径」三种存法；
路径失效时退回形态判定（防素材库搬迁后误报）。
**踩坑**：只做文件系统判定会让 `tests/test_lip_commands.py` 的假路径用例挂掉，
必须保留形态判定兜底。

**② `lip.auto` 同屏必串台（50 条绑定全错）**，双重根因：
- `overlap_voices` 只要有语音「角色不明」就退回**全量重叠** —— 同屏场景里
  几乎总有一条旁白，于是角色过滤形同虚设，谁先重叠就绑谁；
- `voice_matches_who` 直接比字符串，而立绘轨名是 **slug**（`FIG-anon` → `anon`）、
  台词 who 是**中文名**（`爱音`）→ 永不相等。

修法：① 分层判定（有同角色就用 / 全都能判却都不是→不绑 / 全不明才退回）；
② 新增 `_who_alias()` 建 slug↔中文名等价组（含去姓氏短名），并**再扫一遍
素材库实际角色目录** `figure/<slug>/` + 从 `bestdori_import.ROLE_IDS` 补中文名，
所以 `tae` ≡ `多惠` ≡ `花园多惠`，手工加的角色不用再改名。
验证：同屏爱音/灯各绑各的（vc:0 / vc:1），有旁白时不串台。

### 五、ffmpeg 路径统一

`FFMPEG_CANDIDATES` 原来硬编码借用路径
`D:\BaiduNetdiskDownload\Vocal2Midi\ffmpeg.exe`。改为
`MUPPET_FFMPEG` 环境变量 > 随程序分发 > PATH > 常见位置；新增
`ffmpeg_mux_args()` 封装「精简版 ffmpeg 的 mov muxer 必须显式 `-f mov`」。

### 六、滤镜：边缘光（bevel）真正落地到导出链

用户给了《webgal电影感滤镜1.21》文档并要求「接着改进滤镜效果」，
同时明确**「可玩包路线不做适配，滤镜只应用到视频导出」**。

文档 17~19 条配方都带 `bevel`，但导出链之前**完全忽略**这个键（no-op）。
新增 `_fx_bevel()`：alpha 通道 Sobel 取梯度 → 点积定明暗向 →
高斯模糊出光/影带 → 亮部相加、暗部相减，**放在调色之后、alpha 乘法之前**。

**两个实测纠错**：
- 方向一开始反了（亮的那侧反而变暗，130 → 103.9）→ `dot = -(gx*lx + gy*ly)`
  后 130 → 178.6；
- 强度一开始饱和（bevel=1 与 2 结果完全相同，都 +54.7）→ 改软饱和
  `la/(1+la)*2*0.55`，现在 0.3 → +18.9、1 → +40.2、2 → +50.0，单调可分。

16 个电影感预设的 bg/fig 参数全部落地（此前 `bevel*` 被导出忽略）。

### 七、Bestdori 一键导入角色（新模块 + UI 集成）

用户要求「动作数据来源 Bestdori…可以把动作全拉下来」，之后「这次做一下 UI 集成」。

**新模块 `bestdori_import.py`**（约 650 行，不依赖 Qt，可单独 CLI 跑）：
- 索引 `/api/explorer/jp/assets/_info.json`（全站 3657 套服装 / 112 个 `_general`）
- 清单 `/api/explorer/jp/assets/live2d/chara/<键>.json`
- 下载 `/assets/jp/live2d/chara/<键>_rip/<文件>`

**四个踩出来的坑**（都写进注释了）：
1. **`_rip` 后缀**：清单接口的键**不带** `_rip`，下载路径**必须带**；
2. **`.bytes` 后缀**：Unity 包里是 `*.mtn.bytes` / `*.exp.json.bytes`，
   但 `_general` 的清单接口返回的已是真名，不能重复剥；
3. **404 返回 HTML 而不是 HTTP 错误**：必须显式识别 `<!doctype`/`<html`，
   否则会把 404 页面当模型文件存下来（实测 002_general 就踩过）；
4. **`NNN_general` 没有 `buildData.asset`**：它是纯文件集合，只能走清单接口；
   因此实现为「清单优先、buildData 兜底」双路。

性能：`requests.Session` + 连接池 + 6 路并发，单文件 1.47 秒 → 0.69 秒。

**UI**：角色页右上角「从 Bestdori 导入」按钮 → 对话框（角色下拉 / 服装下拉
联网拉取 / 「下载后自动装进素材库」/ 进度条）→ QThread 后台跑，主窗口不假死。
「只拉动作/表情，不下模型」选项用于给已导入模型补动作集。
装库复用 `character_library.add_model`（自动处理 `.mtn_exp` 共享池）。
端到端实测：多惠 **34 动作 + 21 表情**，0 个 HTML 伪装文件。

### 八、DSH 联动表全面校订 + 接口路径兼容

用户要求「记得更新 ai 联动表」。逐条实测对照后发现：问题不是「漏写几条」，
而是**文档里的字段根本不存在**。

1. **端点路径对不上**：文档自 v3.6 起写 `/command`，服务端只认 `/cmd`，
   照文档调必然 404。但 `D:\scripts` 下上百个既有脚本全连 `/cmd`，直接改名会
   一次性打断它们 → **两条路径都收**，内部同一套处理。文档注明等价关系并
   补 `/ping`、`/state` 两个只读 GET。
2. **`state.get` 字段全部写错**：旧文档写的 `width`/`height`/`fps`/`duration`/
   `track_count`/`clip_count`/`dialogue_count`/`act_id`/`playhead`
   **实测一个都不存在**，真实字段只有 `tracks`/`clips`/`dialogue`/`t`/
   `playing`/`port`/`proj_w`/`proj_h`/`proj_fps`。危害在于**不报错** ——
   按文档读 `data.dialogue_count` 只会拿到 `undefined`，AI 容易判成
   「这工程没台词」然后瞎补。
3. **`project.load` 整条命令之前完全没写**，AI 不知道有它就没法接管已有工程。
4. **`voice.*` 13 条命令一条都没写**（代码里全注册着）。新增 5.6 语音整节：
   音色 vs 参考音频、`prompt_text` 是硬门槛、`voice.status` 的 `ok:true`
   只代表引擎目录在（能不能合成看 `service_ok`）、以及**明确列出没实现的**
   `voice.map`/`voice.synth`/`voice.batch`，免得 AI 反复试。
5. 补 `project.save` 的 `force`；`say` 补警告「**不收配音参数**」。
6. 通用约定改正：「所有命令在主线程执行」不准确 —— `voice.*`、`assets.query`、
   `runtime.*`、`script.import` 解析段在 HTTP 线程直跑（不改工程、不进撤销栈）。

**顺带实测出一个还没人知道的坑**（已写进 export.run）：

> **配音撑不长时间轴**。`project_duration` 只由轨道 clip 决定，
> `dialogue[].voice` 完全不参与。最后一句配音若超出轨道末尾就被截掉；
> 极端情况下 `mix_audio` **返回 `None`** —— 成品一点声音都没有，且不报错。
> 实测：轨道 4 秒 + 配音在 5.0 秒 → 返回 `None`；轨道拉到 8 秒后同一句
> 配音 RMS 5656.4 正常响。**「只有配音、没有 BGM」的工程最容易踩。**

覆盖度校订后 **74/74 命令全部有文档**（自动脚本比对代码与文档），
内部锚点全通，事实校验全过。

### 九、质量

- 回归 **26/27**（`test_render_thumb.py` 的 `-1073741819` 是 Qt/WebEngine
  崩溃，用 `git stash` 退回 HEAD 同样复现，非本版引入）
- 关键修复都有独立验证脚本（配音混音 4 场景、长片 31082 帧、BGM 循环、
  口型绑定、bevel 强度曲线、双路径等价、时间轴边界）

---

## v3.7.1（2026-11-30 深夜）总述：转场闪烁清理 + 表情眯眯眼根因 + UI 打磨 + 未保存退出守卫

本版把 v3.7.0 之后的 7 个未发布 commit 一次性定档。核心是两处用户
实测驱动的疑难杂症（转场闪烁、人物总是眯眯眼），都挖到了 SDK 层根因，
并把排查过程与测量坑写进交接文档 2.11~2.17 节。

### 转场与画面
1. **渐变转场闪烁**：旧 _scene_fade 的保护条件写反（bg_tr 只在转场窗口内
   非 None），导致窗口外整帧按黑场系数压暗，每处边界闪 2 秒。
   改为按「工程是否配置转场」判定，彻底不走旧路径；渐变黑场整体下线。
   实测转场窗口内平滑 126.8->81.2、暗帧 0 个、窗口外逐帧差 0.00。
2. **背景转场按场景各自滤镜**：前场景保持自身滤镜不变，后场景带自己的
   滤镜渐入；滤镜在 alpha 到 0.75 时先行完成，消除窗口结束时的亮度跳变。
3. **立绘不做转场**（用户明确要求）：只背景层过渡，人物 clip 边界直出。

### 表情 / 动作（重点）
4. **人物总是眯眯眼 —— 根因是表情队列条目永不退场**：Cubism2 表情条目
   的结束时刻被设成 -1（表情无时长），权重恒 1、永不退场；smile02 的
   PARAM_EYE_R_OPEN mult=0（闭眼笑）一直挂在队列里，把后续所有表情的
   眼睛连乘成 0。逐个切表情读 SDK 队列实测：修复前队列恒为 2 条、
   每条 finished=false；切表情前先 stopAllExpressions() 清旧条目后，
   队列恒为 1 条。新表情仍按 500ms 淡入，自然过渡保留。
5. **动作/表情自然过渡保留**：撤销 v3.7.15~17 的硬切（instant），恢复
   SDK 原生交叉淡化；虚拟时钟已接管 Date，导出与预览同源。
6. **BGM 淡入淡出拆分**：淡入/淡出各自独立开关（2s/0.8s/关）；同曲
   接缝不淡变（按素材路径判同一首歌）；显式写 0 不再被 sanitize 丢弃。

### 工作台 UI
7. 素材库标题按页签改名（角色/音频/背景=素材库，文本=剧情，
   滤镜/转场/特效=对应页名）；页签切换内容区淡入 150ms。
8. 工程属性「分辨率 + 帧率」合并一行，数字字号收小。
9. 批量条长文字按钮改「图标 + tooltip」，解决窄面板下文字被裁成碎片。
10. 运镜编辑器 SpinBox 改主题化、表格行高修正。
11. **未保存退出守卫真正生效**：project_dirty() 原来没有 return，
    视频窗 closeEvent 用 bool(project_dirty()) 恒为 False，守卫从不触发。
    改为返回真实 bool（工程快照比对），保存/载入后刷新基线；标题星号
    跟随真实脏状态，保存后自动清掉。

### 稳定性与联动
12. 保存防覆盖：磁盘 mtime 更新时拒绝保存，force 可强存；DSH 联动
    project.save 支持 force。
13. DSH 联动开关状态记忆、打开工程自动重连；command 扩展。
14. 回归 26/26 全绿；完整成片 12640 帧逐帧渲染 0 失败。

## v3.7.0（2026-11-28 深夜）总述：语音链 V4 + 口型 + 导出提速 + 字幕/语音截断修复

本版把此前 12 个「未发布」段落一次性定档，并合入 2026-11-28 晚的
四项实测驱动的修复。版本号在决定发版时一次性定档，开发期的
commit 不占版本号。

### 本轮新增（2026-11-28 晚）

1. **导出提速（实测驱动，非拍脑袋）**
   - 编码档可选：导出对话框加「编码」，默认 mp4v（小体积），可选
     H.264（实测快 42%，但体积 +280%，故默认不变）。
     本机 ffmpeg 是精简构建、**没有任何视频编码器**，必须走 cv2
     自带 FFmpeg 的 OpenH264；探测尺寸用 64x64（16x16 会误判成不可用）。
   - 编码与合成重叠：编码改到独立线程，合成(NW线程) ∥ 编码(1线程)，
     逐帧 sha256 比对写入编码器的像素序列完全一致，实测 -8.4%。
   - 静态素材缩放缓存：按内容指纹缓存 resize 结果，实测 -2.2%。
   - 试过并**回退**的方案：Worker 后台 deflate/toBlob 异步取像素
     （实测更慢 116s→159s）、泵 TICK_BUDGET_MS 12→24ms（真实导出无收益）。
     结论：PNG 编码放主线程就是最快的，别再折腾异步取像素。

2. **修复多行字幕打字时整行消失**
   - 现象（用户报 projects-1.mp4 7:38-8:10）：打字推进到第二行时，
     `used_x1` 只按最后一个字的 x 算，末字回到行首导致带宽塌成 70，
     整行被裁掉。11 条多行字幕共 218 个打字状态受影响。
   - 修法：带宽取所有已稳定字的最大右边界；单行字幕 834 个状态
     新旧计算完全一致（零副作用）。回归 26/26 通过。

3. **sovits 引擎与语音包做成外置可选目录**
   - 「资产 → 语音外置目录…」可指定引擎根目录与语音包目录，
     也支持手打路径；选一次记住（%APPDATA%/MuppetStudio/voice_paths.json）。
     「语音音色」对话框也有「语音包目录…」与「用引擎内置」。
   - 引擎目录只要求「像引擎」（有 GPT_SoVITS/ 或 runtime/），不强求底模齐，
     避免用户没法先指过去再补装。参考音频跟随语音包目录。
   - 没选过时行为与旧版完全一致，零回归。

4. **修复语音被截断**
   - 现象（用户报 projects.mp4）：配音只播 75%~91%，尾部 0.2~1.8s
     被切掉。根因：同一配音在工程里有两份时长，`dialogue[].voice.dur`
     是合成时按 wav 实测的真值，而配音轨 `clip.dur` 偏短；
     mix_audio 按后者切片，把尾巴丢了。
   - 修法：mix_audio 以 voice.dur 为准（仅未手工裁剪时）。10 条配音
     全部恢复真实长度，端到端导出验证有声跨度与源 wav 逐一相等。

---

## v3.7.0（2026-11-28 深夜）语音轨导进 WebGAL（需求池【语音V4】）

### 之前是什么状态

`voice_synth.py` 文件头写着「导出时把 vocal/ 拷进 WebGAL 包，start.txt
里每句台词前 emit `vocal:xxx.wav`」——那是**当初的计划**，不是实现。
实际 `webgal_export.py` 里 `vocal` 只出现在两处：

| 位置 | 实际作用 |
|---|---|
| `GAME_SUBDIRS` | 建一个**空目录** `game/vocal/` |
| 模块注释 | 说明目录骨架 |

没有一行生成 `vocal:` 指令，也没有一行把 wav 拷进包。所以配好的语音
导出成 WebGAL 游戏后**一句都不会响**，口型也跟着成了空转
（**只对口型没有语音是空中楼阁**）。

### 现在的做法

在台词循环里，每条台词前 emit 一条 `vocal:<文件名>;`，并把 wav 拷进
`game/vocal/`。走的是与 bgm/video 同一套 `_NamePool.alloc` + `copy_in`
（防重名、跨幕去重）。

四个设计决定：

1. **用 `dialogue[i].voice`，不用 tracks 里的投影**
   语音的真相在 dialogue（时间轴上那条轨是只读投影，见 video_model 的
   注释），直接读源头少一层换算。
2. **`prio 3.9`，排在台词（4）之前**
   引擎的 `vocal` 是**不阻塞**的旁白音轨，播完自然结束，不影响台词推进
   节奏。所以一条台词前跟一条就够，**不需要等它播完**——这正好符合
   「语音长度和台词节奏不必严格相等」的实际使用。
3. **脱离台词（`detach=True`）按自己的 `t` 发**
   时间轴允许语音脱离台词单独拖动。那种语音不跟台词走，贴在原台词前
   会让音频和字对不上。改成按 `voice["t"]` 发一条独立事件（仍排在
   同刻台词之前）。
4. **语音缺失只记警告、不阻断导出**
   导出绝不能因为少一个 wav 失败。缺文件 -> 跳过该条、记
   「语音缺失，已跳过: xxx.wav」，其余照常。

### 预览路径同步

`_render_scene_lines`（预览用的精简渲染）也补了 vocal 行，否则会出现
「预览说没声、导出来有声」这种两条路径不一致的情况。那个函数注释里
本来就写着「两条路必须同规格」。

### 验证

新增 `tests/test_vocal_export.py`（6 组 20 项，全过）：

| 组 | 覆盖 |
|---|---|
| 1 | 三条台词：有语音 / 没语音 / 语音缺失 —— 只有两条 emit vocal，缺失的不写进脚本但台词照常 |
| 2 | vocal 行紧跟在台词行之前 |
| 3 | detach 语音按自己的 t=5 发，落在 0s 台词之后、8s 台词之前 |
| 4 | 不同目录同名 wav 去重成 `同名.wav` / `同名_2.wav`，不互相覆盖 |
| 5 | 预览路径同样 emit vocal |
| 6 | 全工程没语音 -> 一行 vocal 都没有、无多余警告 |

真实导出实测的 start.txt：

```text
changeBg:bg.png -next;
vocal:a1_1_高松灯.wav;
高松灯:第一句;
vocal:a1_2_高松灯.wav;
高松灯:第二句;
高松灯:第三句没语音;
高松灯:第四句语音丢了;
```

vocal/ 里 2 个 wav（96044 / 76844 字节），缺失那条记了警告。

全量回归 **25/25**（跳过 `test_render_thumb`，既有：会动用户素材库）。

### 一个返回值的坑（顺手记下）

`export_game()` 返回的是**三元组** `(ok, msg, stats)`，不是 dict。
`res.get("warnings")` 会 AttributeError，要遍历三元组找那个 dict。

---

## v3.7.0（2026-11-28 深夜）口型匹配（lip sync）

### 是什么

语音驱动 Live2D 的嘴：按音频包络逐帧写 `ParamMouthOpenY`，说话时嘴动、
静音时闭嘴。数据层是 `lip_sync.py`（纯算法，不依赖 Qt/WebEngine），
渲染在页面侧，导出在 `l2d_pump` / `video_source` 一路打通。

### 为什么自己做，不用运行时那套

WebGAL 运行时**本身有口型**（`setModelMouthY` / `tA`），但两处不能直接用
（已查证 `templates/webgal_runtime/assets/index-Dcp3ZA1M.js`）：

1. 靠 `AnalyserNode` 实时抓 `<audio>` 频谱（`fftSize=256` +
   `getByteFrequencyData`），**依赖真的在播音**。导出是离线逐帧合成、
   根本没有播放，拿不到频谱。
2. 阈值是「本次播放峰值」的相对量（`OPEN_THRESHOLD = maxAudioLevel*.75`），
   要先播一遍才知道峰在哪 —— 结果不确定，同一份音频跑两次可能不一样。

导出要的是**确定性**：同一个 t 必须永远画出同一张嘴。所以在 Python 侧
离线算包络，把 0~1 的开口度直接下发，两边都不碰音频。

### 算法（`lip_sync.py`）

```
wav -> rms(10ms/跳) -> 50ms 滑动平均 -> (rms/ref)**0.6 -> 0..1
```

三个决定：

- **不用线性幅度**：`abs` 均值当开口度会让嘴碎抖、看着不像说话。指数
  0.6 把包络抬起来（1.0 太僵、0.4 长期半张，都试过）。
- **音节级平滑后再采样**：原始 10ms 包络会让嘴碎抖，50ms 窗平均后按帧率
  重采样。只平滑不削峰 —— 削峰会把「啊」和「一」抹平，嘴就成了匀速开合。
- **中日不同基准**：中文元音更开、rms 更高。`REF` zh=0.30 / ja=0.27。

**参数是实测校准的，不是拍脑袋**：拿语料库 40 段真实语音（8457 个 10ms
窗口）算 rms 分布 -> p50=0.143 / p85=0.205 / p95=0.236 / p99=0.263。
以 ref=0.30 代入，开口度落在 p50≈0.67 / p85≈0.81 / p99≈0.93，
**顶格 0%** —— 既不长期大张，也不纹丝不动。

### 数据模型

figure clip 上挂一个字段：

```json
"lip": {"voice": "vc:0", "gain": 1.0}
```

- `voice` 指向 `voice_clips()` 的投影 id（`vc:<台词下标>`），不是音频路径。
  **理由**：语音的真相在 dialogue 里，用户改台词时间/换音色，lip 自动
  跟着走；记路径的话换音色后立绘还指着旧文件。
- `gain` 是这句话的开口度倍率（0.3~2.5 钳位），喊叫可以调大。
- sanitize：只收 `^vc:\d+$`，脏值丢键不丢 clip（防路径注入）。

API：`VM.lip_bindings(proj)` / `VM.voice_clip_by_id(proj, vid)`。

### 渲染侧（`stage_preview.html`）

`_writeMouth()` 两套 API 都试，**这是实打实的坑**（探针实测）：

| | Cubism 2 | Cubism 3+ |
|---|---|---|
| 写入方法 | `setParamFloat` | `setParameterValueById` |
| 参数名 | `PARAM_MOUTH_OPEN_Y` | `ParamMouthOpenY` |

只写 `setParameterValueById("ParamMouthOpenY")` 在 Cubism2 模型上方法
不存在 -> 抛异常 -> 被 try 吞掉 -> **静默无效**（实测 maxdiff=0）。
现在先用 `getParamIndex` 确认参数存在再写，写没写上有据可查。

驱动路径两条：

- 导出（手动时钟）：`seek()` 里 `update` 之后、`render` 之前写
- 实时预览（自动时钟）：低优先级 ticker 回调，每帧末补写

### 修掉的一个既有 bug：`render()` 不确定

`render()` 原来不开手动时钟，模型吃墙上时间 —— **连续抓 6 次同一参数，
画面尺寸一路 333→332→331→330 地漂**，逐次 maxdiff=255。意味着呼吸/眨眼/
发丝物理在两次抓图之间推进了，任何像素级验证都无法归因。

现在改为：开手动时钟 -> seek 到固定相位 -> 抓图。同一 state 逐位相同
（实测 8 次全同）。

### 顺带记录的几个坑（都花过时间）

1. **`slots is not defined`**：宿主页是 `<script type="module">`，
   `slots`/`vclock`/`app` 都是模块私有。外部 `runJavaScript` 在全局作用域，
   手写 JS 碰它们一律报错，而 **runJavaScript 会把异常吞成空字符串** ——
   好几轮诊断因此拿到空结果、白跑。凡是要看内部状态的一律写进页面源码。
2. **`seek` 同 k 不走步**：循环条件是 `s.k < target`，同一 k 重复请求时
   `steps=0`，循环体里的 `_applyLip` 从不执行 -> 换了 lip 表画面纹丝不动，
   但参数读出来又是对的。已在 seek 里加补写支路。
3. **`update` 会推 `elapsedTime`**：vclock 只接管 `Date.getTime`，管不到
   `model.elapsedTime`。补写支路必须存下/还原它，否则同一 k 反复请求会
   一帧帧往前走（实测连续 5 次同参数、画面每次差 255）。

### 验证

| 项 | 结果 |
|---|---|
| `tests/test_lip_sync.py`（新增 40 项） | 全过 |
| 真机渲染：嘴闭 vs 嘴开 | maxdiff=148，差异集中在 8x8 网格的 6 格内（最密格占 47%），**中位 y=27% x=50%（脸部正中）** |
| 8 个模型全测 | **8/8 有反应**（4 个 maxdiff=255，4 个裁剪框变化） |
| 导出路径 `render_animated` | maxdiff=148，同 k 逐位一致，逐帧推进画面在变 |
| 全量回归 | **24/24**（跳过 `test_render_thumb`，既有：会动用户素材库） |

单测覆盖：包络/静音门限/缓存/中日基准/offset 语义/异常输入/lip 字段
sanitize/路径注入/gain 钳位/round-trip/空工程。

### 已知限制

- 只对 **Live2D 模型**有效。定格图（`l2d_prefetch`）是一张静态缓存图，
  PNG 立绘没有嘴部参数，这两类调不动。
- **依赖语音轨**。目前 WebGAL 导出**不会**写出 `vocal:` 指令（见下），
  所以口型只在工作台预览和本地视频导出里有效。

### 未做（口型的直接依赖）

**语音轨还不会导进 WebGAL**。`webgal_export.py` 里 `vocal` 只出现在建
目录的 `GAME_SUBDIRS` 和注释里，没有一行生成 `vocal:xxx.wav` 指令，
也没拷 wav 进包。`voice_synth.py` 文件头写的「导出时把 vocal/ 拷进
WebGAL 包」是当初的计划（需求池【语音V4】），至今未实现。
**只对口型没有语音是空中楼阁** —— 这是下一件该做的事。

---

## v3.7.0（2026-11-28 深夜）修「实时预览要按空格才刷新」

### 现象

用户报：实时预览的画面必须按下空格（播放/暂停）才刷新。

### 根因：防抖被播放帧率**饿死**

`WebPreviewView.apply_state` 原来是**纯防抖**：

```python
if force: self._do_apply(proj, t)
else:
    self._pending_apply = (proj, t)
    self._deb.start()          # 每次调用都重置 80ms 单次定时器
```

而播放时 `_advance` 每帧调一次（`1000/fps` ≈ **33ms**），
`DEBOUNCE_MS = 80` **大于** 33ms，于是：

- 每 33ms 就 `start()` 一次，单次定时器被无限重启
- 80ms 永远差 47ms 到不了 -> `_flush_apply` **一次都不执行**
- 画面完全冻住
- 一停播放，调用停止，80ms 后定时器终于到期 -> 推一帧

**所以「按空格才刷新」正是它的准确表现。**

> 这不是性能问题，是**节流策略选错**：防抖（debounce）适合
> 「用户停手后再执行」（如输入框搜索），不适合「持续高频事件」——
> 后者必须用前沿 + 尾沿节流（throttle）。

### 修法

`apply_state` 改为**前沿 + 尾沿节流**，并区分播放/拖动：

| 场景 | 行为 |
|---|---|
| `playing=True` | **不节流**，每帧都推（画面要跟手） |
| 拖动时间轴（非播放） | 距上次落地 ≥80ms -> 立刻推（前沿）；否则挂尾沿，**已在计时就不重置** |
| `force=True` | 跳过节流（工程切换/离场急清/页面就绪首推） |

尾沿保证「最多 80ms 一定落地一帧**最新**状态」——推的是
`_pending_apply` 里的那份，所以**不丢帧**。

配套：`video_workbench._sync_real_preview` 把 `playing` 传下去
（原来是 `apply_state(view, t)`，现在 `apply_state(view, t, playing=bool(self._playing))`）。

### 验证

新增 `tests/test_preview_refresh.py`（6 组）：

| 项 | 结果 |
|---|---|
| 播放中 30 帧 | 全部落地 **30 次**（旧实现 = **0 次**） |
| 拖动 20 次（每 10ms） | 只落地 3 次，定时器只为「每次真落地之后」重挂（start 3 次，旧实现 20 次） |
| 尾沿补帧（真 QTimer + 事件循环） | 40ms 后补上，且补的是最新那份 t |
| `force=True` | 连续 3 次全部立刻落地 |
| 降级后 | 零流量 |
| 播放/暂停来回切 | 播放帧一帧不丢 |

**测试有区分力**：把旧实现套进同一场景跑，播放 30 帧落地
**0 次**（脚本：`_scratch/prove_old_bug.py`）。只断言新行为、
不验证旧行为会失败的测试是不可信的，这一步不能省。

### 顺带修两个一直跑不起来的测试

| 文件 | 问题 | 修法 |
|---|---|---|
| `tests/test_voice_commands.py` | 第 63 行后凭空多缩进 4 格 -> `IndentationError`，**整个文件从没跑通过** | 去掉多缩进；断言数 11->13（新增了 `voice.refs.sel/unsel`），并把这两个加进注册检查 |
| `tests/test_voice_probe.py` | `detail` 里存的是 `ProbeDetail` dataclass，测试用 `["status"]` 下标 -> `TypeError` | 改属性访问 `.status` |

### 现状

测试 **23 / 24**。唯一失败 `test_render_thumb.py` 是**既有的**
退出崩溃（所有断言全 PASS，进程退出时 `0xC0000005`，stderr
`Release of profile requested but WebEnginePage still not deleted`），
已用 `git stash` 在干净 HEAD 上复现，**与本改动无关**。
根因是 `QWebEngineProfile` / `QWebEnginePage` 的销毁顺序，
待单独修。

---

## v3.7.0（2026-11-28 深夜）收进千早爱音 748 段日文素材（Anon 干声）

### 来源

`D:\BaiduNetdiskDownload\MyGO!!!!!游戏干声素材\Anon干声素材.zip`（461.9MB）
解压 `anon.WAV` 788.6MB / **78.1 分钟**（Rana 的 4.7 倍）

### 处理链（复用 Rana 那轮的全部经验）

1. 切片：`slicer2.Slicer` 类（绕开 `main()` 的 numpy bug）+ 三元组解析
   907 片 -> 过滤 3~10 秒 -> **755 片**（61.9 分钟有效语音）
2. **声纹一致性**（抽 120 片）：最低 **0.700** / 中位 **0.908**，
   **低于 0.55 的 0 片** -> 确认全是同一个人
3. 全量转写 755 片：**ja 751 / "en" 4**（那 4 片是
   `Ah`/`Uhhhh`/`Ssssss` 这类语气词的误判，置信度只有 0.33~0.59）
4. **清理垃圾**（7 个）：纯语气词（`Ah`/`Ssssss`/`UhhhhMmmmm`/`ふん`/`無理`…）、
   转写为空退化成文件名的（`anon_0357`/`anon_0420`）。
   **为什么必须删**：没有实际语音内容的参考音频会让克隆效果极差
5. 过滤后 **748 段**，两个位置（引擎目录 + 用户数据目录）各一份

千早爱音现在 **753 段**（ja 748 + zh 5），全部 `prompt_ok=True`。

### 踩坑（这轮新的）

1. **转写管道缓冲** —— 第一轮跑 755 片，我用 `Select-Object -Last N` 看
   重定向输出，它要等进程结束才显示，导致全程看不到进度，35 分钟后
   误判「卡住」把它杀了。实际已跑到 **700/755**。

   **修复**：改成**每片落盘的 jsonl**（`fsync`），被杀最多丢 1 片；
   支持断点续跑；日志写文件、用别的方式查看。

2. **DSH 会话重启会清理后台任务** —— 第一轮的进程就是被会话重启带走的
   （exit 1、无报错 traceback）。

   **修复**：改用 `Start-Process` 独立启动，脱离 DSH 生命周期。

3. **`%APPDATA%` 的 `%` 会撞 `%` 格式化** ——
   `r"%APPDATA%..." % (ROLE, LANG)` 报 `ValueError: unsupported format
   character 'A'`。改用 `os.path.join` 拼。

### 验证

22 套测试全过；模块导入 57/57；启动烟测通过。

**DSH 真机全链路**（AI 实际会走的路径）：

| 步骤 | 结果 |
|---|---|
| `voice.refs(role, lang=ja)` | 只列千早爱音 748 段，全部 `prompt_ok=True` |
| `voice.refs.sel` | 强制 prompt_text 校验通过，报 `lang=ja` |
| `voice.refs.pick` | `usable=True`, `lang=ja` |
| `synth_line` 日文台词 | 2.30s，`prompt_lang=ja`，无降级警告 |
| `synth_line` 中文台词 | 2.50s，**跨语种 `prompt_lang` 仍 ja**，无降级警告 |

试听：`_scratch/ab/千早爱音__Anon素材.wav`

### 全库现状

**8 角色 / 938 段 / zh 16 + ja 922**

| 角色 | 段数 | 语种 |
|---|---|---|
| 千早爱音 | **753** | ja 748 + zh 5 |
| 要乐奈 | **174** | ja 174 |
| 其余 6 个 | 11 | zh 11 |

### 未做

- Soyo/Taki/Tomori 三包还在 `.qkdownloading`（190/176/401 MB）
- 千早爱音日文素材还没在 UI 上按语种展示

---

## v3.7.0（2026-11-28 深夜）参考音频加语种分类 + 收进要乐奈 174 段日文素材

### 为什么必须加语种

之前所有参考音频都是中文台词，`voice_refs` 里**没有语种概念**。
现在加入日文素材（要乐奈的游戏干声），必须分开 —— 因为 GPT-SoVITS 的
`/tts` 里 **`prompt_lang` 必须和参考音频的语种一致**（引擎 `assert
prompt_lang in configs.languages`，语种错了韵律对不齐）。

存法：`refs/<角色>/<语种>/<说话内容>.wav`
老结构 `refs/<角色>/<内容>.wav` 视为 `zh`（向后兼容，不用改名）。

为什么用子目录而不是文件名前缀：

- 文件名要保持「说话内容」（`prompt_text` 从它推导），再加前缀会污染
- 子目录能整批移动/删除，操作直观
- 老文件不用改名，不破坏已有数据

### `voice_refs` 改动

- `LANGS` / `LANG_DEFAULT` / `LANG_NAMES` / `_norm_lang`（认
  `ja`/`jp`/`日文`/`japanese`…）
- `_role_dir(role, root, lang)` + `_lang_dirs(role)`
- `refs_for(role, root, lang)` —— 每条带 `lang` 字段，可按语种过滤
- `roles()` 改成**递归下语种子目录**（只看一层会把 `refs/<角色>/ja/` 漏掉，
  踩过：导入要乐奈后她压根不出现在列表里）
- `lang_of_path(path)` —— 从路径反查语种（合成时调用方只有路径）
- `refs_by_lang()` —— 按语种分组统计
- `stats()` 走 `refs_for`（含语种），加 `langs` 分布

### `voice_synth` 改动（关键）

`prompt_lang` 之前的取值是 `prompt_lang or lang`（`lang` = **台词语种**）。
但参考音频的语种和台词语种是两回事 —— 中文台词配日文参考时，
`prompt_lang` 必须是 `ja`。改成：

```python
prompt_lang or ref_lang or lang
```

优先级：显式传 > 参考音频语种 > 台词语种（兜底）。
`info` 里同时报 `text_lang` / `prompt_lang` / `ref_lang`，便于排查。

### DSH 层

- `voice.refs` 支持 `args.lang`（`zh`/`ja`）过滤，返回里带 `by_lang` 分组
- `voice.refs.sel` / `voice.refs.pick` 的返回带 `lang`

### 收进要乐奈的日文素材

来源 `D:\BaiduNetdiskDownload\MyGO!!!!!游戏干声素材\Rana干声素材.zip`
（89.7MB，里面是 `rana.WAV` 16.7 分钟 + `TEENAGE RIOT人声.WAV` 2.3 分钟）

处理链：

1. **文件名是 GBK 编码** —— zip 里第二条显示成 `TEENAGE RIOT╚╦╔∙.WAV`，
   用 `cp437 -> gbk` 还原成 `TEENAGE RIOT人声.WAV`（这也是那个「格式问题」
   提示的来源）
2. 切片：用引擎的 `slicer2.Slicer`，但**它的 `main()` 有 bug** ——
   `librosa.load(mono=False)` 返回 2D，切出的 chunk 是 list 而非 ndarray，
   直接 `chunk.shape` 会 AttributeError。不改引擎（第三方代码，改了升级会丢），
   自己调 `Slicer` 类 + 处理 numpy 转换。
   218 片 -> 过滤 3~10 秒 -> **174 片**
3. **声纹一致性验证**（ERes2NetV2）：174 片与中心的相似度
   最低 **0.705** / 中位 **0.929** / 最高 **0.966**，**低于 0.55 的 0 片**
   -> 确认全是同一个人，可以整批归要乐奈
4. **语种确认**：抽样 20 片转写，**100% 判为 ja**（置信度 0.84~0.99），
   内容与要乐奈人设吻合（`猫は気まぐれ` / `ライブやる` / `ともり`）
5. 全量转写 174 片（指定日文），**0 片转写为空** -> 都能按内容命名
6. 导入 `refs/要乐奈/ja/`，文件名 = 日文内容

要乐奈现在 **174 段日文参考，全部 `prompt_ok=True`**。

### 验证

22 套测试全过（`test_voice_refs` 新增语种各分支 + `roles` 递归 +
`lang_of_path` + `refs_by_lang` + `stats.langs`）；模块导入 57/57；
启动烟测通过。

**端到端真机**：

| 场景 | text_lang | prompt_lang | 结果 |
|---|---|---|---|
| 日文台词 + 日文参考 | ja | **ja** | 合成 1.94s，无降级警告 |
| **中文台词 + 日文参考** | zh | **ja** | 合成 1.46s，**跨语种可用** |

显式传 `prompt_lang` 能覆盖。

### 踩坑备忘

- `slicer2.py` 的 `main()` 有 numpy 转换 bug，用它的 `Slicer` 类绕开
- `Slicer.slice()` 返回的是 **[ndarray, start, end] 三元组**，不是 ndarray
  （直接 `np.asarray` 得到 `dtype=object`，`sf.write` 报错）
- zip 里的中文文件名是 GBK，要 `cp437 -> gbk` 还原
- `roles()` 必须递归语种子目录，否则 `refs/<角色>/ja/` 结构整个人消失

### 未做

- 同目录还有 Anon/Soyo/Taki/Tomori 四个角色的素材包，但都是
  `.qkdownloading` 未下载完（180/190/176/174 MB）
- `TEENAGE RIOT人声.WAV` 是歌曲，不适合当参考音频，未纳入
- 参考音频的语种还没显示在 UI（`voice_refs_ui` 仍按角色平铺）

---

## v3.7.0（2026-11-28 深夜）时间轴语音轨：默认跟台词，可解锁为独立

### 之前只有「台词表的语音列」

它能回答「这句配音了吗」，但不能回答「这段语音在时间轴的哪个位置、
怎么和画面对齐、能不能拖动」。本轮补上真正的时间轴语音轨（用户选 C 方案）。

### 设计核心：语音轨是 `dialogue` 的**投影**，不写进 `proj["tracks"]`

为什么不存进 tracks：

- 存了就有两份真相（`dialogue` 的 `t` 和 clip 的 `start`），必然不一致
- 默认要「跟台词走」，存下来就得每次改台词都同步更新 clip，容易漏
- 删除台词时还要记得删 clip，多一处能出错的地方

代价：语音轨是**只读投影**，编辑动作翻译成对 `dialogue` 的修改
（移动 → 改 `dialogue[i].t` 或 `voice["t"]`）。这是有意的：
语音的真相永远在 `dialogue` 里，只有一处。

### 两种状态

| 状态 | 语义 |
|---|---|
| `detach=False`（默认） | 起点 = 台词行的 `t`，实时算。拖语音 clip 等于拖台词，永远对齐 |
| `detach=True` | 语音有自己的 `t`，可偏离台词。用于「旁白提前」「台词前奏」。此时改台词 `t` 不再影响语音 |

### 新增 API（`video_model`）

```
voice_clips(proj, aid)              -> [clip...]  投影（按起点排序）
voice_track(proj, aid)              -> 轨道描述 | None
voice_set_detach(proj, i, detach, t) -> (ok, msg, data)
voice_move(proj, i, new_t, aid)     -> (ok, msg, data)  按 detach 分流
VOICE_TRACK_ID = "vc1"
```

clip id 用 `vc:<台词下标>`（稳定，拖动/选中都靠它）。

### `sanitize` 的退化规则

```
detach=True 但没给 t   -> 丢弃 detach（否则语音无处安放）
detach 是脏值         -> 当 False（保守：保持跟台词）
detach=True + 负 t    -> 丢弃 detach
```

即：**只有显式 `t >= 0` 才认脱离**，其余一律退回默认行为。

### 时间轴接入（`clip_timeline`）

- `CLIP_COLORS` 加 `"voice"` 青蓝（与音频轨的绿区分）
- `_tracks()` 末尾追加语音轨投影（不写进 `proj["tracks"]`）
- `voice_clips_for_render()` 把语义数据转成渲染器认识的 `source.kind` + `wave`
- `_voice_wave()` 读 wav 包络（归一化 0..1），带 `(path, mtime)` 缓存
- 拖动分流：`_move_one()` 认 `vc:` 前缀 → `VM.voice_move`；其余走 `move_clip`
- 成组移动时把语音 clip 摘出来单独处理（它不在 `tracks` 里，`move_clips` 找不到）
- 面板 API：`set_proj_dir` / `set_voice_track_visible` / `has_voice` /
  `selected_voice_index` / `voice_detach_selected`
- 工作台在构造和每次 `self.proj_dir` 赋值时同步给时间轴（共 6 处）

### 验证

新增 `tests/test_voice_track.py`，共 **22 套测试全过**；模块导入 57/57；
启动烟测通过。覆盖：

- 投影不进 tracks（tracks 里没有 `kind=voice`）
- 默认跟台词：改台词 `t` → 语音跟着走
- 脱离后：改台词 `t` 不再影响语音
- 绑回：清掉 `detach`/`t` 字段，重新跟随
- 拖动分流：未脱离拖=改台词；脱离后=只改语音
- `sanitize` 四种边界
- 时间轴：语音轨出现/在最下/可隐藏/无语音时不出现空轨
- 选中判定（`vc:0` → 0；`v1:1` → -1）+ 面板脱离接口
- 渲染适配 + 波形读取 + 缓存命中

**波形渲染已实际验证**：造 3 段真 wav（带起伏）→ offscreen 渲染成
1100×260 PNG → 统计到 **1616 个语音色（`#2f8f9d`）像素**，3 段 clip 各读出
512 点波形。

### 测试踩的坑

`voice_clips` 按起点**排序**，改了某条的 `t` 之后下标会变 —— 断言要按
`src_index` 找，不能按下标找。一开始两条断言挂在这上面。

### 未做（留给后续）

- 语音 clip 的左右边缘裁剪（trim）—— 现在是拖动移动，不改时长
- 双击语音 clip 跳到台词行（工作台的 `clip_activated` 还没接语音）
- 语音轨的隐藏/静音在导出时的语义

---

## v3.7.0（2026-11-28 深夜）DSH 联动强制要求 prompt_text + 千早爱音补样本

### 一、DSH 联动必须有 prompt_text（不能静默降级）

上一版只在 `voice_synth` 里加了自动推导 + 降级提示。但 DSH 联动是 **AI 控制**：
它看不见听感，一旦静默降级成 `naive_infer`，只会觉得「输出好像有点怪」，
没法自己发现是参考音频的问题。所以 DSH 层要**拒绝**，而不是降级。

新增 `voice_refs.require_prompt(role, name="", override="") -> (ok, path, pt, msg)`：

- `ok=False` 时 msg 说明差什么（如「文件名不是说话内容，请改用按内容命名的
  参考音频，或显式给出 prompt_text」）
- `override` 显式传文本时以它为准（AI 可以从列表里取，或自己写）

接了三个 DSH 命令：

| 命令 | 行为 |
|---|---|
| `voice.refs.sel` | 选定前先 `require_prompt`，配不出就**拒绝选定** |
| `voice.refs.pick` | 返回 `prompt_text` / `prompt_ok` / `usable`，AI 一眼看出能不能用 |
| `voice.refs.add` | 导入时就标出 `prompt_ok`，并在 msg 里提醒 |

`refs_for` 的每条结果也带 `prompt_text` / `prompt_ok` —— AI 看列表就知道
哪段能选、哪段不能，不用先试错。

### 二、千早爱音补 4 段可用样本

之前只剩 1 段（3.96s），没法挑选。`_去BGM` 里的 `spk_3` 试过归并 —— **不行**
（说的是日文、声纹更像高松灯 `0.6405` vs 千早爱音 `0.4631`）。

改用现有那段当种子，合成 4 段**内容平稳**的句子当参考音频。
**先做了二次克隆的 A/B 验证**（合成产物再当参考 = 特征被再放大一次，可能失真）：

| 参考 | 时长 | 过零率 | 谱通量 |
|---|---|---|---|
| 基准（原始段） | 3.40s | 0.1051 | 605.9 |
| 001 | 3.24s | 0.1157 (**+10%**) | 407.3 |
| 002 | 3.52s | 0.1197 (**+14%**) | 366.5 |
| 003 | 3.32s | 0.1017 (**-3%**) | 413.6 |
| 004 | 3.28s | 0.1154 (**+10%**) | 378.7 |

过零率偏差都在 ±15% 内（辅音清晰度没退化）；谱通量低一些（音节边界不如
原始素材锐利），但同长度同静音率，听感没有明显变闷。

**结论：可以用，但只是过渡方案** —— 它不含新信息，只是把那一段的音色特征
放大。长期还是要有真人样本。

4 段都按**说话内容**命名（不是 `001_4.2s.wav`），这样 `prompt_text` 能推导
出来 —— 否则在 DSH 里不可用（正是本轮第一部分要防的事）。

导入后千早爱音有 **5 段可选，全部 `prompt_ok=True`**。

### 三、验证

- 21 套测试全过（新增 `require_prompt` 各分支 + DSH 拒绝非法选定 +
  `pick` 的 `usable` 断言）；模块导入 57/57；启动烟测通过
- **端到端真机**：`voice.refs.sel` 选新素材 -> `prompt_ok=True` ->
  `voice.refs.pick` `usable=True` -> `synth_line` 合成 4.66s ->
  引擎日志「实际输入的参考文本: 今天天气很好，我们一起去练习吧，
  等会儿在车站见。」且 **无 `Prompt free` 降级警告**

### 工具备忘（这次踩的）

`GPT_SoVITS/sv.py` 的 `compute_embedding3(wav)` 要求 wav 是 **[batch, samples]**
二维（源码按第一维遍历 `for wav0 in wav`），传一维会报
`too many indices for tensor of dimension 1`。另外它的 `sv_path` 是相对
`os.getcwd()` 的，必须在引擎根目录下跑。

---

## v3.7.0（2026-11-28 深夜）修 prompt_text 一直为空（口齿不清的主因）

### 问题

`voice_synth` 里 `prompt_text` 写死成 `""`：

```python
"prompt_text": "",
```

看着人畜无害，实际会让引擎降级到 `naive_infer`（日志里那句
`Warning: Prompt free is not supported batch_infer! switch to naive_infer`），
参考音频的**文本韵律不参与对齐**，合成容易吞字、口齿不清。

用户听过 `prompt空` / `prompt有` 的对照，确认「prompt 有明显优于 prompt 空」。

### prompt_text 从哪来

它就是**参考音频里说的那句话**。我们的参考音频本来就用说话内容命名
（`voice_refs` 的设计约定），所以：

- 文件名去扩展名 = `prompt_text`，不用另存一份映射
  （单独存「文件名 → 文本」会有一致性问题：改名就不同步）
- 引擎自带的 `ref.wav`、纯编号命名（`001_xxx.wav`）推不出来 → 返回 `""`
  这种情况仍降级，但**必须告诉用户**，不能静默变差

新增 `voice_refs.prompt_of(path)` / `prompt_for_role(role, name)`：

- `prompt_of` 负责「路径 → 那句话」
- `prompt_for_role` 两者配套返回，避免调用方只拿路径却忘了 `prompt_text`

### `synth_line` 改动

- 新增 `prompt_text` 参数（`None` = 自动推导；显式传则覆盖，用于纠正转写错字）
- `info` 里带 `prompt_text` 和 `prompt_text_ok`
- 降级时 `msg` 追加提示：「参考音频没有可用文本，已降级为 naive 推理，
  吐字可能发虚」—— 用户听出问题时要能对上原因

### 素材清理（用户试听确认）

删掉千早爱音两段有问题的参考音频：

- `她又进入蟑螂模式了…`（用户听出质量问题）
- `怎么了怎么了，性感的我让你害羞了吗`（用户要求删）
  - 该段 RMS **-12.4dB**，比其他段高 **7.6dB**，明显不是同一批归一化产物
    （同批素材统一 -20dBFS），来源是切片合集，没做过响度归一

顺带统一命名：两个位置（引擎目录 / 用户数据目录）同一段的文件名不一致
（用户改过其中一份），已统一成修正后的转写。名字不一致会让 `select_ref`
按名字找的时候对不上，改名后之前的「已选」就失效。

清理后千早爱音剩 1 段：
`我来这儿是有事要跟你说的,素世好像把你当成了博士的切片.wav`（3.96s）

### 验证

- 21 套测试全过（`test_voice_refs` 新增 `prompt_of` 各分支 + `synth_line`
  接线断言）；模块导入 57/57；启动烟测通过
- **端到端真机**：引擎日志出现「实际输入的参考文本: …」，
  且 **`Prompt free` 降级警告消失**（关键证据）
- 显式传 `prompt_text` 能覆盖；传空时 `info.prompt_text_ok=False` 且 `msg`
  有降级提示

### 顺带说明（留给后续 / 需求池）

同期实测发现几个相邻问题，本次**未改**（避免把「修 bug」变成「调参」）：

| 发现 | 数据 |
|---|---|
| `repetition_penalty=1.0` | 同一句生成 **34.7 秒**（正常 5~7 秒），失控重复。当前默认 1.35 是对的，别调低 |
| 保守采样 `top_k=5/top_p=0.85/temp=0.7` | 8.34 秒、静音 **78%**，拖沓 |
| 素材库音量异常 | `怎么了`（已删 -12.4dB）、`凑友希娜`（-23.9dB） |

`D:\下载\声纹分离_二游木柜子P1_去BGM` 里有 **28 段做过 MSST 去 BGM +
响度归一**的素材，质量更好，但**里面没有千早爱音**（只有丰川祥子/椎名立希/
长崎素世/长崎素世夹/高松灯 + 未命名的 spk_3、spk_7）。

---

## v3.7.0（2026-11-28 深夜）参考音频选取开放给 DSH 联动

### 问题：上一版参考音频只能「查」不能「定」

- `voice.refs.pick` 只是**问一下**现在会用到哪段，不改变任何状态
- 具体用哪段是 `pick_ref` 里硬编码「取第一段」

所以 DSH 联动没法真正控制合成用哪一段参考音频 —— AI 只能读，不能选。

### 选定语义（持久化）

新增「已选」记忆：`<voice>/refs/_selected.json` → `{"角色": "文件名.wav"}`

为什么要有记忆（而不是每次传参）：

- 用户对同一个角色会反复用同一段（哪段清楚、哪段带杂音，试一次就知道），
  每次都从列表里挑太烦
- DSH 联动和 UI 用同一份口径，不会出现「UI 里选了、DSH 不知道」
- 进程重启后仍然生效

### `pick_ref` 优先级（从高到低）

1. 显式传入的 `name`（调用方明确指定）
2. **该角色已选的**（`select_ref` 记下的）
3. 该角色的第一段（按名字排序）
4. `""` → 调用方自己决定报错还是回退引擎 `ref.wav`

指定了 `name` 但找不到 → 返回 `""`，**不静默换别的段**（换掉了用户会以为
是自己选错了，比直接报错更难查）。

### 新增 API（`voice_refs`）

```
select_ref(role, name)    -> (ok, msg, info)  选定（name 必须是已有的段）
clear_selection(role="")  -> (ok, msg, data)  清掉（留空 = 全部）
selection_of(role)        -> str
selections()              -> dict
```

### 新增 DSH 命令（现共 13 个）

```
voice.refs.sel    role + name   **选定**该角色用哪段（写入记忆）
voice.refs.unsel  role（可空）   清掉已选（留空 = 清全部）
```

同时增强已有命令的返回，让 AI 能分清「选定的」和「兜底第一段」：

- `voice.refs` → 每个角色条目带 `selected`，顶层也有 `selected` 表
- `voice.refs.pick` → 返回 `selected`（记的是哪段）和 `is_selected`

### 界面

`voice_refs_ui` 每行加「用这段」按钮；已选的那行显示 ✓ 和「已选定」标记；
工具条加「取消选定」；标题栏摘要显示「已选定 N 个」。

### 验证

- 21 套测试全过（`test_voice_refs` 新增选定/清除/优先级/拒绝不存在 等断言）；
  模块导入 57/57；启动烟测通过
- **端到端真机（关键）**：选 A 段合成 → 选 B 段合成 → **比对 PCM**：
  相关系数 **-0.0191**、74.4% 采样有差异、最大差 21268。
  这证明参考音频**真的影响了合成结果**，不是只改了状态。

  只比 `rawA != rawB` 举证力太弱 —— 两次字节数恰好一样（124204），
  差异可能只是头部字段。所以直接比 PCM。

### 顺带修掉一处素材缺失

`%APPDATA%/MuppetStudio/voice/refs` 那份少了 2 段（规范化那一步崩过，
只处理了一部分），千早爱音只剩 1 段。已从引擎目录按内容 sha256 反向补齐，
两边都是完整 14 段。

---

## v3.7.0（2026-11-28 深夜）参考音频库：按角色管理克隆样本

### 修掉的隐患：所有角色都在用凑友希娜的声音当克隆样本

GPT-SoVITS 是**克隆式** TTS：音色权重决定「像谁」，**参考音频**决定
「用哪段话克隆」。原来的实现只认引擎自带的 `ref.wav`：

```python
_find_ref_audio() -> root/ref.wav 或 voices/ 里第一个 wav
```

而 `ref.wav` 实测是**凑友希娜**的声音（和
`切片合集\ykn\我告诉你，你真的玩大了…围裙.MP3` 是同一句话的两版）。
所以不管切到哪个角色音色，参考音频永远是凑友希娜 —— 音色会串。

### 参考音频升为一等公民

新增 `voice_refs.py`：

- 按**角色**分目录：`<voice>/refs/<角色>/<说话内容>.wav`
- 文件名用**说话内容**（用户要求）。参考音频通常要配 `prompt_text`
  （参考音频里说的那句字），文件名就是那句话，不用另记；
  编号命名（`001_xxs_ys.wav`）看不出内容，重名也没法排查
- 提供 `import` / `validate` / `remove` / `pick` / `stats`

`voice_synth.synth_line()` 新增 `ref_role` / `ref_name`，按角色挑参考音频；
没有该角色的参考音频时退回引擎 `ref.wav`，并**明确提示音色会串**。

### 已导入素材（14 段 / 7 个角色 / 共 67.9 秒）

- 声纹分离目录 12 段（6 个角色），用 faster-whisper 转写后按内容命名
- 千早爱音：`怎么了怎么了，性感的我让你害羞了吗.wav`
- 凑友希娜：`我告诉你你真的玩大了现在命令你去给我穿围裙.wav`

全部统一成 **32kHz 单声道 16-bit PCM**（引擎输出就是这个规格）。

### 三个踩过的坑

1. **32-bit float WAV 读不了** —— Python 的 `wave` 模块只认 PCM（format 1），
   遇到 format 3 直接抛 `wave.Error: unknown format: 3`。千早爱音那段就是
   这个格式，会让**整批参考音频「读不出来」**。改成自己解析 RIFF 头，
   支持 PCM / IEEE float / `WAVE_FORMAT_EXTENSIBLE`。
2. **素材目录和引擎目录是两个概念** —— 中间有一版把 `refs_root` 和
   `fallback_ref` 都指向同一个 base，结果「回退到引擎 ref.wav」永远失败。
   现在：`refs` 用素材目录（`%APPDATA%`，引擎没装时也在），`ref.wav`
   用引擎目录。
3. **多根查找要去重** —— 素材可能同时存在于引擎目录和用户数据目录
   （迁移期），按路径去重会把同一段数两遍（统计翻倍）。改成按**内容
   sha256** 去重。

### 角色名归一化

音色名和参考音频目录的角色名写法不一样：

| | 写法 |
|---|---|
| 音色 | `Mujica_豊川祥子_白_v2pp`（日文原字） |
| 参考音频 | `丰川祥子`（简体中文） |

`normalize_role()` 去前后缀 + 内置简繁表 + 只留字母数字汉字；
`match_role()` 用**最长匹配** —— 「长崎素世_夹」必须优先于「长崎素世」，
否则夹子音的参考音频会被普通的抢走。

（不用 opencc：开发机的 Python 3.12 没装，引擎 runtime 里的只在引擎进程
可用。一张小表够用。）

### 界面

`voice_refs_ui.VoiceRefsDialog`：按角色分组的卡片列表，每段显示文件名
（=说话内容）+ 时长 + 试听 + 删除；顶部导入区带实时校验。
入口在「语音音色」对话框的「参考音频…」按钮。

### DSH 联动

新增 4 个命令（现共 11 个）：

```
voice.refs       按角色列出参考音频
voice.refs.add   导入一段
voice.refs.rm    删除一段
voice.refs.pick  给某角色挑一段（合成用）
```

### 验证

- 新增 `tests/test_voice_refs.py`（RIFF 头解析 / 导入 / 归一化 / 多根去重 /
  DSH 接线 / 合成选参考），**21 套测试全过**；模块导入 57/57；启动烟测通过
- **端到端真机**：起引擎 -> 切千早爱音音色 -> 用**她的**参考音频合成
  4.60 秒音频；切高松灯 -> 用**她的**参考音频合成 4.44 秒音频
- 不存在的角色 -> 退回 `ref.wav` 并提示「音色会串」

素材不进 git（`.gitignore` 追加 `/voice/`、`/refs/`、`*.ckpt`、`*.pth`）。

---

## v3.7.0（2026-11-28 深夜）语音引擎分四档发行（9.3GB -> 2.8~4.0GB）

需求池【语音引擎分档】落地。**端到端真机验证**：原始引擎 -> 构建 -> pip 装
torch -> 起服务 -> 合成中文成功。

### 四档实测体积

| 档 | 引擎包 | +CPU torch | +CUDA torch | 说明 |
|---|---|---|---|---|
| 中文基础 | 2.78 GB | 2.99 GB | 5.26 GB | 不含 G2PW（多音字判读退化）、不含日文 |
| 中文完整 | 3.84 GB | 4.05 GB | 6.33 GB | 加 G2PW（onnxruntime 481 + G2PWModel 608） |
| 日文 | 2.97 GB | 3.18 GB | 5.45 GB | 加 pyopenjtalk/ipadic/ja_userdic |
| 中日双语 | 4.03 GB | 4.24 GB | 6.51 GB | 两者都带 |

（整包 13.34 GB -> 引擎 2.8~4.0 GB，是原来的 21%~30%）

### 两大块拿出安装包

- **音色 3.97 GB 不随包分发** —— CC-BY-NC 禁止二次配布，用户自备
  （已有「导入音色」入口）。
- **torch 3.78 GB 让用户自己 pip 装** —— 用户的显卡决定装 CPU(164MB) 还是
  CUDA(2.5GB)；引擎包里塞一份 CUDA torch 会让包大 3.8GB，而 CPU 用户根本
  用不上。

### 引擎源码改了 4 处

都是「本来用不到却会连带崩」的**模块级 import**：

1. `text/g2pw/onnx_api.py` —— onnxruntime 改懒加载
2. `text/cleaner.py` —— 语言模块按可用性挑选（缺某语言依赖不再崩全链路；
   完整安装时结果与原来完全一样）
3. `text/chinese2.py` —— is_g2pw 走环境变量，默认 False
4. `TTS_infer_pack/TTS.py` —— BigVGAN 改懒加载（v2ProPlus 不用它）

**回归底线已验**：打补丁后的原引擎 + 原配置 + 原音色，三种配置都能合成中文
（235KB / 222KB / 207KB 音频），补丁没破坏任何原有行为。

### 五个必须记住的坑

1. **users.pth 必须重写（最隐蔽）** —— 它写死了开发机源码路径，`.pth` 在
   site-packages 初始化时就把路径塞进 `sys.path`，优先级**高于**
   `api_v2.py` 的 `sys.path.append` —— 引擎永远加载开发机那份，我们裁剪/
   打过的补丁**根本不生效**。但不能直接删：它同时让 `import text` 找得到。
   做法：改写成相对路径（3 级上 = 引擎根）。
2. **pip 装 torch 会卸载 torchmetrics** —— 装完 `torch==2.0.0` 后
   torchmetrics 消失 -> `pytorch_lightning.callbacks` 报
   ModuleNotFoundError。必须装完 torch 再补装 torchmetrics。
   `torchaudio` 只在 PyPI 上有 cp39 win wheel，pytorch 的 cpu 源里没有。
3. **mecab / wordfreq / ipadic 不能删**（59+50MB）—— 依赖链是
   `chinese2 -> jieba_fast -> wordfreq/mecab.py -> import mecab`，而
   wordfreq 会为**所有**语言建 analyzer（日文那个也要 ipadic）。跟日文无关，
   是**中文分词**要 —— 我一开始按「mecab 是日文分词器」把它跟韩文系一起
   删了，中文合成直接挂。
4. **报错信息有误导性** —— 缺 onnxruntime 却报 `'mecab'` 缺失。定位靠
   import hook 打栈，不靠读报错。
5. **引擎整目录必须同盘** —— `tools/i18n/i18n.py` 用 `os.path.relpath`，
   跨盘抛 ValueError。

### 木偶侧接线

- `asset_catalog.py` —— 4 个 `voice_engine` 条目；`parts_target_dir` 新增
  `"voice"` 落点语义；四档各装 `voice/<档位>/` **独立目录**（用户可能先试
  「中文基础」，不满意再装「中日双语」，覆盖就白下 3GB）。
- `asset_downloader.py` —— 新增 `mode == "voice_engine"`（单 zip 下载 +
  sha256 fail-closed 校验 + 解压 + 落地校验 + 提示装 torch）。
- `voice_paths.py` —— 按档位查找已装引擎（`installed_tier` / `ensure_voice`）。
- `tools/build_voice_engine.py`（新） —— 可复现的构建脚本。
- `tools/voice_engine_patches/`（新） —— 4 个引擎补丁文件（打完补丁后的完整
  源文件，一眼能看出改了哪几行）；`tools/apply_voice_patches.py` 负责应用
  （幂等，首次应用备份 `.orig`）。引擎源码在仓库外（被 .gitignore 排除），
  只能靠补丁复现 —— 所以补丁必须在仓库里。

### 验证

- 新增 `tests/test_voice_tiers.py`，共 **20 套测试全过**；全模块导入 55/55；
  真实启动烟测 13 项全过。
- 端到端：还原引擎到原始状态 -> 构建（补丁在拷贝后应用到产物里，源引擎
  保持干净）-> pip 装 torch -> 起服务 -> 合成中文（3.32 秒音频 / 峰值 22265）。

---

## v3.7.0（2026-11-28 深夜）语音链 V1 打通 + 删除 V1 归档

### 一、语音 V1：服务连通性探测

需求池【语音V1】落地。**真服务端到端验收通过**（真引擎起 api_v2 全链路）。

关键事实（读 `api_v2.py` 得出，不是猜的）：
  · 默认 `127.0.0.1:9880`；**模块级就 `tts_pipeline = TTS(tts_config)`**，
    所以「服务起来了」= 「模型加载成功了」
  · `/control` 只支持 restart/exit，**没有健康检查命令**
  · `TTS.py:556-557` 明确 `del vits_model.enc_q` —— 加载 v2ProPlus 时那句
    `_IncompatibleKeys(missing_keys=['enc_q...'])` 是**预期行为，不是故障**

探测为什么不能只 ping 端口：`api_v2.py` 是 FastAPI，任何 HTTP 服务都能返回
200/404，只验端口会把网页服务器误判成语音服务。改用响应指纹：
    GET /set_gpt_weights  缺参数 -> 400 {"message":"gpt weight path is required"}
    GET /control          缺参数 -> 400 {"message":"command is required"}

实测（RTX 4060 / v2ProPlus）：
  · 冷启动到端口就绪 **8.1 秒**；二次探测 **0.03 秒**
  · 切 GPT 侧权重 0.37s、SoVITS 侧 0.90s
  · 合成短句「你好，我是千早爱音。」-> 1.94 秒音频 / 耗时 5.35s（含预热）
  · 合成长句（55 字）-> 10.48 秒音频 / 耗时 2.95s（RTF ≈ 0.28）
  · 合成日文「今日は三月二十日、朝の七時です。」-> 3.28 秒 / 1.05s
  · 输出格式：**单声道 32kHz 16bit**（不是 44.1kHz，V3 写文件时参数要对齐）
  · `prompt_text` 留空 -> 引擎警告 `Prompt free is not supported batch_infer`
    并自动降级 naive 模式（能用，但要在 V3 决定留空还是让用户填）

**踩过的坑（对任何「调子进程收输出」都成立）**：起服务时用
`stdout=subprocess.PIPE` 但**不读管道**，子进程写日志把缓冲写满后自己
阻塞 —— 表现像「服务 120 秒还没就绪」，实际只要 8 秒。要么读走 stdout，
要么重定向到文件/NUL。

新增：`voice_probe.py`（探测核心）、`voice_service_ui.py`（设置与检测界面，
探测走 QThread 不卡 UI）、资产管理菜单「— 语音 —」分区。
测试：`tests/test_voice_probe.py`、`tests/test_voice_service_ui.py`。
测试重点是**不许误判**：nginx 欢迎页、空响应 HTTP 都不能被认成语音服务。

### 二、删除 V1 归档 `legacy/v1/`

V1（骨架工作室）2026-11-10 退役后一直冻结在 `legacy/v1/`（10 个文件 /
0.65MB）。2026-11-24 用户指示删除，已从仓库与磁盘一并移除。

删除前核实过：
  · 代码零引用（只有两处注释提到，已同步更新）
  · `重新打包.bat` 本来就用 `-xr!legacy` 排除，打包流程不受影响
  · `seethrough_local.py` 里那条 `../l2d_rig/models` 的 V1 回退永远不可能
    命中，一并删掉（留着只会让人以为还有第二个模型位置）

**注意**：此前的「V1 selftest（31 项）可跑」已永久失效，且**不能再从仓库恢复**
（源码已删）。若将来需要那段历史，只能从更早的 git 提交里翻。

---

## v3.6.1（2026-11-18）BGM 串音 + tooltip 白底黑字 + 左栏按钮精简

> 本版是 v3.6.0 之后的用户实报修复。用户原话：
> 「时间轴上 bgm 有串音」、「这个好像还不对」（tooltip 截图）、
> 「这四个按钮不需要了」、「鼠标移上去的文字说明没有跟随主题」。

### 一、修 BGM 串音（同时修好导出成片）

**根因**：`video_export.mix_audio` 把整条素材采样全塞进缓冲，**从不按
clip 的 `dur` 截断**：

    samples, s2 = extract_audio(path)   # 整条素材（可能 4 分钟）
    at = (start - src_in) * sr
    _place(buf, samples, at)            # 整条写进去

后果（实测复现）：
  · 3 秒的音频片段用了 48 秒的歌 → 片段结束后 45 秒一直在响
  · 相邻/重叠片段各自播全长 → 叠在一起串音
  · 片段被 trim（`src_in > 0`）时起点对了但尾部仍超长

**修法**：按 clip 语义精确切片 —— 从素材 `src_in` 开始取 `dur` 秒
（乘 `speed` 换算素材时长，变速再重采样回目标长度），放到 `start` 处，
越界安全截断；顺带隐藏轨不再参与混音（与画面一致）。

**这个 bug 同时影响导出成片**：`export_video` 也调 `mix_audio`，
所以 v3.6.0 及更早导出的 MP4，BGM 都是超长串音的 —— 重导即可。

实测（48 秒素材、各场景）：
| 场景 | 修前 | 修后 |
|---|---|---|
| 0~3s 片段，之后 | 一直响 | 峰值 0 |
| 两片段中间空隙 | 串音 | 峰值 0 |
| trim 片段后 | 超长 | 峰值 0 |
| 隐藏轨 | 参与混音 | 不参与 |

### 二、tooltip 改自绘窗口（前三次修法都无效）

用户三次反馈 tooltip 是黑底灰字。逐条排除后找到真正原因：

| 尝试 | 结果 |
|---|---|
| `app.setStyleSheet("QToolTip{...}")` | 无效 |
| `app.setPalette(ToolTipBase/ToolTipText=白/黑)` | 无效 |
| `QProxyStyle` 接管 `CE_ToolTipLabel` | 无效 |

**根因**：
  · 真 App 的 style 是 **windows11**（Windows 原生风格），该 style 用
    **系统主题**绘制 QToolTip，**QSS 与 QPalette 两者都被忽略**
  · 改用 QProxyStyle 也不行：`app.setStyleSheet()` 一旦设了 QSS，Qt 内部
    把 style 换成 `QStyleSheetStyle` 并锁定，之后 `app.setStyle(proxy)`
    静默不生效（实测 trace：install 后 isinstance 为 True，设完 QSS
    立刻变 False）。而本项目必须保留 QSS（大量控件样式依赖它）

**最终方案：事件过滤器 + 自绘窗口**
  · `_FrostToolTip`：白底 + 淡灰圆角描边 + 深色字，`paintEvent` 全自绘
  · `_ToolTipWatcher`：装到 QApplication 上，拦截 `QEvent.ToolTip`、
    吞掉原生 tooltip、300ms 后显示自绘窗口；`Leave/Hide/MouseButtonPress`
    收起；屏幕边缘自动翻转避免超出
  · 只接管**有 toolTip 文本**的控件，其余放过
  · 不依赖 style / QSS / palette，任何环境效果一致

**验证**：真窗口 + 全屏抓图采样，tooltip 背景像素 `#ffffff`、文字深色。

### 三、去掉左栏两个按钮（功能移到菜单）

用户：「这四个按钮不需要了」（左栏两个按钮 × 两个页签 = 四处）。

按钮删掉，功能保留 —— 移到视频窗口「文件」菜单：
  · 文件 → 添加素材（图片/视频/音频）…
  · 文件 → 导入木偶工程…
绑的仍是 `wb._add_files` / `wb._add_puppet`，行为不变。
`btn_add_file` / `btn_add_puppet` 置 None（保留属性名，避免旧调用点
AttributeError），调用处加 null 守卫。

### 测试

新增 bgm_bleed_test.py（12 项：片段后静音 / 空隙静音 / trim 边界 /
隐藏轨）、tooltip_white_test.py（8 项：深浅两主题 + 建窗后仍生效）、
remove_btn_test.py（16 项：按钮不存在 / 菜单有替代入口 / 功能方法在 /
切剧情页签不报错 / tooltip 两主题白底）全 PASS。

script_editor_test 1c 断言随需求更新（原断 `btn_add_file.isVisible()`，
按钮移除后会抛 None，改为「不存在或不可见」）。

回归 14 套全绿。

---

## v3.6.0（2026-11-18）角色页 + 素材库音频/滤镜 + 预览声音

> 本版来自用户需求池（桌面 需求池.xlsx）与连续几轮 UI 改造。
> 用户原话：「'媒体'一栏改成'角色'一栏，内部列出基本角色，角色展开可选择
> 本角色的不同模型（有缩略图展示，另外模型旁边要有括号说明是谁的改模，
> 如没有则不需要说明），可拖入时间轴编辑」；
> 「视频编辑中音频直接引用包中的，供用户试听和拖入时间轴」；
> 「另外去掉贴纸功能，将特效功能改成滤镜」。

### 一、「媒体」改为「角色」页（按角色分组选模型）

新增 `character_library.py`：读素材库 asset_index.json 的 model 条目，
138 套模型 / 11 个角色（MyGO 五人 + Ave Mujica 五人 + 纯田真奈），
按「灯 → 爱音 → 素世 → 立希 → 乐奈 → 祥子 → 睦 → 初华 → 海铃 → 若麦
→ 真奈」排序。

- `_RoleHeaderCard`：角色中文名 + 模型数 + ▾/▸，点击展开收起；
  同一时刻只展开一个角色（列表短、找得快）。
- `_ModelCard`：缩略图 + 「服装名（作者）」+ ＋ 上轨，双击也上轨；
  无作者的模型不带括号（用户明确「如没有则不需要说明」）。
- 上轨直接引用素材库模型目录（不复制），source 记
  lib_file/lib_name/lib_author/lib_role。

**改模作者从模型目录里的实际文件读**：合并进来的改模包自带
`改模作者：bilibili北极暖水港.txt`，作者名就在文件名里 —— 比硬编码
映射表可靠（新包带同样文件即自动认得）。读到后清洗掉 bilibili/B站 前缀。

### 二、模型缩略图：渲染的合成立绘（不是散件图集）

**问题**：素材库 115/138 个模型只有 Cubism2 texture atlas（未合成的散件
图集），直接当缩略图会看到五官手脚散落一屏（用户：「这个太惊悚了」）。

**方案**：用项目自带的 WebGAL 运行时离线批量渲染，产出
`<模型目录>/_thumb.png`（360×480 竖幅，透明边已裁、角色撑满）。
界面只读文件，不再实时渲染（用户最终拍板「全截图」方案）。

实现要点（全部实测踩出来，别再回头）：
- 宿主页直接用 `templates/webgal/preview/stage_preview.html`（H3 已验证），
  注入 `__MUPPET_ES__` / `__MUPPET_LIB2__` / `__MUPPET_LIB4__` 三个 token；
  自己造宿主页会踩引擎三前提 + DOM 骨架 + React #root 的坑。
- 命令入口 `window.__muppetOnCmd(JSON)` / 抓图 `__muppetGrab()` /
  状态 `__muppetState()`。
- **中文路径必须 URL 编码**：改模包目录名带中文，不编码 fetch 报
  Network error，所有改模模型渲染失败（最主要的一个坑）。
- **服务端要 unquote**：覆盖 translate_path 后拿到的是百分号编码原文，
  直接拼文件路径是 404。
- **自适应缩放**：不同模型坐标系差异大，固定 scale 会把改模包模型截成
  身体局部。做法是抓图量「非透明包围盒占画布高度比例」，按 0.90 目标
  反算 scale 再抓一轮（纯像素反馈）。
- **裁剪**：grab 拿到整张 1280×720 舞台，按 alpha 包围盒裁 + 补 3:4 竖幅。

结果：116 个模型生成 `_thumb.png`，22 个用自带「预览图.jpg」，138/138
全覆盖。

### 三、音频页：素材库音频试听 + 上轨

新增 `audio_library.py`：读 asset_index.json 的音频条目（bgm 286 +
音效 35 = 321 条）。卡片带名字/时长/BGM-SFX 徽标/▶ 试听/＋ 上轨。

**按组分折叠**（性能修复）：一次性建 321 张卡要 590ms + 布局 340ms
≈ 930ms 全阻塞，用户体感是「音频按钮要按好多下才能进入」（点一下卡住
近 1 秒，以为没点上又点）。改成分组折叠：平静 / 日常 / 悲伤 / 紧张 /
雨天 / 乐队排练 / Mujica OST / 音效 / 其他 BGM（按首字符再细分），
首屏只建 12 个标题卡 —— **13~22ms**，展开最大组 148ms。

### 四、去掉贴纸、「特效」改为「滤镜」

Pivot 从「媒体 | 音频 | 文本 | 贴纸 | 特效 | 转场 | 模板」变成
「角色 | 音频 | 文本 | 滤镜 | 转场 | 模板」。

滤镜 6 个预设：原片 / 黄昏暖 / 雨夜冷 / 褪色 / 高反差黑白 / 柔光。
有选中片段写选中，否则写整幕可见视频轨。`video_model` 新增
`_sanitize_filter()`：只收 setTransform 那套数值键（夹到合法区间）与
4 个布尔滤镜键，未知键丢弃 —— 写盘读盘不丢、脏值不炸。

### 五、播放视频预览时没声音（需求池第1条）

原设计是「预览无声」，本版补上：播放前把音频轨混成一条 wav（复用
`video_export.mix_audio` + `write_wav`，与导出成片同一套混音，听到的
就是导出的），QMediaPlayer 播放并按播放头对齐；混音有缓存（工程指纹
不变不重混）；混音在后台线程跑。

**跨线程回调踩了两个坑（都实测失败）**：
  ① work() 里 `QTimer.singleShot(0, done)` —— 非主线程创建的 timer
     不保证被主线程事件循环派发，`_mix_busy` 永远 True、永远没声
  ② 局部 QObject + Signal —— 对象可能被 GC，同样不派发
最终用**主线程 100ms 轮询共享变量**。

顺带发现：素材库 `00_Muon.mp3` 本身是静音文件（峰值 0），
调试时差点误判成功能没做好。

### 六、展开列表时滚动条不跳回顶部（需求池第2条）

根因：`_rebuild_asset_cards` 清空重加，FlowLayout 高度瞬间归零，
QScrollArea 滚动条被重置到 0。

修法：`_rebuild_keeping(keep_pred)` —— 记住被点的标题卡在**视口内的 Y**，
重建后按新布局里同名标题的 y' 反算 scroll，让它停在原位。
（先试过记像素值、记索引，都会因为布局高度变化而跑偏。）

### 七、改模人信息太长 -> 悬停滚动（需求池第3条）

新增 `_MarqueeLabel`：放得下静态显示（超长省略号），放不下且鼠标悬停时
每 50ms 左移 2px，滚到尾部停 900ms 再回卷；鼠标移开立即复位。
最长的一条 55 字（祥化睦头人…（北极暖水港）），卡片宽 112px 必然截断。

### 八、角色立绘位置可改（需求池第5条，核实无需改动）

实测确认可以改，三种方式：属性面板「布局（舞台）」X/Y/Scale/Rot、
六向对齐按钮、舞台上直接拖动立绘 + 右下角手柄缩放。改动都走
`V.layout_at` 读写 + push_history，可 Ctrl+Z 撤销。

### 测试

新增 preview_audio_test3（7 项）、scroll_real_test（6 项）、
pool_test（14 项）、thumb_final_test（6 项）、role_page_test（24 项）、
role_startup_test（7 项）、audio_group_test（16 项）全 PASS；
回归 15 套全绿（video_model 56、v3_ui 44、clip_marquee 59、
webgal_export 169、webgal_import、stage_view、script_editor 等）。

---

## v3.5.15（2026-11-18）界面主题：白色半透明磨砂 / 黑色可选

> 用户需求：「把 ui 改成半透明磨砂质感白色，把字体颜色变成黑色可以做吗」，
> 随后明确「这个就是给用户一个主题选择，用户可以选白的，也可以选黑的」。

### 一、主题系统（ui_theme.py）

新增 `ui_theme.py`，深/浅两套色板 + 运行时切换：

- **令牌化配色**：window / panel / text / text_dim / text_hi / accent /
  tl_*（时间轴）/ ed_*（剧本编辑器）/ wel_*（欢迎页）/ clip_*（片段色）
  共 60 余个令牌，每个都有深浅两套值。
- **持久化**：选择存 `%APPDATA%\MuppetStudio\ui_theme.json`，下次启动沿用。
- **注册机制**：各模块 `TH.register(fn)` 注册自己的重刷回调，切主题时
  ui_theme 依次调用 + 全量 repaint。自绘控件（时间轴、画布）在 paintEvent
  里读模块级全局色，切主题时整体重新赋值即生效。
- **入口**：`run_app()` 里 `TH.apply(app)`；主菜单「文件 → 界面主题 →
  白色（半透明磨砂）/ 黑色」。

### 二、磨砂是画出来的（不依赖系统 API）

实测三条系统路线都不可用，最终改为纯 Qt 绘制：

- FluentWindow 自己画不透明底，`setMicaEffectEnabled` 采到的是**壁纸**色调，
  透不出窗口背后的内容；
- `setAcrylicEffect` / `SetWindowCompositionAttribute(ACRYLICBLURBEHIND)`
  在纯 QWidget 上有效（实测能透出背后彩色并模糊），但套到 FluentWindow 上
  全被它自己的底色盖住；
- 原生真模糊还得逐帧合成，**工程一大就掉帧**——与用户「可以不透，如果工程
  太大的话」的要求相悖。

最终实现：`VideoWorkbench` / `Workbench` 自绘 `paintEvent` —— 柔和斜向渐变
打底 + 64x64 细微噪点纹理平铺（固定种子，缓存复用），三栏面板用半透明白
叠在上面，底纹从面板底下透出来就是磨砂质感。零额外开销，任何机器效果一致。

### 三、改造范围（10 个文件）

l2d_rig_qt / video_workbench / timeline_panel / clip_timeline / script_editor /
stage_view / welcome_window / close_guard / asset_downloader / ui_theme（新增）。

- 所有硬编码深色换成主题令牌，各模块加 `_apply_theme()` 重刷钩子；
- 浅色主题下文字自动转深色（正文 `#2b3240`、主文字 `#11151c`）；
- **画布/台词皮肤等「画面语义色」不改**：StageView 的台词对话框皮肤、
  MP4 导出用的白字黑描边、图片编辑画布的深色棋盘格——这些是合成到画面上
  的像素，与界面主题无关。
- 深色主题下内层容器保持 `panel_bg`（透明会露出 Qt 默认白底）；
  浅色主题才用 transparent，避免三层半透明白叠成死白。

### 四、修主题偏好读不出来的 bug

`load_mode()` 用 `encoding="utf8"` 读偏好文件，文件带 BOM 时（记事本 /
PowerShell 写出）`json.load` 抛异常 → 静默回退 dark，用户选了白主题下次启动
还是黑的。改成先试 `utf-8-sig`；`save_mode` 写盘也不再带 BOM。

### 五、导入脚本不再需要选第二次

（`cc7fb35`，上一版发布后的改动，一并在本版发出）

用户实报「我现在使用导入脚本功能还是要选两次」。两处原因：

1. `is_game_dir()` 只接受「整合包」形态（含 `game/scene`），用户记住的
   `asset_library` 路径每次都被判无效；
2. `import_game_dir.json` 里存着旧的测试路径（临时目录，早已不存在）。

修法：`is_game_dir` 增加第三种形态（asset_library 本身，靠
`asset_index.json` + `figure/` 判定）；新增 `_auto_import_game_dir()` 按
① 脚本所在 `game/` ② 记住的路径 ③ 全盘扫 asset_library 依次尝试，全部
失败才弹目录选择。同时清理了记忆文件里的失效路径。

### 六、修素材路径含空格被切断（用户实报「祥子的家没有背景图片」）

**根因**：`webgal_import._parse_file()` 用 `.split()` 按空白切参数。
`background/角色生活地点/ave mujica/祥子大宅外（黄昏）.jpg` 里
`ave mujica` 中间有空格，于是只取到 `ave`。

后果链：素材体检误报「背景缺 1（ave）」→ 背景图定位不到 → 导出时那张图
不进包 → 游戏里祥子大宅外黑屏。第13话两处引用（L10/L62）都中招。

**修法**：WebGAL 的选项一律以「空格+短横」开头，所以只按那个切，路径内
空格原样保留；兼容引号包裹。

实测（经 DSH 联动重新导入第13话）：
- 素材体检：`背景缺 1（ave）` → `素材体检：无缺失`
- 素材库回退命中：11 → 13
- 导出包 `game/background` 出现 `祥子大宅外黄昏.jpg`（387 KB ×2）

新增 `parse_file_test.py` 12 项覆盖：带空格路径（含真实 ave mujica 路径）、
多选项、引号包裹、black/none 关键字、立绘目录等边界。

### 七、修视频窗标题栏在白主题下整条黑、字看不见

**根因**：`FluentShellWindow`（v3 视频窗口壳）没有 `_apply_theme()`，也没
登记进 `_STYLED_WIDGETS`。切主题时只有 `MainWindow` 被重刷，视频窗标题栏
停在暗色底，而标题文字已按主题变深，于是黑底深字、什么都看不见。

**修法**：给 `FluentShellWindow` 补 `_apply_theme()`（按主题设标题栏背景
与文字色，并转调 `wb._apply_theme()`）；`setCentralInterface` 里登记到
`_STYLED_WIDGETS` 并立即套一次当前主题。

---

### 测试

- 主题专项：theme_se_stage 25 项、theme76 15 项全 PASS
- 全量回归 10 套 rc=0：v3_ui 43、video_model 56、clip_marquee 59、
  webgal_export、stage_view、script_editor、close_wiring、wb_splitters 等
- 深色主题对照原始代码验证未回归（源版与新版同位置像素一致）
- 真实窗口验证：欢迎页白主题 sidebar `#f9fafb` / content `#eaedf2`

---

## v3.5.14（2026-11-18）场景切换不再丢人物 + 淡入淡出过渡 + 开场黑屏

> 用户实报三件事：「第四话这里总是有残留」（截图右侧睦有重影）、
> 「之后的切换场景都用变暗+变亮过渡，保证人物动作不卡顿」、
> 「这个背景就不要了，让他黑屏好了」（樱花标题图）。

### 一、修场景切换人物残留（none 后向判定过宽）

**根因**：导出器 `_exit_none` 的后向判定，判断的是「该角色之后还回不回
这个槽位」。但它原先只要「之后**任何时刻**回到同槽位」就丢弃 `none`，
**完全没看间隔有多长**。

实测第 4 话：睦在 **210.40s** 离开 right 槽位、**422.80s** 才回来，
中间空了 **212.4 秒**（换了场景、换了背景）。这段时间里 `none -right`
被丢掉了，睦的模型一直挂在槽位上没卸载；回来时对同一槽位再发
`changeFigure`，引擎认定为**新实例**，与旧实例叠加 —— 用户看到的就是
人物重影残留。

**修法**：只有「紧接其后」（间隔 < `NONE_REJOIN_EPS` = 1.0 秒）才算
「换动作、人没走」，才丢弃 `none`；有明显空档就是真离场，`none` 必须
保留，让引擎真正卸载。平移态（`-id`）的判定同样收紧。

修复后第 4 话：`changeFigure` 51 → 52 条（补回丢失的那条 `none -right`），
4 条 `none` 全部对应真实退场，44 处换动作一处没多发。

### 二、场景切换淡入淡出（保证人物动作不卡顿）

用户要「变暗+变亮过渡」，后确认「淡入淡出也可以」。

引擎内置动画 `enter`（alpha 0→1，300ms）与 `exit`（alpha 1→0，300ms）
——查 `animationTable.json` 确认存在。导出时在脚本最前插 4 条：

```
setTransition: -target=bg-main   -enter=enter -exit=exit;
setTransition: -target=fig-left  -enter=enter -exit=exit;
setTransition: -target=fig-center -enter=enter -exit=exit;
setTransition: -target=fig-right -enter=enter -exit=exit;
```

`setTransition` 设的是元素**进入/退出的默认动画**，一次设置全程生效，
之后的每个 `changeBg`/`changeFigure` 自动带淡入淡出。切场景时 L2D 模型
卸载重载的那几百毫秒空白，落在 300ms 淡出里，视觉上不卡。

- 多幕工程只在第一幕输出一次（`ctx["trans_done"]`），不重复刷
- **空工程不插**：没有场景切换就无所谓；且插了会让 `stmt_lines` 非空、
  跳过 `_EMPTY_SCRIPT` 分支，丢掉 `intro` 与空白注释
- `TRANSITION_ON` 开关留着，将来可关

实测（真实剧本插入后跑引擎）：零报错，带过渡与不带过渡末帧亮度一致
（243.4 / 243.4），画面正常。

### 三、开场樱花标题图改黑屏

14 话剧本共 28 处 `changeBg:background/WebGAL_MyGO_Title_Image.webp -next;`
全部换成 `changeBg:black;`。

`changeBg:black` 是**实测确认**的，不靠文档推测：写了 black / none /
空路径三个候选包，逐个起服务抓帧量中心亮度 —— `black` 与 `none` 都是
**0.00**（真黑屏），空路径 38.87（不黑）。选 `black`：语义明确，也不
触发「背景退场」的其他副作用。

配套四处修复（否则这句会被当成"缺素材"刷噪声）：
- 导入端 `_COLOR_BG_KEYWORDS` 识别 `black`/`none`/`white`，落一个
  `path="color:black"` 的伪路径（不发文件请求、不报缺失）
- 导出端把 `color:` 前缀原样写回 `changeBg:black;`，不拷文件
- `_abs_path` 放行 `color:` 前缀（早先会拼成 `D:\...\color:black`，
  报「源文件缺失未拷入」并把背景跳过）
- 素材体检（`asset_audit`）跳过 `color:` 前缀，不再提示「背景缺 1」
  与「相近候选」

### 四、修导入端 setTransition 归错类

`setTransition` 原先不在 `_COMMANDS` 白名单，于是掉进台词分支被当成
`who="setTransition"` 的一句台词，导出时拼成
`setTransition:-target=bg-main;`（残缺行），**回环逐字节一致性直接崩**
（26f/28e 回归锚实测红）。

修法：加进 `_COMMANDS` + `_AUTO_REGEN` 静默跳过（导出端每次自动重新
生成，丢弃无损）。

### 测试

新增常驻用例：`none_logic_test`（6 项：真离场必须有 none、换动作不许有
none、none 数不超过「真离场+收尾」上限）、`transition_test`（10 项：
动画名在引擎表里真实存在、开头恰 4 条、stats 记录、开关可关、空工程
不插）。`webgal_export_test` 补 3 项过渡相关断言（169 项全绿，
含 26f/28e 回环锚）。

回归全绿：webgal_export 169 / webgal_import / webgal_expr_ref /
none_logic 6 / motion_e2e 8 / transition 10 / font_subset 13 /
asset_paths 24 / video_model 56 / video_preset / bg_cover 33 /
clip_marquee 59 / clip_timeline 93 / subtitle_burn 27 /
update_patch 95 / v3_ui 43。

---

## v3.5.13（2026-11-17）导出游戏首屏提速 66%（字体子集化）+ 素材库扩到 138 套立绘

> 承接 v3.5.12 的「场景切换人物卡顿」：上一版修掉了引擎 404 与冗余模型
> 目录，这一版处理剩下的大头 —— 字体。同时把用户给的 WebGAL 改模整合包
> 并入素材库。

### 一、导出包字体子集化（首屏 41.4 MB → 14.2 MB）

用户原话「webgal 场景切换和滤镜添加时候太卡」「刷新了网页帧率就上去了」
—— 后一句是决定性线索：**刷新就顺 = 首屏资源在拖，不是渲染慢**。

先测量再动手。`@font-face` 声明不等于下载（浏览器按需 fetch），所以不能
数 CSS 里有几处 `font-family`，必须看真实请求。用 QWebEngineView 跑真实
导出包 + `performance.getEntriesByType('resource')` 统计，实测三个 TTF
**全部**在首屏被真正下载：

| 字体 | 体积 | 耗时 |
|---|---|---|
| SourceHanSerifCN（思源宋体） | 12.41 MB | 1093 ms |
| OPPOSans（WebgalUI，body 全局） | 9.68 MB | 1365 ms |
| ResourceHanRoundedCN（资源圆体） | 13.98 MB | 1770 ms |
| **合计** | **36.07 MB** | — |

首屏总传输 41.37 MB 里字体占 87%。

**为什么不按剧本字符实时子集化**：用户机器的 `runtime.zip` 里没有
fontTools（实测确认），导出跑在用户端，依赖它会让导出直接失败。改成
**预生成子集随模板分发**（`templates/webgal/fonts/`），导出时只替换产物
里的 `assets/*.ttf`，不动用户机器上的运行时本体（那个是共享的，改了会
影响别的工程）。

字符集取舍：GB2312 全集 6763 字 + 日文常用汉字 + 假名 + 全角 + 标点 +
常见符号 + 剧本专有字符 = 7647 字。没有压缩到「只挑剧本那 1173 字」——
工程一换剧情就得重建字体，那是给自己挖坑，而多带 6000 字只多占 7 MB
里的很小一部分。

实测收益：

| 指标 | 优化前 | 优化后 |
|---|---|---|
| 首屏总传输 | 41.37 MB | **14.17 MB（降 66%）** |
| 字体部分 | 36.07 MB | **7.89 MB** |
| 导出包整包 | 94.6 MB | **66.4 MB** |

OPPOSans 缺 113 个日文假名 —— 查过**原版同样缺这 113 个**，是上游字体的
字形缺失，与子集无关，行为与原版一致。

### 二、素材库扩到 138 套立绘（并入 B站北极暖水港老师的改模包）

用户给的整合包是**套娃结构**：外层 zip 里 69 个内层 zip，其中 46 个是
完整模型、23 个是动作/表情补丁。文件名是 GBK 编码，且内层再套一层。

合并规则：
- 完整模型 → `figure/<角色>/<服装目录>/`，服装名保留版本号
  （`高松灯_力量型_夏季校服_V2/V3/V5` 三个版本各自独立，否则只剩一份）
- 动作/表情补丁 → 并入该角色 `.mtn_exp`，重名时加补丁名做命名空间
  （多个补丁都有 `idle01.mtn`，直接覆盖就只剩一份）
- 通用素材（动作模组/表情模组里没有角色信息的）→ `lib/motion_pool/`
- **绝不覆盖已有素材**：重名一律加 `_2/_3` 后缀

实测：服装目录 97 → **138**，其中 41 个是可独立加载的新模型。合并后发现
5 个模型引用了打包时漏掉的表情文件（上游作者打包不完整），从同角色池里
补上；另有 1 个 `nf01.exp.json` 上游确实没提供，**从键表摘掉**而不是伪造
（拿别的表情改名顶替，用户选「nf01」会得到完全不相干的脸，比缺失更难
排查）。

### 三、素材库自动定位并记住（不用每次选整合包位置）

用户原话：「asset_library 的目录直接让 v3 记住，不要每次导入都选整合包
位置了。具体实现就第一次打开视频编辑扫盘确认 asset_library 的位置，然后
记住，如果之后原位置找不到文件了就再扫，扫不到就让导出 webgal 按钮灰掉
不可用」。

- **首次打开视频编辑**时在**后台线程**确认素材库位置（扫盘要列各盘符根
  目录，放主线程会让窗口卡几百毫秒到几秒）。命中就写进
  `%APPDATA%\MuppetStudio\asset_library_dir.json` 记住。
- 之后直接用记忆位置，**不再扫盘**（实测 0.2ms）。
- 记忆失效（目录被删/移动）时自动重新扫盘；扫盘有界（最多考察 4000 个
  目录，超了直接放弃——宁可让按钮灰掉，也不能让用户点一下卡半分钟）。
- 扫不到时「导出 WebGAL 工程」**灰掉**，tooltip 说明原因与修复办法。
  判据是 `asset_index.json` **且** `figure/` 都在：只有索引没有素材文件
  时导出的包必然缺素材，那种情况同样该灰。
- 记忆文件放用户数据目录而非程序目录：装到 `Program Files` 时那里不可
  写，且程序升级/换盘不该丢这个记忆。

### 四、修导入裸键动作被清空（导出游戏人物全都不动）

用户导入《缓存记忆》第4话后导出，反馈「都没动作，是不是没有绑定上」。

逐环测量定位：原稿 48 条 `changeFigure` 带 `-motion`，导出后变成 0 条。
解析函数正常、`do_change_figure` 收到的参数也正确，断点在 `sanitize`：
`_cubism_key_ok` 要求值**必须含斜杠**（`anon/idle01` 前缀式），而本轮
并入素材库的改模整合包里大批模型用**裸键**（`idle01`/`kime01`），
被当脏值清空 → 动作全灭 → 导出不写 `-motion` → 引擎加载后无动作可播。

修法：判据改为「前缀式 **或** 命中素材库实有键名」。新增
`_lib_motion_keys()` 扫 `asset_library` 全部 `model.json` 收集真实键名
（149 个模型 → 905 个键，首次 77ms，按 `figure` 目录 mtime+子项数缓存，
之后 0.1ms）。`kime01` 能过、`nope_motion` 仍被拒，脏值防线没降级。

修后实测：48/48 条动作完整保留，15 个动作键全部命中。

### 五、开场樱花标题图改黑屏

用户原话：「这个背景就不要了，让他黑屏好了」（指 MyGO 樱花标题图）。

14 话剧本共 28 处 `changeBg:background/WebGAL_MyGO_Title_Image.webp -next;`
全部换成 `changeBg:black;`。

`changeBg:black` 是先用**实测**确认的：写三个候选包（black / none / 空路径）
逐个起服务抓帧量中心亮度，结果是 `black` 与 `none` 都是 0.00（真黑屏），
空路径亮度 38.87（不黑）。选 `black` —— 语义明确、不触发「背景退场」的
其他副作用。

配套修三处（否则这句会被当成"缺素材"报噪声）：
- 导入端 `_COLOR_BG_KEYWORDS` 识别 `black`/`none`/`white`，落一个
  `path="color:black"` 的伪路径（不发文件请求、不报缺失）
- 导出端把 `color:` 前缀原样写回 `changeBg:black;`，不拷文件
- `_abs_path` 放行 `color:` 前缀（早先会拼成
  `D:\...\color:black`，于是报「源文件缺失未拷入」并把背景跳过）
- 素材体检（`asset_audit`）跳过 `color:` 前缀，不再提示「背景缺 1」
  与「相近候选」

实测第4话重新导出：警告 0 条，开场亮度 0.00（黑屏），推进后人物动作帧间
变化 97.9%（在动）。

---

## v3.5.12（2026-11-17）字幕烧录提速 + 导出立绘逐帧动画 + 时间轴框选 + WebGAL 导出瘦身

> 用户先要「先优化字幕」，再要「继续 L2D 逐帧动画」，并拍板**动画优先**；
> 随后报「视频编辑没有框选功能」、`背景没有占满画面`、
> 「webgal 场景切换和滤镜添加太卡 / 场景切换会影响人物，使得人物动作
> 卡顿」，以及导入脚本免重复选择整合包目录。本版把这些全部落地，
> 且**逐帧动画导出仍然逐位可复现**（两次导出产物 sha256 完全相同）。

### 一、字幕烧录提速（blend 管线 6 pass → 2 pass）

分段计时（1080p 真实工程最长台词 56 字）推翻了此前所有猜测：真正的大头
是**面板那一次全幅混合**（1920×322，4.97ms，占字幕路径 50-70%），而不是
怀疑过的 `act_view`（实测 0.000ms，它只建 7 键 dict）。旧 `_blend_band`
一次混合内部是 6 条 pass：`min`+`any` 扫交错 alpha 平面、`cvtColor`、
`subtract`、u16 `multiply`、u16 `add`、`convertScaleAbs`。

- `_band_premul` 改产出「混合辅助件」`(pre_u8, inv, amin, amax)` 随缓存
  存放；`_blend_band` 只剩两条 u8 pass：`out = sat(pre + round(dst*inv/255))`
- 中间缓冲走线程局部 scratch 复用（共享 scratch 是 v3.5.8 并行串色的老雷）
- 分母全程 255（早期 /256 半程分母不一致曾致半透明边缘偏亮）

实测：面板 blend 4.97→0.48ms，stable 帧 7.23→0.63ms，typing 帧
11.12→4.73ms，字幕开/关差 13.3→0.7ms。精度：对旧 u16 算式 maxdiff=1
灰阶、超 1 级像素占比 0。剩余地板是打字尾部 ≤8 个渐显字符的 PIL 现画
3.3ms（三条捷径 tile 缩放/alpha 量化/小带累加都被数据否决）。

### 二、导出立绘逐帧动画（方案 A：主线程渲染泵）

v3.5.11 的方案 B（导出前预渲染每个状态一张定格图）代价是 clip 内画面
不动。本版升级为方案 A：新增 `l2d_pump.py`，导出线程按帧向主线程泵取图，
泵被 QTimer 驱动逐步推进宿主页手动时钟并抓一帧。定格预渲染保留为**兜底**
（泵超时/失败/饿死时那一帧退回定格，画面永不缺失）。

关键难点（都靠实测定位，见记忆「L2D 逐帧动画踩过的坑」）：
- **v2 SDK 的动作时间源是 `new Date().getTime()`（进程全局），与喂给
  `model.update(dt)` 的 dt 无关** → 手动时钟期间换成虚拟时钟、每道一条
  时间轴（每步显式设成 (k+1)×dt），退出立刻还原。不这么做，导出比实时
  快时画面会快进/随机漂。
- 相位定义「第 k 帧 = 从加载起走 k+1 步」：`_render` 只在 deltaTime 非零
  时才结算参数，k=0 一步不走只 render 抓到的是全透明空图。
- 裁剪框来自**模型几何**而非像素测量：像素量会随预热时序漂移 1px，毁掉
  整段可复现（实测两个 slot 差 1px 导致整段全帧对不上）。
- 多角色同屏：宿主页所有立绘摆舞台正中，抓 A 会带上 B 的像素（maxdiff
  255），seek 前 `_solo` 只留目标可见。
- 取图正解：页面侧固定 ROI + PNG 编码（1080p 整张 15.4→ROI 10.3ms）。
  readPixels+btoa 全链 64ms、view.grab 带不透明深色底 alpha 全 255 裁不出、
  webp 编码 20ms 且透明区 RGB 烂——全部实测否决。

**可复现性**：第 k 帧永远等于「从 0 起走 k+1 步」，与线程到达顺序、与
墙上时钟都无关。实测两次动画导出 sha256 逐位相同，`parallel_export_test`
的产物一致锚得以保留（这正是用户「动画优先」时我担心要放弃的东西）。

开销（真实工程 60s 切片）：workers=4 时动画≈定格（取图与 worker 合成天然
重叠，慢 0%）；workers=1 慢 16-18%；素材简单的工程取图成瓶颈慢 2-3 倍。
导出对话框加「立绘动画：逐帧/定格」下拉（默认逐帧），预估动画档乘 2.0x。

### 三、附带修掉两个缺陷

- **workers=8 端到端塌方 5 倍**（18.7fps vs 4 线程 94fps）：立绘层缓存键
  含 `id(img)`，每线程一套独立 SourceManager → N 线程 N 个键，固定
  `_FX_CACHE_MAX=4` 时 8 线程互相逐出、fig 层 100% miss、每帧重算整层滤镜。
  新增 `tune_cache_capacity()` 按线程数定档 + 真实字节兜底。修后 8 线程
  83-104fps，1/4/8/12 线程产物 sha256 逐位一致。
- **中文路径 imread 白失败**：Windows 下 `cv2.imread` 按 ANSI 代码页解析
  窄字符串，中文名必然失败一次才走 fromfile 兜底，那一下失败 open + WARN
  是进程级串行 stderr 写。非 ASCII 直接走兜底，导出全程 0 条 WARN。

### 四、时间轴框选多选（拖一个矩形选中一批 clip）

此前时间轴**只能单选**（`_sel` 存一个 clip id），要删/挪十几个片段就得
点十几次。本版加框选并把它接到底层能力上：

- **空白处拖动 = 框选**（矩形与 clip 矩形**相交**即命中，跨轨可一次捞多行）。
  这里有个真实冲突：空白处**拖动**原本用于 scrub 播放头。取舍是——空白处
  **点击**（按下未移动就松手）保持老语义「取消选中 + 播放头跳过去」，
  只有**拖动**才升级为框选；刻度尺拖动全程 scrub 完全不变。拖动播放头
  仍可用刻度尺或点击定位。
- **Ctrl+点 = 加选/去选**，**Shift+点 = 同轨按时间连选**（跨轨只收两端点，
  按时间扫会莫名其妙捞进别的轨），**Ctrl+A = 全选**当前幕可见 clip。
- **成组拖动**：抓住组内任一成员整体平移，**保持组内相对间距**（吸附算的
  是公共位移 delta，不是逐条各自吸附，否则用户摆好的错位会被打散）。
  整组顶到 0 之前时按最左者整体右推，同样保持间距。任一可动成员撞组外
  片段 → **整组不动**（部分成功等于把成组移动变成撕裂）。锁定轨成员留在
  原地（与「锁定轨可选中不可拖」的单选语义一致）。
- **成组删除 / 成组切分**：一次操作只发一次 `edit_committed`，撤销才能一步
  回到操作前（每个 clip 发一次会把一次操作拆成 N 条历史）。
- 选择模型：`_sels` 有序集合 + `_sel` 主选中（属性面板/外层继续读它，
  单选场景两者等价）。框选每挪一像素都会重算集合，**集合没变不发信号**，
  否则外层属性面板每秒被刷几十次。
- 描边分两档：主选中亮边、多选非主选中淡一档，框选一批后能一眼看出捞到
  了哪几个。

### 五、修掉两个用户实机撞到的缺陷

- **背景没占满画面（左右各 277px 黑边）**：`layer_rect` 硬编码
  `s0 = min(...)`（fit 口径），而 `paste_layer` 按 `cover=True` 用 `max`
  把图放大到 1920×1440 后，**拿 `layer_rect` 给的 fit 尺寸框去裁贴** ——
  放大好的图只贴进 1365×1024 的框，两侧留黑。`layer_rect` 是预览命中框
  与导出贴层共用的同一数学，`_paste_prep`（静态背景缓存路径）里那个
  `s0` 也一起对齐，三处口径统一。
  旧 cover 用例没抓到这个 bug：它拿 **16:9 图贴 16:9 画布**，cover 与 fit
  结果恰好同宽同高、输出相同。新常驻用例 `bg_cover_test` 明确写死**必须用
  宽高比明显偏离画布的素材**（4:3 / 竖图），否则测的是空气。
- **骨架工程导出直接崩**（`AttributeError: 'PuppetSource' object has no
  attribute '_l2d_animate'`）：`frame()` 无条件读 `_l2d_animate`/
  `_l2d_prefetch`，但这两个属性只在 `_cubism2_atlas`（真 L2D 回退分支）里
  赋值；有 `layers_meta.json` 的骨架工程走主构造路径根本不调它。任何骨架
  工程导出都会挂。改为**类级默认值**兜底（覆盖所有提前 return 的分支），
  默认关动画/关预渲染。
- **时间轴编辑从不进撤销栈**：`clip_timeline` 文档约定「外层负责 push
  history」，实际 `edit_committed` 只连了刷新。单选时丢一个片段，多选成组
  删除会一次丢十几个还撤销不回来——缺陷被多选放大，故补 `_on_timeline_edit`
  先 push 再刷新；侧栏「删除片段」按钮也跟着走多选集合。

### 六、WebGAL 导出瘦身：场景切换时人物动作不再卡（整包 147.3 → 94.6 MB）

用户报「webgal 场景切换和滤镜添加太卡」「场景切换会影响人物，使得人物
动作卡顿」。**先测量再动手**：导出本身只花 0.28-0.8 秒，慢不在导出计算，
而在导出包本身的加载负担。用真实运行时 + 真实导出包在页面侧量到：

```
[XHRLoader] Failed to load resource as json (Status 404):
  game/figure/soyo/.mtn_exp/expressions/__base__/soyo/default.exp.json
[ExpressionManager] Failed to load expression: ...default.exp.json
Texture added to the cache with an id [...] that already had an entry
```

三个真实缺陷（每个都靠产物实测定位）：

- **剧本引用了不存在的表情文件 → 引擎每次 404**。台词级动作原样把工程里
  的 motion/expression 写进脚本，**完全不做键名表校验**。工程里存
  `soyo/default`，而 `default` 不是任何模型 `model.json` 的真实键名（瘦身
  后更不会有），引擎请求 `default.exp.json` 必然 404 —— ExpressionManager
  报错，**人物动作卡顿**。而素材库里它确实存在：
  `<role>/.mtn_exp/expressions/__base__/<role>/default.exp.json`。
  修法是 `_add_default_expression` 在瘦身后显式把它补进键表 + 按需拷贝，
  同时台词级动作改走 `_match_motion_name` 校验（与 clip 级口径对齐），
  匹配不到的选项**不写**，杜绝坏引用。
- **跨角色前缀匹配失败把键表清空**。`_match_motion_name` 只做精确/末段
  前缀匹配，工程里写 `soyo/default` 而某模型键名表里叫 `anon/default`
  时匹配失败 → 走 fallback → 键表被清空 → **3842 个被引用的池文件根本
  没有对应文件**。补「去角色前缀按末段名再匹配一次」。
- **角色根整棵拷贝，未使用的服装目录带着原始 232 表情 / 664 动作进包**。
  soyo 有 14 个服装目录、sakiko 有 5 个，实际只用到 3 个；没用到的服装
  目录里那份原始 `model.json`，引擎一旦扫到就请求几千个不存在的池文件。
  现在 `copytree` 只拷**用到的**服装目录，且同角色其它用到的服装目录也
  一起瘦身（早先只瘦身当前 `model_dir`）。

实测（真实工程 `video_project.json`）：

| 指标 | 优化前 | 优化后 |
|---|---|---|
| figure/ 体积 | 25.2 MB / 255 文件 | **4.1 MB / 43 文件** |
| 整包体积 | 147.3 MB | **94.6 MB** |
| 引擎加载模型的请求条目 | ~900 / 模型 | **3 个模型共 33 条** |
| 缺失引用 | 3842 | **0** |

### 七、导入脚本记住整合包目录（不再每次重复选）

用户要：「导入脚本第一次选择脚本文件，第二次选择整合包文件，第二次选完
就默认是这个地址不要再重复选择，直到某次导入时找不到整合包文件」。

- 选过之后记进 `import_game_dir.json`（独立文件，不塞进
  `recent_projects.json` —— 那是「工程」列表，混进去会污染欢迎页/最近菜单）
- 下次导入直接用记住的目录，**不再弹框**
- 直到 `is_game_dir` 判定它失效（目录被删 / 没有 `game/scene`）才重新弹框；
  判据看 `game/scene` 而不是「目录存在」，否则把空目录记进去会让导入拿到
  空资源
- 脚本自身就在 `game/` 下时直接用它，不问也不记
- 失效时弹框的起始目录给旧路径的父级，少点几层

### 测试

新增常驻用例：`subtitle_blend_precision_test`（26 项，锁 _blend_band 绝对
像素值 + 双乘 a 区分力）、`l2d_animation_test`（26 项：60/60 全服务、零
重载、相邻 k 逐帧不同、两次导出 sha 相同、饿死保护、cancel 响应）、
`l2d_multi_lane_test`（12 项：独奏 + 单调逐位一致 + 防空过 ABORT）、
`l2d_clock_restore_test`（7 项：stop 后虚拟时钟还原、预览不被卡成定格）、
`clip_marquee_test`（57 项：框选几何/跨轨/Ctrl 并集、**空白点击与刻度尺
scrub 的老语义回归保护**、成组拖动含保持间距与整组回弹与锁定轨成员、
成组删除切分各只发一次 committed、Shift 同轨连选、Ctrl+A、隐藏轨排除、
`move_clips`/`remove_clips`/`snap_points_multi` 单元级、信号只在变化时发）、
`bg_cover_test`（33 项：4:3/竖图 cover 铺满、fit 语义零 diff、
`layer_rect`/`paste_layer`/`_paste_prep` 三处口径逐像素一致、cover×scale
叠加、偏移布局溢出裁切、真实素材）、`webgal_expr_ref_test`（8 项：导出包
里 start.txt 引用的每个 motion/expression **文件必须存在**、default 进
键表且文件在包、键表文件全在、无孤儿表情、引擎按相对路径能取到每个文件）、
`import_gdir_test`（15 项：整合包目录判据/存-取往返/目录被删后失效/持久化
文件损坏不崩/ts 字段）。
回归全绿：subtitle_burn 27 / typing_cache 8 / video_export 35 /
parallel_export 9 / fx_map 32 / export_dialog 28 / l2d_render 23 /
update_patch 95 / clip_timeline 93 / video_model 56 / hscroll 24 /
v3_ui 43 / f2_l5 37 / video_preset 全过 / stage_view / script_editor /
webgal_export 167 / bg_cover 33 / clip_marquee 59 / import_gdir 15。

---

## v3.5.11（2026-11-17 上午）导出视频里的立绘改成**完整 L2D**（不再是保龄球剪影）

> 用户报「目前导出视频内人物应当是完整 l2d 而不是保龄球模型」。这是本版
> 最重要的问题：**实时预览里人物是完整的，只有导出是剪影**，两边不一致。

### 一、根因

立绘素材是 **Cubism2 模型目录**（`.chara/model.moc` 695KB + 两张 1024²
纹理图集 + physics.json + model.json），而导出管线的 `PuppetSource` 遇到
这类目录走 `_cubism2_atlas()` 回退，**渲染成一张圆头+椭圆身体的灰色剪影
占位卡**（用户口中的"保龄球"，卡上还印着目录名）。实测占位卡只有 **19 种
颜色**，而真实纹理图集是完整人物（脸、五官、发丝、身体部件全套）。

根因是 Cubism2 `.moc` 是专有二进制格式，Python 侧没有渲染器，当初只能做
剪影占位。但项目里**早就有完整渲染能力**——`webgal_preview.py` 的实时预览
通过 WebGAL 运行时自带的 pixi-live2d-display 把真模型渲染进 QWebEngine。

### 二、方案（方案 B：主线程预渲染 + 导出线程查缓存）

**为什么要预渲染而不是实时渲染**：QWebEngine 渲染依赖 GUI 主线程事件循环，
在导出 QThread 里跑会死锁（实测报 `QObject::startTimer: current thread's
event dispatcher has already been destroyed`）。所以：

- 导出前在主线程把全工程**唯一立绘状态**渲染好（真实工程只有 **8 个状态、
  ~2 秒、内存 6.5MB**）
- 导出线程逐帧只做「按 clip 查缓存 + 贴图」，零渲染、零线程问题
- 状态键 = (模型路径归一化, motion, expression)；None 与 "" 统一归一

**代价与取舍（必须写清）**：同一 clip 内画面恒定（不含呼吸/眨眼逐帧变化）。
换来导出可重现 + 速度。逐帧动画需要方案 A（主线程队列式渲染），是更大的
架构改动，留待后续。

### 三、实现（新增两个模块）

- **`l2d_renderer.py`**：离屏 QWebEngine 渲染器。复用 `webgal_preview` 的
  muppet:// scheme + 宿主页，把「推状态显示」变成「推状态 + 抓一帧像素」。
  `render(state) -> (H,W,4) RGBA`，输出**透明底、已裁到人物本体**的立绘，
  位置变换仍由导出侧 `_paste_rgba` 应用（与图片源同一条路径）。
- **`l2d_prefetch.py`**：状态收集 + 预渲染缓存（线程安全只读），
  `build_for_project(proj)` 主线程构建。

### 四、路上排掉的五个硬关卡（都是静默失败，不排查就是黑图/剪影）

1. **`window.PIXI` 永不建立** → 引擎主包在 `window.renderPromiseResolve()`
   处抛 TypeError 中断求值 → 宿主页必须自备该握手函数
2. **`/game/` 路由缺失** → 主包启动请求 `game/config.txt` 被 scheme handler
   拒绝（AxiosError）→ 在 `resolve()` 里补 `/game/**` 路由
3. **命令信封格式错** → 宿主页读 `{cmd, args:{...}}`，发成 `{act, ...}` 会被
   **静默丢弃**（症状：渲染"成功"但纯色，unique colors=1）
4. **抓帧时机太早** → 模型加载需 ~5s（主包求值+SDK+moc解析+贴图），必须
   轮询 `__muppetState().models` 等模型真正进 stage
5. **`QImage.bits()` 是视图不是拷贝** → QImage 离开作用域后内存被复用，
   下游拿到悬垂数据（保存成 0 字节 + 进程崩溃）→ 必须 `np.array(copy=True)`

另外两个静默坑：
- **预渲染分支提前 return 漏初始化 `_motion_id`** → `frame()` 抛
  AttributeError → 导出侧 `getattr` 吞掉 → 静默退回占位卡
- **旧逐轨路径（fx=False，预览走这条）没灌 `set_preset`** → 缓存键为空
  → miss → 占位卡（预览也会是剪影）

### 五、性能

- 单帧渲染 265ms → **26ms**（去掉固定 250ms 死等，改成按需等一帧）
- 真实工程全片（519s）：预渲染 2s + 导出与 v3.5.9 同档
- 预览侧走同一条 `compose_frame` 路径 → **预览与导出画面一致**

> **给用户的话**：点「导出」后首次会有一小段「准备立绘…」（约 2 秒，
> 预渲染全工程的立绘状态），属正常现象，不是卡死。

### 六、验证

- 新增 `l2d_render_test.py` **23 项**：状态键归一化 / 状态收集去重 /
  预渲染产物是透明底完整立绘（颜色数 >2000 vs 占位卡 19）/ PuppetSource
  接入 / 无 preset 兜底不崩 / 线程内查缓存不死锁 / **compose_frame 两条
  路径（fx=True/False）都命中缓存且整帧颜色数 >10000**
- 回归：fx_map 32 / subtitle_burn 27 / video_export 35 / parallel_export 9 全绿
- 端到端：真实导出 mp4 抽帧 **45101 种颜色**（占位卡时代 <1000），
  肉眼确认是完整素世立绘
- 退出清理：应用退出时 `l2d_renderer.shutdown()` 销毁离屏 view，
  进程退出码 0（不再 0xC0000005 崩溃）

---


## v3.5.10（2026-11-17 上午）导出冗余清理：单帧 96→27ms，端到端 4 线程 93fps

> 用户说「还是有点慢，看看是不是代码冗余」。先做**逐项插桩审计**（不拍脑袋）：
> 把 compose_frame 里每帧要做的事逐段计时——结论是**怀疑的 Python 级冗余
> 全部不成立**（`_active_fx`/`_tracks_of`/`act_view`/`layout_at`/`source_key`
> 的 normpath/`_fx_sig`/台词线性扫描 加起来 <0.05ms/帧，字典操作在毫秒预算
> 里可忽略）。但顺着查到了**真正的数组级冗余**，全部清掉。

### 一、背景层命中路径双重转换（主要收益）

- 缓存命中时旧路是 `hit(uint8) → bgc(float32 25MB) → canvas(uint8)`——
  两次全帧转换 + 每帧白分配 25MB。改为**命中直写 canvas**（零中间数组），
  缓存改存 **uint8**（与 canvas 的截断转换逐像素一致，存储还降到 1/4）。
  非命中路径才分配 float32 bgc。

### 二、fig 层惰性分配

- `fig = np.zeros((H,W,4))` 每帧必分配 8.3MB，即使缓存命中根本用不到。
  改为 `fig = None` 惰性创建；**命中时直接把缓存层按 bbox over 进 canvas**，
  连分配和全帧拷贝一起省掉（`_fig_pass` 加 `nonlocal fig` 回写）。

### 三、实测（真实工程 1080p，519 秒）

| 指标 | v3.5.9 | v3.5.10 |
|---|---|---|
| 单帧合成 | 34.4ms | **26.8ms** |
| 1 线程 | 60.4fps | **72.8fps** |
| 4 线程 | 83.1fps | **93.0fps** |
| 全片（4 线程） | ~3.1 分钟 | **~2.8 分钟** |

从 v3.5.7 累计：单帧 412 → 26.8ms（**15.4x**）。

### 四、验证

- **产物 sha256 与优化前完全相同**（workers=1/4/8 三方一致，说明是纯冗余
  清理、像素零变化）。
- fx_map 32 / subtitle_burn 27 / subtitle_typing 8 / parallel_export 9 /
  video_export 35 / update_patch 95 / export_dialog 23 / worker_limits 全绿。

---

## v3.5.9（2026-11-17 上午）导出再提速：alpha-over 包围盒裁剪（单帧 96→34ms，端到端 83fps）


> 用户说「继续优化」。cProfile 定位到 compose_frame 本体 70ms/帧的大头是
> fig 层 alpha-over 的全帧 numpy 复合运算（产生 7 个 25MB 临时数组）。
> 真实工程 1080p：单帧 **96.4 → 34.4ms**（-64%），端到端 **1 线程 60.4fps、
> 4 线程 83.1fps**（v3.5.8 为 28.4 / 57.9），519 秒工程 4 线程 **~3 分钟**。

### 一、fig alpha-over 包围盒裁剪（-40ms/帧，最大单项）

- 立绘通常只占画面一块（实测 40% 区域），**bbox 外的 fig 全透明，混合
  恒等（canvas 不变）**。改为先用 numpy 行列 any 算 alpha 非零包围盒，
  只在该区域做 `fig*a + canvas*(1-a)` 复合运算。probe 实测 71.65 →
  31.69ms（-56%），**逐像素 maxdiff 0**（纯实现替换，cv2 float/uint16
  变体有舍入差被否决）。
- bbox 计算方式对比：**numpy 行列 any 2.38ms 优于 cv2.findNonZero
  7.02ms**（省 4.6ms/帧）。fig 全透明时整个跳过。

### 二、字幕 panel+name 预合成（blend 3→2 次）

- 名字同句不变 → `_panel_named_layer(W,H,who)` 把 name band 以
  RGBA-over-RGBA source-over 预叠进 panel band 并缓存（含 premul 重算），
  每帧 blend 从 3 次（panel/name/text）减到 2 次。结合律严格成立，
  与分两次 blend 的差异仅 uint8 舍入顺序（probe maxdiff 2，容差内）。

### 三、probe 否决项（避免反向优化，留档）

- `canvas[...] = bgc`（numpy 隐式转换 2.33ms）已优于 cv2.convertScaleAbs
  （3.06）与 cv2.multiply dst 直写（3.99）——保持现状
- `np.zeros` 分配 float32 全帧 0.01ms（calloc 零页几乎免费），**复用缓冲
  fill(0) 反而 1.04ms（memset 24.9MB）**——不引入缓冲池
- 编码 cv2.cvtColor + VideoWriter 合计 ~7ms/帧，帧级并行下不是瓶颈，
  不换编码器

### 四、验证

- parallel_export_test 9 项（workers=1/2/4 产物 sha256 一致）、
  subtitle_burn 27、subtitle_typing 8、fx_map 32、video_export 35、
  update_patch 95、export_dialog 23、worker_limits 全绿。
- 端到端（12 秒 360 帧）：1 线程 60.4 / 4 线程 83.1 / 8+ 线程 ~38.5fps
  （多线程仍受内存带宽+GIL 限制，上限口径不变）。

---

## v3.5.8（2026-11-17 凌晨）导出提速二轮（~85ms/帧）+ 增量更新链式化 + 剪映式导出参数


> 三条线：①用户报「导出还是好慢」——24 核只用了 1 核+逐帧重画冗余，真实工程
> 1080p 导出从 v3.5.7 的 ~240-315ms/帧 压到 **~85ms/帧**（2.9x，全片 ~37 分钟）；
> ②用户定思路「点更新拉取此版本后的所有增量包逐次安装，装完删包」——增量
> 更新链式化，以后发版只出相邻一跳；③剪映式导出参数（分辨率/帧率/耗时预估）。

### 一、导出性能二轮（`video_export.py` / `video_source.py`）

- **调色链 cv2 SIMD 化**：合并矩阵从 numpy matmul 换 `cv2.transform`（多核
  SIMD，maxdiff 6e-5）；gamma 三方案实测选 **cv2.LUT uint8**（cv2.pow 超
  等价性容差出局）；`clip+astype` 合并为 `cv2.multiply` 饱和单趟。调色
  72 → ~9.5ms/帧。
- **字幕稳定区缓存**（39.6 → 15.5ms/帧）：打字机已 fade 完成的字符前缀
  增量缓存（`_typing_band`，键 (W,H,text)，LRU@8），每帧只画淡入中的
  活跃字符。**根治一个真语义 bug**：PIL ImageDraw 在 RGBA 目标上是 lerp
  合成而非标准 source-over，与逐字路径在半透明交叠区不可结合（maxdiff
  236）——终版 premul float 带管线，带路径 vs 逐字路径 maxdiff ≤3。
  `_blend_band` 同步 cv2 u8 定点化（21.7 → 5.6ms/次；第一版 /256 分母让
  半透明边缘系统偏亮 0.4% 已修）。
- **静态贴层缓存**（_paste_rgba 46 → 均摊 13ms）：`is_static` 源（图片/
  Cubism2 剪影卡）resize/warp 结果缓存（键 id(img)+布局+画布，LRU@8）；
  占位卡 alpha 包围盒裁剪 + 全程原地 float 工作区。
- **层结果缓存**（bg/fig 整层输出，静态输入+非时变滤镜时整帧命中）：
  拦截口径=时变算子黑名单（glitchFilm/rgbFilm/noise/oldFilm）；bg pass
  60→5ms、fig pass 80→12ms。
- **bg∥fig 滤镜并行**（ThreadPoolExecutor(2)，大操作释放 GIL，A/B 实测
  省 40ms）。
- 实测分段（24 帧稳态）：dialogue 15.5 / bg chain 7.9 / fig chain 6.1 /
  bg_layer 5.5 / color 3.8 / over 2.1 / gamma 1.4——剩余大头是缓存预热
  帧摊销与合成底噪。新增 `subtitle_typing_cache_test` 8 项（金标准：带
  路径 vs 逐字路径 maxdiff≤3）。

### 二、增量更新链式化（`update_checker.py` / `welcome_window.py`）

- `find_patch_chain`：从本机版本**贪心爬链**到最新（同 from 选 to 最高、
  to≤from 无视、**末跳 to 必须==远端最新**，爬不到=链断回落整包，
  fail-closed 保持）。
- 全链逐包下载+校验+解包（共享总进度条，状态栏显示「按序下载 N 个增量包
  （共 X MB）：vA → vB → vC」），全链就绪一次 `patch_ready(首包, 最终版,
  hops list)`。
- `pending_patch()` 返回 **list**（单跳=链长 1，旧 dict 输入自动包装）；
  任何一环 zip/stage 丢失 → 整链作废。
- 应用脚本 `_apply_bat_text()` 多段化：argv 每跳一对 (stage, zip)，
  shift 循环逐段「备份→robocopy→rc≥8 整链回滚→**成功段立即删掉该段 zip
  与 stage**」（用户定的：装完删包）。**修一个隐蔽 bug**：cmd 的 shift
  会移动 %0，`%~f0` 自删在 shift 后指向错误文件——开头 `set "SELF=%~f0"`
  记住自身再删。
- `update_patch_test` 扩到 95 项：2 跳全链路（假服务器）、链中环 sha 失败
  整链回落、链断规划 None、单跳=链长 1 回归、多段 bat 真执行+删包断言。
- 发版策略：v3.5.8 最后一次为 3.5.6/3.5.5/3.5.3/3.5.2 铺直跳（存量旧
  客户端），v3.5.9 起**只出相邻一跳**；更老客户端先靠 v3.5.8 直跳升上来
  再链式。

### 三、剪映式导出参数（`video_workbench.py` / `video_export.py`）

- 导出对话框：分辨率档位精确像素（跟工程 / 720p / 540p / 480p）、**帧率
  独立调节**（跟工程 / 60 / 30 / 24 / 15 / 自定义任意 1-120）、**并行线程
  数可选**、选择后实时显示**耗时预估**，导出中显示剩余时间。
- `VideoExportWorker` 新参数 `fps=`（新帧率采样，帧数=时长×fps，时间线
  时刻照常取 t）、`workers=`（帧级并行线程数）、`quality=` 保留占位——
  **实测 cv2 mp4v 后端不支持质量调节**（QUALITY set 后输出字节不变、
  H264 假成功 0 字节），比特率精确控制当前编码器做不到，速度旋钮 =
  分辨率 + 帧率 + 线程数。
- 实测参考（519 秒工程，fx=True）：1080p/30 ≈ 27 分钟、720p/30 ≈ 12
  分钟、540p/30 ≈ 7 分钟、720p/15 ≈ 6 分钟、480p/24 ≈ 5 分钟。

### 四、帧级并行导出（用户问「风扇都不转，是不是占用率太低，可以多占运存」）

- **帧级流水**：N 个线程乱序合成、主线程按序写编码器，滑动窗口
  （N×2）防 futures 全量积压内存；每线程独立 SourceManager（各自解码
  句柄，导出结束统一 close）。
- `export_worker_limits()`：**实测拐点定档**——1 线程 28.4fps、4 线程
  **57.9fps（2.04x，最优）**、8 线程 34.6、23 线程 34.5（多线程各自
  解码撞磁盘/内存带宽与 GIL，越多越慢）。故默认 = clamp(核数//4,2,4)
  （24 核→4），上限 = clamp(核数//2,4,8)；UI 下拉只给这个区间，不放出
  只会更慢的假选项。
- `cv2.setNumThreads(1)` 封住 OpenCV 内部线程池（否则与帧级并行嵌套
  争用），导出结束恢复默认值。
- **修掉三个只在多线程下暴露的真实串帧 bug**（单线程永远测不出来）：
  ① `_OV_BUF` alpha-over float 工作区是模块级共享 → 12/12 帧串色
  maxdiff 154，改 **thread-local**；② `_PASTE_CACHE` 用 `id(img)` 做键，
  对象释放后地址被复用而命中别人的 prep，改为**缓存值持有 img 强引用 +
  `is` 身份校验**；③ `_SUB_TYPING_CACHE` 是**有状态增量累积**（`drawn`
  单调推进），多线程互相推进导致缺字/串色 → 改 thread-local
  （`_sub_typing_cache()`）；字幕三个静态缓存加 `_SUB_LOCK`（只锁字典
  结构，计算在锁外）。
- 新增 `parallel_export_test.py` 9 项专门防这类回归：4 线程乱序 == 单
  线程顺序逐像素 maxdiff 0、三轮重复跑结果稳定、线程局部缓冲隔离、
  缓存命中不破坏确定性、**workers=1/2/4 导出 mp4 sha256 完全一致**。

---


> 实测 1080p 全开导出 **412 → ~185-210 ms/帧**（滤镜净成本 ~330 →
> ~85-110ms，随机器负载波动），普通预览/实时预览不再被滤镜链拖死。

### 一、导出提速（`video_export.py`）

- **调色链合并**（`_fx_color`）：sepia 折半混入本身也是仿射
  （`rgb*(1-0.5k) + (rgb@S.T*1.07+8)*(0.5k)`），与 brightness/contrast/
  colorRGB/saturation 全部合并成**单个 3x3 矩阵 + 偏移**，一次 matmul
  替代原来 5 趟全帧扫描；gamma 用 256 级 LUT（`_gamma_lut` 缓存）替代
  全帧 np.power。gamma 从链中间挪到仿射之后——仅 sepia+gamma **同时**
  使用时像素有微小观感差，其余情况逐像素等价。
- **bloom 1/4 分辨率**：亮区提取/模糊整条管线降到 w/4,h/4（INTER_AREA
  下行、模糊核同比例缩小、INTER_LINEAR 放回），全帧只留最后一次加法。
- **blur 半分辨率**：核 ≥9 时 1/2 分辨率模糊（视觉等效），小核保持全帧。
- **背景静态层缓存**（`_paste_bg_layer`/`_BG_CACHE`）：FX 路径里 image
  源的贴底结果按（路径+mtime+布局+画布尺寸）缓存 float32 结果（上限 2
  份），逐帧导出只算一次 resize+blend；视频/puppet 源逐帧变化不缓存。
- 编码器调查结论：本机 ffmpeg 是纯音频裁剪版（只有 aac/pcm，无任何
  视频编码器），libx264 方案不可落地，编码器维持 cv2 mp4v
  （compose 是大头，编码占比小）。

### 二、预览减负（`video_workbench.py`）

- **普通预览不渲染滤镜**：`compose_frame(..., fx=False)` 新快路径，恒走
  旧逐轨叠加（~53ms/帧）——滤镜效果看实时预览（引擎 GPU 渲染）或导出
  成片。默认 fx=True，导出/引擎对照不受影响。
- **实时预览跳过逐帧合成**：实时态引擎自绘画面，render_frame 早退分支
  跳过 compose_frame + set_frame（此前每帧几百 ms 纯浪费，即用户说的
  「实时预览也好卡」）；保留台词表高亮与引擎 diff 同步。

### 三、实时预览返回入口修复（`video_workbench.py`）

- 角标 bug：实时态页面 widget 盖住先创建的「实时预览」角标，切进去就
  找不到返回按钮；创建时容器未布局宽度 0，定位也错。修复：`eventFilter`
  监听容器 Resize → `_place_preview_badge()`（adjustSize + 重摆 +
  `raise_()` 常驻顶层）；进出实时态分别切换 tooltip（实时态提示「再点
  一次返回普通预览」）。

### 四、测试与验证

- `fx_map_test.py` 扩到 32 项：合并矩阵 vs 逐趟参考实现等价（无 gamma
  tol 0.5 / gamma LUT tol 2 / 组合顺序 tol 2.5）、fx=False 预览路径
  逐像素忽略滤镜、背景缓存命中/布局变化换键。
- `export_bench.py` 复测：旧路径 ~51ms / 滤镜净 ~85-110ms / 字幕净
  ~31-51ms / 全开 ~185-210ms（多轮有 CPU 负载波动）。
- subtitle_burn_test 27 项回归全绿。

---

## v3.5.6（2026-11-16 20:4x）滤镜映射立项一期：setTransform 调色参数 → numpy 逐帧


> 用户拍板「启动立项」。目标：视频导出也带滤镜（与引擎 target 语义一致），
> 补齐「导出 = WebGAL 实际画面」的最后一块。

### 一、数据链（`video_export.py`）

- `_parse_effect_cmd`：解析留档的 setTransform 指令
  （`{json 参数} -target=bg-main -duration=2000`），坏 JSON/非 setTransform → None
- `_active_fx`：t 时刻生效状态 {target: params}——引擎语义为同 target
  后者覆盖、持续到再被覆盖；`-duration` 过渡动画本版忽略（直接切换）
- 220 预设参数全集合：调色系（brightness/contrast/saturation/gamma/
  colorRGB/sepia）、光效系（bloom/bloomBlur/bloomBrightness/bloomThreshold）、
  几何系（blur/pixelSize）、暗角（vignetting/vignettingAlpha）、
  噪点（noise）、透明度（alpha，fig 层）、特效开关（glitchFilm/rgbFilm/
  oldFilm）

### 二、分层合成重构（compose_frame）

有活跃滤镜时走**三层画布**：背景层（cover/BG 轨，黑底 RGB）→ `bg-main`
滤镜 → 立绘层（`FIG-*` 轨，非预乘 RGBA 透明底，`_paste_rgba` alpha-over
累积）→ `fig-*` 滤镜 → 其余轨按列表序叠上 → 字幕。与引擎 target 语义
一致（bg-main=背景、fig-*=立绘，互不波及）。**无活跃滤镜 = 旧逐轨叠加
路径，逐像素零 diff**（老工程/手动工程零影响）。

### 三、滤镜实现（`_fx_chain`，全部 numpy/cv2 逐帧）

pixelSize 马赛克 → glitchFilm 行错位（按帧种子确定性）→ rgbFilm 通道
分离 → blur 高斯 → sepia → 调色链（gamma→brightness→contrast→colorRGB→
saturation）→ bloom（亮区提取+模糊+叠加，系数 `_FX_BLOOM_K=1.1` 对照
引擎校准）→ noise 噪点 → oldFilm 亮度颤动 → vignetting 暗角（按尺寸缓存
falloff）。fig 层 alpha 参数乘 alpha 通道（灵体化/淡出语义）。

### 四、引擎对照校准（验收）

`fx_compare.py`：临时 runtime 注入测试剧本（changeBg + setTransform 复古
胶片预设 15）→ 引擎真实截图 → compose_frame 同参数同背景 → 并排 +
分区数值统计（避开引擎 UI 条）。校准迭代：sepia 全强度混入会吃掉原色相
（引擎 SepiaFilter 是部分混合）→ 折半；链序调整为 sepia 先于调色；bloom
系数定 1.1。结果：色调/构图与引擎一致，亮度差 ~10%（引擎闭源 filter
精确公式属逆向范畴，当前为可交付近似）。

### 五、验证

`fx_map_test.py`（26 项）：cmd 解析/时间线覆盖/各参数语义断言/噪点确定性/
分层合成互不波及/fig alpha 半透明/无滤镜零 diff。字幕 27 项 + 全量回归
28 套全绿。

### 六、下一期（未做）

- 引擎截图对照下的逐滤镜精调（当前亮度/饱和与引擎差 ~10%）
- 其余特效开关：godrayFilm（光束）/reflectionFilm（水波）/bevel（浮雕）/
  shockwave/shake/dotFilm——出现频率低，出现时按需补
- `-duration` 过渡动画（滤镜切换的渐变过程）

---

## v3.5.5（2026-11-16 18:2x）视频字幕对齐 WebGAL 引擎画面 + 背景铺满语义

> 用户拍板：「只需要导出和 WebGAL 实际画面一样即可」+「字幕要和 WebGAL
> 一样缓慢写出」。即视频导出的锚点从"预览页近似"改为**引擎真实渲染**。

### 一、先拿"游戏实际画面"参照（新方法）

`webgal_engine_shot.py`：WebEngine 加载 `templates/webgal_runtime` 引擎 →
DOM 状态机轮询自动点穿 标题页 / PRESS-THE-SCREEN（合成 click 骗不过引擎，
必须 Win32 真鼠标）→ 语言选择 → 剧情 → 截图。参照图存
`D:\scripts\temp\webgal_engine_ref\`。

**两个关键事实（截图 + 读混淆 CSS 确认）**：
1. 运行时生效主题 = `game/template/Stage/TextBox/textbox.scss`（北风主题），
   引擎内置默认主题（css 模块 1a401：12% 高黑框）被它覆盖
2. **入口 index.html 对 #root 强制缩放，布局基准 = 2560×1440**
   （scale = 视口高/1440）——scss 里全部 px 值映射到视频画布要 ×H/1440
   （430px 面板 @1080p 实际 322px）

### 二、字幕烧录重写为引擎皮肤（`video_export.py`）

替换 v3.5.4 的 MyGO 风实现：

- **渐变面板**：全宽贴底、高 430px@1440 基准；118deg 蓝灰三色渐变
  (147,165,207,.9)→(182,198,222,.82)@48%→(228,239,233,.82)；双向 mask
  渐隐（to bottom + to right 分段线性相乘）——numpy 生成、按 (W,H) 缓存
- **正文**：白字 + `#2e2312` 描边 0.12em + 右下阴影 + 字距 0.2em，左对齐
  于文字区（左缩进 490px@2560），贪心换行 ≤4 行；字体 = **资源圆体**
  （runtime assets 里引擎同款 ttf 优先，退雅黑/黑体）
- **名字**：85% 字号画在面板顶部，下方 2px 白色渐隐分割线
  （border-image 渐隐近似）；旁白（who 空）不画名字区
- **打字机**：逐字浮现 ~60ms/字（自适应压缩，保证打字+渐显 ≤ dur 的
  70%），单字 0.5s 渐显（引擎 TextDelayShow 近似）——和 WebGAL 一样
  缓慢写出
- 打字中逐字符绘制；整句打完后走整句图层缓存；面板/布局全部缓存。
  缓存图层用 `Image.new → draw → np.asarray(img).copy()`
  （**坑：`Image.fromarray(npzeros)` 是拷贝语义，Draw 画不进 numpy**）
- 已知取舍：引擎的 italic 合成斜体未模拟（资源圆体本身圆润，差异小）；
  背景底色的 darken blend 未做（渐变已含等效效果）

### 三、背景铺满语义（changeBg = cover）

- `webgal_import.do_change_bg` 给背景 clip 的 layout 写 `cover: True`
  （`_sanitize_layout` 对未知键原样透传）
- `paste_layer`：`cover=True` 时缩放基准 min→**max**（铺满裁剪居中），
  并跳过旧默认快路径；无标记 = 旧 fit 行为逐像素不变（老工程零 diff；
  旧工程要 cover 需重新导入）

### 四、验证

`subtitle_burn_test.py` 重写（27 项）：渐变面板特征、名字区/分割线、旁白
无名字区、打字机三帧递增+打字中不进整句缓存、`subtitle=False` 逐位一致、
4 行上限、cover/fit 双语义、PIL 降级、样张 3 张 + **引擎参照图并排**。
全量回归 28 套零失败。

### 五、仍未做（下一候选）

- **滤镜映射**：setTransform 15 预设 → numpy 逐帧（游戏里有滤镜，视频里
  还没有）——需要逐滤镜与引擎截图比对，工作量大，单独立项
- 立绘 motion 动画在视频里仍是静帧（引擎里是动态循环）

---

## v3.5.4（2026-11-16 16:5x）视频导出烧录台词字幕（预览=导出 闭环）

> 用户问「目前视频导出和实时预览的效果一样吗」→ 逐层对照发现：视频管线
> （`compose_frame`）只有轨道素材合成，**没有字幕层**（滤镜也从未实现，
> 有意留给 WebGAL 引擎渲染）。用户拍板先补字幕烧录（方案 1）。

### 一、compose_frame 加台词层（`video_export.py`）

- 签名加 `subtitle=True`（默认开）：合成末尾把**当前幕的活跃台词**画进帧里
  （多条同时活跃取最后一条，与 `stage_view._active_dialogues` /
  实时预览页同语义；旁白 who 空 = 无名字牌）
- 视觉规格 = **MyGO 风皮肤**（工作台 Qt 预览与实时预览页 DOM 同款）：
  无底框、白字黑描边（~3px@1080p）、名字 = 蓝色圆角胶囊 #4c88ff 居中于
  文字块上方、水平居中贴底（底边距 46px@1080p）、自动换行最多 4 行；
  所有尺寸按画布分辨率等比缩放（正文 44px@1080p 基准）
- **从此三处一致**：实时预览页字幕 ≈ 工作台预览字幕 ≈ 视频导出字幕
  （同规格、各渲染实现；工作台调用点显式 `subtitle=False` 避免 Qt 双重字幕）

### 二、性能（导出不能被字幕拖慢）

- 台词图层按 `(W,H,who,text)` 缓存（上限 24 条 FIFO）：同一句台词几十帧
  只画一次；实测缓存命中后**单帧字幕开销 7.72ms**（1920×1080）
- 混合只动 alpha 非零的**行带**（字幕块约占画面高度 15%，其余零开销）
- 换工程/换幕可调 `clear_subtitle_cache()`；PIL 缺失时**安静降级**（无字幕、
  不崩导出）

### 三、字体与边界

- 字体链：msyhbd.ttc（名字加粗）/ msyh.ttc（正文）→ simhei → SourceHanSans
  → PIL 内置（兜底，可能无中文但绝不崩）
- 超长无空格中文串贪心断行（同 stage_view 算法）；`\n` 强制断行；超 4 行截断
- 字号/描边/边距全部钳制，最小 1080p 以下工程（如 720p）同样可读

### 四、验证

`D:\scripts\temp\subtitle_burn_test.py`（20 项）：台词窗口出现/消失、旁白无
胶囊、多条取末条、`subtitle=False` 与旧输出逐位一致（回归保护）、长文本
4 行上限不越界、缓存复用与单帧开销、PIL 缺失降级、3 张 1080p 样张肉眼核对
（对话/旁白/长文本）。全量回归 28 套零失败。

### 五、已知边界（后续候选）

- **滤镜仍未进视频管线**（用户拍板先字幕；滤镜映射工作量更大且只能近似引擎）
- 实时预览页背景是 cover 铺满，视频里 BG 轨 clip 是 contain 适配——背景
  几何两边不同（改动会动老工程画面，需版本门控，未做）
- 台词样式跟随预览皮肤常量，若日后改预览皮肤需同步此处（规格注释已互相指向）

---

## v3.5.3（2026-11-16 08:3x）更新按钮直接拉增量包（不再每次下 420MB 整包）

> 用户要求：「之后用户点击更新按钮直接拉增量包下来吧」。
> 原来点「检查更新」只会下完整安装包（420MB，Setup.exe --auto），
> 小版本改几个 .py 也要重装整个程序。现在**增量包优先**。

### 一、更新链路改造（`update_checker.py`）

`version.json` 新增清单字段（发布脚本生成，手写也行）：

```json
{"version": "3.5.4",
 "installer_sha256": "<整包 hex>",
 "patches": [{"from": "3.5.3", "to": "3.5.4",
              "file": "MuppetStudio-Update-v3.5.4-from-v3.5.3.zip",
              "sha256": "<增量包 hex>", "size": 123456, "files": 8}]}
```

客户端行为（`UpdateThread`）：

1. 取 version.json → 远端更新 → **先找 `patches` 里 from == 本机版本 的条目**
2. 找到：只下那个 zip（几十~几百 KB）→ 校验 sha256 → **换源交叉校验**
   （另一镜像声明的同一 from→to sha 必须一致）→ 解包到
   `%TEMP%\muppet_update\stage-v<新版本>\`
3. 解包成功 → 发新信号 `patch_ready(zip, to_ver)`；欢迎页弹「立即重启更新 /
   稍后（退出时自动更新）」
4. 没找到 / 下载失败 / 校验不符 / 解包失败 → 状态栏说明原因，**自动回落整包**
   （老链路完全不变）

**为什么退出后才覆盖、而不是当场覆盖**：运行中的 `.exe/.pyd` 被系统锁住，
且覆盖到一半崩了会把安装装坏。所以：

- 解包在进程内做（坏包/坏路径当场发现，不用等退出）
- 覆盖由退出时拉起的 detached `_apply_patch.bat` 做：
  等本进程 PID 消失 → 备份将被覆盖的旧文件到
  `<安装目录>\_backup_before_update_v<新版本>\` → `robocopy` 覆盖 →
  失败（rc ≥ 8）自动从备份回滚 → 重启 `木偶工作室.exe`

`.bat` 正文**纯 ASCII**（cmd 按控制台代码页读它，中文必乱），安装目录/启动器
中文名全部走命令行参数（命令行是 Unicode）。等待用 `ping -n` 而不用
`timeout`：stdin 被重定向时 `timeout` 会直接报错退出。

### 二、安全（沿用 v3.4.0 的 fail-closed 策略）

- 清单未声明 `sha256` → **拒绝**该增量包（回落整包）
- 换源交叉校验不一致 → 删包拒绝（回落整包）
- 解包防护：拒绝绝对路径 / 盘符 / `..`（zip slip）、符号链接条目、
  条目数 > 20000、解压总量 > 256MB
- 增量包必须是真 zip（`PK\x03\x04` 头）
- 只认 `from` 与本机版本**完全相等**且 `to` == 远端最新版的条目
  （防清单里残留旧条目被误用）

### 三、欢迎页（`welcome_window.py`）

- 进度条满格后弹确认框；选「立即重启」→ 拉起脚本 + 清待应用状态
  （防止退出钩子再拉起第二个脚本）+ 退出应用（脚本覆盖完自动重启）
- 选「稍后」→ 状态栏「增量包已下载，退出时自动更新」；再点更新按钮会
  重新弹确认框（而不是像整包那样只提示一句）
- 退出钩子 `_run_pending_update()` 改为**增量包优先**，两者互斥

### 四、已知边界

- **跨多版本不拼链路**：3.5.1 的用户遇到 3.5.4 时，若清单里没有
  `from: 3.5.1` 的条目，仍回落整包。要支持就连发两段（3.5.1→3.5.2、
  3.5.2→3.5.4）或单独打一条 from 3.5.1 的包，成本都在发布端。
- **首次生效需要一次手动升级**：本功能在 v3.5.3 才有，装 v3.5.2 及更早的
  用户点按钮仍是老逻辑（下整包）。第一次升到 3.5.3 请用手动增量包，
  之后按钮就能自动拉增量包了。

### 五、验证

`D:\scripts\temp\update_patch_test.py`（本地 http 假服务器跑完整真链路）：
清单解析 / 单条 patch 兼容 / 空 patches / 跨版本不匹配 / sha 声明缺失拒绝 /
zip slip 拒绝 / 符号链接拒绝 / 解包条目数 / 真实下载 + 校验 + 解包 +
`patch_ready` 信号 / 下载 404 时回落整包 / 应用覆盖脚本在临时安装目录
真实执行（备份 + 覆盖 + 回滚）+ 退出钩子优先级。

---

## v3.5.2（2026-11-15 23:0x）时间轴加水平滑块 + 键盘导航 + 预览性能优化

> 用户报两批问题：
> ①「bug:时间轴没有滑块左右拖动,也没有快捷键」
> ②「实时预览没有背景和文字和滤镜。实时预览卡顿可以接受,但是非实时预览
>   时也很卡」
> 本节记录 ① 与 ② 的**性能部分**；② 的"缺背景/文字/滤镜"是功能缺口
> （实时预览页只实现立绘层），另行处理。

### 一、补上水平滚动条（滑块）

`clip_timeline.py` 面板自带 `QScrollBar`：
- 内容宽 > 视口宽时自动出现，值域 = `content_width - viewport`（像素域，
  与 `view_t0 * pps` 一一对应）；内容不足视口时**整条隐藏**（老工程零 diff，
  实测短工程 `visible=False`）。
- 拖滑块 → `view_t0` 跟着走；`refresh()` / `resizeEvent` / 缩放 都会重算
  范围与可见性。
- **无 Ctrl 滚轮也横滚**（以前这句被 "交给外层滚动容器" 的注释接住，
  外层不存在 → 白滚）。
- **拖 clip / 拖播放头贴左右缘自动横滚**（`_edge_autoscroll`）：拖超出
  视口的 clip 时内容跟着走，否则拖到边缘就拖不动了。
- `follow_playhead` 开关也改走 hbar（播放头出视口自动滚进来）。

### 二、补上键盘导航

`video_workbench.py` 新增 6 个 QShortcut（之前只有 Ctrl+S/Z/Y、空格、
时间轴里的 Del）：

| 键 | 动作 |
|---|---|
| `←` / `→` | 前后 **1 帧**（1/fps） |
| `Shift+←` / `Shift+→` | 前后 **1 秒** |
| `Home` / `End` | 跳到片头 / 片尾 |

越界自动钳位（开头再按 ← 不动、末尾再按 → 不动）。QShortcut 是
WindowShortcut，但 Qt 会先给焦点控件发 ShortcutOverride —— 在输入框里
打字不会被抢光标键。

### 三、修掉 3 个自己引入的回归（都实测发现）

1. **提示文案把窗口撑宽了**：把工具条 hint 从 54 字加长到 80 字后，
   `sizeHint` 宽从 1100 涨到 1506，整个窗口被逼宽 —— 被
   `clip_timeline_test` 的 grab 宽度断言逮到。改：hint 只留最要紧的几个，
   快捷键明细放进 tooltip。
2. **`maybe_scroll_to` 少减左列宽**：`t_to_x` 是屏坐标（含 view_t0），
   但算新 `view_t0` 时用 `(vw-40)/pps`，`vw` 是**整个面板宽**、没扣掉
   左侧 150px 轨道头列 → 播放头停在视口右侧外（实测 x=1210 > 宽 1100）。
   修正后 x=1060，正确落进视口。
3. **未布局时滑块滚不动**：面板刚构造 / 脱机测试时 width=0，
   `content_width - 0` 的滑动范围算得出来，但反推 `view_t0` 会被截回 0。
   改：`_viewport_w()` 在宽度异常时退回 sizeHint，且 `maybe_scroll_to`
   **先算目标 view_t0 再套滑块**，不再从 `bar.value()` 反推。

### 四、预览性能优化（用户报「非实时预览也很卡」）

用 `perf_probe.py` / `perf_real.py` / `perf_pixmap.py` / `perf_paint.py`
四支探针实测定位，**不是猜的**：

- `compose_frame`（真正合成）**只要 0.01~0.03ms** —— 完全不是瓶颈
- `stage.set_frame` 原来 **4.04ms**，且**空工程也要 3.9ms** -> 固定开销
- 剖析出三处浪费，逐个修掉：

1. **`QImage.copy()` 全量拷贝（3.2ms）且多余**：`QPixmap.fromImage()`
   本来就会拷像素，QImage 只是中间视图。去掉 copy。
2. **paintEvent 每帧 `SmoothTransformation` 缩放**：把已构建的 pixmap
   再平滑缩放一次（CPU 密集），改为 `SmoothPixmapTransform` 直接
   drawPixmap 到目标矩形。
3. **降采样方式选错**（三条路都实测过，注释里写明别走回头路）：
   - `arr[::2,::2]`：非连续视图，QImage 不吃，还得拷一遍 1.81ms，
     比全量拷更慢 -> 否
   - 块平均（reshape+mean+astype）：画质好但 **53ms**，float32 中间数组
     + 两次全量遍历 -> 否
   - `ascontiguousarray(core[::step,::step])`：一步到位，step=3 时
     **0.79ms** -> 采用
4. 字幕 `_wrap_text` 逐字符 `horizontalAdvance`（300 字 = 300 次字体
   度量/帧）+ `_dialog_font()` 每帧 new QFont -> 都加缓存。
5. `set_frame` 加 pixmap 重建节流（28ms 最小间隔，30fps 足够），
   但**末帧必须落地**：节流期间记脏标记 + QTimer 补建，不丢帧。

**实测结果**（用户量级工程：11 轨 / 101 clip / 299 台词 / 600s）：

| 指标 | 优化前 | 优化后 |
|---|---|---|
| `stage.set_frame` | 4.04 ms | ~2.1 ms |
| 完整 `render_frame` | 7.84 ms | **4.39 ms**（228fps 上限） |
| 播放（含真实重绘） | 77.8 fps | **110 fps** |
| `render_frame` + 真实 repaint | — | **4.90 ms** 中位 |

新增 `perf_correctness_test.py` 16 项守护**优化没牺牲正确性**：pixmap
宽高比仍 16:9、几何居中不溢出、字幕换行不丢字、坐标变换互逆、
节流不丢末帧。

### 五、实时预览补齐三层：背景 / 字幕 / 滤镜（用户报「实时预览没有背景和文字和滤镜」）

**根因**：实时预览页只实现立绘层 —— 推送端发 5 条命令（loadModel /
setTransform / playMotion / setExpression / clearModel），页面也只认这 5 条。
背景、字幕、滤镜**从来没有代码**，不是坏掉是压根没写。

补齐（`stage_preview.html` + `webgal_preview.py` 两端）：

| 层 | 实现 | 命令 |
|---|---|---|
| 背景 | `PIXI.Sprite` 压 stage 最底层（zIndex=-1），cover 铺满不拉伸 | `setBackground{url}` |
| 字幕 | DOM 层：白字黑描边（8 方向 text-shadow）+ 蓝名字胶囊 | `setSubtitle{who,text}` |
| 滤镜 | CSS `filter`（brightness/contrast/saturate/blur）+ `#tint` 色层模拟色彩偏移 | `setFilter{...}` |

推送端（`_do_apply` 尾部新增三支，各自 diff 不重复发）：
- `_apply_bg`：取最底可见视频轨的 image clip -> 路径经 `/model/<key>/`
  静态通道注册（复用既有 scheme handler，不新开路由）
- `_apply_subtitle`：act_view 取当前时刻生效台词 -> who/text
- `_apply_filter`：从 `proj["effects"]` 找 ≤t 的最后一条 setTransform，
  解析 JSON 当 CSS 参数下发

**顺带修的既有 bug**：`_sync_real_preview` / `_push_preview_state` 里读的是
`self._aid`，而 workbench 的幕游标叫 `_cur_aid` —— 永远拿到 None，多幕工程
切幕时预览始终推第一幕的数据。改为 `_cur_aid` 并传给 `webview._aid`。

**踩过的坑（都写进注释了）**：
1. `__init__` 只建控件，**必须显式 `start()`** 才装载宿主页（诊断时 page.url
   为空、`__muppetState` undefined，排查花了些时间）
2. `getBoundingClientRect` 在这个 WebEngine 环境里基准不可靠 —— 想用它同步
   字幕位置，实测字幕飞到左上角。改用「`#stagebox` 自己就是 16:9 画面框 +
   overlay 纯 CSS inset:0」的方案，不需要任何 JS 坐标同步
3. canvas 定位三个坑：交给 PIXI 默认尺寸 -> 按 1280 参与 flex 布局被挤出容器
   （x=-500，只剩右半）；`width:100%` + flex 居中 -> x 还是 -500；
   **最终 absolute + inset:0 才脱离 flex 计算正确贴合**。注意只改 CSS 显示
   尺寸，位图 attribute 必须留 1280x720（舞台坐标都按它算）
4. 字幕 `display` 必须是 `flex` 不能是 `block` —— CSS 靠 `justify-content:
   flex-end` 把字幕压到画面底部，设 block 会让它跑到顶部
5. `#stagebox` 加 `flex:0 0 auto`，否则会被 body 的 flex 拉伸

**验证**：新增 `preview_layers_test.py` 21 项全绿 —— A 段（命令层，不需
WebEngine）验三层命令都发、背景 url 能被 handler 解析到真实文件、diff
不重复发、越界后台词清空、无背景工程发空 url；B 段（真起 WebEngine）从
`__muppetState()` 读回背景 sprite / 字幕 DOM / CSS filter 的真实状态。
实机截图 `D:\scripts\temp\v352_preview_shots\`（教室+暖滤镜+字幕、
夜空+暖滤镜+换角、旁白无名字胶囊）。

### 验证
新增 `hscroll_test.py` 24 项（滑块出现/隐藏、拖滑块、滚轮横滚、贴边自动滚、
6 个快捷键、follow 跟随、高度账目）全绿；`clip_timeline_test` 93 项全绿
（其中 15/16 段按"有滑块"的新语义重写，旧断言用 30/40 秒逼滚动的写法
在值域受限后已无意义）；全量回归 25 套零红。
实机截图存 `D:\scripts\temp\v352_shots\`（长工程有滑块 / 短工程无滑块）。

## v3.5.1（2026-11-15 21:2x）滤镜闭环 + 素材严格规范 + 投喂包瘦身（v3.5.0 安装包之后的三轮改动）

> 为什么单独发一个 3.5.1：v3.5.0 安装包（`MuppetStudio-Setup-v3.5.0.exe`）
> 打出来之后又改了三轮。用户装的是那个包，如果他和我都显示 3.5.0，
> 出问题就分不清他装的是新的还是旧的。所以这轮改动升到 3.5.1，并出
> **增量包**（只含 10 个改动文件，178KB，不用重下 420MB）。

### 一、滤镜闭环：让 AI 真的敢用滤镜（用户要求「修改提示词让 ai 多用滤镜」）

**根因不是 AI 不会写，是提示词在劝它别写**：指令第 8 条原文写着
"默认不写画面特效 / 官方 WebGAL 4.6.6 不保证支持"——而 `setTransform`
早在 v3.4.8 就实测支持了（那是未实测时的保守判断，忘了改回来）。

1. **提示词指令第 8 条翻转为正面引导**：已实测支持、默认就该用；给出
   覆盖率要求（3 分钟以上剧情至少 1/3 场景带滤镜）、背景+人物成对
   （`-target=bg-main` / `fig-center`）、换场 `-duration=500~1500`、
   场景结束必须重置；`setTempAnimation` 运镜仍属按需验证。
2. **新增「电影感滤镜预设」节**：从 `effect_table.json` 的 15 组环境光
   配对预设动态生成，背景行+人物行原样可抄。生成时修正原表两个坑：
   `-target=素世1`（作者自己的槽位名）→ `fig-center`；「淡色黄昏」原本
   只有人物行（背景写在文字里）→ 补一条配色匹配的背景行。
3. **导入/导出补齐滤镜载体（真 bug）**：`setTransform` 不在导入端命令
   白名单，`setTransform:{json}` 被当**台词**吃进 dialogue —— AI 越听话
   多用滤镜，玩家在对话框里看到的 JSON 越多（实测 20 行脚本多出 8 条
   JSON 台词）。修法：加白名单 → 静默跳过 → 原始指令+时刻留档到
   `proj["effects"]`；`_sanitize_effects` 校验 t 非负、首 token 白名单、
   参数体必须是 JSON；导出端按 t 原样 emit，往返不丢不叠加。

### 二、投喂包严格规范：库内素材必须逐字照抄

用户真实踩坑：`素世家客厅（夜晚）.png`（库里是「晚上」）、
`RiNG/RING门口视角2.jpg`（库里只有「（雨）」版）→ 导入报「背景缺 2」。
回退匹配只做机械归一（大小写/空格/标点），不做语义理解，近义改写必然落空。

- 规范新增 **5.1.1 铁律** + 错误对照表（拿这次踩坑当反面教材）：
  文件名原样复制 / 带完整分类子目录 / 不许"意思差不多" / 禁止自造形近名；
  判据写明：导入报「背景缺 N」= 违反本节。
- 新增 **5.1.2 占位命名**：库里确实没有的必须写
  `background/占位_<描述>.png`，带 `占位_` 前缀才被分类为占位符。
- 提示词包背景清单加「抄写规则」+ 8 条完整路径范本（解决"目录和文件名
  分开给、要 AI 自己拼"这个最易错环节）。

### 三、投喂包瘦身：78KB → 66KB（删的全是重复）

- 提示词包 20.5KB 里有 14.9KB 是规范正文 100% 原样复制（逐节比对确认），
  规范只在独立附件维护。
- `motion_keys.json` 21KB → 13.3KB，**键名一个不少**（有还原断言守护）：
  11 个角色的 note 完全相同 → 提顶层；motions/expressions 有 217 条重合
  → 抽到 both；按命名空间分组。
- 提示词包 11 个角色各挂一份同一份 `anon/` 键名示例 → 只说一次；
  BGM 同义 tag（flac/m4a、calm/安静、sad/悲伤）按文件集合去重合并别名。

### 四、F2-L5 多幕 UI 收尾 + 导出前置预检

- 幕 TabBar + 分支编辑区（选择点/条件跳转/幕尾续接）真正可用；
  单幕工程整行隐藏（老工程零 diff）。
- 修 3 个实机截图揪出的 bug：分支区挂在 300px 左列被挤成「...」（改纵向
  堆叠）、幕尾续接下拉在 `next=None` 时谎报「幕一(a1)」、表格只露 1 行。
- 导出 WebGAL 前预检：孤立幕（点不进去的幕）+ 素材体检摘要，不阻断。

### 验证
`verify_strict_spec` 17 + `verify_filter_presets` 14 + `verify_filter_e2e`
10 + `verify_filter_roundtrip` 24 + 增量包安装验证 17 项全绿；
全量回归 **25 套零红**。

### 增量包
`dist/MuppetStudio-Update-v3.5.1-from-v3.5.0.zip`（178.6KB，11 个文件 +
`_apply_update.bat` + `UPDATE.txt`）。**只含内容真的变了的文件**，绝不含
`launcher.log` / `recent_projects.json` / `__pycache__` 这类运行时生成物
（覆盖过去反而可能弄坏用户自己的记录）。

## v3.5.0（2026-11-15 15:3x）**最后一版**：F2 分支剧情全链路（L1-L5）+ H3 实时预览

> 用户拍板："那就开始进攻v3.5"，且这是**最后一版**。范围：H3 WebEngine 实时预览
> + F2 分支剧情。下面按"已落地"记录，L1-L5 全部完成、25 套回归零红。

### 滤镜闭环：让 AI 真的敢用、用了不丢（用户要求「修改提示词让 ai 多用滤镜」）

**根因不是 AI 不会写滤镜，是提示词在劝它别写**：指令第 8 条原文写着
"默认不写画面特效 / 官方 WebGAL 4.6.6 不保证支持"——而 `setTransform`
早在 v3.4.8 就实测支持了（那样写是未实测时的保守判断，忘了改回来）。
AI 读到"不保证支持"当然一条都不写。

改动三处：

1. **提示词指令第 8 条翻转为正面引导**：`setTransform` 已实测支持、
   默认就该用；给出覆盖率要求（3 分钟以上剧情至少 1/3 场景带滤镜）、
   背景+人物成对（`-target=bg-main` / `fig-center`）、换场用
   `-duration=500~1500` 过渡、场景结束必须重置、`setTempAnimation`
   运镜仍属按需验证。
2. **提示词包新增「电影感滤镜预设」节**：从 `effect_table.json` 的
   15 组环境光配对预设动态生成，背景行+人物行**原样可抄**（不用 AI
   自己编参数）。生成时做归一化修正原表两个坑：
   - `-target=素世1`（作者自己的槽位名）→ 统一成 `fig-center`
   - 「淡色黄昏」原本只有人物行（背景写在文字说明里）→ 补一条配色
     匹配的背景行，否则只改人物不改背景 = 环境光不配对
3. **导入/导出补齐滤镜载体**（这是必须的连带修复）：
   - **真 bug**：`setTransform` / `setTempAnimation` 不在导入端命令白名单，
     `setTransform:{json}` 被当**台词**吃进 dialogue —— AI 越听话多用滤镜，
     玩家在对话框里看到的 JSON 就越多（实测 20 行脚本多出 8 条 JSON 台词）。
   - 修法：加进白名单 → 静默跳过（不记警告，它们是有意的合法指令）→
     同时把原始指令+时刻留档到 `proj["effects"]`（`video_model._sanitize_effects`
     校验：t 非负、首 token 白名单、参数体必须是 JSON `{`/`[`，脏值丢弃）。
   - 导出端在 `comments` 之后按 `t` 原样 emit 回真实指令（prio -0.5），
     保证「导入 → 编辑 → 导出」往返**不丢滤镜、不叠加**。

验证：`verify_strict_spec`（素材严格照抄）17 项、`verify_filter_presets`
14 项、`verify_filter_e2e` 10 项、`verify_filter_roundtrip` 24 项全绿；
全量回归 25 套零红。实测往返：4 条滤镜 → 二次导入仍 4 条，台词始终 4 条。

### F2-L5 多幕 UI——**完成（本轮收尾）**
数据层 L1-L4 此前已通，本轮把"用户在界面里能不能真的编辑分支"补齐。

- **幕 TabBar**（`video_workbench._refresh_act_bar`）：每幕一个 PillPushButton +
  「+ 新增幕 / 改名 / 复制 / 删除」；**单幕工程整行隐藏、一个按钮都不建**
  （既有 UI 零 diff，实测 `isVisible=False 按钮=0`）。
- **分支编辑区**（`script_editor._BranchPanel`）：选择点表（提示/选项文本/→幕/
  副作用/条件）+ 表单 + 条件跳转 + 幕尾续接；只在多幕工程出现。
- **幕感知投影**：`clip_timeline.set_act`、`script_editor._dialogue`、
  `stage_view.set_frame(aid)`、`video_export.compose_frame(aid)`、
  `video_model.project_duration(aid)` 全部按当前幕取数。

### 实机截图暴露的三个真 bug（都修了）
1. **分支区在左列被挤成 `...`**：面板挂在素材库列（默认 300px，最小 180），
   而 5 列表格 + 5 个横排表单的实际最小宽度 505 > 可用 321 ——
   每个控件被压到几十像素，文本全是 `...`，**面板实际不可用**。
   改：表格列宽 Interactive 定窄值（52/Stretch/44/62/52）、表单/跳转/续接
   **全部纵向堆叠**、控件压到 28px 高、面板 `setMinimumWidth(150)`；
   实测 341px 宽下完整可用（截图 `f2_l5_shots/`）。
2. **幕尾续接下拉撒谎**：`next=None`（播完即停）时 ComboBox 停在 index 0，
   显示「幕一（a1）」——用户以为已经设成 a1，一点保存就真把 a1 写进去了。
   改：空值回落 placeholder（`setCurrentIndex(-1)`）。
3. **测试脚本手写幕 id 导致假红**：`add_act` 首次调用会把 v1 懒升级
   （占掉 a1），在 `new_project()` 后按"第一个幕就是 a1"手写断言会全部错位。
   测试侧改为一律 `act_ids()` 实取。（顺带把回归跑批脚本 `run_regression.py`
   重写成能识别 4 种输出形态：stdout 汇总 / `[OK]` 标记 / 同名 `.log` 明细
   / `PASS COUNT`，此前 12 套测试因判定正则太窄被误判成红。）

### 导出前置预检：把"导出完才发现"变成"动手前就说清"
- 新增 `video_model.unreachable_acts(proj, entry=None)`：按分支边
  （choice.options[].target / jumps[].target / next）从入口幕做可达性分析，
  返回**点不进去的幕**（有环不死循环、脏数据不抛）。
- `l2d_rig_qt._webgal_precheck_text`（导出 WebGAL 工程对话框）：选完目录后
  列出「N 幕 / N 个选择点 / N 个条件跳转」+ 孤立幕警告 + 素材体检摘要；
  **不阻断**，任何一步炸了只丢这行提示。
- WebGAL 导出对话框加了黄色提示条（`rgba(200,161,58,...)`），无问题整块不出现。

### H3 实时预览——**已接入工作台并真实出画面**
`webgal_preview.py`（video-source 交付的 H3a）此前**完全没被 workbench 引用**，
本次完成 J3 §5「视图共存」：

- `QStackedLayout` 同位切换：page0=`StageView`（永远在场，承担全部交互），
  page1=`WebPreviewView`（懒创建、`WA_TransparentForMouseEvents`）——
  设计 §5「交互恒归 StageView」落地。
- 预览区右上角「实时预览」角标开关：**仅 `available()` 为真时创建**
  （设计 §2 硬规则 1/3：无 WebEngine 环境下连开关都不出现，既有 UI 零 diff）。
- `render_frame` 尾部挂 `_sync_real_preview(t)`：实时态按 diff 推状态，
  非实时态**首行 return 零开销**。

### 修掉三个真实 bug（都实测复现 → 修复 → 截图验证）
1. **实时预览引擎不启动（P0）**：页面 module 就绪前下发 `loadModel` 会被
   bootstrap 的 `if (window.__muppetOnCmd)` 静默丢弃，而 `boot()` **只在
   loadModel 里被调用** → 引擎永不启动、画面全黑。修法：连 `pageReady`，
   延迟 400ms 后再推首帧（`_on_preview_page_ready`/`_push_preview_state`）。
   实测：修前 `booted:false`，修后 `booted:true + events:['boot','ready']`。
2. **人物被左右横向挤扁**（用户报「人物是扁的」）：`stage_preview.html`
   的 `scale.set(v)` **只设 scale.x**，`scale.y` 保留旧值 1.0 ——
   横向被压缩 `fit` 倍（实测 0.288），纵向不变 = 扁。改 `scale.set(k, k)`
   显式等比；`__muppetState` 同步暴露 `sy` 便于断言。实测 `sx=sy=0.288`。
3. **画布被硬拉成容器形状**：`canvas{width:100%;height:100%}` 把 1280×720
   的 16:9 画布拉成预览区形状（非 16:9 时人物变形）。改 CSS contain 式
   letterbox（`max-width/max-height:100%` + `aspect-ratio:16/9`）。

### F2-L1 分支剧情数据层——**完成（懒升级策略，零破坏）**
- **偏离设计的一处决策**：设计 §2.3 要求"内存恒为 v2 多幕形态"，实测会
  让 564+ 项既有回归（直接访问 `proj["tracks"]`）全炸。改为**懒升级**：
  `new_project()` 仍返回 v1 单幕形状（tracks/dialogue 在顶层），
  只有 `add_act()` 才升级 v2。验收锚"单幕导出逐字节等于现状"因此天然成立。
- 新增工程模型（`video_model.py`）：`PROJECT_VERSION=2`、`new_act`、
  `act_view(proj, aid)`（v1/v2 双形状投影，**返回原引用**保证写穿透）、
  `is_multi_act`、`_upgrade_to_v2`、`find_act`/`act_ids`/`act_list`/
  `next_act_id`/`act_duration`、`add_act`/`rename_act`/`duplicate_act`/
  `remove_act`（级联清引用）。
- 分支结构：`choices`（cid/t/prompt/options[text,target,set,when]）、
  `jumps`（t/when/target）、`next`、工程级 `vars`；上限
  `MAX_CHOICES_PER_ACT=8`/`MAX_OPTIONS_PER_CHOICE=6`。
- `sanitize_project(obj, warn=None)` **双形态**：v1 原行为逐字节保留，
  v2 逐幕校验 + 悬空引用收集警告（保留原名做往返保真）。
- 全部消费方零改动接入：`_tracks_of(proj, aid)`/`_dialogue_of` 幕感知
  （v1 返回顶层原引用 = 旧行为全等；v2 返回幕内真实 list）。
- **修掉两个真 bug**（cpu-engine 报 + 自测）：
  - `proj.get("tracks") or []` 的 **falsy 陷阱**：空列表返回新表 →
    `add_track` 写丢（打崩 webgal_import_test）。改 isinstance 判定。
  - **轨道 id 跨幕重复**：每幕都从 v1/a1 起导致 `find_track`/`_clash`
    命中错误幕。定为**轨道 id 幕内唯一、clip id 全工程唯一**。

### 应用图标换新（圆角 + 去掉 V3 白色加粗描边）
用户要求："v3图标改成圆角的(去掉图标白边),但保留v3字样的完整"。
美术稿由用户自己重出（`anon_sewing_icon.png` 重新交付），本侧只做工程落地：

- **美术侧（用户交付）**：1024×1024 RGBA，四角 alpha=0 真透明圆角；
  V3 字样的白色加粗外圈改为透明（缩放后仍完整保留绿色 V3 字形与笔画）。
- **ICO 重生成**：`D:\scripts\temp\icon_build_ico.py` 出 7 档尺寸
  （16/24/32/48/64/128/256），小尺寸先 4× 超采样再降采样 + UnsharpMask，
  保证 16/24px 下 V3 不糊成一坨（旧 ICO 只是把 1024 硬缩，小尺寸发糊）。
- **exe 必须重编**：图标是**编译时** `/win32icon` 嵌入的，只换 `.ico` 不生效
  （v3.4.6 踩过的坑）→ 重编 `木偶工作室.exe`（启动器）与 `Uninstaller.exe`。
  安装包 `MuppetStudio-Setup` 留到发布时由 `dist/重新打包.bat` 统一重打。
- **验证**：`QIcon` 读出全部 7 档尺寸、各档四角 alpha≈0；
  从两个 exe 提取内嵌图标，四角 alpha=0 确认圆角已生效。
- **同步到用户实际运行的副本**：桌面/开始菜单快捷方式指向
  `D:\scripts\temp\rel_test_v346`（v3.4.6 安装位），另一份装在
  `%LOCALAPPDATA%\Programs\木偶工作室`。两处均同步新 png/ico/两个 exe，
  `ie4uinit -show` 刷 icon cache 后，快捷方式实际渲染的 32px 图标四角
  alpha=0（圆角生效，V3 无白圈）。
- **踩坑记录**：`ie4uinit -show` 会把 `iconcache_*.db` 全部重建成 24~1MB
  的骨架文件——这是**正常缓存重建过程**，Explorer 会在需要时回填，
  不是损坏，不要在此基础上再删缓存（重复删会让开始菜单图标空白一小会）。
- 版本处理：并入 v3.5.0 **不单独 bump**（用户拍板："小改动并入大改动后
  不变版本号是合理的,可以计入更新日志"）。

### F2-L2 分支剧情导出层——**完成（单幕逐字节不变）**
用户拍板「继续冲v3.5」。设计见 `docs/F2分支剧情设计.md` §3，全部用
**标准 WebGAL 语法，零方言**：

- **多幕 -> 多 scene 文件**：`game/scene/<safe(aid)>.txt`，首幕同时写
  `start.txt`（引擎固定入口）。`stats` 新增 `scenes` 计数。
- **choice** -> `choose:文本1:scene1.txt|文本2:scene2.txt;`（§8-1 已核实）。
  选项文本按 demo_escape 规则转义：`:` `,` `.` `|` `\`。
- **option.set** -> **伪幕技术**：生成 `<aid>__c<cid>_<i>.txt`，内容是
  `setVar:…;` + `changeScene:<真目标>;`。零方言、组合任意（§3.2）。
- **option.when** -> 伪幕内 `if:cond:…;` + 兜底目标（§8-3 未证实语法，
  没有 when 时不生成，绝不猜）。
- **jumps** -> 幕内 `if:表达式:target.txt;`（§8-2 实测：`if` 是真实命令，
  传言的 `jumpIf` **不存在**）。
- **next** -> 幕尾 `changeScene:<target>.txt;`。
- **vars 初始化** -> **只写 start.txt 头部**（§3.2：各幕不重复声明，
  避免播放中被重置）。
- **关键实现**：`export_game` 加内部参数 `_scene`/`_ctx`，逐幕递归调用
  自身；`_ctx` 携带跨幕共享上下文（资源名字池/已拷资源去重/first_bg/
  stats），多幕共用同一份 background/figure，不重复占体积。
  **单幕路径不传 `_ctx`，逐字节等于旧输出**（回归锚 A5 实测验证）。
- 确定性：伪幕/scene 文件名由 `(aid, cid, option_index)` 纯函数决定，
  同工程两次导出逐字节一致。
- 新增 `render_branch_script()`：内存预览（不写盘），给 `act.script` 命令用。

### F2-L3 分支剧情导入层——**完成（多文件 BFS + 伪幕折叠）**
- 新入口 `import_project_dir(game_dir, entry)`：从 `start.txt` **BFS**
  收集被引用 scene（`changedScene`/`if`/`choose` 目标），visited 防环，
  **每文件一幕**。
- `choose` -> choices 节点（选项文本反转义；目标 scene 名映射成幕 aid，
  映射不到保留原名，往返不丢）。
- `if` -> jumps；`changeScene` -> next；`setVar` -> 工程级 vars
  （默认值按字面量解析：`"stay"`->str、`0`->int、`true`->1）。
- **伪幕吸收（往返闭环关键）**：只含 `setVar`+`changeScene` 且被 choose
  指向的文件 -> **不生成为幕**，其 setVar 吸收回对应 `option.set`，
  目标改指伪幕里的真 scene。实测 2 幕（吸收 1 个伪幕）。
- `import_script` 单文件入口行为不变（无分支语句时不升级 v2）。

### F2-L4 remote 命令组——**完成（14 条命令）**
设计 §5。与既有命令风格一致，全部主线程派发：
- `act.list/add/switch/rename/duplicate/remove/next/script`
- `choice.set/remove`、`jump.set/remove`、`var.set/list`
- **懒升级语义**：单幕工程（v1）首次调用 `act.add` 才升级 v2，回执里
  `upgraded:true` 明确告知，不让 DSH 代理误判工程结构突变。
- 当前幕游标存 `wb._cur_aid`（编辑器会话状态，**不进工程文件**）。

### 修掉三个真实 bug（都是本轮实测抓到的）
1. **`option.set` 被 sanitize 洗成空列表（P0）**：`_sanitize_str_list`
   只认 list，导入端写入的 `"k=v;k2=v"` 字符串被 silently 丢掉 ->
   伪幕吸收的副作用全部丢失。改：同时接受字符串，按分号切分归一成列表。
   连带修 `remote_control.choice.set` 与导出端伪幕生成（统一列表形态）。
2. **伪幕吸收时序错**：`_fold_branch` 在 `builder.run()` 内就把 choices
   搬进 `acts`，之后再改 `builder._choices` 无效。改：run **之前**建好
   `_pseudo_map`，在 `_fold_branch` 内部吸收。
3. **v2 工程统计 KeyError**：v2 里 `tracks/dialogue` 在 `acts[0]` 内，
   顶层没有 -> `self.proj["tracks"]` 直接 KeyError。改：统计走
   `act_view` 投影。

### 修用户实拍的两个 bug（台词参数 + 坏引用）
用户实拍：`D:\下载\start.txt` 导入后导出的包，台词里出现 `-fontSize=small`，
背景也不对。取证到官方 4.6.6 运行时 js 源码后定位两个根因：

1. **台词参数被当成正文（P0）**
   - 引擎切分规则（`index-Dcp3ZA1M.js` 的 `i0e`）：**第一个「空格+减号」**
     之后全是参数（`const b=/ -/.exec(g)`），`GU` 按 `" -"` split 取
     `key=value`；`fontSize` 取值后 `switch` 要精确等于 `"small"`。
   - 我们导入端**没剥参数**，把 `-fontSize=small` 当台词正文存进工程 ->
     剧情编辑器里看到参数混在台词中；且台词正文若本身含 `" - "`
     （如 `A - B`），引擎会把后半段当参数**整段吃掉**。
   - 修法：
     - 导入端 `webgal_import._strip_say_args()`：按引擎规则切分，
       **只剥离合法参数形态**（`-key=value` / `-key`），像 `" - B 这样的内容"`
       这种明显是正文的内容**保留在正文里**，不吞字。
     - 导出端 `webgal_export._escape_say_body()`：正文里的「空格+减号」
       插 **U+200B 零宽字符**保护。**为什么不用反斜杠**：引擎只对
       `"\\;"` 做反转义（`g.replaceAll("\\;",";")`），`\\-` **不会**被还原，
       正文会显示成 `A \- B`（带反斜杠）；而引擎对零宽/全角字符**不做
       任何清洗**（实测 js 里 0 处引用），U+200B 视觉完全不可见，且
       `/ -/` 匹配不上 -> 整句安全地当正文显示。
   - **实机验证**：用户在官方 4.6.6 运行时里真渲染确认三句台词
     （`普通台词` / `带参数的台词` / `正文含减号 A - B 这样的内容`）
     **全部完整显示，无参数混入、无丢字**。

2. **素材缺失仍 emit 坏引用**
   - 源脚本 `changeBg: 选择背景图片;` 是脚本作者的**占位符**（素材库里
     根本没有这个文件），导入端静默降级成不存在的路径，导出端**照样
     emit** `changeBg:选择背景图片` 但文件没拷进去 -> 引擎加载失败，
     背景不对。
   - 修法：导出端 `copy_in()` 失败就**不 emit** 该条引用（背景/立绘/
     音频/视频四类全改），并记明确警告「XX 素材缺失，已跳过」。
   - 验证：导出包里**每个** `changeBg`/`changeFigure` 引用都有对应文件。

### 验证（本轮新增）
- `say_args_test.py` **24 项全绿**（参数剥离/不吞正文/零宽保护/往返
  逐字一致/坏引用不 emit/引用完整性）
- `f2_l2_test.py` **46 项全绿**（含 **A5：单幕输出与 git HEAD 逐字节
  一致**、多幕/伪幕/if/next/vars/确定性/内存预览/边界）
- `f2_l3_test.py` **44 项全绿**（单文件不变/BFS/choose/伪幕吸收/jumps/
  vars/往返闭环/循环引用/悬空目标/转义）
- `f2_l4_test.py` **75 项全绿**（14 条命令 + 上限 + 健壮性 + 懒升级）
- `f2_l2_e2e.py` **16 项全绿**（真导出 playable 包：index.html/启动器/
  live2d core/全部 scene/皮肤/导入器可解析）
- **全量回归 22 套全绿**：f2_l1/l2/l3/l4 + video_model/layout/source/
  integration/export/preset + clip_timeline/timeline/script_editor +
  webgal_import/export/preview/preview_audit + remote_control +
  figure_limit/dialogue_action/cubism_key/asset_consume

### 验证
- 新增 `f2_l1_test.py` **60 项全绿**（形状/懒升级/act_view 零 diff/
  幕管理/分支往返/悬空引用/上限截断/脏值容错/v1 兼容）。
- 全量回归 **15 套全绿**：f2_l1 / video_model / video_layout / video_source /
  video_integration / video_export / video_preset / clip_timeline /
  timeline / script_editor / webgal_import / webgal_export /
  remote_control / figure_limit / webgal_preview。
- H3 实机截图：`D:\scripts\temp\ui_shots\h3_wb_sw.png`（workbench 实时
  预览出立绘，58KB；canvas 导出 219KB）。

---

## v3.4.10（2026-11-15 14:3x）产品命名统一：旧称「骨架工作室」退役

> 用户指示："记得不要写骨架工作室,现在改成木偶工作室了"。

- **命名规范**：产品名统一「木偶工作室」；「骨架工作室」为废弃旧称。
- 存量清理：README 2 处、l2d_rig_qt.py 注释 3 处改为新称。
- **不改**：CHANGELOG 历史条目（当时语境）、legacy/v1 冻结区（目录铁律）。
- 用户可见 UI 无需改——欢迎页/窗口标题/类型卡片本就叫「木偶工作室」，
  仅文档与注释残留旧称。

---

## v3.4.9（2026-11-15 12:0x）WebGAL 播放卡顿根治：导出包动作池按引用瘦身，请求数 2722→36

> 用户报障："webgal播放太卡了"（场景切换卡、人物重新加载卡）。

### 根因（CDP Network 实测，timing_probe/mtn_detail）
引擎（pixi-live2d-display）加载模型时会**全量预载 model.json 里定义的
全部动作/表情文件**——而 v3 动作池架构把 664 条动作 + 232 条表情全写进
每个 model.json，于是：
- 每个模型加载 = **~897 个 HTTP 请求**（664 mtn + 233 exp，全唯一无缓存）
- 三人同屏 + 场景切换重载 = **2688 个请求**；Chrome 6 并发排队，长尾
  单请求 4101ms，人物上屏要等十几秒，场景切换再卡一遍
- 请求全部由 model.json 的 file 字段驱动（定义瘦身即可根治）

### 修法（webgal_export.py，v3.4.9）
1. 新增 `_collect_puppet_motion_refs(proj)`：预扫工程收集每个 Cubism2
   模型**实际引用**的动作/表情（puppet clip 的 motion/expression +
   台词级动作规则 10 全量并入每个模型，保守并集）。
2. `_copy_cubism2_model` 增加瘦身分支（used=None 保持旧行为逐字节兼容）：
   - 角色根全树拷但**排除 .mtn_exp 动作池**（.chara/多服装结构保持）
   - model.json 的 motions/expressions 重写为「剧本引用 + idle01/default
     保底」子集（`_slim_cubism2_json`，两种 json 形态都处理）
   - 池文件按瘦身后定义逐文件拷贝（防路径逃逸校验）
3. 素材库本体**不动**（全池照旧，Studio 编辑全量可用）；只有导出包瘦身。

### 实测效果（同一工程，timing_probe 前后对比）
| 指标 | 瘦身前 | 瘦身后 |
|---|---|---|
| 总请求数 | 2722 | **36** |
| mtn 动作请求 | 2688 | **12** |
| 最慢单请求 | 4101 ms | **28 ms** |
| 池文件/模型 | ~897 | 6 |

### 附带
- `game_server.exe` 启动器 / bat 未动；首次加载即快，无需缓存头补丁。
- blackscreen_test 环境性失败（glob 用户目录剧本文件已移走），与本次
  无关；export 154/0、flicker、import、integration 全绿。

---

## v3.4.8（2026-11-15 10:0x）WebGAL 滤镜实测可用：推翻「不保证支持」旧结论，文档解禁

> 用户问："目前webgal滤镜可以做了吗"。v3.4.6 收录特效表时标注
> 「官方 WebGAL 4.6.6 不保证支持」——那是未实测的保守判断。本次实测推翻。

### 实测证据（三层）
1. **引擎代码层**（grep `index-Dcp3ZA1M.js`，1517KB）：
   - `setTransform` 是官方命令枚举第 29 号（`e[e.setTransform=29]`），
     `setTempAnimation=27` 同在；
   - 滤镜工厂注册表：oldFilm / dotFilm / reflectionFilm / glitchFilm /
     rgbFilm / godray / bloom / vignetting / bevel / blur / pixelSize /
     shockwave / radiusAlpha 各有实现类；
   - 默认参数表与 effect_table.json 的参数一一对应（bevelRed/
     bloomThreshold/oldFilm…），目标槽位 `fig-center/left/right` 原生支持。
2. **真实运行层**：用导出包真实引擎跑
   `setTransform:{"brightness":0.7,"saturation":0.2,"colorRed":180,
   "colorGreen":190,"colorBlue":255} -target=bg-main`——画面肉眼可见地
   变暗、降饱和、偏蓝（对比原画暖橙黄昏），截图
   `D:\scripts\temp\ui_shots\f_C_filtered.png`。
3. **作者背书**：教程原文要求「WebGAL 4.5.13+」——滤镜语法从 4.5.13 起
   就是官方引擎能力，4.6.6 自然携带。

### 附带发现（测试方法学）
flicker_test 一系 CDP 测试的 JS 合成点击（dispatchEvent）**从未真正
推进过 WebGAL 场景**（React 合成事件 + 引擎自管输入拦截）——此前那些
「推进 N 句后实例不变」的断言实际是在验证「未推进」。真实推进要用
CDP `Input.dispatchMouseEvent`。本次 filter_probe.py 已用真输入事件。

### 文档解禁（templates/webgal/）
- `WebGAL演出特效参考.md`：兼容性章节改「✅ 实测可用」，附实测方式
  与截图路径；`setTempAnimation` 仍按需验证。
- `网页端AI提示词包.md` 第 8 条：「默认不写画面特效」→「画面滤镜可用
  但克制」（氛围需要时用 + 场景结束必须重置 + 电影感滤镜 bg/fig 成对）。
- `WebGAL脚本编写规范.md` 第 7 节末条同步解禁滤镜语法。

### 验证
- effect_table_test / video_integration / webgal_export 等回归 rc=0；
- 导出链本身零改动（滤镜指令走脚本原文透传，无需导出器支持）。

---

## v3.4.7（2026-11-15 09:1x）视频编辑 UI 三处打磨：轨道头显隐按钮 / 深色主题露白 / 下载对话框配色

> 用户要求原话："对视频编辑的UI进行优化,例如隐藏图层的按钮,模块内的字体问题,还有下载资源界面的颜色问题"。

### 1. 时间轴轨道头「隐藏图层/锁定」按钮重绘（clip_timeline.py）
- **根因**：轨道头 👁/🔒 是 12px 的 emoji 文字绘制——依赖系统 emoji 字体，
  部分机器渲染成黑白单色甚至方块；未激活态 alpha=90 太暗几乎看不见；
  命中区 20px 偏窄。
- **修法**：换成 QPainter 矢量自绘（不依赖任何字体）——
  - 眼睛=贝塞尔杏仁形+实心瞳孔；**隐藏态降透明并画红色「闭眼」斜杠**，一眼区分
  - 锁=上半圆锁梁+圆角锁体；**锁定态金色填充**，未锁灰描边
  - **新增 hover 反馈**：悬停的按钮画半透明圆角底（_ClipArea 已有
    MouseTracking，新增 `_hover_at`/`_hover_icon` 状态，离开面板清空）
  - 命中区 EYE_W 20→24
- **附带**：时间轴工具条 ✂🗑▶ emoji 按钮（同款字体依赖问题）换成
  FluentIcon.CUT/DELETE/PLAY 图标按钮，与工作台其它按钮风格统一。

### 2. 「下载资源界面」颜色修复（asset_downloader.py）
- **根因**：`AssetDownloadDialog` 是裸 QDialog，不吃 qfluentwidgets 深色
  主题——系统默认浅底；而其内部的 BodyLabel/CaptionLabel/ProgressBar 在
  深色主题下全是浅色 → **白底白字**，标题/进度/已下载字节全部看不见
  （offscreen 截图实测确认）。
- **修法**：对话框铺工作台深色底 `QDialog{background:#20232a;}`，
  浅色文字恢复可读；进度条轨道在深底上正常显色。

### 3. 「模块内字体/露白」修复（script_editor.py + video_workbench.py）
- **剧情编辑器**：QTableWidget 与 QPlainTextEdit 是裸 Qt 控件——深色
  主题下表格/内容框是**系统默认白底**+ 系统默认 12px 小字，与 fluent
  组件拼在一起突兀。统一铺 `#1b1e24` 深底 + 圆角描边 + fluent 13px
  字号（表头 12px），选中高亮沿用生效行配色 #2f3d5c。
- **素材库滚动区**：`asset_scroll` viewport 默认浅底——素材面板中部
  露一整块白（属性面板 pscroll 之前修过同款，素材库漏了）。viewport 与
  host 统一 `#20232a`；host 用 objectName 限定而非通配选择器，避免
  盖掉 CardWidget 自绘底色。

### 验证
- offscreen 截图对照：下载对话框白底白字→深底白字清晰；表格/内容框
  露白消失；时间轴轨道头矢量眼睛/锁（睁眼+瞳孔 / 红斜杠闭眼 / 金锁）
  渲染正确。
- 既有回归全绿（video_integration / timeline 系列 rc=0）。

---

## v3.4.6（2026-11-14 23:0x）资产管理按当前编辑页过滤：不再列无关资产

> 用户要求原话："资产管理里面和当前编辑页无关的资产就不显示了"。

### 问题
`AssetMenuMixin` 被骨架工作室（`Workbench`）与视频编辑（`FluentShellWindow`）
共用，两处都无条件列出全部 7 个资产，混着对方才用的项——骨架页看到
「WebGAL 引擎运行时」「WebEngine 预览包」，视频页看到 3 个 AI 拆图模型
和 CUDA 加速包，都不是当前页能用的东西。

### 修法
Mixin 新增 `ASSET_PAGE` 类属性 + `_asset_visible(a)` 判定：
- `"skeleton"`（`Workbench`）→ 只显示 `runtime` / `model` / `accel`
- `"video"`（`FluentShellWindow`）→ 只显示 `runtime` / `python_pack` /
  `runtime_pack`
- `None`（未声明）→ 全放行，保持旧行为（向后兼容旧调用方与既有测试）
- 未知页面名同样全放行（未来加页不误杀）

分组标题也按过滤结果决定：某组过滤后为空则**连标题一起不显示**，
避免出现「— 模型 —」下面空荡荡。

### 各页实际菜单（GUI 实测）
| 页面 | 菜单内容 |
|---|---|
| 骨架工作室 | 运行环境（Python 运行时）/ 模型（LayerDiff3D、Marigold、MobileSAM）/ 推理加速（CUDA 包） |
| 视频编辑 | 运行环境（Python 运行时 + WebEngine 预览包 + WebGAL 引擎运行时）；模型组与加速组整组不出现 |

`runtime`（内置 Python 运行时）两页都保留——它是「装完能不能打开」的
前提，与编辑内容无关但两页都必需。

### 测试
- 新增 `asset_page_filter_test.py`（**32 项全 PASS**）：宿主声明、
  7 个资产逐项可见性、向后兼容（未声明/未知页面全放行）、分组模拟、
  数据未被删改（ASSETS 仍 7 条，过滤只影响显示）、无资产被彻底隐藏。
- 新增 `asset_menu_gui_test.py`（**18 项全 PASS**）：真实构造两个窗口、
  点开菜单读回实际文字，验证骨架页无 WebGAL/WebEngine、视频页无
  模型/CUDA、空分组标题不渲染、连续三次打开无残留累积（防蜈蚣效应）。
- 回归：asset_catalog / asset_btn / asset_ui / asset_menu_pct /
  asset_library / asset_consume / webgal_export 全 0 退出。

---

## v3.4.5（2026-11-14 22:5x）演出特效扩展包：220 条滤镜/运镜/氛围特效入库

> 用户提供了两份 docx（B 站 UP 主「北风的猫5306」制作），要求「提取出来
> 加到表里」：《WebGAL 高级演出特效代码整合（去重最终版）》+
> 《webgal电影感滤镜1.21（新增多种低模糊滤镜）》。

### 与既有 motion_table 的关系（为什么不塞进去）
`motion_table.json` 里的 motions/expressions 是**角色立绘动作与表情**
（664 动作 + 232 表情，可执行、供给 video_workbench 与导出器）。这两份文档
是**画面特效指令**（`setTransform` 静态滤镜 / `setTempAnimation` 镜头动画），
作用对象是背景与整屏，与角色动作不是同一类。硬塞会污染 motion_table 的
结构与消费方（eval_motion/catalog 都假定条目可执行）。
经用户确认：**单独建表**，不改导出器。

### 新增 `templates/webgal/effect_table.json`（192KB，220 条）
7 个分类，每条含可直粘的 `code`、解析后的 `params`、`target`、`duration`、
`next`、适用场景 `notes`、出处 `source`：

| 分类 | 条数 |
|---|---|
| 滤镜特效类（setTransform） | 50 |
| 动画特效类（setTempAnimation） | 88 |
| 恋爱场景专用特效 | 32 |
| 复合特效类（滤镜+动画结合） | 29 |
| 通用重置指令 | 2 |
| 通用重置指令（补充附录） | 4 |
| 电影感滤镜（环境光配对） | 15 |

### 新增 `templates/webgal/WebGAL演出特效参考.md`（5.5KB）
给 DS 查表用的规格页：三个核心指令用法、`-target=` 四槽位、常用参数
（色调/泛光/大气/故障/变形/边缘光）速查、典型场景示例、重置指令必须性。

### 引擎兼容性（重要，已写进文档与表元数据）
这些指令**不是官方 WebGAL 标准命令集**，是 MyGO 二创引擎扩展：
原文档要求 WebGAL 4.5.13+ 并提到 mygo2.5 引擎；官方 4.6.6 不保证支持。
因此标注为「需特定引擎的扩展包、**默认不启用**」，导出器**不会**自动生成
这些指令。项目规范第 7 节「只支持标准 WebGAL」仍然有效。

### 提取过程中的 3 个真 bug（都修了）
1. **附录编号回退**：文档末尾补充段重新从 1 编号，原解析把它们混进
   「通用重置指令」，正确应拆成独立「补充附录」分类（2 + 4 条）。
2. **`背景：/人物：`顺序不固定**：前 12 组背景在前，从「室内有光暖色」
   起后 4 组人物在前——写死顺序会让 fig 取空或错位成占位名「素世1」。
   改为按标记出现顺序取值。
3. **省略 `-target=`**：原文有 4 组只写 `-next -duration=0`（引擎默认
   fig-center），有 1 组写了占位名 `素世1`。构建时按行角色补正为
   `bg-main`/`fig-center`，并在 notes 里保留原文写法提示。

### 测试
新增 `effect_table_test.py`：**39 项全 PASS**。校验结构合法、220 条
code 形态（`cmd:` 开头 + `;` 结尾）、cmd/target 合法性、params 全部
JSON 可解析（无字符串残留）、分类条数精确匹配、电影感滤镜配对性、
与 motion_table 类别隔离（motions 未被污染）、配套文档声明齐备、
关键词可检索（震动/慢/樱花/暗角）。

---

## v3.4.4（2026-11-14 22:2x）WebGAL 人物闪烁修复：立绘不再每次说话都重建

> 用户报障原话："在webgal中每次对话人物会闪烁"（用户随后实测确认已修复）。

### 根因（读 WebGAL 4.6.6 引擎 bundle 定位，非猜测）
引擎 `index-Dcp3ZA1M.js` 的 changeFigure 处理函数 `H$`：
```js
let ee = true;
if (n !== "") { /* 有 id：按 freeFigure 匹配 */ }
else M[zd[r]] === e.content && !Y && (ee = false);   // 无 id：按槽位比内容
ee && ( unmountPerform(...), removeEffectByTargetId(...),
        removeAnimationSettingsByTarget(...) );      // ← 卸载旧模型实例
```
去重只在「同槽位 **同内容**」时成立（ee=false，仅换动作/表情，模型实例保留）。
**一旦发出 `changeFigure:none`，槽位被清空**，后续同角色的 changeFigure
必然 ee=true → 卸载旧实例 + 重建 + 200ms 淡入 = **人物闪烁**。

而导出器此前把「同一角色换动作被拆成多个 clip」当成了「角色退场」：
每个 clip 结束都发一次 `changeFigure:none`。工程里 FIG-<角色> 轨道的
clip 是按动作切分的（soyo 9 段/taki 7 段/sakiko 7 段…），于是
**每句台词前**都是 none + 重新载入 = 每说一句闪一次。
这也违反用户 2026-11-14 定的「立绘默认持续在场，除非明确声明退场，
否则永不移除」。

### 修法（`webgal_export.py`）
- `changeFigure:none` 改为「**先登记、后向判定**」：`_NONE_PENDING` 暂存，
  全部事件收集完再统一裁决。
- 判定口径：**按（槽位, 角色）配对**——问的是"清空这个槽位之后，这个角色
  还会回到**这个槽位**吗？"：
  - 同角色还会回同一槽位（含 clip 首尾相接、none 与新 changeFigure
    **同一时刻**的边界）→ 不是退场，丢弃 none（换动作由新的 changeFigure
    直接覆盖，引擎同 key setStage 自行替换实例）；
  - 不会再回来 → 真退场，保留 none（角色交替/离场必须保留，否则旧模型
    还占着槽位，新角色会重叠）。
- 修复后本剧本 none 由 **21 处降到 2 处**（仅剩两处真退场：祥子离场、
  素世追出去）。

### 验证（新增 `flicker_test.py`，含对照实验）
用 CDP 驱动真实 Chrome 推进 14 句对话，给每个 Live2D 模型实例打身份戳
（WeakMap，Live2DModel 的 `tag` 字段保留可读名 `Live2DModel(模型名)`，
挂在 `window.__PIXI_APP__.stage`），比对推进前后实例 id：

| | 旧行为 | v3.4.4 |
|---|---|---|
| none 数量 | 21 | 2 |
| 推进前实例 | id 1,2,3 | id 1,2,3 |
| 推进后实例 | **id 4,5,6（全部重建）** | **id 1,2,3（未变）** |
| 保留实例 | **[]** | **[1,2,3]** |

即：旧行为下模型被完整重建（id 全变 = 闪烁），修复后实例身份保持不变。
测试同时含静态判据（none 数量、闪烁模式扫描），对照组下 FAIL、修复后 PASS。

回归：selfcontained 22/0、webgal_export 0 退出、webgal_import 0 退出、
asset_library 0 退出、motion_table 0 退出、remote_control 0 退出、
blackscreen 16/0、flicker 6/6。

---

## v3.4.3（2026-11-14 21:0x）素材库定位修复：装到任意目录也能找到

> 打包安装包时实测发现的**真 bug**，不是理论风险：v3.4.2 把 core 放进素材库
> 后，各模块仍按 `程序目录/../webgal_games/asset_library` 推断素材库位置——
> 那是**开发机布局**（`D:\work\puppet\muppet_studio` 与 `D:\work\puppet\
> webgal_games` 平级）。真实用户把程序装到安装器让其自选的任意目录时，
> 这个推断必然落空 → core 找不到、素材索引 1471 条全丢。
> 实测复现：装到 `D:\scripts\temp\install_test_v342` 后
> `_find_live2d_core()` 返回 None、`load_asset_index()` 报素材库未构建。

- 新增 **`asset_paths.py`**（唯一口径，import 零副作用），候选链：
  ①env `MUPPET_ASSET_INDEX`（**硬限定**，测试隔离用，设了就只认它）
  ②`<程序目录>/asset_library`（**推荐部署位**：解压到程序目录旁即可）
  ③`<程序目录>/../webgal_games/asset_library`（开发机布局，兼容源码树）
  ④`<程序目录>/../asset_library`
  ⑤注册表 `HKCU\Software\MuppetStudio\AssetLibraryDir`（用户手工指定）
  判定"是素材库"的唯一标准：目录里有 `asset_index.json`。
  全不命中时返回 ②，由调用方按"缺失"降级（不崩）。
- `webgal_import.asset_index_path` / `webgal_export._asset_lib_core_dir` /
  `webgal_preview._asset_lib_core_dir` 三处全部改为委托 `asset_paths`，
  并各自保留 try/except 兜底（`asset_paths` 缺失也不炸，回退旧行为）。
  这消掉了"三处各写一套相对路径、各自可能算错"的隐患。
- `asset_paths.describe()` 提供诊断（候选列表 + 各自是否命中），
  排查"为什么找不到素材库"时直接看这个。

验收（真实安装 + 真实部署，整合包物理移走）：
装 `--fresh D:\scripts\temp\final_install_test` → 素材库解压到程序目录旁 →
`asset_library_dir()` 命中程序目录下那份、`core_dir()` 存在、
`load_asset_index()` **1471 条**、非 playable 导出
`live2d_core=True` 零警告、core 两文件落地 `lib/`、
`start.txt` 内含 core 补丁注释、水印 v3.4.2→**v3.4.3**。

安装包重打（含 `asset_paths.py`，条目 406→407）：
`MuppetStudio-Setup.exe` 419.23 MB；`installer_verify.py` **28/28**；
`--fresh` 实测 20,454 文件 / 1246.2 MB。
测试：selfcontained 22/0、webgal_export 0 退出、webgal_import 0 退出、
asset_library 0 退出、stage_view 0 FAIL。

---



## v3.4.2（2026-11-14 20:4x）完全独立：Live2D core 随素材库交付

> 用户诉求原话："用户电脑里没有'整合包-B站北风的猫5306教学整合版'怎么办，
> 必须做完全独立"。此前 core js 只从整合包/二创引擎里找，等于产品隐式依赖
> 一个 3.4GB 的第三方网盘包——用户删掉整合包就没法导出带人物的可玩包。

- core 落地位置：**`asset_library/lib/`**（live2d.min.js 129,056B +
  live2dcubismcore.min.js 206,678B，与整合包同名文件 MD5 一致）。
  素材库本就是唯一的必备依赖目录，core 并入后「装好素材库=全能力」。
- `webgal_export.py` 新增 `_asset_lib_core_dir()`：定位口径与
  `webgal_import.asset_index_path` 对齐（env `MUPPET_ASSET_INDEX` 覆盖，
  否则默认同级 `webgal_games/asset_library`）。查找链改为
  ①env `MUPPET_LIVE2D_CORE_DIR` ②runtime 树 `lib/` ③**素材库 `lib/`**
  ④env `MUPPET_WEBGAL_PACK_DIR`（测试隔离限定）⑤整合包位（降级为可选兜底）。
  关键：用 `MUPPET_ASSET_INDEX` 而非 `MUPPET_WEBGAL_PACK_DIR` 做隔离开关，
  于是"整合包不存在"不再等同于"core 找不到"。
- `webgal_preview.py` 同步（`_find_lib_dir` 插入素材库位）：H3 实时预览
  同样不再要求本机有整合包。
- 警告文案改写：从"设置 MUPPET_LIVE2D_CORE_DIR"改为
  "把两个 js 放进素材库 asset_library/lib/，或设置该环境变量"——
  指向用户真能执行的动作。
- 文档同步：`WebGAL脚本编写规范.md` §10、`网页端AI提示词包.md` §10
  均改为"core 随素材库交付、无需整合包、产品完全独立"。
- 版权红线不变：core js **仍不进 git、仍不进安装包**（`.gitignore` 的
  `templates/**/live2d.min.js` 等规则保留）；素材库在安装包之外，
  由用户自行部署，只在用户本地磁盘之间流转。

实测（`MUPPET_WEBGAL_PACK_DIR` 指向不存在目录，模拟本机无整合包）：
`_find_live2d_core()` 命中 `...\asset_library\lib`，真实导出
`live2d_core=True`、warnings 为空、产物 `lib/` 两文件齐全、
`window.live2dPromise` 注入在 module script 之前。

测试：`selfcontained_test.py` **22/0**（4c/4d/4e 改为断言"整合包缺失仍
找到 core"，4f/4g 新增"连素材库也指空才降级"的反向验证）；
`webgal_export_test.py` **154/0**（21e 补 `MUPPET_ASSET_INDEX=empty`，
否则素材库默认位永远命中、验不出缺失状态）。

---

## v3.4.0（2026-11-14 凌晨）舞台布置 × DSH 联动 × WebGAL 双向

> 成体系新功能集中版（用户规矩 minor+1）：文字→自动布置→WebGAL 可玩导出全链路，
> 以及素材库、Live2D 模型直导出、同屏三人规约。发布形态：tag 入库，
> Release/安装包上传挂到 v3.5.0（用户拍板"v3.4 不用上传，直接冲 v3.5"）。

### 舞台布置（方案A，C 余量）
- `stage_view.py` StageView 预览：拖拽摆位/滚轮缩放/命中，`layout_at(clip,t)`
  唯一读取入口；layout 契约 {x,y,scale,rot}+sanitize 保留未知键（opacity/crop/
  keyframes 预留，v3.5 C 类关键帧只改其内部）。
- `video_export.py` 多轨自底向上 RGBA 合成 + `layer_rect` 共享几何（paste 与
  命中同源）；`video_source.py` ImageSource 保 alpha（修复立绘变实心紫块事故）。
- 工作台属性面板：布局组+六向对齐；右栏暗色对比度修复。

### DSH 联动（`remote_control.py`，127.0.0.1:8765）
- 本地 HTTP 命令通道：project.new / scene.set_bg / figure.add·move·remove /
  motion·expression.set / say / timeline.seek / snapshot / webgal.export /
  script.import / assets.query / runtime.status·import / state.get。
- 安全：Origin 403 / 非 JSON 415 / >2MB 413 / sha fail-closed；HTTP 线程零 Qt，
  QTimer.singleShot(0, receiver) 主线程派发（本机 PySide6 无 QWidget.after）。
- 「DSH 联动」菜单开关；退出时 aboutToQuit 停服。

### WebGAL 双向
- `webgal_export.py` 规则 1-11：多轨→scene 脚本、台词行、**playable 可玩包**
  （运行时树拷贝双击即玩）；**H1 Cubism2 模型目录直导**（整角色根含
  .chara/.mtn_exp，运行时原生支持无需 .moc3；动作三级匹配写真实键名）、
  H1b 顶层扁平 model.json 兼容、H2a 台词带动作自动插 changeFigure -motion 行。
- `webgal_import.py`：时间游标算法、命令白名单、素材库回退定位（orig 清理后
  走包内副本）。E2E 实测用户剧本 39 语句→29 台词 0 警告。
- `runtime_pack.py`：运行时 zip 导入/官方下载（sha256 钉版 MPL-2.0），
  不进安装包；模板页状态卡 + 资产管理下载。

### 素材库（AI 选素材的数据底座）
- `asset_library`（仓库外，版权红线）：整合包扫描打标 1471 条
  （bg 1053/bgm 286/sfx 35/model 97 引用型），MyGO 原版 BGM 收编、
  Mujica OST flac 引用登记；`assets.query` 命令 + 导入回退 + 投喂包
  （D:\work\puppet\AI投喂包，make_ds_pack.py 生成）。
- 用户清理整合包已利用原件（1.10GB）后，index 由副本重建；builder 加
  REFUSE 防呆（原件缺失拒覆盖）。

### Live2D 数据与规约
- `motion_table.py` 数据文件化（templates/webgal/motion_table.json，mtime 热重载）；
  G5 Cubism 键名形态放行（taki/angry01 全程存活）；规范 5.2 每句配动作。
- ~~同屏最多 3 人~~ **已于 2026-11-14 下午按用户新规撤销**（见下「立绘行为重做」）。
- 剧情编辑器（文本页）：时刻/名字/内容/时长/动作/表情表格，点行跳转、
  当前句高亮、undo 全覆盖。

### 立绘行为重做（2026-11-14 下午，用户实测反馈驱动）
用户三条新规：①**角色数量不设上限**（撤销同屏 3 人）②**任何人说话都不得隐藏
其他在场立绘**，立绘默认持续在场、只有脚本显式声明退场才移除 ③**立绘可任意
平移**（不再钉死 left/center/right）。
- **根因修复（用户亲自诊断）**：`webgal_import` 分轨键取 `os.path.basename(path)`，
  导致所有角色挤进同一条 `FIG-model.json` 轨（单轨单活跃 clip → 后来者挤掉
  前人），这才是"一人说话另一人消失"的真正根因。改为 `_who_of(path)` 按**角色
  粒度**分轨（`figure/<角色>/…` → `FIG-<角色>`），同角色换装才复用同轨。
- `remote_control` 同步改为按角色复用轨（`_fig_track_for`），杜绝同角色双轨叠影。
- **驻场语义**（`webgal_export`）：立绘 clip 终点==工程终点属脚本自然收尾，
  **不 emit `changeFigure:none`**；只有中途显式退场/换装才在该刻出 none 且必带
  槽位。修复"话说到一半人没了"。
- 撤上限全链：`FIGURE_LIMIT = None`（助手函数保留供信息展示）、RC 不再拒绝、
  工作台不再拦截、导入导出不再报"上限 3"警告；测试断言全部翻转为"放行"。

### 动作表扩容（DS 反馈「表里给的动作太少了」）
- 实测素材库：97 个模型**每个都有 664 动作 + 232 表情，且动作集完全相同**；
  664 键 = 11 个角色命名空间合集（anon/mana/mutsumi/nyamu/rana/sakiko/soyo/
  taki/tomori/uika/umiri），**动作跨角色通用**——任何模型都能播任何命名空间的
  动作（用户点破："每个模型都可以用别人的动作"）。
- `templates/webgal/motion_table.json` v2：保留 7 个程序化动作 + 5 表情，
  新增 664 cubism 动作 + 232 cubism 表情，附 11 组 namespaces 说明与 21 条
  recommended 推荐层（避免 664 条裸键名稀释 AI 注意力）。
- 投喂包新增 `motion_keys.json`（21KB 键名清单），规范新增 5.3 节「动作/表情
  键名：跨角色共享库」。索引只记 40 个的根因（build_asset_library `[:40]` 截断）
  已定位。
- `webgal_export` 修一个**真 bug**：`_proj_end` 计算遇非 dict 台词条目直接
  AttributeError 崩溃（脏数据一条就炸整个导出），已加类型防护。

### git 源码同步（新功能，用户需求）
- `git_sync.py`：比对本地 `VERSION` vs 远端 `origin/main`，远端新则**备份后**
  只覆盖差异文件（`git checkout <remote> -- <diff 清单>`，不 reset --hard，
  保住 HEAD 可回滚）。用户三条硬约束：只比版本号 / **工作区有未提交改动一律
  拒绝**（保护在途工作）/ **仅在用户点击更新按钮时才比对**（零自动检测：不
  轮询、不启动检查、不加角标）。
- 接线：欢迎页「检查更新」按钮 → 先比源码版本 → 再走原安装包更新链。

### 体验与安全
- 未保存退出守卫三态（保存并退出/确认退出/取消，History.changes 基线）。
- 进工作台默认最大化（offscreen 容错降级）。
- E2E 定版链抓修 4 个真 bug：RC figure.add 不识别 model.json 目录、
  motion 校验丢 G5 键名、export 不传 game_name、4:3 导入背景被几何误判成立绘。
- 应用内预览/MP4 字幕同步 MyGO 风（无底框 + 8 方向黑描边白字 + 蓝胶囊名牌）。

### 可玩包黑屏测试（用户要求「测试运行 webgal 是否会黑屏」）
用 DS 真实剧本（74 语句 / 4 角色）走完整产品链：导入 → 导出可玩包 →
http.server 模拟启动器 → headless Chrome 自动点进游戏 + 推进 30 句对话。
**结论：不黑屏，人物正常渲染**（实拍见 scripts/temp/bs_game_shot2.png——
素世/灯/立希三人同屏、各自表情不同、字幕 MyGO 风、水印 v3.4.0）。
测试过程中揪出并修掉 2 个**真 bug**：
- **导出包缺引擎必需资源**：playable 导出把运行时 `game/` 整目录跳过，
  导致 `template/template.json`、`animation/animationTable.json`、
  `userStyleSheet.css` 全部缺失（引擎启动 3 个 404）。改为 `_merge_missing`
  **只补缺失、绝不覆盖**导出内容（scene/start.txt、config.txt、background/
  等一个字节不动）。
- **水印版本号印错**：`_app_version()` 只读 version.json，而 v3.4.0 定版时
  用户拍板"不上传、version.json 保持 3.3.0"，导致导出的包水印仍显示
  v3.3.0。改为优先读 `l2d_rig_qt.py` 的 VERSION 常量（唯一版本源），
  version.json 降为兜底。新增回归断言 20g2/20g3 锁死。

### 测试
新增/大改 22 套件：stage_view 41 · webgal_export 152 · webgal_import 41 ·
remote_control 57 · motion_table 58 · video_preset 26 · close_guard 24 ·
close_wiring 12 · wb_template 14 · asset_library 86 · asset_consume 47 ·
cubism_key 33 · dialogue_action 18 · figure_limit 22 · figure_limit_wb 6 ·
script_editor 34 · video_source 116(+H2/H2r) · video_layout 63 ·
update_checker 71 · **git_sync 46 + git_sync_ui 18** · runtime_e2e_smoke + E2E 16。
全量回归 **19/19 套件全绿**（2026-11-14 下午）。

---

## v3.3.0（2026-11-13 15:50）L2D 适配启动 + 下载进度可视化 + 加速包 P0 修复

> 版本说明：原计划 3.2.2（模板占位/installer 清理），因 L2D 导出属成体系新功能
> （用户规矩 minor+1），合并升为 **v3.3.0**，以下全部随本版打包。

### L2D 适配 Phase A（用户路线：「模板用于适配 webgal,推荐先做好 l2d 的适配」→「开工」）
- 新建 `l2d_export.py` 纯模块：木偶工程 → **Cubism/WebGAL 运行时目录**
  （model3.json + motions/idle+keyframes motion3.json + textures + parts_map.json
  + PSD 拷贝 + Cubism 导入指引）。
- **格式编码以官方核实**（对照 CubismSpecs + CubismWebFramework + WebGAL 所用
  pixi-live2d-display 源码，纠正早期简报 7 处凭记忆错误）：Target="Parameter"、
  段类型码 Linear=0/Bezier=1/Stepped=2、贝塞尔段 7 数+控制点三等分
  (AreBeziersRestricted)、Motions 对象数组、DisplayModels→cdi3、Meta 五件套。
- 关键帧缓动**解析式转段**（smoothstep=三等分贝塞尔闭式解 3τ²-2τ³），
  与 eval_track 对拍误差 <1e-4；idle 与内置动画同源采样 <0.02°。
- `.moc3` 为 Cubism 专有格式无法离线生成——链路为"Cubism Editor 最少手工"：
  导入 PSD（CA 自动转部件）→ 按 parts_map 绑参数 → 导出 moc3 放回目录 →
  WebGAL showLive2d 引用整个目录。
- UI 接线：文件菜单「导出 JSON」与「导出 MP4」之间新增「**导出 Live2D 工程**」
  （后台线程+防重入+成功自动打开产物目录）。
- 测试：l2d_export_test 78 / l2d_export_ui_test 9。

### 加速包永远装不上（P0，用户实测截图报障）
- 根因：v3.2.1 的档位预热线程 import torch → 主进程 torch 常驻 →
  asset_downloader 解压守卫（防 DLL 锁定，本身正确）永远拒绝 → N 卡新用户
  无法安装 CUDA 加速包。
- 修复：档位展示链改用**子进程探测** `_cuda_available_probe()`（独立 python
  跑 torch.cuda.is_available，CREATE_NO_WINDOW，60s 超时，失败语义全表容错）；
  主进程 `_cuda_available()` 保留给拆图正常路径。P0 哨兵：预热完成后
  `"torch" not in sys.modules` 断言。守卫文案改明白："重启后不要拆图，直接
  资产管理点安装，自动续传几秒完成"。测试 tier_probe_test 14。

### 下载进度可视化（用户需求两条）
- 欢迎页「检查更新」按钮下方新增**可见进度条**（150px+百分比文字；qfluentwidgets
  1.11.3 ProgressBar 不渲染自带文字，需补标签；代次保护防旧定时器误杀新下载）。
- 资产管理菜单：下载中的资产条目显示「⬇ 名称（**下载中 45%**）」（_ACTIVE
  登记表 + _emit_progress 统一出口 + finally 兜底清除）；重复点击防重入提示。
- 测试：update_bar_test 48 / asset_menu_pct_test 18。

### 模板页占位（v3.2.2 原计划内容，并入本节）
- 视频工作台 Pivot 转场右侧新增「模板」页，内置「导入模板」按钮（纯占位，
  点击提示敬请期待——Phase B WebGAL 模板铺路）。

### installer 临时副本泄漏修复（d3e6e5f）
- ProcessExit 注册 CleanupTemp 覆盖全部 Environment.Exit 路径；曾实测堆出
  109 个 7.7GB 垃圾，修复后冒烟零残留。

---

## v3.2.1（2026-11-12 23:30）视频工作台可用性修复 + 用户报障三连

### 面板可拖拽（用户需求「各模块的宽高应当可调节」，task-16）
- 视频工作台三列（素材库|预览|工程属性）改水平 QSplitter（最小 180/420/180），
  上方区域|时间轴改垂直 QSplitter（时间轴初始约 38%、最小 120），handle 6px
  配色与主界面一致（#3a3f4a / 悬停 #4d88ff），不可拖没。
- 尺寸记忆：QSettings 存 splitter sizes，启动恢复（坏数据容错）。
- 测试 wb_splitters_test 22 项（offscreen isCollapsible 恒真不可靠，改行为断言）。

### 时间轴高度拖不动（用户报障，lead 直修 clip_timeline.py）
- 根因两层：面板垂直 sizePolicy=Fixed（QSplitter 拒绝分配空间）+
  _update_height 把 minimumHeight 钉成全部轨道内容高并强制 resize。
- 修法：垂直 Preferred；minimumHeight 降为「工具条+刻度尺+一行」；
  **行高按可用高度自适应等比压缩**（下限 14px，剪映同款），拖大恢复默认，
  绘制与命中同源（压缩态点选精确）。哨兵 tl_height_test 13 项。

### 视频窗口菜单栏（用户需求带截图，task-17）
- 抽出 AssetMenuMixin，Workbench 与 FluentShellWindow 共用（属性名不变）。
- 视频窗口标题栏新增 文件/编辑/资产管理 三菜单：文件=新建/打开/保存/另存为/
  导出视频/最近工程(仅 video 类型)/退出（去掉 PSD/AE/JSON/GIF/导入图片）；
  编辑=撤销/重做（去掉全部木偶专属）；资产=整套复用含档位行、首击先填后弹。
- video_workbench 仅新增 save_as()；新建工程在 shell 侧实现（wb 无 act_new）。
- 测试 video_menu_test 23 项。

### 资产管理点击未响应 ~18s（用户报障，task-18）
- 档位行 engine_tier 在主线程 import torch（实测 11.8s）+ comfy 探测
  3 端口×4s 串行（6.2s）。三层修复：后台预热线程（daemon threading.Thread，
  批准偏离——QThread 在 torch import 期间析构 abort 0xC0000409）、菜单只读
  _TIER_CACHE（未就绪显示「正在检测档位…」）、comfy 并行探测 1s 超时 + 20s TTL。
- 测试 tier_thread_test 6 项（哨兵：stub 3s 探测主线程差值 -8ms）。

### 加速包点击弹「还没有配置下载地址」（用户报障）
- _start_asset_download 预检查只认顶层 url，parts 分卷资产（链接在
  parts[i].url）被误挡。条件改 `if not url and not a.get("parts")`。

### 非预设分辨率工程构造崩溃（lead 复现发现）
- _set_res_combo 调 ComboBox.insertText（qfluentwidgets 无此方法）→
  640×360 工程 AttributeError。改 insertItem + 同名去重。

### 退出竞态死锁（lead 全量回归抓到，py-spy 定案）
- 预热线程 import torch 持 OS loader lock 时进程退出（含 os._exit）卡死，
  flaky ~1/6。修复：构造 MainWindow 不再自动预热（脚本直构秒退安全）、
  预热改 run_app 启动 1.5s 后 singleShot + 菜单点开兜底，两处均查
  _APP_EXITING（aboutToQuit 置位）。asset_ui_test 连跑 6/6 干净。

### 测试维护
- parts_dl_test 9b 过期断言（硬编码 tag v3.1.0）改为 Release 下载路径+
  版本 tag 正则形态校验，升级 tag 不再失效。

---

## v3.2.0（2026-11-12 19:10）自动更新闭环 + 推理引擎四档优先级链

### 检查更新（欢迎页 → 后台下载 → 静默安装，全程零弹窗）
- 欢迎页左下角新增 32×32 圆形按钮（FluentIcon.UPDATE，悬停提示「检查更新」），
  点击才发网络请求：`update_checker.py` 按 raw.githubusercontent → ghfast.top →
  jsdelivr 三镜像回退拉 version.json（30s 总预算）→ 数字化 semver 比对 →
  有新版则后台下载新 installer（.part 断点续传、416 自愈、sha256 校验、MZ/PK
  文件头探测），完成后 InfoBar 提示「退出后自动安装」。
- 退出触发：`run_app` 挂 `aboutToQuit` → 有 pending 包就 DETACHED 拉起
  `MuppetStudio-Setup.exe --auto --dir <安装目录>`，异常全吞绝不卡退出。
- 安装器新增 `--auto [--dir]` 静默模式（dist/installer.cs RunAuto）：无 UI，
  缺 --dir 回退注册表 InstallPath；三层目录校验（存在/l2d_rig_qt.py+launcher.ini
  标志/黑名单与 DoFresh 同套）；只等待**引用该安装目录**的进程退出（≤60s，
  每 2s 轮询，不强杀）；复用 DoUpdate；成功自动重启应用。
  退出码 0=完成 / 2=无目录 / 3=校验失败 / 4=等待超时 / 5=更新失败，
  日志 %TEMP%\muppet_update.log（UTF8 无 BOM）。
- 测试：update_checker_test 61 PASS、installer auto 22 PASS、跨组件 E2E
  （真 spawn 假资源验契约）10 PASS、接线验收 6 PASS。
- 集成 bug（真包冒烟抓到）：--auto 不打 --no-pause 时失败路径的 Report 会弹
  无人点击的 MessageBox → 进程假死（日志已写完但不退出）。修复：RunAuto 顶部
  无条件 noPause=true，静默模式彻底封死任何弹窗路径；黑名单/不存在目录均秒回 rc=3。
- 发版约定：每次出新 installer 必须同步更新仓库根 version.json
  （version + installer_sha256 + notes），否则用户端检查不到新版。

### 推理引擎四档优先级链（用户拍板：加速包 → CUDA 运行时 → CPU 兜底）
- `engine_tier()` 返回 (tier, reason)：**accel_pack**（CUDA 可用且加速包
  done_marker 已装）→ **system_cuda** → **comfy**（触发条件与 v3.1.1 相同，
  AMD 路线不动）→ **cpu**。资产管理菜单顶部显示「当前拆图档位」。
- CPU 从 v3.1.1 的硬拒绝改为**最后兜底档**：前三档全不可用时允许拆图，
  但先弹确认（警告约 2-3 小时/张@512px），确认后写会话标志本会话不再弹，
  并按任务快照自动重投；env `MUPPET_ALLOW_CPU_ENGINE=1` 静默逃生保留；
  CLI 无确认途径仍拒绝（rc=2 + 文字指引）。
- seethrough_local 新增 `CpuConfirmationRequired(RuntimeError)`（继承旧类型，
  v3.1.1 捕获代码兼容）；installer.cs AmdGuide 文案同步新定位。
- 测试：engine_chain_test 44 PASS（档位矩阵/env 逃生/会话记住/CLI 拒绝/UI 接线）。

### 其他
- 资产管理按钮首击无响应修复（commit 93c9151，v3.1.1 tag 后随包）：菜单填充
  从 menu_opened 提前到 clicked，qfluentwidgets 首击链路不再弹空菜单。

---

## v3.1.1（2026-11-12 17:50）CPU 定位修正：只为打开软件，不是拆图通道

### 用户拍板
内置 CPU 版 torch 是**程序运行环境**（GUI/视频模块顶层依赖，装完即开），
**不作为拆图通道**——2-3 小时/张的 CPU 拆图不该"自动发生"。

### 行为修正
- `seethrough_local.decompose`：无 CUDA 时**默认拒绝**本地引擎拆图，
  报错文案给三条出路（CUDA 加速包 / ComfyUI+ROCm / 显式逃生阀
  `MUPPET_ALLOW_CPU_ENGINE=1`）。引擎路由本就"无 CUDA→comfy"，
  这次把 CPU 硬跑的口子也收进显式开关
- 反量化 CPU 路径**保留不删**（真实验证过：分层 24 层/91 分钟跑通，
  身体+头部组数值正常）——高级用户开逃生阀可用
- installer AmdGuide 重写：明确"拆图不走 CPU"，N 卡装 CUDA 包、
  A 卡走 ComfyUI+ROCm 两条路
- catalog 文案同步：runtime desc 不再宣传"CPU 推理栈"；cuda_pack desc
  标注"A 卡不适用此包"
- 资产 URL 对齐 tag v3.1.1

### 验证
- `cpu_engine_quick` 23 项（5b 改为断言逃生阀存在）
- `asset_catalog_test` / `asset_ui_test` 文案断言全过
- 安装包重打 411.1MB，v3.1.1 注入确认

### 3.1.1 内追加：资产管理按钮首击无响应修复（队友 finisher）
- 根因：qfw 弹出链 `mouseReleaseEvent → clicked(同步) → _showMenu → menu_opened`，
  重建挂在 menu_opened 上 = **先弹后填**，首击弹出的是空菜单
  （adjustSize 按 0 项算，视口高度≈0 → 体感"没反应"），第二次点击才可见
- 修法：重建时机挪到 `am.clicked`（直连槽在 _showMenu 之前同步执行，先填后弹）；
  `_rebuild_asset_menu` 内部与 v2.9.1 蜈蚣修复零改动
- `asset_btn_test` 12 项（首击即 9 项就绪/连点不重复/view 无残留/文本抽查）
  + `asset_ui_test` 14 项回归全过
- 安装包重打并替换 Release 资产（3.1.1 未分发过旧包，无用户影响）

## v3.1.0（2026-11-12 16:40）推理运行时两层化：CPU 内置开箱即跑 + CUDA 加速包应用内下载

### 架构决策（用户拍板）
- 安装包内置 **CPU 版 ML 栈**（torch 2.11.0+cpu + diffusers/transformers/
  accelerate/peft/sklearn）→ 任何人装完即可拆图，**不再要求自备 Python 环境**
- **CUDA 加速包**（torch cu130 + bitsandbytes，zip 1.87GB 分 3 卷）放 GitHub
  Release，「资产管理 → 推理加速」一键下载安装（N 卡提速回 14 分钟/张）
- A 卡适配 = 设备回退链的副产品（CUDA 不可用自动走 CPU）

### seethrough_local.py：设备回退链
- `pick_device()`：env `MUPPET_FORCE_DEVICE=cuda|cpu` 优先，否则自动探测
- CUDA 分支：**现有 nf4 路径逐行不变**（回归零风险）
- CPU 分支：`_load_pipeline_cpu` 纯 Python **nf4 反量化**加载
  - 格式实测：packed uint8 **高位 nibble 先**、qmap 16 值表在模型文件里
    （零 bitsandbytes 依赖）、block=64 absmax、shape 藏在 quant_state JSON
  - 金标准验证：与 CUDA bnb `dequantize_4bit` 比对，最大相对误差 0.12%
    （=bf16 舍入级）；`_fit_state_dict` 自动适配 text encoder 的
    `text_model.` 前缀变体（去/加两种 checkpoint 形态都遇到）
- 所有 `torch.cuda.*` 收进 `is_available`/cuda 分支守卫（静态断言覆盖）
- CPU 模式 decompose 开头打慢速预警（40-90 分钟/张 + 引导下载 CUDA 包）
- 实测：CPU 模型加载 285s、RSS 9.4GB（16GB 内存机器可行）

### asset_catalog / asset_downloader：分卷下载
- 新资产 `cuda_pack`（kind=accel, mode=parts）：3 卷 ×669MB、整包 sha256、
  done_marker=`torch/lib/cudnn64_*.dll` 纯文件探测（绝不 import torch）
- `runtime_root()`：env → <install>\runtime → sys.executable 回退（开发机）
- `_run_parts` 六道安全闸：torch 已 import 拒绝（防 DLL 锁）/磁盘预检/
  卷级断点续传/流式拼接/sha 失败**删全部卷**（防坏卷永久污染）/
  pre_delete 失败中止不解压
- `_download_file` 新增 **416 自愈**：残留 .part 超出服务器文件时
  丢弃重下（否则包更新后老用户永远拼不出正确文件）
- 资产管理菜单新增「— 推理加速 —」分组

### runtime.zip v2（build_runtime_v2.py）
- GUI 栈（本机）+ ML 栈（干净 venv 全量+排除法复制，重叠包本机优先）
- 排除法而非白名单：曾漏 `typing_extensions`（单文件包）导致自检失败，
  全量复制天然覆盖依赖闭包（functorch/pydantic/psutil 等）
- 自检扩展：ML import + `'cpu' in torch.__version__` 防 CUDA 泄漏 +
  fp32 matmul + safetensors 读写往返

### 验证
- `cpu_engine_quick` 23 项：设备链 5 组合、反量化数学（nibble 高低位/
  块缩放/shape）、state_dict 键处理、前缀变体、静态守卫、cuda_pack 目录
- `parts_dl_test` 24 项：本地 http.server 假分卷 E2E（下载/续传/拼接/
  sha 拒绝+删卷/在用保护/磁盘预检/镜像回退/asset_urls 形态）
- `asset_ui` 16+2 项：推理加速分组 + CUDA 包条目
- CUDA 包真实构建：zip 1.87GB（deflate1）sha256 已回填 catalog
- CPU 真实分解 + runtime v2 自检 + 全套回归（见下）

### 待办（本版内）
- runtime.zip v2 上传 + catalog URL/size 回填
- cuda_pack 3 卷上传 v3.1.0 Release（用户已批准放 git）

## v3.0.3（2026-11-12 13:04）欢迎页去掉「🏠 主页」装饰项

- 左侧栏「主页」标签是仿 AE 的**纯静态装饰**（本就在主页，点击无动作），
  连同其上方分隔线一并移除；侧栏只剩 新建项目 / 打开项目 + 底部条数提示
- `welcome_test` 41 项全过（布局无破坏）

## v3.0.2（2026-11-12 12:53）欢迎页视频编辑卡标注「测试功能」

- 类型对话框卡片标题：「视频编辑」→「**视频编辑（测试功能）**」
  （第一阶段刚落地，预览无声/无 ripple 等边界用户应知情）
- `welcome_test` 41 项（新增 4e2 标题断言）

## v3.0.1（2026-11-12 11:19）应用图标换 V3 版 + 启动器源码重建

### 图标
- 源图 `C:\Users\80715\Pictures\版本图标\v3_labeled.png`（1024×1024，
  绿发缝纫少女+V3 角标，转 RGB 规整）
- 覆盖 `anon_sewing_icon.png`（808KB）与 `anon_sewing_icon.ico`
  （141KB，16/24/32/48/64/128/256 七档，LANCZOS）——文件名不变，
  代码 ICON_PNG/ICON_ICO 常量零改动
- `/win32icon` 是编译期资源：三个 exe 全部重编（安装器经 bat、
  Uninstaller.exe 经 Uninstaller.cs、启动器见下）

### 启动器源码重建（重要）
- 发现历史问题：**木偶工作室.exe 的源码 launcher.cs 从未入库**
  （git 全历史只有 Uninstaller.cs/installer.cs），本次想重编换图标时找不到源
- 按 CHANGELOG v2.8.0 行为规格重写 `launcher.cs`（已入库）：
  ini→runtime→常见路径→PATH(排除 WindowsApps)→py -3 五级探测、
  探测成功写回 ini、6 库依赖体检（Retry/Cancel）、CreateNoWindow 启动
- 实测：双击语义启动成功拉起 `python.exe l2d_rig_qt.py`、ini 未被误写
- 注意：重写版行为对齐规格但未经用户机器长期验证，装机后留意启动问题反馈

### 验证
- verify_icons：三个 exe 各 7/7 ICO 帧命中且指纹一致
- 安装包 246.8MB @ 11:19，APP_VERSION=3.0.1 注入确认

## v3.0.0（2026-11-12 10:59）视频编辑模块第一阶段：剪映式工作台

### 需求
打开软件选「视频编辑」项目类型 → 进剪映式布局的视频工作台：
多轨时间轴（clip 块）、素材库、预览、导出。**木偶工程可作为动画片段直接上轨**。

### 新增模块（5 个文件）
- **video_model.py**（纯 Python 数据模型，无 Qt）：proj/tracks/clips 三层 JSON 结构；
  add/move/trim/split/remove/delete_range 全部**先校验后原地改**（同轨禁重叠、
  素材长度约束、锁定轨拒绝、MIN_DUR=0.05s）；吸附 snap_points/snap_time；
  sanitize_project 脏文件容错（nan/负值/坏 kind/坏 id 逐个剔除，坏轨重排不丢）
- **video_source.py**（队友 B）：FrameSource 统一接口 `frame(t)->RGB ndarray`；
  ImageSource（imdecode 中文路径兜底）/ VideoSource（≤16 帧顺序读、远跳 seek、
  LRU 64 帧缓存，重复取帧 0 解码，stats 可断言）/ PuppetSource（复用
  l2d_rig_core.render_frame，keyframes 塞 rig 走 sin 基线+覆盖路径，逐帧确定性）；
  probe_source 自动探测 kind/尺寸/时长；AudioLoader/waveform（ffmpeg 转 wav，
  找不到静默降级）；close 后取帧统一抛 SourceClosed
- **clip_timeline.py**（队友 A）：ClipTimelinePanel 多轨 clip 时间轴自绘面板：
  轨头列（👁/🔒 直切标志）、刻度尺 scrub、clip 色块按 kind 配色、拖移动/两端 trim
  （吸附命中画 #ffd166 辅助线、失败静默回弹）、✂切分/🗑删除/▶跟随工具条、
  Ctrl+滚轮 0.5~400px/s 缩放以鼠标为锚；编辑全走 video_model，成功恰发一次
  edit_committed（外层据此 push history）
- **video_export.py**：compose_frame 逐帧合成（**预览导出同一条代码路径**；
  fit 等比黑边、上层轨优先、隐藏轨跳过、坏帧不中断）；SourceManager 缓存池；
  mix_audio 全工程混音（wav 直读/ffmpeg 提取、44.1k 重采样、int16 饱和）；
  VideoExportWorker：cv2 写无声 mp4 → ffmpeg 合流 aac（无 ffmpeg 降级无声）
- **video_workbench.py**：剪映式布局壳——顶部 Pivot（媒体/音频/文本*/贴纸*/特效*/
  转场*，*=空页占位）+ 保存/导出按钮；左素材库（FlowLayout 卡片+真解码缩略图，
  双击上轨到末尾）；中预览（QTimer 逐帧、720p 上限缩放、播放条）；右属性
  （分辨率/帧率 + 选中 clip 起/入/时长 spin，拒绝回弹）；底部时间轴。
  撤销重做=工程快照栈（Ctrl+Z/Y，60 步上限，JSON 对比去重）；Ctrl+S 保存；
  工程存 `projects/<名>/video_project.json`

### 集成
- 欢迎页「视频编辑」卡**解禁**（type_id=video_edit）；历史表类型列显示「视频工程」
- 门控 `_welcome_gate`：新建视频 → FluentShellWindow（单页 FluentWindow 壳，
  同款标题栏）；打开目录按 `video_project.json` 分流视频/木偶窗口；
  **坏目录留在欢迎页不建窗**（木偶路径 find_meta 预校验、视频路径 load 失败回退）
- `load_recent` 兼容双类型工程目录；视频工作台写 recent 带 `type:"video"`
- 预览第一阶段**无声**（画面所见即所得），声音在导出里体现——已知边界，写入文档

### 验证（新增 6 套测试）
- `video_model_test` 53：构造/添加/移动/trim/split/delete_range/吸附/
  sanitize 脏数据 9 连/JSON 往返
- `video_source_test` 87（队友 B）：自造 mp4/png/wav/木偶目录，乱序 seek、
  缓存命中、中文路径、cv2 5.0 grab() 返回 bool 适配
- `clip_timeline_test` 93（队友 A）：hit test/拖拽/吸附/回弹/锁定/隐藏/缩放/
  scrub/QWheelEvent 8 参构造
- `video_export_test` 35：fit_paste 黑边/上层轨/缓存/混音饱和截断/Worker 端到端
- `video_integration_test` 22：**真实素材全链路** probe→帧源→合成→导出成片→
  回读抽帧验证颜色与帧数
- `v3_ui_test` 43：工作台构建/4 素材导入/Pivot 过滤/双击上轨/撤销重做/
  预览播放/spin 编辑与重叠回弹/保存打开往返/**门控四路由**（新建视频、
  视频目录、木偶目录、坏目录）/欢迎页类型列/recent 兼容
- 全套回归 **19 套 0 FAIL**（13 套 puppet 老件 + 6 套 v3 新件）
- offscreen 渲染 v3shot.png：布局六区全就位（Pivot/素材卡缩略图/预览帧/
  双色 clip 块/播放头/属性面板）

### 踩坑记录
- qfluentwidgets Pivot：`switched` 信号不存在→`currentItemChanged(str)`；
  `currentItem()` 返回 PivotItem 对象且**无 routeKey()**→用信号参数自行记录 tab
- FlowLayout.takeAt(0) 返回 widget 本体而非 QLayoutItem（`.widget()` 直接 AttributeError）
- NTFS 上 `f.truncate(3GB)` **不是稀疏文件**，真占磁盘把 C 盘写满 ENOSPC——
  测试大占位文件一律放 D 盘并测后 rmtree
- Qt 槽内异常默认被吞（stderr 丢弃时完全看不见），排查用最小复现脚本直调

## v2.12.1（2026-11-12 10:10）流程 bug 修复：「打开项目」不再跳过欢迎页

### 问题
欢迎页点「打开项目」直接进了工作台，目录选择框是在工作台里弹的。
正确流程：**在欢迎页选好工程**（且校验通过）才进工作台。

### 根因与修法
- 旧链路：`btn_open → browse_requested → _welcome_gate._enter(先建主窗) → act_open_project 弹框`
- 新链路：`btn_open → WelcomeWindow._on_browse 在本页弹 QFileDialog →
  is_project_dir 校验（layers_meta.json 或 *_layers.json，同 find_meta 规则）→
  通过才发 open_requested(dir)`，走历史项目同一条门控进工作台
- 取消 / 非工程目录都**留在欢迎页**（非法目录 InfoBar 报错，不建主窗）
- `browse_requested` 信号与门控接线整体删除（防回潮，测试断言信号不存在）

### 验证
- `welcome_test` 40 项（新增 5）：取消不发信号 / 非工程目录不发信号 /
  合法目录发 open_requested / 欢迎窗无 browse_requested / 门控不再调
  act_open_project（QFileDialog.getExistingDirectory 打桩注入返回值）
- 全套回归 **13 套 505 断言 0 FAIL**

## v2.12.0（2026-11-12 09:55）启动欢迎页：先选项目类型 / 打开历史项目

### 需求
打开软件后不再直接进工作台，先进**欢迎页**（仿 After Effects 主页）：
选「新建项目类型」（目前只有图片编辑）或双击历史项目，然后才进工作台。

### 新增 `welcome_window.py`
- **左侧栏**：新建项目（主按钮）/ 打开项目 / 🏠主页高亮 / 「最多 5 条」提示
- **右侧**：居中大标题「欢迎使用 木偶工作室」+ 最近使用项表格
  （名称 / 最近使用 / 大小 / 类型 四列）+ 右上筛选框（按名称子串过滤，
  全滤掉显示「没有匹配…」，空列表显示「暂无历史项目…」）
- 名称优先读 `rig_project.json` 的 name，否则目录名（与 Workbench 同规则）；
  最近使用取工程目录最新 mtime → 相对时间（刚刚/X分钟前/X小时前/X天前/日期）；
  大小 = 目录递归总字节 → KB/MB/GB
- 打开方式：双击行 或 选中按回车（`_RecentTable.keyPressEvent` 子类实现，
  不用实例属性覆写——PySide6 虚拟调用不认实例属性）
- **类型对话框** `_TypeDialog`（MessageBoxBase）：图片编辑卡（默选，蓝框）
  + 视频工程卡（置灰不可点，敬请期待），确定按钮「进入工作台」
- 本模块**不 import l2d_rig_qt**（脚本直跑时 `__main__` 双实例问题），
  最近列表/版本/图标由参数传入，交互结果用信号（new/open/browse_requested）发出

### `l2d_rig_qt.py` 启动门控
- 抽 `_welcome_gate()`：建欢迎窗 + 接三路信号到「建主窗→关欢迎→执行动作」
  （**先建后关**：反序会在两窗间隙触发 quitOnLastWindowClosed 把应用退掉）
- `run_app()` 改为先进 `_welcome_gate()`，选定才进工作台；
  测试与「文件→打开工程」内部调用仍可直接 `MainWindow()`，不受门控影响
- VERSION 2.11.3 → 2.12.0

### 验证
- `welcome_test` 35 项：基本渲染（标题含版本/行数/名称优先级/相对时间/
  KB+GB 大小/类型列/空态隐藏）、筛选（匹配显隐/全滤提示/清空恢复）、
  打开信号（双击+回车发目录）、类型对话框（默选/禁用卡不响应/按钮文案）、
  新建路由（打桩 exec 发 image_edit + 空列表提示）、
  **门控接线**（open/new/browse 三路都建主窗且关欢迎窗，打桩 load_dir/
  act_open_project/act_new 验证调用）、真实 load_dir 冒烟
- 全套回归 **13 套 500 断言 0 FAIL**
- offscreen 渲染 welshot.png 像素采样确认布局正确（侧栏 #262932 在左、
  主区 #1f2126 在右、青主按钮+灰按钮各就位）

## v2.11.3（2026-11-12 09:30）时间轴顶部拖拽条 + 图层标题精简

### 时间轴高度调节：滑块 → 分隔条式拖拽条
- 头部「高度」滑块**已移除**（占位、丑）
- 改为面板**顶部 2px 拖拽条**，样式与右侧「骨架节点/图层」分隔条同款
  （静置 `#3a3f4a`，悬停/拖拽高亮 `#4d88ff`，光标上下箭头）
- 热区 6px（条 + 头部上留白），按住上下拖即改面板高度（84–720px）
- 拖高时行高仍同步放大（最多基准 2.5 倍），轨道真正撑开
- 高度继续走 `anim.panel_h` 持久化，下次打开工程恢复

### 图层标题精简
- 「图层（顶=最前，拖动重排；PS 式：眼睛显隐 / 缩略图重命名 / 锁定，右键菜单）」
  → **「图层」**——功能用户已经熟了，长说明占一行没必要

### 验证
- `v2113b_test` 27 项：滑块彻底移除（属性/控件/标签/方法四层检查）、
  拖拽条像素色（静置/悬停/恢复/横贯整宽）、拖拽 ±80px 改高、上下限夹紧、
  行高放大、悬停/leave 状态机、持久化往返（真实 rig_project.json，260 存读 +
  旧工程缺省回自适应）、头部布局
- 全套回归 12 套全 PASS（anim 63 + timeline 46 + v2112 28 + persist 18 +
  render_kf 17 + v2113b 27 + mesh 96 + layer_menu 52 + proj_nav 24 +
  transform 45 + asset_catalog 23 + asset_ui）

## v2.11.2（2026-11-12 00:35）时间轴体验三项：高度可拖 / 字号自适应 / 字色提亮

### 1. 时间轴高度可拖拽
- 面板**上边缘 5px 热区**可拖动调高（光标变上下箭头），范围 84–720px
- 不限行数：把面板拖高时**行高同步放大**（最多到基准 2.5 倍）填满可用空间，
  轨道被真正撑开，关键帧更容易点中 —— 而不是行高不变、下面留一片空白
- 高度被记住（`panel_h`），下次打开工程恢复

### 2. 字号自适应
- 头部新增「字号」下拉：**紧凑 85% / 标准 100% / 大 125% / 特大 150%**
- 行高、刻度区高度、名列宽、关键帧菱形、播放头三角、字体大小**全部按比例缩放**
- 字号下限 9px，保证最小档也能读
- 大字号下提示文字自动隐藏，避免把窗口撑出屏幕

### 3. 字色提亮（原来刻度几乎看不清）
| 用途 | 旧色 | 新色 | 亮度 |
|---|---|---|---|
| 刻度/次要文字 | `#9aa4b2` | `#c8d1dc` | 163 → **208** |
| 行名/主文字 | `#e6edf3` | `#f2f6fa` | 232 → **245** |
| 网格线 | `#2c3340` | `#3a4356` | 与底色差 36（原来几乎同色） |

- 新增整秒刻度色 `#8fa3bd`，秒内次刻度稍暗，层级更清楚
- 刻度文字从 `setPointSize(7)` 改为 `setPixelSize(11*scale)`，可控且更大

### 持久化
- `rig_project.json` 的 `anim` 段新增 `ui_scale` / `panel_h`
- 老工程（无这些字段）回落到 1.0 / 自适应；脏值（`"abc"`、负数、越界）全部安全回落

### 验证（46 项新断言）
- `tl_v2112_test` 28 项：拖拽高度（+100px 精确）、上下限夹紧、各档缩放尺寸、
  字号随缩放变化、颜色亮度阈值、各档位绘制不崩、坐标换算
- `persist_test` 18 项：存档字段、读回应用、老工程容错、脏值回落、
  **4 档缩放 × 3 种高度 = 12 种组合全部往返正确**
- 全套回归 10 套全 PASS

## v2.11.1（2026-11-12 00:10）更换软件图标（缝纫少女 mutsumi）

- 图标换成新的缝纫主题插画：绿发少女 + 剪刀 + 线轴 + 花布，和「木偶工作室」的定位一致
- 从 1024×1024 原图生成 7 个尺寸的 ICO（16/24/32/48/64/128/256），PNG 保留 1024 原尺寸
- **三个 exe 全部重新编译**（`/win32icon` 是编译期嵌入，光换 .ico 文件不会更新已有 exe —— 这是之前踩过的坑）：
  - `木偶工作室.exe`（启动器）
  - `Uninstaller.exe`（卸载器）
  - `MuppetStudio-Setup.exe`（安装器）
- 验证方式：从 PE 资源里逐字节比对 ICO 的 7 帧位图，三个 exe **7/7 全部命中且完全一致**

## v2.11.0（2026-11-11 23:50）关键帧动画 + 时间轴：动画从"看"变成"做"

**这是 v3.0 的第一块基石**。此前动画只有几个写死的 `math.sin` 循环，用户既不能加轨道也不能打关键帧；现在可以做动画并导出。

### 新增：关键帧 + 时间轴（anim.py / timeline_panel.py）
- **数据层 `anim.py`（纯函数，无 Qt 无 IO）**：节点 → 参数（rot/tx/ty/sc/sc_y）→ 按时间排序的关键帧列表；支持 `linear / in / out / inout / hold` 五种缓动；首尾帧外取端点值不外推；全部接口容错（脏数据不抛异常）
- **时间轴面板（画布底部）**：头部工具条（`+ 关键帧` / `清空动画` / 时长 / 帧率）；自绘轨道区（时间刻度按 1-2-5 规整、行交替底色、行名、关键帧连线）；黄色菱形关键帧点、蓝色播放头带顶部三角
- **交互**：拖播放头 scrub；点时间轴空白跳转；点关键帧选中；拖关键帧改时间（0.01s 吸附）；双击删除；右键改缓动/删除
- **打帧语义**：`+ 关键帧` 给当前选中的骨架节点打帧，值取当前时刻的 sin 基线 —— **打帧不改变当前画面**

### 渲染接入（向后兼容是硬约束）
- `animation_for(node, t, nd, tracks=None)` 新增可选 `tracks`：先算原 sin 基线，再用关键帧覆盖**用户显式打过帧的通道**
- **无关键帧的工程逐像素一致**（17 项断言验证，含 `np.array_equal` 全等比较）—— 老工程打开行为完全不变
- 关键帧存在 `rig["keyframes"]`，渲染时由 `_cum_transforms` 取出传入，天然支持存档与导出

### 撤销/重做
- `History` 快照新增 `keyframes` 字段，**深拷贝值记录**（和 bbox/names 同样的坑：引用快照会被后续编辑污染）
- 所有时间轴操作遵守项目既有约定「**先改数据，再 push**」

### 时长 / 帧率可调
- 替换写死的 `% 10.0` 循环与固定 30fps：时间轴头部可设时长 0.2–600s、帧率 1–120
- 播放回绕、滑块映射、MP4/GIF 导出全部改用可调值

### 存档
- `rig_project.json` 新增 `keyframes` 与 `anim{duration,fps}` 字段
- 读回带容错：老工程（无这些字段）→ 空关键帧 + 默认 4s/30fps；坏 JSON 不挡工程打开

### 验证（126 项新断言）
- `anim_test`：63 项（插值/缓动端点/乱序/同 t 去重/单调性/容错/JSON 往返/nan-inf 拦截）
- `render_kf_test`：17 项（**逐像素向后兼容**、关键帧生效、位移幅度实测 ±36px、动态改帧、旋转、sc_y 语义、脏数据不崩）
- `timeline_test`：46 项（面板构建、打帧、seek、插值、撤销/重做、深拷贝隔离、删除、时长帧率、存档往返、坐标换算、高度自适应）
- 全套回归 9 套全 PASS（含 mesh 96 项、layer_menu、transform、asset 系列）

### 已知限制（v2.11.0 范围）
- 不支持框选多个关键帧 / 曲线编辑器（bezier 手柄）/ 自动关键帧模式
- 网格形变仍是"一次性烘焙"，尚不可关键帧化（v3.0 计划）

## v2.10.2（2026-11-11 23:10）拆分进度移到底栏 + 导航栏修复重叠/支持拖宽

### 拆分进度挪位
- 进度以前"塞进导航栏"，但导航栏默认是隐藏的，用户根本看不见 —— 现在改为**画布底栏播放条右侧**的进度条（`qfluentwidgets.ProgressBar`）+ 百分比文字，空闲时自动隐藏不占位
- 保留 `progress` 的抗倒退逻辑（只增不减），结束时统一清除

### 导航栏两个问题
1. **修重叠**：展开导航栏后，标题栏按钮（文件/编辑/资产管理）压在工程列表上 —— 根因是库把标题栏钉在窗口顶部整宽（`titleBar` 覆盖层），而导航栏在 `hBoxLayout` 里只占内容区。修法是展开时把标题栏整体右移到导航栏右缘、宽度相应减少；折叠时还原
2. **修顶部空白**：库只给内容区加了 48 的顶部边距（`widgetLayout.setContentsMargins(0,48,0,0)`），导航栏没加，导致第一项被标题栏压住像"空白"。现在给导航栏也补 48 顶部边距

### 导航栏宽度可调
- 导航栏右缘挂一条 4px 拖拽把手（悬停变蓝），拖动实时调宽，范围 120–420px
- **双击把手恢复默认 140px**
- 窗口 resize 时把手与标题栏偏移自动重算
- 折叠时把手自动隐藏，避免在空白处留一条热区

### 验证
- 导航布局 14 项断言全 PASS：展开后 `titleBar.x == nav.width`（不重叠）、按钮全局 x ≥ 导航栏右缘、把手贴右缘、宽度 220/120(夹紧)/420(夹紧)、折叠后标题栏回 x=0 且把手隐藏
- 进度条 12 项断言全 PASS：空闲隐藏、35% 显示、位置在 time_lbl 右侧且同一行、防倒退、结束清零并隐藏
- 回归 7 套全 PASS（layer_menu / finisher / proj_nav / transform / mesh(96) / asset_catalog / asset_ui）

## v2.10.1（2026-11-11 22:50）去掉左上角返回按钮 + 安装器标题带版本号

### 主窗口
- 去掉左上角那个 ← 返回按钮：单页应用没有"返回"语义，留着纯属噪音
- 实现走 `navigationInterface.setReturnButtonVisible(False)`，库版本不兼容时兜底直接隐藏 `panel.returnButton`

### 安装器
- 窗口标题从「木偶工作室 安装向导」改为「**木偶工作室 v2.10.0 安装向导**」，方便用户一眼确认装的是哪个版本
- 版本号不再手写：`installer.cs` 里留 `@@APP_VERSION@@` 占位常量，打包时由 `dist/inject_version.py` 从 `l2d_rig_qt.py` 的 `VERSION` 读取注入，单一版本源不跑偏
- 新增 `dist/inject_version.py`（打包脚本自动调用，独立脚本比内联 python -c 可靠）

### 验证
- 主窗口实测：`returnButton.isHidden() == True`、`isVisible() == False`，标题 `木偶工作室 v2.10.1` ✅
- 安装器实测：`EnumWindows` 读到标题 `木偶工作室 v2.10.1 安装向导` ✅
- 回归 6 套：finisher / proj_nav / transform / mesh(96) / asset_catalog 全 PASS；layer_menu 的 21c 是计时抖动项，重跑 ALL PASS ✅

## v2.10.0（2026-11-11 22:30）安装包内置 Python 运行时：装完即用，不再要求系统 Python

**核心目标**：用户双击安装完，直接双击「木偶工作室.exe」就能打开，不需要自己装 Python。

### 安装包内置运行时（runtime）
- 安装包把便携式 Python 运行时（8575 个文件 / 642MB 解压后）作为**内嵌资源**打包，安装时自动解压到 `<安装目录>\runtime\`
- 全新安装（`--fresh`）与更新（`--update`）都会确保运行时就位；已存在则**内部直接跳过**，不重复解压
- 解压后**自动重写 `launcher.ini`**，把 `python=` 指向内置运行时的绝对路径——修掉"装完提示找不到 Python"的老毛病（原来打进包里的 launcher.ini 带着开发机路径 `D:\Python312\python.exe`，用户机器上根本不存在）
- 安装包体积从 49MB -> 246MB（含 233MB 运行时）

### 资产管理：模型改为按需下载（不再塞进安装包）
- 新增 `asset_catalog.py` 的真实文件清单：LayerDiff3D（23 个文件 / 3.76GB）、Marigold（15 个文件 / 1.93GB），**清单与真实模型目录逐文件对齐**，避免"漏下文件导致应用读不到"
- 全部 38 个模型文件的镜像 URL 实测可达（`hf-mirror.com`，HEAD 全部 200）
- `asset_downloader.py` 支持三种形态：逐文件（模型，含断点续传）、单文件（sam 的 `mobile_sam.pt`）、zip 包（runtime）
- **下载后严格校验**：清单里每个文件都必须真实落地且 > 0 字节，否则报错而不是"假装成功"——这是防"读不到文件却无限重下"的关键闸门
- sam 改用官方 MobileSAM 权重源（`hf-mirror.com/dhkim2810/MobileSAM`），与原先内置的 `mobile_sam.pt` **SHA256 完全一致**（40728226 字节）

### 修复
- 资产下载器补上 GitHub Release 的 302 跳转跟随（原来会静默失败），并加 ghfast 镜像兜底
- 安装器 `ExtractRuntime` 全程走 `InvokeOnUI` 更新状态，工作线程安全
- `asset_ui_test` 卡死修复：测试原先真的触发了 620MB 下载 + `dlg.exec()` 模态循环，offscreen 下永不返回；改为打桩验证调用

### 安装器界面
- **左侧 banner 换成新插画**（白发少女 + 铃兰，1680×2240 原图裁成 220×400，比例精确 0.550）
- 修掉误导文案：复选框原来写「下载模型权重（nf4 量化，约 5.3 GB，需联网且支持断点续传）」，但安装器早已不再下载模型 —— 改为「检查并整理已有模型（模型改由应用内「资产管理」下载）」，另外 4 处状态文案同步修正
- 验证方式：`PrintWindow` 直接抓窗口位图，确认 banner 资源 sha256 与源文件逐字节一致（`4d620fa4e10568d6`）

### 验证
- 内置 runtime 独立跑 Python 3.12.10 ✅，PySide6/shiboken6/cv2/numpy/PIL/scipy/qfluentwidgets/psd_tools 全部导入成功 ✅
- 全新安装实测：8575 个文件全量解压到 `runtime\`，`launcher.ini` 正确指向内置 python ✅
- 内置 runtime 导入应用 `IMPORT_OK`，VERSION=2.9.1（升级前），GUI 主窗口创建成功、标题正确、事件循环正常退出 ✅
- 资产下载 E2E：sam 真实下载 40728226 字节、位置正确、二次下载 **0.00 秒**不重下 ✅

## v2.9.1（2026-11-11 18:00）修资产菜单"蜈蚣"叠加 + 安装器去掉模型下载

- **修 bug（用户反馈）**：每点一次「资产管理」，菜单就像叠了一层，越点越长成"蜈蚣"。
  - **根因**：`RoundMenu.clear()` 只清 `actions` 与 `_subMenus`，**`view`(QListWidget) 里的行会残留**。实测连续重建 6 次，view 行数 4→5→6→7 单调增长，视觉上就是一层层叠加的菜单。
  - **修法**：新增 `_asset_clear_menu()` —— 除了 `clear()` 还显式 `while view.count(): view.takeItem(0)`，并丢弃旧子菜单引用。实测连续重建 6 次，view 稳定 **9 行 / 7 个 action 不变**。
  - 菜单**保持原来的平铺样式**（不改成子菜单，用户明确要求）。
- **安装器去掉模型下载（架构调整落地）**：`DoUpdate` 里原三分支（完整/不完整就重下/没有就下）改为——
  - 模型完整 → 提示"完整性检查通过，未改动"；
  - 不完整 → **`RepairModels` 归位整理 + 报告缺几个文件**，提示「打开应用后在顶部资产管理里下载」（不再调 `DownloadModels`）；
  - 完全没有 → 提示"安装后到资产管理下载 LayerDiff3D 与 Marigold"。
  - 按用户要求：**安装时依旧检查模型文件并分类归位**，只是不再负责下载。
- **安全加固**：`asset_downloader._extract_zip` 的 zip slip 校验补 `os.sep`。原写法 `startswith(abspath(dest))` 是字符串前缀匹配，当 dest 末段名是兄弟目录名前缀时（如 `models/sam` vs `models/samEVIL`），恶意 zip 里的 `../samEVIL/x` 能写出目标目录。由队友测试实测复现后修复。
- **新增回归**：`asset_download_test.py`（队友交付，**44 项全 PASS**）——用本地 `http.server` 动态生成 zip，实测**断点续传真的生效**（服务器收到 `Range: bytes=110-`，起点精确等于预写半截长度）、服务器不支持 Range 时降级全量、截断包正确判失败、cancel 235ms 退出、`.part` 清理、进度信号、zip slip 两种变体拦截。
- **实测**：八套回归全绿（layer_menu / finisher / proj_nav / transform_test / mesh_test 96 / asset_catalog 22 / asset_ui 13 / asset_download 44）。注：layer_menu 的 `21c` 是性能项，偶发波动（单跑 3 次全过，37.9~43.2ms vs 基线 26.7~29.6ms）。
- **版本号**：bug 修复 -> patch+1 -> **v2.9.1**。

## v2.9.0（2026-11-11 17:20）资产管理中心 + 安装包不再下模型

- **「资产管理」菜单**（顶栏 `文件 / 编辑 / 资产管理`，编辑右侧）：下拉列出全部可下载资产，**已下载的显示 ✔ 和实际占用**，未下载的显示 ⬇ 和体积，点一下即下载。分两组：运行环境 / 模型。菜单每次打开都实时重建（本地可能刚下完或用户手删了目录），底部有「刷新状态」。
  - 实测渲染：`— 运行环境 —` / `⬇ 内置 Python 运行时（591 MB）` / `— 模型 —` / `⬇ 分层模型 LayerDiff3D (nf4)（3242 MB）` / `⬇ 深度模型 Marigold (nf4)（1812 MB）` / `✔ MobileSAM（精细拆分）（已下载 39 MB）` / `刷新状态`
- **架构调整（用户要求）**：**取消"安装包下载模型"这条路径**。安装包今后只装程序本体，装完即可打开；Python 运行时 + 全部模型都移到资产管理里按需下载。这样用户装完不会被 5.3GB 下载卡住，体验更好。
- **新增三个模块**：
  - `asset_catalog.py`（队友交付，22/22 自测通过）：纯数据层。定义 ASSETS（runtime 620MB / LayerDiff3D 3.4GB / Marigold 1.9GB / MobileSAM 40MB），提供 `is_installed` / `installed_size` / `missing_assets` / `installed_path` / `asset_by_id`，全部容错不抛异常。
  - `asset_downloader.py`：后台线程下载（5GB 直接在主线程会卡死 UI），支持 **HTTP Range 断点续传**、多镜像依次尝试（hf-mirror 优先）、`.part` 残留复用、zip 自动解压（智能剥掉单层顶层目录）、防 zip slip、可取消。配套 `AssetDownloadDialog`（进度条 + 已下/总量 + 百分比 + 取消）。
  - 两个方法 `_rebuild_asset_menu` / `_add_asset_action` / `_start_asset_download` 挂在 Workbench 上。
- **修**：`FluentIcon.SYSTEM` 不存在（改用 `DEVELOPER_TOOLS`）；三个资产方法缩进错误被嵌成局部函数（`_add_asset_action` / `_start_asset_download` 现为正常类方法）；资产按钮最初插错容器（Workbench 内部的 `tb_lay` 不是顶栏，真正顶栏在 `MainWindow` 的 `tbar.insertWidget`），已修正到 `insertWidget(3, ...)`。
- **实测**：资产 UI 专项 13 项全 PASS（按钮存在/文字/菜单分组完整/四类资产齐全/已装显示✔未装显示⬇/未配 url 点击不崩）；asset_catalog 22/22；七套回归全绿（layer_menu / finisher / proj_nav / transform_test / mesh_test 96 项 / asset_catalog / asset_ui）。
- **版本号**：体系性架构调整 -> minor+1 -> **v2.9.0**。

## v2.8.0（2026-11-11 16:10）启动器 Python 环境自适应 + 修模型"假就位"误报

- **启动器 Python 环境自适应**（解决真实用户反馈：装到 `F:\木偶工作室` 启动报"找不到 Python: D:\Python312\python.exe"）：原启动器把 `D:\Python312\python.exe` 写死为回退值，换台机器就崩。现在按顺序探测：
  1. `launcher.ini` 里显式 `python=` 且文件存在 → 用它
  2. 同目录 `runtime\python.exe`（为将来内置便携运行时预留）
  3. 常见安装位置（`C:\Python312/311/310/313/39`、`D:\` 同款、`Program Files`、`Program Files (x86)`）
  4. `PATH` 里的 `python.exe`（**主动排除 WindowsApps 商店别名**，避免弹应用商店）
  5. Windows `py` 启动器：`py -3 -c "import sys;print(sys.executable)"` 问出真实路径
  - 探测成功会**自动写回 launcher.ini**，下次直接命中，用户无需手改配置。
  - 全都找不到时不再只报"找不到 Python"，而是弹出**可操作的引导**：列出所需库（PySide6/opencv/numpy/torch/diffusers/transformers/peft/accelerate/bitsandbytes/scikit-image）+ 完整 pip 命令 + N 卡 CUDA 版 torch 的安装建议。
  - 新增**依赖体检**：找到 Python 后用 `importlib.util.find_spec` 检查 6 个关键库，缺哪个就明确列出并给出对应 pip 命令，不再"黑屏闪退"。
  - 实测：ini 写死不存在的 `Z:\nope\python.exe` → 自动探测到真实解释器 → 写回 ini → 脚本正常执行（exit 0）。
- **修"模型已下载就位"误报**（用户反馈截图：更新完成提示"模型已下载就位"，但实际目录只有 7 个文件 / 0.01GB，缺 32 个）：
  - 根因：`HasModels()` 只检查**单个 unet 权重文件是否存在**，残缺模型也被判为"已装好"，于是更新流程跳过一切模型处理、还打印"已下载就位"。
  - 修法：`HasModels()` 改为走 `FindBadModels()` **全量 manifest 校验**——每个文件都存在且大小正确才算装好。
  - 实测：残缺目录（ceshi）判定 `BAD=32`，完整目录判定 `COMPLETE`，两类结果正确区分。
- 同时规范化了 `installer.cs` 的双倍空行（多次脚本化编辑的残留）。
- **实测**：五套回归全绿（layer_menu / finisher / proj_nav / transform_test / mesh_test 96 项）；启动器自适应探测、缺库体检、模型完整性判定均端到端验证通过。
- **版本号**：环境自适应属体系性增强 -> minor+1 -> **v2.8.0**。

## v2.7.2（2026-11-11 15:35）修自由变换拖动"对象飞走"

- **修 bug（用户反馈）**：自由变换里用鼠标拖动位移时，对象会**飞走**（位移远大于鼠标移动，越拖越失控）。
  - **根因**：拖动逻辑是**增量式**——`drag_move` 每次执行 `cx += (x - start_x)`，而 `start_x` 记的是**按下时**的坐标、拖动过程中不更新。于是每帧都会把"从按下点到当前点"的整段位移**再累加一次**，鼠标稍微一动位移就指数级放大。
  - **修法**：改为**绝对基准重算**——按下时用 `deepcopy` 存一份状态快照 `_ft_drag_base`，拖动期间每帧都从这份快照重新计算目标状态（而不是在当前状态上叠加）。拖动结束/取消时清空快照。平移、控制点缩放、框外旋转、网格点变形**四种拖动全部统一**走这个机制。
- **实测（回归验证）**：鼠标平移 (60,40)，对象位移 **59.2 × 40.1**（旧 bug 下会放大数倍乃至失控）；二次拖动 (-20,-16) → **-20.9 × -17.4**；拖角缩放 hw 318.5 → 337.6 → 357.7 随鼠标线性增长；旋转 90° 稳定（delta 1.47 rad）；尺寸/角度在纯平移时严格不变。五套回归（layer_menu / finisher / proj_nav / transform_test / mesh_test 96 项）全绿。
- **版本号**：bug 修复 -> patch+1 -> **v2.7.2**。

## v2.7.0（2026-11-11 14:40）网格变形 + 安装器「修复模型」按钮

- **自由变换网格变形（PS 的「变形」模式，回答用户"内部格点能否变换"——可以）**：选项栏新增「网格」开关（自绘 3×3 网格图标）。开启后变换框内画出 4×4=16 个格点，**拖动任一内部格点即可做局部弯曲**（发丝飘动、布料褶皱这类不规则形变），整体缩放/旋转仍照常可用，两者正交叠加。新增 `transform_tool` 的 5 个纯函数：`mesh_init/mesh_points/mesh_hit/drag_mesh/warp_mesh`（`GRID_N=3`，状态里加 `mesh` 字段存局部偏移）。
  - 实现：`warp_mesh` 用**分段双线性反向映射**——每块四边形拆两个三角形各自求仿射，`cv2.remap` 采样；块内连续、块间共享边所以无接缝。
  - **修掉一个自己引入的坐标 bug**：初版把输出画布局部坐标又加了一次世界偏移 `ox/oy`，导致非原点 bbox 的恒等变形被截断（规律精确吻合「输出宽 = ow − ox」）。改为严格区分「源图坐标（0..w-1）」与「画布局部坐标」，恒等时 bbox 精确原样返回。这个 bug 由队友独立写的 `mesh_test.py` 用「offset bbox 恒等哨兵」抓到。
  - 实测：纯函数层 **96 项断言全 PASS**（含旋转态拖点、n=4、脏 mesh 容错、不可变性、洞区 alpha 传播；性能 1000×1000 恒等 107.5ms / 拖动 142.1ms）+ UI 接线后五套回归全绿。
- **安装器「修复模型」按钮**（用户要求：解决"读不到下载内容却一直下载"）：新增按钮 + CLI `--repair <dir>`，一次执行三步：
  1. **把程序文件更新到最新**（复用 `ExtractOverwrite`，绝不动 models/ 与用户产物）
  2. **扫描并整理模型目录**：把**平铺**在 `models/24yearsold/` 顶层的文件归位到正确 repo 子目录；同名文件（`model_index.json` / `LICENSE` 等两个 repo 都有）不靠名字猜，改用**大小匹配**唯一确定归属；清理 `.part` 残留与空目录
  3. **只补缺失/损坏的文件**（`DownloadModels` 本就跳过大小正确的，故只下缺的）
- **为什么会有"一直下载"**：这正是 v2.6.1 修的那个老 bug 的现场——旧 `DownloadModels` 漏了 repo 子目录，两个 repo 的同名文件互相覆盖，而 `HasModels` 查的是带子目录的路径 → 永远判定"未安装" → 每次安装都重下 5.3GB。修复按钮把这类历史装坏的目录一次收拾干净。
- **实测（模拟真实故障）**：造平铺文件 + `.part` 残留 → `--check-models` 报 `BAD=38` → `--repair` 输出 `UPDATED=325 ERR=0 / MOVED=2 BAD=36`（`model_index.json`+`LICENSE` 正确归位到 marigold 子目录、`.part` 已清、程序文件已更新、顶层空目录已删）→ 6/6 断言全 PASS。
- **版本号**：新增功能体系 -> minor+1 -> **v2.7.0**。
- 本次**未推送 GitHub、未上传 Release**（按要求）。

## v2.6.1（2026-11-11 13:50）自由变换实时预览 + 安装器模型完整性检查

- **自由变换实时预览**（用户反馈「变换时画面不是实时更新的」）：拖动控制点/移动/旋转、以及在选项栏输入宽高角度时，画面**立刻**跟着变换，不再只更新选项栏数字。实现：`redraw()` 里临时把正在变换的层替换成 `warpAffine` 结果再渲染，**渲染后立即恢复**（`try/finally` 保证异常也不污染图层数据），复用 `render_frame_rgba` 的合成逻辑（depth/叠放顺序全一致）。实测像素级验证：拖动中原图与预览差异 75606 px、**提交后与拖动预览差异 0 px**（所见即所得）；拖动中/释放后图层 `img`/`bbox` 均未被污染；取消/撤销均正确回原。
- **安装包模型完整性检查**（用户要求「更新时检查模型完整性，完整走老路，不完整覆盖坏模型重下」）：
  - 更新时新增 `FindBadModels()`：遍历 manifest 校验每个文件**存在 + 大小**，完整则明确提示「模型完整性检查通过，未改动」并**绝不触碰 models/**；不完整则**只重下坏的那些**（`DownloadModels` 本来就跳过大小正确的、覆盖重下不符的），修完复检。
  - 无网络时不静默失败，提示「检测到模型不完整但无法连接下载源，可稍后联网重跑自动修复」。
  - 安装界面勾选框文案区分三态：「模型完整（5.3 GB），无需下载」/「检测到 N 个模型文件不完整，本次更新将自动修复」/「未检测到模型…顺带下载」。
  - 新增 CLI 钩子 `--check-models <dir>`（输出 `COMPLETE` 或 `BAD=N` + 坏文件列表），便于自动化验证。
- **顺带修掉一个潜伏老 bug**：`DownloadModels` 的落盘路径把 `file` 直接拼到 `models/24yearsold/` 顶层，**漏了 repo 子目录**——而 `HasModels`、应用加载路径（`seethrough_local.py` 的 `MODELS_DIR + NF4_*`）、本机真实布局都是 `models/24yearsold/<repo后缀>/`。即全新安装勾选下载会**下错位置、应用加载不到**（本次加完整性检查时才暴露：完整目录被误报 BAD=38）。新增 `ModelDest()` 统一三处路径。
- **安装界面加最小化按钮**（用户要求「给最小化按钮，让用户可以在后台下载」）：`win.MinimizeBox = true`（最大化仍禁用），5.3GB 下载时可缩到任务栏后台跑。已用 Win32 确认 `MINIMIZEBOX=true`、最小化后窗口存活（`IsIconic=true`）。
- **实测**：`--check-models` 三场景全对——完整目录 `COMPLETE`(rc=0)、空目录 `BAD=38`、硬链接完整结构+截断 1 个文件 `BAD=1` 且精确指出文件名；自由变换实时预览像素级验证 3/3 + 安全不污染 8/8；四套回归（layer_menu / finisher / proj_nav / transform_test）全绿 rc=0。
- 本次**未推送 GitHub、未重打包公布**（按要求）。

## v2.6.0（2026-11-11 12:40）自由变换（Ctrl+T）

- **自由变换**（编辑菜单 + `Ctrl+T`）：对**当前选中图层**开启 PS 式交互式变换框——拖 8 个控制点缩放（角点=对侧角固定，Shift 等比；边点=单轴）、框内拖动=移动、框角外拖动=旋转；`Enter`/双击提交，`Esc` 取消。提交用 `cv2.warpAffine` 重采样图层像素并按 alpha 收紧 bbox（引擎零改动，渲染/PSD/AE/JSON 导出自动正确），可撤销、首次变换保留原图（右键「还原原图」可用）、锁定层拒绝。
- **变换状态模型**（新模块 `transform_tool.py`，纯函数无 Qt 依赖）：`{cx, cy, hw, hh, ang}` 中心+半宽高+旋转角（图像全分辨率坐标）。8 控制点、命中测试、三种拖拽、仿射求解全从这 5 个数推导，且始终是仿射（矩形→平行四边形，三点定 `getAffineTransform`）。
- **选项栏三态**：画布上方选项栏按模式切控件组——套索模式显示「羽化/曲线/重新应用」，自由变换模式显示「宽/高/角度」输入框 + ✓提交/✕取消（PS 在选项栏输入数值的行为，拖动控制点时输入框实时回填）；都不激活时整条隐藏。`_ft_spin_syncing` 防 spin↔画布死循环。
- **两个真 bug 修复**：
  - `warp_state` 返回 bbox 时把原点 `(x0,y0)` **多加了一次**（ox/oy 已是图像坐标）——提交后图层会跳位 `(原bbox.x0, 原bbox.y0)`。由队友（ui-integrator2）写的独立回归 `transform_test.py`（36 项）抓到 12b「恒等变换位置不变」，我此前的测试只查尺寸没查位置所以漏过——刚体平移下尺寸/面积/alpha 全对，只有位置断言能命中。已修：`return sub, (ox+nx0, oy+ny0, ox+nx1, oy+ny1)`。
  - `ft_commit` 先 emit 后清状态，槽里刷新选项栏时 `ft_active()` 仍为 True → 提交后选项栏不隐藏。改为先清 `_ft` 再 emit。
- **附带改进**：图层选中变化（`_on_current_layer_changed`）即时刷新编辑菜单可用性（自由变换/图层补洞项），不再只靠菜单打开时刷新——快捷键路径不经过菜单，必须实时跟上。图层补洞的启用判定从「alpha==0 像素数≥16」改为「`find_enclosed_holes` 找到被包围的洞」，与执行逻辑一致（bbox 角上的外部透明不再误触发）。
- **编辑菜单现为 10 项**：撤销/重做 ─ 复制/剪切/粘贴/反选/取消选择 ─ 图层补洞 ─ 自由变换 ─ 拆分图片。两处旧断言（layer_menu_test 22c、finisher_test C3）同步更新为 10 项。
- **实测**：自由变换 UI 专项 26/26（菜单项/进入退出/状态初始化/选项栏三态切换/拖角放大/选项栏回填/Enter 提交/像素放大/bbox 位置正确/渲染/撤销/旋转/Esc 取消不改层/锁定拒绝/输入宽高角度生效/切换选中刷新）+ 可见性回归 8/8 + `transform_test.py` 36/36（纯函数层：状态/四角/控制点/命中/三种拖拽/恒等·放大·旋转·退化·不改输入·洞图 alpha 传播/组合/叉积面积）；四套回归全绿 rc=0。截图核对：白色虚线框 + 8 方块控制点 + 中心锚点，选项栏「宽 696 / 高 746 / 角度 0」实时显示。
- **版本号**：新增功能 -> minor+1 -> **v2.6.0**。
- 本次**未推送 GitHub、未重打包安装包**（按要求）。

## v2.5.0（2026-11-11 11:55）曲线套索 + 取消选择 + 图层补洞（Mocha 集成第一批）

- **曲线套索（PS 曲线套索）**：选项栏新增「曲线」开关（自绘 S 形贝塞尔图标 `make_curve_icon`）。开启后圈选的控制点之间用 **Catmull-Rom 样条**加密（每段 14 采样点，`lasso_tool.expand_curve_points`），选区边界变成光滑曲线——用 4 个点就能圈出圆润轮廓。闭合后画布显示平滑曲线轮廓 + 空心圈标出控制点（可继续拖动调整）；预览与掩码走同一份加密点集（`selection_points`），不会出现"预览是曲线、裁剪是折线"的不一致。与加选/减选/羽化/反选/复制/剪切/粘贴/应用裁剪全部兼容（选区 dict 多个 `curve` 标记，所有掩码生成处统一走 `selection_points`）。实测：4 控制点圈发丝，折线 106141 px vs 曲线 144377 px（平滑外扩，符合预期）。
- **「取消选择」菜单项**（编辑菜单，`Ctrl+D`）：清除选区（含反选标记），与 PS 一致——无选区时置灰。
- **图层补洞（Mocha Remove 模块简化版）**：编辑菜单新增「图层补洞」。选中图层后，自动找**被不透明像素包围的透明洞**（`find_enclosed_holes`：连通域分解，触边的透明分量=外部不填，不触边且 ≥16px 的才是洞），用 `cv2.inpaint`（Telea）从周边像素填 RGB、洞内 alpha 置 255；洞外逐字节不变、可撤销、锁定层跳过、无洞时菜单项置灰并提示。用途：移动/剪切图层后底下露出的空洞一键补上。新依赖：无（cv2 5.0.0 已具备）。实测：合成层 30×30 洞 900px 全填满、撤销精确回到带洞基线、纯外部透明不误填。
- **协作**：`lasso_tool.inpaint_holes` 纯函数由队友（ui-integrator2）实现并自测 11/11；`holes` 可选参数（调用方传连通域掩码，区分洞/外部）接口对齐后接线。
- **编辑菜单现为 9 项**：撤销/重做 ─ 复制/剪切/粘贴/反选/取消选择 ─ 图层补洞 ─ 拆分图片。两处旧断言（layer_menu_test 22c、finisher_test C3）同步更新为 9 项。
- **实测**：曲线套索专项 19/19（开关同步/curve 标记/样条加密 56 点/面积对比/取消选择/Ctrl+D/洞检测 4 例）+ 补洞专项 5/5（基线/填满/洞外不变/撤销×2）；三套回归全绿 rc=0。
- **版本号**：成体系新功能（Mocha 能力集成第一批）-> minor+1 -> **v2.5.0**。
- 本次**未推送 GitHub、未重打包安装包**（按要求）。

## v2.4.0（2026-11-11 10:55）套索图标 PS 化 + 编辑菜单选区四项

- **多边形套索图标**：改用**自绘 PS 风格图标**（`make_lasso_icon()`）。qfluentwidgets 没有套索图标，之前借用 `FluentIcon.EDIT`（铅笔）。现在画的是「直线段围成的套索环 + 收口甩出的绳尾 + 起点方块标记」，即 Photoshop 多边形套索的视觉特征；256px 渲染由 Qt 平滑缩放，深色工具栏上用浅灰 `#dcdcdc`。
- **「编辑」菜单新增选区四项**（PS 语义）：复制 `Ctrl+C` / 剪切 `Ctrl+X` / 粘贴 `Ctrl+V` / 反选 `Ctrl+Shift+I`。
  - **复制/剪切/反选需要激活的选区**：菜单每次打开按选区状态刷新可用性（`_sync_edit_menu_state`），无选区时置灰——与 PS 一致。粘贴按剪贴板是否有图像启用。
  - 菜单顺序：撤销 / 重做 / ─ / 复制 / 剪切 / 粘贴 / 反选 / ─ / 拆分图片。
- **反选（选择反向）**：`lasso_tool.combine_masks(..., invert=True)` 把合并掩码取反——选区变成「多边形之外的全部区域」，之后复制/剪切/应用裁剪都作用在未被圈住的部分；羽化在反选**之后**做，软边才自然。画布上用**橙黄虚线描出画布边框**表示「框外已选中」，再点一次可切回（`act_invert_selection` 是开关）。选区清空时反选标记自动复位。
- **实测**：专项 18/18（图标非空且有内容、菜单七项齐全且顺序正确、无选区三项禁用、有选区三项启用、反选掩码 380716 = 总像素 449722 − 正常掩码 69006 分毫不差、反选可切换、反选提取成功）+ 真实快捷键 Ctrl+Shift+I 生效 + 反选视觉截图核对；三套回归全绿（layer_menu_test 两处旧断言"编辑菜单恰 3 项"已同步更新为 7 项）。
- **版本号**：新增功能 -> minor+1 -> **v2.4.0**。
- 本次**未推送 GitHub、未重打包安装包**（按要求）。

## v2.3.0（2026-11-10 21:45）套索选区状态 + 复制/剪切/粘贴（PS 风格）

- **套索改为 PS 式两段操作**：闭合选区 -> **进入"选区激活"状态**（画布显示选区边框，可继续加选/减选、拖顶点调整形状），**不再立即裁剪**。
  - `Ctrl+C` 复制选区内容 / `Ctrl+X` 剪切（同时从原层抠掉）/ `Ctrl+V` 粘贴为**顶部新图层**（列表顶=最前，名字 `pasted`/`pasted_2`…）
  - `Delete` / `Backspace` / `Enter` 才**真正裁剪**原图层；`Esc` 取消选区
  - 粘贴的位置=剪贴板记录的原位置（越界自动夹到画布内），可粘到其它程序（PNG 进系统剪贴板），也能从别的程序粘图进来（无元数据时按"Image"图层处理）
- **剪贴板带元数据**：PNG 之外用自定义 MIME `application/x-muppet-layer` 存 tag/node/depth/尺寸/位置，粘贴时恢复成同类型图层。
- **选区状态单一真源**：状态存在 Workbench（`_selection_data`/`_selection_active`），画布只负责绘制、通过 `selection_changed` 信号同步。**曾因两边各存一份导致复制/剪切/应用全部无效**（画布有选区但 Workbench 不知道）。
- **新增 `lasso_tool.extract_selection(layer, selections, feather)`**：取出选区内容但不裁原层（复制/粘贴用），与 `clip_layer_by_mask`（裁剪用）分工明确。
- **快捷键**：Ctrl+C / Ctrl+X / Ctrl+V / Del / Backspace / Enter / Esc（QShortcut 注册在 MainWindow）。
- **实测**：真实鼠标流程 8/8（双击闭合进入选区态、闭合不立即裁剪、Ctrl+C 剪贴板有图+元数据、Ctrl+V 新增顶层图层且选中、Ctrl+X 原层被剪小、Delete 应用裁剪、应用后清选区、粘贴层可被移动工具拖）；三套回归全绿 rc=0。
- **版本号**：新增功能体系 -> minor+1 -> **v2.3.0**。

## v2.2.1（2026-11-10 21:35）羽化控件移到画布上方选项栏（PS 风格）

- **羽化控件位置**：从左侧竖排工具栏移到**画布上方的横条选项栏**（PS 的选项栏位置），内容 = 「羽化 [数字框] px」+ 右侧「✓ 重新应用选区」按钮。**未选套索工具时整条隐藏**（`setVisible`，不占空间）。
- **工具栏回到 44px**：只留移动 / 套索两个图标按钮（之前为塞下羽化控件被撑到 72px，且标签竖排错位）。
- **修 NumSpinBox 数字显示问题**：① `setFixedHeight(26)` 会把 33px 高的内部 editor 压扁并错位（实测 editor 变成 20x33 且 y 偏移 32）——改用 setMinimum/MaximumHeight(33)；② qfw `SpinButton` 默认较宽（两个约占 60px），把 editor 挤成 29px 只能露出「0」——箭头改 `setFixedWidth(16)`，editor 恢复到 54px，数字完整可见。
- **版本号**：UI 调整 -> patch+1 -> **v2.2.1**。

## v2.2.0（2026-11-10 21:20）套索 L2 实用版 + 复制图层

- **多边形套索 L2**（在 v2.1.0 的 L1 基础上）：
  - **加选/减选布尔**：Shift = 加选（默认）、Alt = 减选；画布侧累积已闭合选区，提交时一次性计算 `掩码 = 所有加选区并集 - 所有减选区`（`lasso_tool.combine_masks`）。加选=蓝色实线边框，减选=红色虚线（PS 配色）。
  - **羽化**：工具栏加"羽化"数字框（0..20 px），对掩码做高斯模糊得到 0..255 软边 alpha。
  - **保留原图/还原**：首次裁剪时把原始 img/bbox 另存到 `_orig_img`/`_orig_bbox`，右键菜单出现「还原原图」可恢复；也支持在原图基础上多次选取（每次裁剪继承原图备份）。
  - **选区可视化 + 顶点可拖**：已闭合选区绘制边框，**拖动顶点可调整形状**，点工具栏 ✓ 按钮（重新应用选区）重新裁剪。
- **新增「复制图层」**：图层右键菜单里（拆分此层之后、删除之前）新增「复制图层」。复制品紧邻源层**上方**（列表顶=最前），名字 `原名_copy`（重名则 `_copy_2`…）；img 共享同一份 numpy 数组（不 deepcopy，图片数据不修改），tag/node/depth 照抄；visible 同步、locked 默认 False；draw_order 与 rig['_layers'] 同步；复制后自动选中，可直接用移动工具拖动；可撤销。
- **工具栏加宽 44→72px**：容纳"羽化"标签 + 数字框 + 重新应用按钮。
- **实测**：L2 专项 12/12（布尔减选挖空验证、羽化软边像素、保留原图+还原、加减选提交、羽化控件同步、顶点命中/空白不命中、重新应用生效）+ 复制图层 12/12（层数+1、img 同引用、紧邻源层上方、visible 同步、locked=False、draw_order/_layers 同步、选中、二次复制 _copy_2、撤销恢复、可命中、菜单项顺序=置顶/重命名/还原原图/锁定/拆分/复制图层/删除）；四套回归全绿 rc=0。
- **版本号**：新增功能 -> minor+1 -> **v2.2.0**。

## v2.1.0（2026-11-10 20:15）多边形套索工具（L1）

- **新工具**：工具栏加「多边形套索」按钮（与移动工具互斥）。用法：图层面板选中一个图层 -> 点套索按钮 -> 画布上左键逐点圈选 -> 双击或 Enter 闭合 -> 该图层被裁剪成"只剩选区内像素"。Esc 取消。画布上用蓝色虚线折线 + 顶点显示当前选区。
- **原理（引擎零改动）**：图层内容 = "img"（按 bbox 裁剪的 uint8 RGBA）+ "bbox"（摆放坐标）。选区多边形 -> cv2.fillPoly 生成掩码 -> img 的 alpha 与掩码相乘 -> img 裁到选区与 bbox 的交集、bbox 相应收紧。渲染/导出（PSD·AE·JSON·MP4·GIF）全部自动正确——它们只认 img+bbox。新增模块 `lasso_tool.py`（polygon_mask / clip_layer_by_polygon），与引擎解耦可独立测试。
- **坐标处理**：多边形点集用**图像全分辨率坐标**（与 layer['bbox'] 同一坐标系），画布显示的是 LOD 帧 -> 全分辨率→LOD→widget 两级换算（`ox + px*sc*s`）。曾因少乘一次 sc 导致顶点错位（实测选区点算出来 1034 而非 259），已修。
- **可撤销**：裁剪用**新 dict 替换**图层（不原地改 img）——历史快照存的是对象引用，原地改会让旧快照看到新内容、撤销失效（与图层改名同一套路）；裁剪后 `rig.pop('_lite')` 作废 LOD 缓存。
- **工具互斥自己实现**：**不用 QButtonGroup 的 exclusive 模式**——它会吞掉 setChecked(False)，导致无法取消工具回到"左键拖骨架支点"（回归测试 24f 直接抓到）。改为 `_on_tool_toggled` 手动维护互斥。
- **双击闭合去重**：双击最后一点时鼠标按下已加过一个重复顶点，闭合时去掉末尾重合点（阈值 0.5px）。
- **L1 范围说明**（未做，可后续加）：加选/减选（布尔运算）、羽化、蚂蚁线选区、还原原图、套索自动吸附边缘、跨图层布尔运算。
- **实测**：套索专项 13/13（裁剪面积比、无交集/点数不足返回 None、原层不被修改、bbox 与 img 一致、信号路径、渲染、撤销恢复）+ 交互路径 3/3（点击加点/Esc 取消/Enter 闭合/双击闭合）+ 工具切换 6/6；四套回归（layer_menu 51 项 / finisher / proj_nav / rename）全绿 rc=0。
- **版本号**：本次是新增功能，按规则 minor+1 -> **v2.1.0**。

## v2.0.2（2026-11-10 19:44）图层面板 PS 化 + 性能优化 + 版本号机制

- **图层面板 PS 化（QStyledItemDelegate 委托绘制）**：行结构 = 眼睛(24px) | 缩略图(36px，棋盘底) | 名称+tag | 锁标。眼睛单击切显隐、行尾点击切锁定（锁定层移动/删除/拆分/置顶全部跳过并提示「图层已锁定」）、双击缩略图区进重命名。
- **图层重命名**（_rename_layer / delegate 的 setModelData 调用）：清洗非法字符 \ / : * ? " < > |、限长 60、重名自动 _2/_3 后缀；同步 layers 字典的 name、visible/locked 的**键**、rig['draw_order']、rig['nodes'][*]['layers']、当前选中态。改名可撤销。
- **History 快照补 names 键**：改名和移动一样是**原地改图层属性**，对象引用快照回退不了。快照新增 "names": [每层名]（按**下标**存，名字自己会变不能当键），apply 时按**对象 id** 对应回原名，并同步 visible/locked 的键迁移；bboxes 的键也从层名改成对象 id（改名会让层名键失效）。**教训：对象引用快照方案里，任何"原地改图层属性"的工具都必须补值记录**。
- **性能：隐藏/显示全部图层卡顿已修**（用户反馈「点击隐藏所有图层后画布要好久才能更新」）。三处根因与修法：① _toggle_all 原来调 
eload_widgets() 重建全部 item（clear + 17 次新建 + 17 行重绘）→ 改成**只刷行**（viewport.update()）；② delegate 的 _thumb 返回原图尺寸 pixmap、paint 时每次都 scaled(SmoothTransformation) 重缩放（637x706→32x32，17 行 = 17 次缩放）→ 改为**直接缓存缩放后的小图**；③ paint 里 
ext(l for l in wb.layers ...) 线性查找（17 行 × 17 层 = 289 次比较）→ 改为 wb.layer_by_name() 的 O(1) 字典索引。**实测真窗口：平均 64.6ms → 23.6ms，最大 97.8ms → 33.4ms**。
- **修一个真 bug**：delegate 的眼睛点击调 wb.toggle_visible(name)，但 Workbench **根本没有这个方法** → 点眼睛会 AttributeError 崩溃。已补 `toggle_visible`()（切 visible + 只刷行 + redraw）。
- **移动工具空白区可拖**：实测图层 bbox 内有 20%~71% 是透明像素（按 alpha 判定会大片拖不动），且画布上不在任何 bbox 内的空白处也应当能拖当前选中层（PS 拖已选对象的手感）。改为：**只要有选中层且它可见未锁定，画布任意位置按下都拖它**。
- **锁定第二道防线**：之前只有画布 hit-test 拦锁定层，绕过 hit-test 直调 _on_move_grab/_on_move_drag 能拖锁定层（qa-runner 指出的边界）。现在两个槽函数内部也检查 locked。
- **版本号机制**：单一版本源 = l2d_rig_qt.py 的 VERSION 常量（窗口标题 "木偶工作室 v" + VERSION 引用它），README 同步；此后每次小更新 patch+1，成体系大功能 minor+1。
- **测试**：layer_menu_test 44 项 / finisher_test 全项 / proj_nav_test 全绿 rc=0；qa-runner 独立适配了移动工具新语义的断言（24c2 系列 + 24h 锁定），并如实报告了锁定防线的边界。

## 版本号规范

- **单一版本源**：`l2d_rig_qt.py` 的 `VERSION` 常量，窗口标题引用它。
- **递增规则**：每次小更新 patch+1（v2.0.1、v2.0.2…）；成体系大功能 minor+1；破坏性/架构级 major+1。
- **CHANGELOG 新节标题格式**：`## vX.Y.Z（日期 时段）主题`。
- 历史各节（2026-11-09~10）为 v2.0.0 开发期记录，不回溯补号。

## v2.0.1（2026-11-10 下午）工程化 + 新建弹窗 + 移动工具修正

- **新建弹窗加工程名**：「文件 → 新建」弹窗现在可输入工程名 + 画布宽高（1..8192，默认 1024×1024）。确认后立刻创建 `projects\<工程名>\` 目录、写占位 rig_project.json、并在**导航栏新增该工程项**（点它直接载入）；「工作台」按钮已从导航栏移除。保存时默认建议当前工程名，用户可改（改名会建新目录并同步导航项）。
- **NumSpinBox（修 qfluentwidgets 的坏控件）**：实测 qfw 1.11.3 的 `SpinBox`/`CompactSpinBox`/`DoubleSpinBox` **全部**把内部 QLineEdit 挤成 **1px 宽**（`QRect(0,1,1,31)`），数字区完全不可见、点不进——这就是用户报的"宽高输入框无法使用"。试过 `hBoxLayout.insertWidget(0, lineEdit)`：lineEdit 可见了，但 QSpinBox 失去对它的引用，`setValue()` 不刷新文本、手改文本也不回写 value，功能坏，否决。最终自研 `NumSpinBox`（qfw LineEdit + QIntValidator + 复用 qfw SpinButton 箭头、支持长按连发），对外接口 value/setValue/setRange 与 SpinBox 兼容。
- **移动工具语义**：改为**只拖图层面板当前选中层**（不再自动命中最上层）。且**图层的空白区域也能拖**——bbox 内的透明像素（实测图层 bbox 内 20%~71% 是透明区）可拖，画布上不在任何 bbox 内的空白处按下也拖当前选中层（PS 拖已选对象的手感）；隐藏层/锁定层不可拖。
- **拆分图片入口移到「编辑」菜单**（文件菜单 10 项、编辑菜单 3 项）。
- **空画布拖图自适应**：没建过工程时直接拖图 → 画布尺寸=图片尺寸、工程名=图片文件名（中文保留）、自动建工程目录+导航项；已有画布时旧行为不变（超尺寸图等比缩放居中）。
- **修一个潜伏 bug**：菜单改版时 `em.aboutToHide.connect(lambda: self._menu_about_to_hide(exp))` 残留引用已删除的 `exp` 变量，aboutToHide 触发即 NameError（此前侥幸不炸是因为 RoundMenu.close() 不发该信号）。
- **测试**：finisher_test 37 项 / layer_menu_test 39 项 / proj_nav_test 全绿 rc=0；SpinBox 真窗口截图确认真实渲染（非 offscreen）。
- **版本号规范**（用户新定规矩）：此后每次小更新都要递增版本号（patch+1，如 v2.0.1、v2.0.2；成体系大功能 minor+1）。单一版本源 = l2d_rig_qt.py 的 VERSION 常量，窗口标题引用它；CHANGELOG 新节标题用 `## vX.Y.Z（日期 时段）主题`。历史各节（2026-11-09~10）为 v2.0.0 开发期记录，不回溯补号。

## 2026-11-10（下午3）新建弹窗：自定义画布尺寸

- **用户需求原文**：「文件下拉菜单选择新建后，需要弹窗让用户输入长和宽(像素)，根据输入创建画布尺寸」。
- **实现**：新增 `NewCanvasDialog(MessageBoxBase)`——标题 + 说明 + 两行 `BodyLabel` + `SpinBox`（宽/高，range 1..8192，默认 1024×1024），yesButton 文字「创建」。`act_new(ask_size=False)`：菜单触发传 `True` 弹窗，取消则直接 `return` 保持当前工作台不动；启动初始化 `act_new(False)` 不弹（**这个默认值是有意的**：任何遗漏的无参调用都不会阻塞）。弹窗结果存 `wb._new_canvas = (W, H)`，`_drop_add_layer` 建 rig 时消费（优先用它，没有则沿用首图尺寸=旧行为），消费后置 `None` 防止后续误用。
- **踩坑两个（重点记）**：
  - **对话框方法绝不能命名 `size()`**——会覆盖 `QWidget.size()`，而基类 `MaskDialogBase.__init__` 第 28 行内部就调 `self.size()`，那时 `w_spin` 还没创建，直接 `AttributeError`。已改名 `canvas_size()`。
  - **offscreen 测试弹窗不能用 `app.activeModalWidget()` 找对话框**——不可靠（定时器找不到对象 → `exec` 永远等待，实测卡死 10 分钟被 kill）。可靠做法：monkeypatch 对话框类为 Spy 子类，`__init__` 里把实例 append 进列表，定时器里对 `captured[-1]` 设值并 `yesButton.click()`。另外 `MaskDialogBase.done()` 有 100ms 淡出动画依赖事件循环推进，click 后要多 `processEvents`。
- **MessageBoxBase API 备忘（1.11.3）**：无标题属性，用 `viewLayout.addWidget(SubtitleLabel(...))` 自建；`validate()` 返回 `False` 可阻止关闭（本次没用上）；`SpinBox` 注意是 **B 大写**（`Spinbox` 导入会报错）。
- **测试**：弹窗专项 9/9（启动不弹 / 确认后 `_new_canvas` / 首图后画布=指定尺寸 / bbox 在画布内 / 取消不动 / 默认 1024 / 上下限钳制）；`layer_menu_test` 32 项 ALL PASS rc=0。
- **打包**：本轮 Setup 由 Lead 重打包。

## 2026-11-10（下午2）PS 风格工具栏 + 移动工具 + 去箭头

- **用户需求原文**：「顶层按钮下拉小箭头去掉」+「左侧导航栏右侧加一列工具栏，参考 Photoshop，先内置一个移动按钮，选中后可移动选定图层」。
- **去箭头**：`ToggleDropDownButton` 类内覆写 `_drawDropDownIcon(self, painter, rect): pass`（基类 `DropDownButtonBase.paintEvent` 调它画右缘 10×10 箭头）。**只影响标题栏「文件」「编辑」两个按钮**，`RoundMenu` 菜单项自己的箭头不动。冒烟 9/9（含 `grab()` 触发 `paintEvent` 验证覆写被调用）。
- **工具栏布局**：`Workbench` 左列改为 `canvas_row = [tool_bar(44px 竖排, #252a33 圆角) + canvas]`，位于导航栏右侧、画布左侧（视觉顺序：导航｜工具栏｜画布）。先内置一个按钮 `btn_move`（`TransparentToggleToolButton` + `FluentIcon.MOVE`），toggle 语义。
- **关键设计决策**：
  - **移动 = 原地改 `l["bbox"]`**（bbox 即摆放坐标，img 是裁剪像素）——渲染/导出/PSD/AE/JSON 全链路自动正确，**零 `l2d_rig_core` 改动**。
  - **History 快照新增 `bboxes` 值记录**：原快照存对象引用，原地改 bbox 无法回退——这是对象引用快照方案的死角，**以后再加任何原地改图层属性的工具都要记得这点**；`push` 的「无变化不压栈」判断同步纳入 bboxes。
  - **默认工具是 pan 不是 move**：保持原有「左键拖支点」行为不破坏（`btn_move` 默认不选中）。这点曾错过：一开始默认 `checked=True`，会把支点拖拽整个禁掉，属于行为回归。
  - **拖动语义（PS Move 工具）**：按下命中最上可见层（`_layers_ref` 按图层列表序，前=叠放顶）→ 立即选中该层（同步列表）→ 按住期间从按下点累计偏移（避免逐帧增量误差）；中键/空格平移在任何模式下保留。
  - **canvas 不直接碰 layers 结构**：通过 `move_grabbed` / `move_dragged` / `move_released` 三信号回 `Workbench`，`redraw` 时 `set_layers` 同步命中数据 `[(name, bbox, visible)]`。
- **顺带修的潜伏 bug**：菜单改版时 `em.aboutToHide.connect(...(exp))` 残留引用已删除的 `exp` 变量，`aboutToHide` 触发会 NameError（此前侥幸不炸是因为 `RoundMenu.close()` 不发该信号，看门狗路径才发）。已改 `edit`。
- **测试**：移动工具冒烟 10/10（默认 pan / 激活 move / 命中 / 平移 / 越界保宽高 / 撤销重做 / 列表同步）；回归脚本由 qa-runner 并行适配（comfy_route 的 V1 selftest 断言因 V1 退役改 SKIP；layer_menu 渲染阈值 +20→+40ms，因基线随机器负载漂移 25→56ms）。
- **打包**：本轮未重打包 Setup（等 qa 全绿后 Lead 统一提交打包）。

## 2026-11-10（下午）顶层菜单改版：文件/编辑双按钮

- **用户需求原文**：「顶层菜单按钮改名为'文件'，去掉导出按钮，将导出按钮内的功能合并到'文件'按钮中。在文件按钮旁边新增'编辑'按钮，将文件按钮中的撤销和重做功能挪到编辑按钮里」。
- **最终结构**：标题栏 = 折叠按钮 + 「文件」 + 「编辑」。
  - 「文件」菜单顺序：新建 → 打开工程 → 最近打开（子菜单）→ 导入 PSD → 拆分图片（SeeThrough）→ ─分隔─ → 保存 → 另存为 → ─分隔─ → 导出 PSD → 导出 AE 脚本 → 导出 JSON → 导出 MP4 → 导出 GIF。
  - 「编辑」菜单只有两项：撤销 Ctrl+Z → 重做 Ctrl+Y。
- **实现要点**（`l2d_rig_qt.py _build`）：原 `exp`（`ToggleDropDownButton`「导出」）删除，其 5 个 Action 直接 `addAction` 进 `m`（文件菜单）；撤销/重做两个 Action 从 `m` 移到新 `RoundMenu em` 并挂 `edit_btn`。对象名 `wb.exp_btn/exp_ref` → `wb.edit_btn/edit_ref`。
- **坑（必看）**：`_dropdowns` 看门狗列表要同步换成 `(menu, m), (edit, em)`——**漏掉这个的话编辑菜单不会自动收起**（光标移出 250ms 收起机制按这个列表管理）。`MainWindow` 标题栏 `insertWidget(2, wb.exp_btn)` 改 `wb.edit_btn`。
- **快捷键不变**：Ctrl+Z / Ctrl+Y 仍是 `QShortcut` 直接绑 `act_undo / act_redo`，与菜单位置无关。
- **测试**：冒烟 4 项全过（文件菜单内容 / 编辑菜单内容 / 标题栏控件序列 / 撤销+导出功能仍正常）；回归适配由 qa-runner 并行（`layer_menu_test` 中引用旧菜单结构的断言需按新结构改）。
- **打包**：本轮未重打包 Setup（纯 UI 改动，等 qa 回归全绿后 Lead 统一打包提交）。

## 2026-11-10（凌晨）应用内集成 ComfyUI 路线（A 卡一键拆图）

- **动机**：A 卡无 CUDA，进程内 nf4 引擎（bitsandbytes 专属）跑不了。新增 `comfy_decompose.py`，通过本机 ComfyUI 的 HTTP API 提交 See-through 插件工作流，A 卡用户应用内一键拆图，体验对齐 N 卡。
- **引擎自动选路** `l2d_rig_qt.py _engine_mode()`：有 CUDA→local（进程内 nf4，最快）；无 CUDA→comfy（`quant_mode=none` 即 bf16，`auto_download=True`）。环境变量 `MUPPET_ENGINE=local|comfy` 可强制（N 卡想跑全精度更高画质时用 comfy）；`COMFY_API` 可指定服务地址（默认试 `127.0.0.1` 的 8188/8000/8189）。
- **关键事实（别再搞错）**：插件 v0.2.2 的 `SeeThrough_SavePSD` 节点**不产出 PSD**，它写分层 PNG + `*_layers.json`，PSD 是插件前端 "Download PSD" 按钮在浏览器里用 ag-psd 合成的。我们要的正是 PNG+json，与 `load_layers` 契约一致，所以根本不需要 PSD 中间格式。安装器旧指引里"工作流末尾导出分层 PSD"那句是错的，已改。
- **收集方案（零目录依赖）**：`/view?filename=seethrough_psd_info.log&type=output` 拿到本次 json 名 → 再 `/view` 拿 json → 逐层 `/view` 取 PNG。好处是**不需要知道 ComfyUI 装在哪**，官方绿色版/Desktop/自装版通吃；上传用 `/upload/image`，同理不猜 input 目录。
- **归属双校验（踩坑）**：`/history` 拿不到 SavePSD 的 json 路径——实测本次成功 prompt 的 outputs 是空 `{}`（ComfyUI 只把注册了 ui 的图像类输出写进 history）。而插件写的 `output/seethrough_psd_info.log` 是"最后一次跑"的状态 → `comfy_decompose.collect()` 已加**归属双校验**：json 里的 `prefix` 必须等于本次前缀、`timestamp` 不得早于提交时刻（留 120s 余量），任一不符就放弃收集并提示"ComfyUI 可能被别的任务同时使用"，绝不静默导入别人的分层。实测三分支：正确前缀收 29 层 / 错前缀拒绝 / 未来 since 判陈旧拒绝，全对。
- **节点签名 ground truth（实测自本机 `custom_nodes/ComfyUI-See-through/nodes.py` v0.2.2，非网查）**：`QUANT_MODES=["none","nf4"]` 默认 none；`DEFAULT_LAYERDIFF_REPO=layerdifforg/seethroughv0.0.2_layerdiff3d`、`DEFAULT_DEPTH_REPO=layerdifforg/seethroughv0.0.1_marigold`（**注意深度模型默认 repo 是 layerdifforg 不是 24yearsold**）；nf4 版是 `24yearsold/seethroughv0.0.{1_marigold,2_layerdiff3d}_nf4`。`_resolve_model_path` 支持 "org/repo" 写法按 basename 回退到本地目录。
- **端到端实测数据（N 卡机器用 junction 复用应用已下好的 nf4 模型，零下载）**：推理 733s、产出 29 层 + 58 张 PNG（含 depth）、`load_layers` 读出 29 层 1024×1024、`build_rig` 得 11 个骨架节点、渲染非空 0.230。进度估算用的 700s 线性模型正好贴合。
- **零下载测试法（N 卡机器验证 comfy 链路用）**：`New-Item -ItemType Junction D:\ComfyUI\main\models\SeeThrough -> D:\work\puppet\muppet_studio\models\24yearsold`，插件即可复用应用已下好的 nf4 模型（它们是标准 diffusers 目录，含 model_index.json），不必下 12.5GB。ComfyUI 侧解析模型目录走 `folder_paths.get_folder_paths("SeeThrough")`。
- **体量事实**：SeeThrough 全精度模型 layerdiff3d 9.46GB + marigold 3.05GB = 12.5GB（是 nf4 5.31GB 的 2.4 倍），A 卡首跑由插件 `auto_download` 自动拉，可中断重跑续传。
- **顺带修的产品级 bug**：之前删"拆分图片"按钮后没留任何 UI 入口，导致应用**完全无法触发拆图（N 卡也受影响）**。已恢复为菜单「拆分图片（SeeThrough）」，并加 `#pct=` 前缀日志支持估算进度条（comfy 路线无中间进度可查，按 700s 线性估）。
- **打开工程/load_dir 兼容 ComfyUI 输出目录**：`find_meta()` 优先 `layers_meta.json`，否则取最新 `*_layers.json`，A 卡用户也可自己在 ComfyUI 跑工作流、再用「打开工程」直接选那个输出目录。
- **安装包侧决定**：保留「A 卡拆图支持」代下选项（ComfyUI 安装器 172MB + 插件 zip + 生成的 `A卡拆图指引.txt`），但**测试端不跑这条下载链路**（体积大、依赖外网镜像，用户也可自行下载，链接都在指引里）。GPU 自动选路线逻辑不变，N 卡用户流程零影响（Setup 49.28MB）。
- **事故记录（务必别再犯）：`COMFY_API` 被写成"优先"而不是"限定"**。测"ComfyUI 没开时该报错"这条分支，用 `COMFY_API=http://127.0.0.1:8` 指死端口，但 probe() 是 `[env] + [8188,8000,8189]` 依次试——死端口失败后**回退到本机真在跑的 8188**，于是本该失败的探测变成了真提交一个 quant=none 的拆图任务（GPU 100%、显存 7.8GB）。已改为：**设了 `COMFY_API` 就只连它，失败直接 None**（配置就该被尊重）。教训：测"服务不可用"分支时，绝不能让发现逻辑有回退余地；先单测 `probe()` 返回 None，才允许继续跑上层。
- **`/interrupt` 对 SeeThrough 节点无效**：插件的推理节点不在 interrupt checkpoint 上，连发 6 次 interrupt 任务照跑、队列照满。唯一止损手段是重启服务进程（记下原命令行 `D:\Python312\python.exe main.py --listen 0.0.0.0 --port 8188`、cwd `D:\ComfyUI\main`，kill 后按原样拉起，验证 `/system_stats` 与空队列即恢复）。
- **子代理三路交叉验证补出的事实**（zip 哈希 + 本机源码 + 实时 `/object_info`，与本机结论一致）：`QUANT_MODES=["none","nf4"]`；`use_lama` 是 **required** 不是 optional；`LoadImage` 的 API 输入**只有 `image`**（`upload` 是前端控件，已从图里删掉）；`auto_download` 落点是 **C 盘 `%USERPROFILE%\.cache\huggingface\hub`，不是 `ComfyUI\models`**（12.5GB 会吃掉 C 盘，指引已教用 `HF_HOME` 改盘、`HF_ENDPOINT=https://hf-mirror.com` 走镜像）；`use_lama=true` 还会经 torch.hub 额外下 `lama_large_512px.ckpt`，所以应用默认关；README 里 Marigold 写成 `24yearsold/…`（无 _nf4 后缀）不准确，以代码为准。
- **结构校验优先于跑推理**：拿 `/object_info` 逐节点比对"我们送的 key 是否都在 required/optional、required 是否有缺项"，比跑一次 13 分钟的推理更快也更硬（改一行图就能秒验）。已作为 comfy 路由单测的第 2 项固化。
- **qa-runner 独立验证**：`comfy_route_test.py` 42 项断言全绿（发现层/交叉校验/find_meta/引擎选路/worker 分流/无 CUDA 不拦截/py_compile），全程只发 GET，未碰 GPU 任务。
- **测试脚本自身两个缺陷已修**（都是我的锅，非产品问题）：
  1. `layer_menu_test.py` 不显式收尾 → Qt 在解释器退出阶段随机崩，退出码翻成 `0xC0000005`/`0xC0000409` 而断言其实全 PASS（qa 实测 4 次里 2 崩）。已加 `worker.stop()+w.close()+deleteLater()+processEvents()` 并 `sys.exit(0 if not fails else 1)`，让**退出码只反映断言结果**；连跑 3 次 rc 均为 0。
  2. 第 22 项渲染阈值 +15ms 贴线（高负载时 Δ 实测能到 16~20ms 误报 FAIL，降载后 Δ 9~15ms）。真回归量级远大于此，放宽到 +20ms；修完实测 Δ≈9-10ms 稳定通过。
  3. 口径提醒：该脚本 `ck()` 实际只有 **17 条**，标签编号跳到 23——"23 项"是最大标签不是条数，以后别按 23 计数。

## 2026-11-09（深夜4）AMD 卡支持 + 安装前 GPU 自动选路线

- **目标**：`"在安装前监测是 a 卡还是 n 卡,根据监测结果自动选择路线；改 a 卡代码影响 n 卡吗"`。
- **结论（先答用户）**：改 A 卡适配**不影响 N 卡**——三铁律：纯增量代码分支 + 运行时下载（不进 Setup 内嵌包）；GPU 检测只读 WMI 无副作用且异常回退 N 卡；双显卡**有 N 卡优先 N 卡**（本地引擎直接拆图），避免误下 172MB ComfyUI。Setup 实测仍 49.27MB，N 卡下载量不变。
- **`GpuVendor()`（installer.cs，CLI 钩子 `--gpu` 输出 `nvidia|amd|other|unknown | 名称`）**：只读 `Win32_VideoController` 的 Name/AdapterCompatibility，匹配 nvidia / amd|radeon|advanced micro；**双显卡有 N 卡 → 返回 nvidia**（不误勾 A 卡包）。此外留测试钩子 `MUPPET_FAKE_GPU=amd|nvidia|other`（签名内 return，仅测 A 卡 GUI 用）。
- **GUI 新增**：窗口 330→400px；显卡名标签 + `amdChk` 复选框。N 卡：复选框禁用+文案"当前为 N 卡可直接拆图"；A 卡：**自动勾选**+nf4 模型框置灰跳过（"A 卡不可用"）；其他/未知：默认不勾、提示按需勾选。
- **AMD 路线附件（`DownloadAmdExtras`，运行时下载到安装目录 `comfyui_setup\`）**：ComfyUI 官方安装器（`download.comfy.org/windows/nsis/x64`，实测 172.45MB，含 ROCm 支持，降级 dl.todesktop）+ See-through 插件（`ghfast.top` 镜像 master 分支 zip，实测 7.30MB）+ 生成的 `AMD_使用说明.txt`（Audit HIP SDK 只给官方链接不自动装；驱动/ROCm 依赖由 ComfyUI 首跑自拉）。E2E 实测两条路线 exit=0：N 路线无 comfyui_setup、A 路线 ComfyUI-Setup 172.45MB + 插件 7.30MB + 说明书 1195 字节。
- **新增通用断点续传下载 `DownloadToFile([mirrors], dest, minBytes, progress)`**：`.part` 断点+Range 续传，多镜像依次尝试，替代原先死板的单个 URL 下载。
- **显存/模型体量事实（实测，写进 CHANGELOG 勿再重查）**：`layerdifforg/seethroughv0.0.2_layerdiff3d` 全精度 **9.46GB(24 文件)**、`24yearsold/seethroughv0.0.1_marigold` **3.05GB(16 文件)**，合计 **12.5GB**（vs nf4 5.31GB）——A 卡路线体积是 nf4 的 2.4 倍。
- **拆图入口丢失 + 修复（关键回归）**：允许 local-only 后删了"拆分图片"按钮，当时没补 UI 入口→**应用完全无法触发拆图（N 卡也受影响）**。本轮修复：载入菜单加 `menu → 拆分图片（SeeThrough）`（`FluentIcon.ZOOM`），复连`_pick_image`；`start_decompose` 前加 `_cuda_available()`（惰性 cache `torch.cuda.is_available`，一次 import）拦截——无 CUDA（A 卡/核显）弹 A 卡引导 InfoBar 不启动 worker；有 CUDA 走原 `DecomposeWorker`。无 CUDA 拦截后编辑/删除/撤销/导出仍正常（PASS 5）。
- **测试**：`layer_menu_test.py` 第 22 项改中位数抗噪（本机 DSH/QQ 常态吃 CPU，单轮噪声达 20ms；实测干净 17 层 5 轮 25.4ms 极稳、加 2 层中位差仅 7.4ms<15ms，判定非回归）。全 23 项 ALL PASS。
- **待办**：维护者确认是否需要"应用内集成 ComfyUI 回退路径"（git 的 decompose.py 还在，但 workflow 须按 jtydhr88/ComfyUI-See-through 新插件重写；角色是 A 卡主路线而非 N 卡兜底）。

## 2026-11-09（深夜3）安装器"网络诊断"按钮

- 背景：用户问"下载时开着加速器怎么办，能否放刷新 IP 功能"。**程序无法自动刷新公网 IP**（路由器/光猫持有，本机无红拨权限；rasdial 仅 PPPoE 直连有效且需管理员），落地为**检测+指引+断点续传重试**三件套。
- `DiagnoseNetwork()`（installer.cs，CLI 钩子 `--diag`）：
  1. 虚拟网卡检测：描述含 tap/tun/leigod/biubiu/vpn/netease 或 **26.x 地址**（雷神 TUN 特征）→ 提示关加速器/加白名单；
  2. 镜像实测：Range 拉 1MB 计时，<0.5MB/s 报过慢并指引；
  3. **429 识别**：镜像限流时明确提示"红拨宽带/重启路由器刷新公网 IP，再点安装可断点续传"。
- GUI 按钮排改为 安装(90)/网络诊断(210)/退出(330)；下载失败弹窗也带同样指引。
- 实测首跑即抓到真问题：Famatech Radmin VPN 网卡在场 + hf-mirror 对本机 IP 429（高频探测触发）——两分支全部实战验证。

## 2026-11-09（深夜2）SAM 定案 mobile_sam + 占地盘算法 + 能力边界

- **权重选型**：vit_b 357MB 下载太慢（加速器干扰时 0.02MB/s）；改 **mobile_sam 38.8MB**（TinyViT，`build_sam_vit_t`），源 `https://hf-mirror.com/dhkim2810/MobileSAM/resolve/main/mobile_sam.pt`（26 秒下完）。已就位 `models\sam\mobile_sam.pt`，**计划直接塞进安装包**（不再走"勾选下载"）。新增运行时依赖 **timm**（tiny_vit_sam 需要，pip 已装 1.0.31）。
- **vendored HQ-SAM 改版三坑**（sam_subsplit.py `_load_sam` shim 已全修）：
  1. `predictor.py` 总给 encoder 传 `get_interm_embeds` 并解包二元组——TinyViT 不认该 kwarg，需包一层吸收；
  2. 包装时**必须捕获赋值前的 bound forward** 直接调，`_enc(x)` 会再进 `__call__`→`self.forward`（=包装本身）无限递归；
  3. vendored `TinyViT.forward` **本来就返回 `(features, interm)` 二元组**，包装原样透传，再包一层会让 decoder 收到 tuple 崩 `repeat_interleave`。
- **占地盘算法**（替换 IoU 去重）：SAM 掩码多粒度嵌套（整块包含部件），只去重会重叠（实测 topwear 覆盖 222%）。改为升序贪心：小掩码优先认领像素、大掩码拿剩余、散点并入最大块 → 子层互斥、并集≈原 alpha（实测重叠=0）。
- **能力边界（实测，别给用户过度承诺）**：back hair 5 块/topwear 6 块/face 3 块 OK（每层 ~1.5s GPU）；**front hair、eyewhite-l 拆不出**——93% 像素是单一主块+碎片，mobile_sam 无发绺语义（vit_b 同理）。UI 提示"未能拆出≥2有效块"如实反馈。
- 待办：把 mobile_sam.pt 打进安装包 zip（Setup 体积 12.85→~51MB）；安装器去掉 SAM 下载项。

## 2026-11-09（深夜）渲染预乘管线 + 别名根除 + 性能优化

- **预乘 alpha 管线**：`render_frame_rgba(..., premul=True)` 跳过出口除法直出预乘 RGBA，画布 `set_frame` 用 `Format_ARGB32_Premultiplied` 消费；GIF/导出仍走 straight（出口一次除法）。
  - 坑①：预乘累加必须带衰减 `C += src*a` 是错的，正确是 `C = C*(1-a) + src*a`（曾漏衰减致绿色不压暗）。
  - 坑②：`build_rig` 曾 `rig["_layers"] = layers` **直接别名**传入列表——对两者各 append 一次即产生重复引用（拆分/撤销连环错）。已改 `list(layers)` 拷贝；`_drop_add_layer` 同步改拷贝。凡见 `_layers"] = self.layers`（无 list()）即地雷。
- 画布绘制优化：棋盘格从逐格循环（~289 次 fillRect/帧）改 2x2 平铺 QBrush 一次 fill；缩小路径 FastTransformation（源本是 2x LOD，双线性无增益）。
- **机器噪声教训**：DSH 自身+QQ 常态吃 4 核，渲染计时波动 25→60ms。测试断言改**相对基线**（同场 load_dir 后对比，增量 <15ms），绝对阈值无意义。
- 回归资产：`D:\scripts\temp\layer_menu_test.py`（23 项：菜单结构/拆分/撤销重做/拖入/导出）、`zoom_edge_test.py`。

## 2026-11-09（晚）PS 布局 + 图层右键菜单 + 透明背景 + 再拆分 + 安装器双模式

**布局（l2d_rig_qt.py `_build`）**
- 改为 PS 风格两栏：左=画布整列（含播放条），右侧垂直 QSplitter：上=骨架节点表、下=图层列表；外层水平 splitter 比例 3:2，内层 280:320，均可拖。
- 「保存当前帧」按钮+方法已删（与 GIF 导出零耦合，ExportWorker 独立路径）。
- 「拆分图片」按钮已删；拆分能力仍在 DecomposeWorker/start_decompose，入口由 Lead 另行安排。

**图层右键菜单（`_layer_menu`）**
- 置顶 / 拆分此层（子菜单：基础拆分·连通域 / 智能拆分·SAM）/ 删除。
- 删除、拆分均可 Ctrl+Z 撤销。

**History 重构（关键）**
- 快照存**图层对象引用**（非名字），故删除/拆分可完整恢复；新增 `seed()` 载入后播基线。
- 不变式：undo_stack 栈顶==当前状态；undo=弹顶给 redo、应用新栈顶。push 前比较 id 列表防无变化压栈。
- apply 会恢复 layers/draw_order/_layers/node_layers/pivots 并 `rig.pop("_lite")`。

**透明背景**
- 引擎新增 `C.render_frame_rgba`（RGBA，背景 alpha=0）；`render_frame(..., bg=(0,0,0))` 保留为黑底合成兼容接口。
- 画布 `set_frame` 收 RGBA→ARGB32；`paintEvent` 图像区先铺 PS 棋盘格（#3a3f4a/#2c303a）再叠图。
- GIF 导出真透明：`_gif_frames` 255 色 FASTOCTREE + alpha<128→索引 255 + disposal=2。MP4 仍黑底（格式无透明）。
- 坑：`_blend_rgba` 必须 Porter-Duff 且 alpha 出口乘回 255——曾用 0-1 公式写进 0-255 通道，整帧 alpha=1 全黑。

**图层再拆分（模型不支持递归拆分，走启发式两级）**
- A `C.subsplit_layer(layer, min_area=400, dilate=3)`：alpha 连通域，子层名 `原-1/-2` 面积降序，<2 块返回 []。实测 SeeThrough 部件层多为单连通块→A 常返回 []，属正常。
- B `sam_subsplit.sam_subsplit_layer(layer, min_area=2000, max_parts=6)`：懒加载单例 SAM vit_b（顶层不 import torch），权重 `models\sam\sam_vit_b_01ec64.pth`（357MB，未在场 raise 中文提示）；amg 掩码∩alpha、IoU>0.9 去重。
- UI 接线 `_layer_subsplit` + `_apply_subsplit`（子层就地替换原层，保持列表位置）。
- 拖入图片=`_drop_add_layer` 新增图层（空工作台先建空 rig+seed 基线），不再触发拆分。

**安装器（dist\installer.cs → MuppetStudio-Setup.exe）**
- 双模式：更新（注册表 HKCU\Software\MuppetStudio\InstallPath + 常见位置探测旧装，校验标志文件，只覆盖程序文件，绝不动 models/ 与 seethrough_out/）/ 全新（选目录）。
- 更新时检测模型：缺则复选框启用「顺带下载」；下载前 `CheckLinkAvailable` 探测镜像（GET+Range 探针，不通弹窗告知、应用照常装）。
- CLI 测试钩子：`--detect / --update <dir> [--models] / --fresh <dir> [--models] / --probe / --probe-url <url>` + `MUPPET_SETUP_REPORT` 环境变量收报告。
- 守卫：拒绝盘根/Windows 本身及子树/System32/用户目录本身；覆盖写带 5 次重试（防杀软锁）；zip-slip 检查；Setup 在目标目录内则自复制到 temp 重启。
- 坑：.NET Framework 4.0 默认 TLS1.0，必须显式开 TLS1.2/1.3（纯 int 强转 SecurityProtocolType），否则镜像探测报 SecureChannelFailure。
- 坑：PowerShell here-string 里 `r'C:\'` 反斜杠贴引号会炸，写临时 .py 文件跑。

---

## 2026-11-09（下午）画布 PS 缩放 + 导航默认隐藏

- 画布 PS 式缩放：fit/manual、Ctrl+0/1/±、Ctrl+滚轮锚点缩放、空格/中键平移、左下倍率角标；`zoom_edge_test.py` 30 项。
- 导航栏默认隐藏，标题栏按钮唤出 140px（`setCollapsible(False)`+双层 setFixedWidth 钉宽；qfluentwidgets panel eventFilter 会自动 expand 到 322px 是根因）。
- 坑：offscreen 下 itemWidget 宽 312≠面板 140，文字有裁切风险，真实机器需肉眼确认或把宽度约束下推到绘制项。

## 2026-11-09（上午）打开工程/最近打开 + 原生 exe 启动器 + 安装包

- 菜单：打开工程（选目录）、最近打开（recent_projects.json，去重置顶上限 5，menu_opened 懒重建）。
- 启动器为 C# 原生 exe（launcher.ini 配 python/script，CreateNoWindow，失败弹框），bat/vbs 全删。
- 安装包：内嵌 zip+manifest，hf-mirror/HF 双镜像 Range 断点续传+大小校验；卸载器三层安全校验（标志+ini 内容+路径黑名单）selftest 18 PASS。

## 2026-11-08 前后 V2 主体成型

- SeeThrough 本地引擎（vendored `see-through/` + nf4 模型 `models/24yearsold/`）：铁律——加载后必须 `.to("cpu")+empty_cache`（bitsandbytes nf4 参数 from_pretrained 即落 GPU，4.8GB 常驻触发 WDDM 分页，症状 util 100% 功耗 31W）。全流程 774s。ComfyUI HTTP 为回退。
- 骨架引擎 `l2d_rig_core.py`：CA_TAG/NODE_OF_TAG/depth_for_name、build_rig、draw_order（远→近，列表顶=最前）、pivot 三模式、`_affine` 支持非均匀 sc_y；眨眼=eye+lid 底锚纵向压扁（`_blink_s` 周期 4.6s），brow 独立静止。
- 渲染性能 689ms→20ms：bbox 裁剪 uint8 RGBA + 子矩形 warp + `_lite_rig` 半分辨率 LOD 缓存（结构变更必须 pop _lite）；纯平移快速路径。
- 坑：cv2.warpAffine 裁剪源 M2=T(-r)@M@T(x0,y0)；cv2.transform 点集必须 (N,1,2) 否则整帧全黑。
- PSD 导入自动排序（语义深度表 TAG_DEPTH + tight-save + 空层剔除）；拖图即拆；导航进度百分比。
- blink 节点拆分（eye/lid/brow 三类）、eye 不再连眉缩放消失。
- GitHub: https://github.com/hajimi-114514-manbo/12d （models/ gitignore）。

## V1（l2d_rig，冻结）

- tkinter 骨架工作室，`selftest.py` 31 PASS 回归基线。任何 V2 改动不得触碰 V1 文件。

---

## 测试约定

- 不涉拆图的验证一律用 `示例工程\`（17 层+layers_meta.json），`Q.save_recent` 打桩防污染 recent_projects.json。
- offscreen 跑 Qt：`QT_QPA_PLATFORM=offscreen`，鼠标用 sendEvent press+release，`_cursor_pos()` 注入口。
- 回归三件套：zoom_edge_test(30) / V1 selftest(31) / Uninstaller selftest(18)。

## 2026-11-10（09:55） V1（骨架工作室 v1.0）退役归档 + 安装器迁入仓库

- **V1 退役**：D:\work\puppet\l2d_rig\（13 个文件，~700KB：l2d_rig_studio.py 主程序、旧 decompose.py、selftest.py、骨架工作室.exe、README_骨架工作室.md 等）本地目录已删除。删除前**先归档进本仓库 legacy/v1/ 并推送 GitHub**——用户原以为"上传到 GitHub 后"，实测仓库里只有 V2，先补归档才删，避免永久丢失。
- **安全性核查（删前做过）**：V2 引擎模型目录 seethrough_local.py MODELS_DIR **优先用自带 models\**（sam 38.8MB + nf4 5.3GB 都在 V2），../l2d_rig/models 回退只在自带目录缺失时触发——而 V1 的 models 目录早已不存在，回退本就是死代码。删除不影响任何功能。laowu_icon.ico/png V2 有自己的副本。grep 全库确认无 D:\work\puppet\l2d_rig 绝对路径引用。
- **注意**：qa 回归三件套里的"V1 selftest（31 项）"跑的是 l2d_rig\selftest.py，V1 删除后该项**永久不可再跑**（代码已归档在 legacy/v1/，需要时可从仓库恢复）。回归改为两项：layer_menu_test + Uninstaller selftest。
- **安装器源码迁入仓库**（原来只在本机 D:\work\puppet\dist，无版本控制，仓库恢复后装不出安装包）：dist\installer.cs（51KB，GPU 检测/AMD 下载/断点续传/指引）+ dist\重新打包.bat 移入 muppet_studio\dist\，与既有 Uninstaller.cs 同一约定；旧 D:\work\puppet\dist 已删除。Setup exe 原计划也提交进仓库，实测直连 GitHub 上传 49MB blob 两次被掐（12 分钟 0 进展 / 卡死 6%），小提交秒过——已从 git 摘出（gitignore），改为走 GitHub Release 资产分发；创建 Release 需要的 token 因凭据失效暂缓，可浏览器拖拽上传（Steam++ 加速下最简单）。
- **重打包.bat 两个坑（记牢）**：
  1. **.bat 必须纯 ASCII 注释**：cmd 按 ANSI(GBK) 读 .bat，UTF-8 中文注释会被误解析成命令（'uppetStudio-Setup.exe（exe' is not recognized...），原 bat 全英文注释所以从没出过问题；
  2. **不能用相对路径 ..\* 打包**：7z/cmd 会把它解析到 D:\ 根（去扫 Config.Msi/pnpm-store/.BIN），必须用 %~dp0 拼绝对路径 %APP%\*。
- **7z 排除清单新增 -xr!dist -xr!legacy**：dist 防止 49MB exe 被打进 zip（Setup 自包含变 ~100MB），legacy 防止退役代码随包分发。两者都实测生效（49.89MB → 49.29MB）。
