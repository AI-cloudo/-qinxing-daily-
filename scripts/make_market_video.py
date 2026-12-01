# -*- coding: utf-8 -*-
"""禽类行情动态视频渲染管线（飞鸿品农式研究报告排版）
数据: qinxing-daily data.json -> 动态折线动画 -> edge-tts 旁白 -> ffmpeg 合成竖屏 mp4
用法: python3 make_market_video.py            # 全片
      PREVIEW=1 python3 make_market_video.py  # 只渲染前一半（预览）
"""
import asyncio, json, math, os, random, re, subprocess, sys, time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch
import numpy as np
import imageio_ffmpeg

# 路径全部支持环境变量注入：本地默认值=历史行为，云端（GitHub Actions）用 QX_ROOT/QX_DATA_REL/QX_FONT_PATH 覆盖
ROOT = os.environ.get("QX_ROOT", "/Users/yitouxiaomaolv/WorkBuddy/2026-09-07-14-45-36")
DATA_PATH = os.path.join(ROOT, os.environ.get("QX_DATA_REL", "data/qx_data.json"))
OUT_DIR = os.path.join(ROOT, "videos", "_build")
FPS = 24
W, H = 1080, 1920
VOICE = "zh-CN-YunxiNeural"

os.makedirs(OUT_DIR, exist_ok=True)
FF = imageio_ffmpeg.get_ffmpeg_exe()

FONT_FILE = os.environ.get("QX_FONT_PATH", "/Library/Fonts/Arial Unicode.ttf")
FP = font_manager.FontProperties(fname=FONT_FILE)
FP_B = font_manager.FontProperties(fname=FONT_FILE, weight="bold")

# ---- 研究报告配色：纸白底 + 墨黑 + 一个主色 ----
PAPER = "#FBFAF7"
INK   = "#1D1D1B"
SUB   = "#8F8C85"
ACCENT= "#B5442F"   # 深朱红（报告红）
RED, GREEN, GRAY = "#C03A2B", "#2E7D5B", "#8F8C85"
LINE  = "#E4E1DA"

LOGO_IMG = os.path.join(ROOT, "assets", "logo.png")
LOGO_PIC = None
BG_IMG = os.path.join(ROOT, "assets", "bg_farm.png")   # 水彩田园背景图（报告风淡底）
BG_PIC = None
BG_OVERLAY = 0.84   # 白遮罩强度：越大背景越淡

data = json.load(open(DATA_PATH))
META = data["meta"]
CARDS = {c["name"]: c for c in data["trend_cards"]}

def ease(t):
    return 0 if t <= 0 else 1 if t >= 1 else 3*t*t - 2*t*t*t

PUNCT = "，。、；：？！）】》"
def wrap(s, n=17):
    lines, cur = [], ""
    for ch in s:
        cur += ch
        if len(cur) >= n:
            lines.append(cur); cur = ""
    if cur: lines.append(cur)
    # 行首标点上移到上一行
    for i in range(1, len(lines)):
        while lines[i] and lines[i][0] in PUNCT:
            lines[i-1] += lines[i][0]
            lines[i] = lines[i][1:]
    return [ln for ln in lines if ln]

# ---------- 旁白与场景（按当日数据自动生成） ----------
def price_cn(p):
    u = "零一二三四五六七八九"
    s = f"{p:.2f}"
    whole, frac = s.split(".")
    n = int(whole)
    if n >= 10:
        t, o = divmod(n, 10)
        y = (("一" if t == 1 else u[t]) + "十" + (u[o] if o else "")) + "块"
    else:
        y = u[n] + "块"
    j, f = int(frac[0]), int(frac[1])
    if j == 0 and f == 0:
        return y + "整"
    if j == 0:
        return y + "零" + u[f]
    return y + u[j] + "毛" + (u[f] if f else "")

def fen_str(d):
    u = "零一二三四五六七八九"
    cents = round(abs(d) * 100)
    if cents <= 0:
        return "不到一分"
    if cents < 10:
        return u[cents] + "分"
    j, f = divmod(cents, 10)
    s = u[j] + "毛"
    return s + (u[f] if f else "")

def caliber(ser):
    nm = ser.get("name", "均价")
    if "棚前" in nm: return "棚前价"
    if "出场" in nm: return "出场价"
    return "均价"

