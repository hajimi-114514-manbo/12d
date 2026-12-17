# -*- coding: utf-8 -*-
"""P0-2 门禁：preview.* 的人物必须是**真立绘**，不能是灰剪影。

## 这个测试守的是什么

用户报：所有 `preview.frame` 输出里背景正常、**人物全是纯灰剪影**。

后果比"图难看"严重得多：r9 文档把「让 Agent 能看见画面」列为三大能力之首，
而剪影等于看不见 —— 表情选得对不对、soho/smile01 那种「叉腰笑」有没有做
出来、放大后糊不糊，Agent 永远判断不了。而且它**不报错**：画面里有人形
（alpha 覆盖 15% 左右），所以最容易被当成"渲染成功"。

## 根因（一句话）

`PuppetSource.__init__` 在**构造那一刻**就定盘（video_source.py:554~620）：
有预渲染或泵开着 -> 真立绘（is_static=False）；都没有 -> 画一张
`_silhouette_card()` 灰剪影当 _atlas。而 `SourceManager` 按路径**永久缓存**。
`wb._sources` 是工作台启动时建的，那会儿啥都没备 -> 躺着全是剪影对象，
之后再把泵开起来也没用。

所以修法的关键不是"加个 animate 开关"，而是**顺序**：先备预渲染/泵，
再用**新开的** SourceManager 取值。见 `video_export.l2d_begin/l2d_session`。

## 三条硬断言

① animate=True 的人物区域**有纹理**（lap_mean 显著高于剪影），不是纯色图形
② animate=False 仍能工作（且是**真立绘的定格图**，不是剪影）
③ 两者**背景**基本一致（证明修人物没改坏背景）

外加：返回体必须带 render_mode（让 Agent 知道本次看到的是真立绘还是兜底）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import preview_vision as PV
    import video_export as VE
    import video_workbench as VW
    import remote_control as RC
    import l2d_prefetch as LP
    import l2d_pump as LPM
    import numpy as np
    import cv2

    # ---------------- 造一个**真的** puppet 工程 ----------------
    #
    # 为什么要真模型：剪影 bug 只在 puppet 源上出现（图片源永远正常），
    # 所以假素材（画几个方块）测不出来 —— 它会"通过"得毫无意义。
    # 这里用素材库里真实存在的 Live2D 模型目录；找不到就跳过并**明确说
    # 明原因**（不静默 PASS，否则 CI 上等于没测）。
    tmp = os.path.join(os.environ.get("TEMP", "."), "_p0_2_gate")
    os.makedirs(tmp, exist_ok=True)
    import video_source as VS

    model = VS._resolve_asset_path(
        "figure/anon/school_winter-2023")
    if not model or not os.path.isdir(model):
        print("!! 找不到真实立绘模型（figure/anon/school_winter-2023）")
        print("!! 本门禁依赖真模型才能区分'剪影'与'真立绘'，跳过断言。")
        return 2

    bg_path = os.path.join(tmp, "bg.png")
    a = np.zeros((360, 640, 3), np.uint8)
    a[:, :] = (40, 60, 90)
    cv2.imwrite(bg_path, a)

    def mkproj(V):
        return {
            "width": 640, "height": 360, "fps": 30.0,
            "tracks": [
                {"id": "bg", "kind": "video", "name": "BG",
                 "hidden": False, "locked": False, "clips": [{
                     "id": "bg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                     "source": {"kind": "image", "path": bg_path,
                                "w": 640, "h": 360},
                     "layout": dict(V.default_layout(), cover=True)}]},
                {"id": "fg", "kind": "video", "name": "FIG-爱音",
                 "hidden": False, "locked": False, "clips": [{
                     "id": "f1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                     "source": {"kind": "puppet", "path": model},
                     "motion": "anon/nf01", "expression": "anon/default",
                     "layout": {"x": 0.5, "y": 0.6, "scale": 0.8,
                                "rot": 0.0}}]},
                {"id": "a1", "kind": "audio", "name": "音频轨 1",
                 "hidden": False, "locked": False, "clips": []},
            ],
            "dialogue": [], "effects": [],
        }

    import video_model as V
    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj = mkproj(V)
    wb._cur_aid = None
    wb._seed_history()
    wb._t = 2.0
    app.processEvents()

    W, H, T = 640, 360, 2.0
    proj = wb.proj

    def bare_frame(t):
        """同 t、隐藏 FIG 轨 -> 只有背景。用它圈出人物像素。"""
        import copy
        p = copy.copy(proj)
        p["width"], p["height"] = W, H
        p["tracks"] = [dict(tr, hidden=True)
                       if str(tr.get("name") or "").startswith("FIG") else tr
                       for tr in (p.get("tracks") or [])]
        return VE.compose_frame(p, float(t), wb._sources.get,
                                canvas=np.zeros((H, W, 3), np.uint8),
                                aid=None, subtitle=False)

    def fig_metrics(arr, bare):
        """人物区域指标。lap_mean = 该区域 |Laplacian| 均值（纹理能量）。

        为什么用纹理而不是"三通道差值"：剪影占位卡的填充色是
        (212,215,220)，通道极差只有 8 —— 用「差值<3」这种阈值**抓不住它**。
        但它内部是纯色几何填充、没有五官发丝，梯度接近 0；真立绘有成片的
        高频细节。实测 8话：改前 lap_mean=31.6，改后 58.9（+87%）。
        """
        m = np.abs(arr.astype(np.int16) - bare.astype(np.int16)).max(2) > 6
        n = int(m.sum())
        if n == 0:
            return {"fg_px": 0, "lap_mean": 0.0, "n_colors": 0}
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3))[m]
        px = arr.astype(np.int16)[m]
        q = (px // 8)
        return {
            "fg_px": n,
            "lap_mean": float(lap.mean()),
            "n_colors": int(len(np.unique(q[:, 0] * 1024 + q[:, 1] * 32
                                        + q[:, 2]))),
        }

    def render(t, animate):
        """用 PV 的会话机制渲染一帧（返回 arr + 会话证书）。"""
        with PV.open_session(wb, proj, W, H, animate=animate) as sess:
            arr, err = PV._render(wb, proj, t, W, H, subtitle=True,
                                  session=sess)
            mode, mode_text = PV.render_mode_of(sess)
            cert = dict(sess.get("cert") or {})
            src = sess["sm"].get({"kind": "puppet", "path": model})
            branch = {
                "is_static": getattr(src, "is_static", None),
                "placeholder": getattr(src, "placeholder", None),
                "_atlas": getattr(src, "_atlas", None) is not None,
            }
        return arr, err, mode, mode_text, cert, branch

    print("=" * 78)
    print("① ★ animate=True：人物必须是真立绘（不是灰剪影）")
    print("=" * 78)
    # 先清成"改前"状态（无预渲染、无泵），确保下面测的是修复本身
    LP.prefetch().clear()
    with __import__("contextlib").suppress(Exception):
        LPM.pump().configure(False)
        LPM.pump().stop()
    wb._sources.close_all()

    arr_a, err_a, mode_a, text_a, cert_a, br_a = render(T, True)
    print("  render_mode=%r  %s" % (mode_a, text_a))
    print("  cert=%r" % ({k: cert_a.get(k) for k in
                          ("animate", "owned", "prefetch", "want")},))
    print("  PuppetSource 分支=%r" % (br_a,))
    check("animate=True 渲染成功", arr_a is not None, err_a[:60])
    check("★ render_mode == 'animated'", mode_a == "animated", repr(mode_a))
    check("★ PuppetSource 不是剪影分支（placeholder 为空）",
          br_a.get("placeholder") == "", repr(br_a.get("placeholder")))
    check("★ is_static == False（逐帧可变的真立绘）",
          br_a.get("is_static") is False, repr(br_a.get("is_static")))
    check("没有 _atlas 剪影图", br_a.get("_atlas") is False)

    bare = bare_frame(T)
    ma = fig_metrics(arr_a, bare)
    print("  人物区域: fg=%d  lap_mean=%.2f  n_colors=%d"
          % (ma["fg_px"], ma["lap_mean"], ma["n_colors"]))
    check("人物区域有足够像素可判定", ma["fg_px"] > 2000, "%d" % ma["fg_px"])
    # 剪影卡是纯色几何填充：实测 lap_mean≈20~38；真立绘 ≈53~67。
    # 阈值取 45（两端留足余量），不卡死具体数值。
    check("★ 人物区域有纹理（lap_mean > 45，非纯色剪影）",
          ma["lap_mean"] > 45.0, "%.2f" % ma["lap_mean"])
    check("★ 人物区域颜色足够丰富（n_colors > 300）",
          ma["n_colors"] > 300, "%d" % ma["n_colors"])

    print()
    print("=" * 78)
    print("② animate=False 仍能工作（定格：真立绘但不逐帧动）")
    print("=" * 78)
    arr_b, err_b, mode_b, text_b, cert_b, br_b = render(T, False)
    print("  render_mode=%r  %s" % (mode_b, text_b))
    check("animate=False 渲染成功", arr_b is not None, err_b[:60])
    check("★ render_mode == 'static'", mode_b == "static", repr(mode_b))
    check("返回体说明走向了定格", "定格" in text_b or "静态" in text_b,
          text_b[:50])
    mb = fig_metrics(arr_b, bare)
    print("  人物区域: fg=%d  lap_mean=%.2f  n_colors=%d"
          % (mb["fg_px"], mb["lap_mean"], mb["n_colors"]))
    check("★ 静态路径也是真立绘（不是剪影）",
          mb["lap_mean"] > 45.0, "%.2f" % mb["lap_mean"])

    print()
    print("=" * 78)
    print("③ ★ 背景一致性：animated vs static 的非人物像素应基本一致")
    print("=" * 78)
    mA = np.abs(arr_a.astype(np.int16) - bare.astype(np.int16)).max(2) > 6
    mB = np.abs(arr_b.astype(np.int16) - bare.astype(np.int16)).max(2) > 6
    bg = ~(mA | mB)
    d = np.abs(arr_a.astype(np.int16) - arr_b.astype(np.int16)).max(2)
    bg_mean = float(d[bg].mean())
    bg_max = int(d[bg].max())
    print("  背景像素 %d  平均差 %.4f  最大差 %d"
          % (int(bg.sum()), bg_mean, bg_max))
    check("背景像素占比合理（>20%）",
          float(bg.mean()) > 0.2, "%.3f" % float(bg.mean()))
    check("★ 背景平均差 < 2（没把背景改坏）", bg_mean < 2.0,
          "%.4f" % bg_mean)
    check("★ 背景最大差 < 40（无结构性改动）", bg_max < 40, "%d" % bg_max)

    print()
    print("=" * 78)
    print("④ 返回值契约：render_mode / animate / hint")
    print("=" * 78)

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    ok, msg, d1 = run("preview.frame", {"t": T, "width": 640})
    d1 = d1 or {}
    print("  preview.frame msg: %s" % msg)
    check("preview.frame 成功", ok is True, msg[:60])
    check("★ 默认走 animated（animate 默认 True）",
          d1.get("render_mode") == "animated", repr(d1.get("render_mode")))
    check("带 render_mode_text", bool(d1.get("render_mode_text")),
          repr(d1.get("render_mode_text")))
    check("带 animate 字段", d1.get("animate") is True,
          repr(d1.get("animate")))
    check("animated 时 lip_ready=True", d1.get("lip_ready") is True)
    check("★ 文件真的存在", os.path.isfile(d1.get("image_path") or ""))
    check("viewable=True（调用方据此知道这是图）",
          d1.get("viewable") is True)
    check("仍有结构化分析", bool((d1.get("analysis") or {}).get("mean")
                            is not None))

    # animate=False 显式传
    ok2, msg2, d2 = run("preview.frame",
                        {"t": T, "width": 640, "animate": False})
    d2 = d2 or {}
    print("  animate=False msg: %s" % msg2)
    check("★ 显式 animate=False 生效",
          d2.get("render_mode") == "static", repr(d2.get("render_mode")))
    check("static 时 lip_ready=False", d2.get("lip_ready") is False)
    check("static 的 hint 会提醒不是动画",
          "static" in str(d2.get("hint")), repr(d2.get("hint"))[:80])

    print()
    print("=" * 78)
    print("⑤ preview.compare / preview.range 也带 render_mode + 走动画")
    print("=" * 78)
    okc, msgc, dc = run("preview.compare", {"t1": T, "t2": T + 0.5,
                                           "width": 640})
    dc = dc or {}
    print("  compare: %s" % msgc)
    check("compare 成功", okc is True, msgc[:60])
    check("★ compare 带 render_mode", "render_mode" in dc,
          repr(dc.get("render_mode")))
    check("★ compare 默认 animated", dc.get("render_mode") == "animated",
          repr(dc.get("render_mode")))
    check("compare 的 before_info 也标了模式",
          (dc.get("before_info") or {}).get("render_mode") == "animated",
          repr(dc.get("before_info")))

    okr, msgr, dr = run("preview.range", {"from_sec": 1.0, "to_sec": 4.0,
                                          "samples": 4, "width": 320})
    dr = dr or {}
    print("  range: %s" % msgr)
    check("range 成功", okr is True, msgr[:60])
    check("★ range 带 render_mode", "render_mode" in dr,
          repr(dr.get("render_mode")))
    check("★ range 默认 animated", dr.get("render_mode") == "animated",
          repr(dr.get("render_mode")))
    check("range 有 frames", len(dr.get("frames") or []) == 4,
          "%d" % len(dr.get("frames") or []))
    # range 的多帧共用**一个**会话：预渲染/起泵只付一次成本
    check("range 的 4 帧里没有渲染失败",
          all("error" not in f for f in (dr.get("frames") or [])))

    print()
    print("=" * 78)
    print("⑥ 泵归属：借用别人的泵时不许 configure/stop（别打断正在跑的导出）")
    print("=" * 78)
    pm = LPM.pump()
    with __import__("contextlib").suppress(Exception):
        pm.configure(True, 30.0, 1)
        pm._active = True          # 模拟"导出正在进行"
    try:
        cert = VE.l2d_begin(proj, fps=30.0, workers=1, animate=True)
        print("  借用态 cert: animate=%r owned=%r"
              % (cert.get("animate"), cert.get("owned")))
        check("★ 泵已在跑时 owned=False（只说借用）",
              cert.get("owned") is False, repr(cert.get("owned")))
        check("★ 泵已在跑时仍报 animate=True（画面确实是动画的）",
              cert.get("animate") is True, repr(cert.get("animate")))
        r = VE.l2d_end(cert)
        check("★ l2d_end 不会停别人的泵",
              r.get("stopped") is False and pm._active is True,
              repr(r.get("stopped")))
    finally:
        with __import__("contextlib").suppress(Exception):
            pm._active = False
            pm.stop()
            pm.configure(False)

    print()
    print("=" * 78)
    print("⑦ 边界：无立绘工程不炸、静态模式不依赖残留状态")
    print("=" * 78)
    with __import__("contextlib").suppress(Exception):
        pm.configure(True, 30.0, 1)
    # 工程里没有 puppet clip -> cert.want == 0，不该报错也不该乱提示
    p2 = cl = dict(proj)
    cl["tracks"] = [t for t in proj["tracks"]
                    if not str(t.get("name") or "").startswith("FIG")]
    cert2 = VE.l2d_begin(cl, animate=True)
    print("  无立绘: want=%r prefetch=%r animate=%r"
          % (cert2.get("want"), cert2.get("prefetch"),
             cert2.get("animate")))
    check("无立绘工程 want=0 且不抛异常", cert2.get("want") == 0,
          repr(cert2.get("want")))
    with __import__("contextlib").suppress(Exception):
        VE.l2d_end(cert2)
    # animate=False 必须显式把全局 enabled 收回去
    with __import__("contextlib").suppress(Exception):
        pm.configure(True, 30.0, 1)
    cert3 = VE.l2d_begin(proj, animate=False)
    check("★ animate=False 会收回残留的 enabled",
          bool(pm.enabled) is False, repr(pm.enabled))
    with __import__("contextlib").suppress(Exception):
        pm.stop()

    print()
    if FAILS:
        print("失败 %d 项:" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