def trend_of(vals):
    first, last = vals[0], vals[-1]
    diff = last - first
    if abs(diff) < 0.015:
        return diff, GRAY, "走平", "—", "最近十天基本走平", "行情稳，该卖就卖，不用等。"
    if diff > 0:
        big = diff >= 0.06
        return diff, RED, "小幅上涨" if not big else "持续上涨", "▲", f"最近十天累计涨了{fen_str(diff)}", \
            "涨得温和，采购不用追高。" if not big else "涨得有点急，采购分批拿货，别一次压满。"
    big = -diff >= 0.06
    return diff, GREEN, "小幅回落" if not big else "回落明显", "▼", f"最近十天累计跌了{fen_str(diff)}", \
        "手里有货的别急着甩，但也别赌反弹。"

def pick_hook(stats, date_iso):
    """每日随机钩子：通用钩子 + 按当日行情现编的数据钩子（按日期定种子，同一天不变）"""
    rng = random.Random(date_iso)
    biggest = max(stats, key=lambda s: abs(s["diff"]))
    dyn = []
    if biggest["diff"] > 0.015:
        dyn.append(f"{biggest['name']}在涨，追不追？")
        dyn.append(f"{biggest['name']}涨了，等不等？")
    elif biggest["diff"] < -0.015:
        dyn.append(f"{biggest['name']}在跌，接不接？")
        dyn.append(f"{biggest['name']}跌了，要不要等？")
    static = ["今天，该不该出手？",
              "手里有货，今天卖不卖？",
              "明天会不会更便宜？",
              "现在补货，是赚是亏？",
              "这波行情，怎么看？"]
    return rng.choice(static + dyn)

def build_scenes():
    m = re.match(r"\d{4}-(\d{2})-(\d{2})", META["date_iso"])
    cn_date = f"{int(m.group(1))}月{int(m.group(2))}号"
    scenes = [dict(kind="title", text=f"{cn_date}，全国禽类行情，一次给你说清楚。")]
    stats = []
    for c in data["trend_cards"]:
        ser = c["chart"]["series"][0]
        vals = ser["values"]
        diff, dcolor, dtxt, dmark, trend, advice = trend_of(vals)
        price = float(c["price"])
        lo, hi = min(vals), max(vals)
        span = hi - lo
        if span < 0.02:
            rng = "十日价格基本贴着走，没有大波动。"
        else:
            ratio = (price - lo) / span
            if ratio >= 0.8:   pos = "贴着区间最高走"
            elif ratio >= 0.6: pos = "站在区间中上部"
            elif ratio > 0.4:  pos = "落在区间中位"
            elif ratio > 0.2:  pos = "落在区间中下部"
            else:              pos = "贴着区间最低走"
            rng = f"十日最低{price_cn(lo)}、最高{price_cn(hi)}，现在{pos}。"
        text = f"{c['name']}，{caliber(ser)}{price_cn(price)}，{trend}。{rng}{advice}"
        scenes.append(dict(kind="chart", card=c["name"], text=text,
                           dir_color=dcolor, dir_txt=dtxt, dir_mark=dmark))
        stats.append(dict(name=c["name"], diff=diff, dtxt=dtxt,
                          dcolor=dcolor, dmark=dmark, price=price))
    scenes.append(build_summary(stats))
    scenes.append(dict(kind="outro", text=(
        "每天一条，行情速览。深度判断和买卖门道，点关注进主页。"
        "行情仅供参考，不构成交易依据。")))
    total = len(scenes)
    for i, sc in enumerate(scenes):
        sc["page"], sc["pages"] = i + 1, total
    # 封面帧：放在最前，无旁白、不编页码（抖音默认取第一帧当封面）
    cover = dict(kind="cover",
                 date_cn=META["date_cn"],
                 date_iso=META["date_iso"].replace("-", " / "),
                 hook=pick_hook(stats, META["date_iso"]),
                 items=[(s["name"], f"{s['price']:.2f}", s["dtxt"], s["dmark"], s["dcolor"])
                        for s in stats])
    return [cover] + scenes

def build_summary(stats):
    """横向综合判断：涨跌家数 + 动静最大品类 + 采购策略"""
    ups   = [s for s in stats if s["diff"] > 0.015]
    downs = [s for s in stats if s["diff"] < -0.015]
    flats = [s for s in stats if abs(s["diff"]) <= 0.015]
    biggest = max(stats, key=lambda s: abs(s["diff"]))
    if ups and downs:
        tone = f"整体分化明显：{len(ups)}涨、{len(downs)}跌"
        if flats: tone += f"、{len(flats)}平"
        tone += "。"
    elif not ups and not downs:
        tone = "四个品类集体走平，市场进入观望。"
    elif ups and not downs:
        tone = f"方向一致向上：{len(ups)}个品类在涨。"
    else:
        tone = f"方向一致向下：{len(downs)}个品类在跌。"
    direction = "涨" if biggest["diff"] > 0 else ("跌" if biggest["diff"] < 0 else "横")
    headline = tone + (f"动静最大的是{biggest['name']}，十日{direction}了{fen_str(biggest['diff'])}。"
                       if direction != "横" else "各品类都按兵不动。")
    if len(ups) > len(downs):
        advice2 = "上游整体偏强，冻品端成本要抬。该锁的货分批锁，别等回调等了个寂寞。"
    elif len(downs) > len(ups):
        advice2 = "上游整体偏弱，短期还有下探空间。采购不用急，按需补货，把账期握在自己手里。"
    elif downs:
        advice2 = "涨跌互现，按品类分开操作：涨的别追，跌的别赌底，稳住库存节奏。"
    else:
        advice2 = "行情平静，正是盘点库存、梳理供应商的好时候。"
    return dict(kind="summary", stats=stats, headline=headline, advice2=advice2,
                text=headline + advice2)

SCENES = build_scenes()
PREVIEW = os.environ.get("PREVIEW") == "1"

# ---------- TTS ----------
async def tts_one(text, path):
    import edge_tts
    c = edge_tts.Communicate(text, VOICE, rate="+8%")
    await c.save(path)

def audio_dur(path):
    r = subprocess.run([FF, "-i", path], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", r.stderr)
    if not m: return 5.0
    h, mn, s = m.groups()
    return int(h)*3600 + int(mn)*60 + float(s)

def prepare_scenes(scenes):
    for i, sc in enumerate(scenes):
        mp3 = os.path.join(OUT_DIR, f"s{i}.mp3")
        if sc["kind"] == "cover":
            # 封面帧无旁白，静音 1.8s
            sc["dur"] = 1.8
            subprocess.run([FF, "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                            "-t", "1.8", mp3], capture_output=True)
            sc["audio"] = mp3
            print(f"scene {i}: cover (silent 1.8s)")
            continue
        ok = False
        for attempt in range(1, 4):  # edge-tts 偶发网络失败，重试 3 次
            try:
                asyncio.run(tts_one(sc["text"], mp3))
                dur = audio_dur(mp3)
                ok = True
                if attempt > 1:
                    print(f"TTS retry ok (attempt {attempt}) scene {i}")
                break
            except Exception as e:
                print(f"TTS attempt {attempt} failed scene {i}:", e)
                if attempt < 3:
                    time.sleep(2)
        if not ok:
            print("TTS fallback (silent) after 3 retries scene", i)
            dur = max(3.0, len(sc["text"]) * 0.21)
            subprocess.run([FF, "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                            "-t", str(dur), mp3], capture_output=True)
        sc["dur"] = max(2.8, dur + 1.0)
        sc["audio"] = mp3
        print(f"scene {i}: {sc['dur']:.1f}s")

# ---------- 绘制（研究报告风） ----------
def base_frame():
    global BG_PIC
    fig = plt.figure(figsize=(W/100, H/100), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
    fig.patch.set_facecolor(PAPER)
    ax.add_patch(plt.Rectangle((0, 0), 1, 1, color=PAPER, zorder=-2))
    # 水彩田园背景：垫在纸白底之下、内容之上，白遮罩压淡保持报告风可读性
    if BG_PIC is None:
        BG_PIC = plt.imread(BG_IMG)
    ax.imshow(BG_PIC, extent=[0, 1, 0, 1], aspect="auto", zorder=-3)
    ax.add_patch(plt.Rectangle((0, 0), 1, 1, color=PAPER, alpha=BG_OVERLAY, zorder=-2))
    return fig, ax

def txt(ax, x, y, s, size, color=INK, weight="normal", ha="center", va="center", alpha=1, zorder=3, ls=1.4):
    kw = dict(fontsize=size, color=color, ha=ha, va=va, alpha=alpha, linespacing=ls, zorder=zorder)
    prop = FP_B if weight == "bold" else FP
    ax.text(x, y, s, fontproperties=prop, **kw)

def rule(ax, y, x0=0.07, x1=0.93, color=INK, lw=1.8, alpha=1, zorder=1):
    ax.plot([x0, x1], [y, y], color=color, lw=lw, alpha=alpha, zorder=zorder, solid_capstyle="butt")

def header(ax, sc, alpha=1.0):
    """报告页眉：左栏目名、右日期、双细线"""
    txt(ax, 0.07, 0.952, "禽农四季 · 禽类行情日报", 22, SUB, ha="left", alpha=alpha)
    txt(ax, 0.93, 0.952, META["date_cn"], 22, SUB, ha="right", alpha=alpha)
    rule(ax, 0.934, color=INK, lw=2.0, alpha=alpha)
    rule(ax, 0.927, color=LINE, lw=1.0, alpha=alpha)

def footer(ax, sc, alpha=1.0):
    """报告页脚：左水印、右页码，细线在上"""
    rule(ax, 0.062, color=LINE, lw=1.0, alpha=alpha)
    txt(ax, 0.07, 0.036, "@禽农四季 · 每天1条行情速览", 20, SUB, ha="left", alpha=alpha)
    txt(ax, 0.93, 0.036, f"{sc['page']:02d} / {sc['pages']:02d}", 20, SUB, ha="right", alpha=alpha)

def subtitle(ax, text, alpha=1.0):
    """旁白字幕：一条细线 + 左对齐编辑体文字；行数多时自动缩小字号防溢出"""
    n_fit = max(1, len(wrap(text, 19)))
    if n_fit <= 2:      size, step, width = 29, 0.042, 19
    elif n_fit <= 3:    size, step, width = 26, 0.037, 21
    else:               size, step, width = 23, 0.032, 24
    lines = wrap(text, width)
    rule(ax, 0.215, color=LINE, lw=1.0, alpha=alpha)
    y = 0.172
    for ln in lines:
        txt(ax, 0.07, y, ln, size, "#2A2A27", ha="left", alpha=alpha)
        y -= step

def draw_cover(ax, sc, t):
    """封面帧：橙色品牌渐变底 + 大字标题 + 当日四品类速览（抖音封面用）"""
    global LOGO_PIC
    k = ease(t/0.3)
    # 渐变底：上亮橙 → 下深橙红
    top = np.array([0xEA, 0x7C, 0x2D]) / 255
    bot = np.array([0xB8, 0x3D, 0x26]) / 255
    g = np.linspace(0, 1, 256).reshape(-1, 1, 1)
    grad = bot*(1-g) + top*g
    ax.imshow(grad, extent=[0, 1, 0, 1], aspect="auto", origin="lower", zorder=-1)

    # 白色圆托 + logo
    ax.scatter([0.5], [0.80], s=29000, color="white", alpha=0.96*k, zorder=1, edgecolors="none")
    if LOGO_PIC is None:
        LOGO_PIC = plt.imread(LOGO_IMG)
    lw_px = 0.22 * W
    lh = lw_px / H
    if k > 0.05:
        ax.imshow(LOGO_PIC, extent=[0.5-lw_px/W/2, 0.5+lw_px/W/2, 0.80-lh/2, 0.80+lh/2],
                  aspect="auto", zorder=2)

    txt(ax, 0.5, 0.672, sc["date_iso"], 32, "#FFFFFF", "bold", alpha=k)
    txt(ax, 0.5, 0.578, "禽类行情速览", 88, "#FFFFFF", "bold", alpha=k)
    if k > 0.5:
        rule(ax, 0.515, x0=0.34, x1=0.66, color="#FFFFFF", lw=2.2, alpha=k)

    # 钩子（每日随机：通用池 + 数据钩子；不剧透答案，只抛问题）
    k_hook = ease((t-0.25)/0.3)
    if k_hook > 0:
        hook = sc.get("hook", "今天，该不该出手？")
        hsize = 58 if len(hook) <= 10 else 50
        txt(ax, 0.5, 0.415, hook, hsize, "#FFFFFF", "bold", alpha=k_hook)
        rule(ax, 0.352, x0=0.40, x1=0.60, color="#FFFFFF", lw=1.6, alpha=0.8*k_hook)
        txt(ax, 0.5, 0.298, "涨跌在哪 · 该卖该等 · 一次说清", 30, "#FFFFFF", alpha=k_hook)

    txt(ax, 0.5, 0.128, "每天一条 · 行情速览", 32, "#FFFFFF", "bold", alpha=k)
    txt(ax, 0.5, 0.082, "结论先行，不绕弯子", 24, "#FFFFFF", alpha=0.85*k)

def draw_title(ax, sc, t):
    k = ease(t/0.35)
    header(ax, sc, alpha=k)
    txt(ax, 0.07, 0.865, "每日更新 · 数据看走势 · 结论听人话", 24, SUB, ha="left", alpha=k)
    txt(ax, 0.07, 0.72 + 0.02*(1-k), "每天一条\n行情速览", 92, INK, "bold", ha="left", alpha=k, ls=1.25)
    k2 = ease((t-0.2)/0.3)
    if k2 > 0:
        txt(ax, 0.07, 0.565, META["date_iso"].replace("-", " / "), 44, ACCENT, "bold", ha="left", alpha=k2)
        rule(ax, 0.535, x0=0.07, x1=0.24, color=ACCENT, lw=3.0, alpha=k2)
    k3 = ease((t-0.35)/0.3)
    if k3 > 0:
        items = [(c["name"], caliber(c["chart"]["series"][0])) for c in data["trend_cards"]]
        y = 0.445
        for i, (nm, cb) in enumerate(items):
            txt(ax, 0.07, y, f"{i+1:02d}", 28, ACCENT, "bold", ha="left", alpha=k3)
            txt(ax, 0.13, y, nm, 30, INK, "bold", ha="left", alpha=k3)
            txt(ax, 0.93, y, cb, 24, SUB, ha="right", alpha=k3)
            rule(ax, y-0.022, color=LINE, lw=0.8, alpha=0.8*k3)
            y -= 0.052
    footer(ax, sc, alpha=k)
    subtitle(ax, sc["text"], alpha=min(1, max(0, (t-0.3)/0.25)))

def draw_chart(ax, sc, t):
    card = CARDS[sc["card"]]
    ch = card["chart"]
    dates = ch["dates"]; ser = ch["series"][0]; vals = ser["values"]
    lo, hi = min(vals), max(vals); span = max(hi-lo, 0.01)
    price, unit = card["price"], card["unit"].strip()

    header(ax, sc, alpha=ease(t/0.15))
    a = ease(t/0.2)

    # 章节序号 + 品类大标题（左对齐，报告感）
    k_no = ease(t/0.18)
    no = sc["page"] - 1
    txt(ax, 0.07, 0.872, f"{no:02d}", 30, ACCENT, "bold", ha="left", alpha=k_no)
    txt(ax, 0.07, 0.812, card["name"], 62, INK, "bold", ha="left", alpha=a)
    txt(ax, 0.07, 0.762, ser.get("name", "全国均价") + " · 近十日走势", 25, SUB, ha="left", alpha=a)

    # 趋势词：右上角，细字 + 三角/横线符号
    k_dir = ease((t-0.5)/0.25)
    if k_dir > 0:
        txt(ax, 0.93, 0.815, sc["dir_mark"] + " " + sc["dir_txt"], 30, sc["dir_color"],
            "bold", ha="right", alpha=k_dir)

    # 大价格 + 主色短下划线
    k_price = ease((t-0.35)/0.3)
    txt(ax, 0.07, 0.675, price, 104, INK, "bold", ha="left", alpha=k_price)
    txt(ax, 0.07 + 0.098*len(price) + 0.02, 0.675, unit, 28, SUB, ha="left", alpha=k_price)
    if k_price > 0:
        ax.add_patch(plt.Rectangle((0.07, 0.622), 0.11, 0.007, color=ACCENT, alpha=k_price, zorder=2))
        txt(ax, 0.93, 0.648, f"十日区间 {lo:.2f} – {hi:.2f}", 22, SUB, ha="right", alpha=k_price)

    # 极简折线：墨色细线 + 末端趋势色点
    x0, x1, y0, y1 = 0.09, 0.91, 0.435, 0.585
    xs = np.linspace(x0, x1, len(dates))
    ys = [y0 + (v-lo)/span*(y1-y0) for v in vals]

    for gy in (y0, (y0+y1)/2, y1):
        rule(ax, gy, x0=x0, x1=x1, color=LINE, lw=0.8, alpha=a)

    k_line = ease((t-0.15)/0.5)
    n_show = max(2, int(1 + k_line*(len(vals)-1) + 0.001))
    if k_line > 0:
        c_line = INK
        ax.plot(xs[:n_show], ys[:n_show], color=c_line, lw=3.2,
                solid_capstyle="round", zorder=3)
        if n_show < len(vals):
            ax.plot([xs[:n_show][-1]], [ys[:n_show][-1]], "o", color=c_line, ms=8, zorder=4)
        else:
            k_dot = ease((t-0.68)/0.2)
            ax.plot([xs[-1]], [ys[-1]], "o", color=sc["dir_color"], ms=9+5*k_dot, zorder=4)
            txt(ax, xs[-1]-0.012, ys[-1]+0.042, f"{vals[-1]:.2f}", 28, sc["dir_color"],
                "bold", ha="right", alpha=k_dot, zorder=5)
            txt(ax, xs[0], ys[0]+0.045, f"{vals[0]:.2f}", 21, SUB, ha="left", alpha=k_dot, zorder=5)

    for i in range(len(dates)):
        txt(ax, xs[i], y0-0.038, dates[i].replace("11/", ""), 18, SUB, alpha=a)

    footer(ax, sc, alpha=ease(t/0.15))
    subtitle(ax, sc["text"], alpha=min(1, max(0, (t-0.25)/0.2)))

def draw_outro(ax, sc, t):
    global LOGO_PIC
    k = ease(t/0.3)
    header(ax, sc, alpha=k)
    if k > 0:
        if LOGO_PIC is None:
            # 正圆 logo 顶满画布（四角透明），不能再裁边，否则圆被截成方角
            LOGO_PIC = plt.imread(LOGO_IMG)
        lw_px = 0.30 * W
        lh = lw_px / H
        ax.imshow(LOGO_PIC, extent=[0.5-lw_px/W/2, 0.5+lw_px/W/2, 0.62, 0.62+lh],
                  aspect="auto", zorder=3)
    txt(ax, 0.5, 0.50, "每天一条 · 行情速览", 38, INK, "bold", alpha=k)
    k2 = ease((t-0.45)/0.3)
    if k2 > 0:
        rule(ax, 0.44, x0=0.30, x1=0.70, color=ACCENT, lw=2.4, alpha=k2)
        txt(ax, 0.5, 0.395, "深度判断 · 买卖门道", 34, ACCENT, "bold", alpha=k2)
        txt(ax, 0.5, 0.345, "点关注 · 进主页", 34, INK, "bold", alpha=k2)
    txt(ax, 0.5, 0.27, "行情仅供参考，不构成交易依据", 23, SUB, alpha=k)
    footer(ax, sc, alpha=k)
    subtitle(ax, sc["text"], alpha=min(1, max(0, (t-0.2)/0.2)))

def draw_summary(ax, sc, t):
    a = ease(t/0.2)
    header(ax, sc, alpha=a)
    k_no = ease(t/0.18)
    txt(ax, 0.07, 0.872, f"{sc['page']-1:02d}", 30, ACCENT, "bold", ha="left", alpha=k_no)
    txt(ax, 0.07, 0.812, "综合判断", 62, INK, "bold", ha="left", alpha=a)
    txt(ax, 0.07, 0.762, "四品类横向对比 · 采购策略", 25, SUB, ha="left", alpha=a)

    # 四品类涨跌清单
    k_list = ease((t-0.2)/0.3)
    y = 0.665
    for s in sc["stats"]:
        if k_list > 0:
            txt(ax, 0.07, y, s["name"], 30, INK, "bold", ha="left", alpha=k_list)
            txt(ax, 0.93, y, s["dmark"] + " " + s["dtxt"], 28, s["dcolor"], "bold",
                ha="right", alpha=k_list)
            rule(ax, y-0.024, color=LINE, lw=0.8, alpha=0.8*k_list)
        y -= 0.052

    # 核心判断（大字）+ 采购策略，均自动换行防溢出
    k_head = ease((t-0.45)/0.25)
    hl = wrap(sc["headline"], 14)
    y = 0.44
    if k_head > 0:
        for ln in hl:
            txt(ax, 0.07, y, ln, 30, INK, "bold", ha="left", alpha=k_head, ls=1.4)
            y -= 0.048
    k_adv = ease((t-0.6)/0.25)
    if k_adv > 0:
        rule(ax, y-0.028, x0=0.07, x1=0.24, color=ACCENT, lw=3.0, alpha=k_adv)
        ay = y - 0.078
        for ln in wrap(sc["advice2"], 15):
            txt(ax, 0.07, ay, ln, 26, "#2A2A27", ha="left", alpha=k_adv, ls=1.4)
            ay -= 0.044

    footer(ax, sc, alpha=a)

def draw_any(ax, sc, t):
    if sc["kind"] == "cover":
        draw_cover(ax, sc, t)
    elif sc["kind"] == "chart":
        draw_chart(ax, sc, t)
    elif sc["kind"] == "title":
        draw_title(ax, sc, t)
    elif sc["kind"] == "summary":
        draw_summary(ax, sc, t)
    else:
        draw_outro(ax, sc, t)

# ---------- 渲染 ----------
def render_scene(i, sc):
    nframes = max(2, round(sc["dur"] * FPS))
    seg = os.path.join(OUT_DIR, f"s{i}.mp4")
    wr = imageio_ffmpeg.write_frames(seg, (W, H), fps=FPS, codec="libx264",
                                     pix_fmt_out="yuv420p", quality=6,
                                     macro_block_size=1, ffmpeg_log_level="error")
    wr.send(None)
    for f in range(nframes):
        t = f / (nframes - 1) if nframes > 1 else 1.0
        fig, ax = base_frame()
        draw_any(ax, sc, t)
        fig.canvas.draw()
        buf = np.asarray(fig.canvas.buffer_rgba())[:, :, :3]
        wr.send(buf.tobytes())
        plt.close(fig)
    wr.close()
    final_i = os.path.join(OUT_DIR, f"s{i}_av.mp4")
    subprocess.run([FF, "-y", "-i", seg, "-i", sc["audio"],
                    "-c:v", "copy", "-c:a", "aac", "-ar", "24000", "-ac", "1",
                    "-af", f"apad=whole_dur={sc['dur']:.2f}", final_i],
                   capture_output=True)
    print(f"scene {i} rendered: {nframes} frames")
    return final_i

def main():
    scenes = SCENES[:3] if PREVIEW else SCENES
    name = "预览-研究报告排版-上集" if PREVIEW else f"禽类行情速览-{META['date_iso']}"
    final = os.path.join(ROOT, "videos", name + ".mp4")
    print("1) TTS ...")
    prepare_scenes(scenes)
    print("2) render ...")
    parts = [render_scene(i, sc) for i, sc in enumerate(scenes)]
    lst = os.path.join(OUT_DIR, "list.txt")
    with open(lst, "w") as f:
        for p in parts: f.write(f"file '{p}'\n")
    print("3) concat ...")
    subprocess.run([FF, "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-c", "copy", "-movflags", "+faststart", final], capture_output=True)
    d = audio_dur(final)
    print(f"DONE: {final}  ({d:.1f}s, {os.path.getsize(final)//1024} KB)")

    # 4) 导出独立封面图（抖音发布时"选封面"手动指定用）
    cover = SCENES[0]
    fig, ax = base_frame()
    draw_cover(ax, cover, 1.0)
    fig.canvas.draw()
    buf = np.asarray(fig.canvas.buffer_rgba())[:, :, :3]
    cover_jpg = os.path.join(ROOT, "videos", f"封面-{META['date_iso']}.jpg")
    from PIL import Image as _Img
    _Img.fromarray(buf).save(cover_jpg, quality=92)
    plt.close(fig)
    print(f"COVER: {cover_jpg}")

if __name__ == "__main__":
    main()
