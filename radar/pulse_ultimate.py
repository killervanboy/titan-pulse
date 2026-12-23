#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Titan-Pulse (代号：泰坦脉搏) - 华尔街机构行为学 & SMC 终极量化终端 (Ultimate Edition v2.0)
全要素完美集齐 & 架构升级：
1. 顶部三大宏观雷达：光通信时钟 + 半导体Capex传导 + 流动性三部曲(防御中军->核心先锋->垃圾狂欢)
2. 表格严谨定宽对齐：基于 Unicode 东亚字符宽度 + ANSI 颜色码剥离，实现像素级终端对齐
3. 核心 SMC 引擎升级：真实 Open 价格实体影线计算 + K线时间戳严格对齐 + 15m FVG(失衡区)识别 + A股动态SMC接入
4. 极速并发引擎：ThreadPoolExecutor + Session 连接池复用 + 雷达数据零冗余共享，秒级刷新
5. 智能双通道声音警报：做多/做空触发 + 15分钟同周期防抖冷却机制
"""

import sys
import os
import re
import json
import time
import unicodedata
import subprocess
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter

try:
    from agent import TitanAnalystAgent
except ImportError:
    try:
        from radar.agent import TitanAnalystAgent
    except ImportError:
        TitanAnalystAgent = None

# 核心监视池
WATCHLIST = [
    # 光通信链条
    {"name": "诺基亚(先行)", "code": "NOK", "type": "us", "group": "optical", "role": "先行基石"},
    {"name": "Credo(先锋)", "code": "CRDO", "type": "us", "group": "optical", "role": "高弹性先锋"},
    {"name": "康宁(落地)", "code": "GLW", "type": "us", "group": "optical", "role": "滞后耗材"},
    # 半导体制造与算力基建链条
    {"name": "费城半导ETF", "code": "SOXX", "type": "us", "group": "semi", "role": "全球半导总锚"},
    {"name": "应用材料", "code": "AMAT", "type": "us", "group": "semi", "role": "设备卖铲人"},
    {"name": "SK海力士", "code": "SKHY", "type": "us", "group": "semi", "role": "HBM核心中军"},
    {"name": "Nebius", "code": "NBIS", "type": "us", "group": "semi", "role": "算力云高Beta"},
    {"name": "D-Wave Quantum", "code": "QBTS", "type": "us", "group": "risk", "role": "极端投机先锋"},
    # 金融与特殊资产
    {"name": "SoFi Tech", "code": "SOFI", "type": "us", "group": "fin", "role": "FinTech散户"},
    {"name": "每日互动", "code": "sz300766", "type": "cn", "group": "a_share", "role": "数据要素核心"},
    {"name": "Critical Metals", "code": "CRML", "type": "us", "group": "mat", "role": "上游稀缺矿物"},
]

# ANSI 转义序列正则，用于精确计算终端显示宽度
ANSI_ESCAPE_RE = re.compile(r"\033\[[0-9;]*m")

# 警报防抖冷却记录: {(code, alert_type): last_trigger_timestamp}
_ALERT_HISTORY = {}
ALERT_COOLDOWN_SECONDS = 900  # 同一标的同一方向 15 分钟(一根15m K线周期)内只响一次

# 全局复用连接池 Session
def create_http_session():
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=20, pool_maxsize=20, max_retries=1)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) TitanPulse/2.0"})
    return session

GLOBAL_SESSION = create_http_session()


def get_display_width(text):
    """计算字符串在终端中的真实显示列宽（剥离ANSI颜色码，中文字符计2列）"""
    clean_text = ANSI_ESCAPE_RE.sub("", str(text))
    width = 0
    for ch in clean_text:
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def pad_display(text, target_width, align="left"):
    """按终端真实显示宽度填充空格，确保含中文和ANSI颜色的表格列绝对对齐"""
    text_str = str(text)
    cur_width = get_display_width(text_str)
    pad_len = max(0, target_width - cur_width)
    if align == "right":
        return (" " * pad_len) + text_str
    elif align == "center":
        left_pad = pad_len // 2
        right_pad = pad_len - left_pad
        return (" " * left_pad) + text_str + (" " * right_pad)
    return text_str + (" " * pad_len)


def play_alert_sound(code, alert_type="short"):
    """带冷却防抖的双通道声音警报"""
    now_ts = time.time()
    key = (code, alert_type)
    last_ts = _ALERT_HISTORY.get(key, 0)
    if now_ts - last_ts < ALERT_COOLDOWN_SECONDS:
        return

    _ALERT_HISTORY[key] = now_ts
    try:
        sys.stdout.write("\a")
        sys.stdout.flush()
        sound_file = (
            "/usr/share/sounds/Yaru/stereo/dialog-error.oga"
            if alert_type == "short"
            else "/usr/share/sounds/Yaru/stereo/complete.oga"
        )
        subprocess.Popen(
            f"paplay {sound_file} 2>/dev/null || canberra-gtk-play -f {sound_file} 2>/dev/null",
            shell=True,
        )
    except Exception:
        pass


def analyze_three_macro_radars(results_map):
    """
    三大宏观与机构行为雷达（直接复用并发拉取的日线动量数据，零额外网络请求延迟）:
    Radar 1: 光通信产业链时钟 (NOK -> CRDO -> GLW)
    Radar 2: 半导体资本开支传导 (AMAT -> SKHY -> NBIS)
    Radar 3: 流动性三部曲 (防御中军 -> 核心先锋 -> 垃圾投机狂欢)
    """
    try:
        mom_metrics = {}
        day_metrics = {}
        for t in ["NOK", "CRDO", "GLW", "AMAT", "SKHY", "NBIS", "QBTS"]:
            info = results_map.get(t, {})
            mom_metrics[t] = info.get("mom_4w", 0.0)
            day_metrics[t] = info.get("change_pct", 0.0)

        nok_m, nok_d = mom_metrics.get("NOK", 0.0), day_metrics.get("NOK", 0.0)
        crdo_m, crdo_d = mom_metrics.get("CRDO", 0.0), day_metrics.get("CRDO", 0.0)
        glw_m, glw_d = mom_metrics.get("GLW", 0.0), day_metrics.get("GLW", 0.0)

        amat_m, amat_d = mom_metrics.get("AMAT", 0.0), day_metrics.get("AMAT", 0.0)
        skhy_m, skhy_d = mom_metrics.get("SKHY", 0.0), day_metrics.get("SKHY", 0.0)
        nbis_m, nbis_d = mom_metrics.get("NBIS", 0.0), day_metrics.get("NBIS", 0.0)
        qbts_m, qbts_d = mom_metrics.get("QBTS", 0.0), day_metrics.get("QBTS", 0.0)

        # --- 雷达 1: 光通信时钟 ---
        if crdo_d < -5.0 or (crdo_d < -3.0 and glw_d < -3.0):
            r1 = f"\033[1;31m[光链: 先锋承压杀跌] 先锋CRDO暴跌({crdo_d:+.1f}%)！高位踩踏杀估值，严禁接飞刀，等15m企稳！\033[0m"
        elif glw_d > 2.0 and crdo_d < 0.0:
            r1 = f"\033[1;33m[光链: 滞后补涨] 康宁GLW补涨({glw_d:+.1f}%)，先锋CRDO滞涨({crdo_d:+.1f}%)！机构开始出货，切勿追高！\033[0m"
        elif crdo_m > 5.0 and crdo_d > -1.5 and glw_d < 3.0:
            r1 = f"\033[1;31m[光链: 核心主升] 抱团高弹性CRDO加速拉升！吃鱼身，准备止盈换GLW！\033[0m"
        elif nok_d > 1.5 or (nok_m > 3.0 and crdo_m < 2.0):
            r1 = f"\033[1;36m[光链: 预备起跑] NOK异动建仓，主升浪未发酵，潜伏先锋CRDO！\033[0m"
        elif crdo_m < -5.0 and glw_m < -3.0:
            r1 = "\033[1;32m[光链: 周期退潮] 光通信全线获利了结，等待下一轮先行信号\033[0m"
        else:
            r1 = f"\033[0;37m[光链: 轮动震荡] NOK(日{nok_d:+.1f}%) -> CRDO(日{crdo_d:+.1f}%) -> GLW(日{glw_d:+.1f}%)\033[0m"

        # --- 雷达 2: 半导体Capex传导 ---
        if amat_d < -4.0 or (amat_d < -2.5 and skhy_d < -2.5):
            r2 = f"\033[1;31m[半导体: 设备剧震/Capex承压] 卖铲人AMAT日内暴跌({amat_d:+.1f}%)！晶圆扩产预期降温，规避风险！\033[0m"
        elif skhy_d > 2.5 or (skhy_m > 4.0 and skhy_d > -1.0 and nbis_m < 0.0):
            r2 = f"\033[1;31m[半导体: 业绩兑现] HBM存储巨头SKHY主升({skhy_d:+.1f}%)，AI硬件景气度高潮！\033[0m"
        elif amat_m > 4.0 and amat_d > -1.0 and skhy_m < 2.0:
            r2 = f"\033[1;36m[半导体: 扩产先行] 卖铲人AMAT走强({amat_d:+.1f}%)，晶圆厂扩产确认！逢低吸纳存储SKHY！\033[0m"
        elif amat_m < -4.0 and nbis_m < -6.0:
            r2 = "\033[1;32m[半导体: Capex收缩分歧] 设备龙头AMAT领跌，大机构削减资本开支，高估值谨慎做空！\033[0m"
        else:
            r2 = f"\033[0;37m[半导体: 轮动震荡] 设备AMAT(日{amat_d:+.1f}%) -> 存储SKHY(日{skhy_d:+.1f}%) -> 算力NBIS(日{nbis_d:+.1f}%)\033[0m"

        # --- 雷达 3: 流动性三部曲 (Flight to Beta) ---
        def_day = (nok_d + glw_d) / 2
        core_day = (crdo_d + skhy_d) / 2
        spec_day = (qbts_d + nbis_d) / 2

        if core_day < -4.0 and spec_day < -5.0:
            r3 = f"\033[1;32m[阶段④: 流动性抽血/全面去杠杆] 核心先锋({core_day:+.1f}%)与高Beta小票({spec_day:+.1f}%)全线深跌踩踏，严控仓位！\033[0m"
        elif spec_day > 5.0 and core_day < 2.0:
            r3 = f"\033[1;35m[阶段③: 垃圾狂欢] 投机小票QBTS/NBIS单日暴拉({spec_day:+.1f}%)，流动性末期外溢，见顶信号！\033[0m"
        elif core_day > 1.5 and (crdo_m + skhy_m) / 2 > 3.0:
            r3 = f"\033[1;31m[阶段②: 核心爆发] 机构加杠杆猛推核心Alpha赛道，主升浪赚钱效应最强！\033[0m"
        elif def_day > -1.0 and spec_day < -3.0:
            r3 = f"\033[1;36m[阶段①: 避风防守] 资金抱团低估值底盘中军，风险偏好低，小票严重失血！\033[0m"
        else:
            r3 = f"\033[0;37m[三部曲: 结构分化] 中军防守(日{def_day:+.1f}%) | 核心先锋(日{core_day:+.1f}%) | 投机小票(日{spec_day:+.1f}%)\033[0m"

        return r1, r2, r3
    except Exception:
        return "[光链计算中...]", "[半导体计算中...]", "[流动性计算中...]"


def analyze_htf_trend(highs, lows, closes):
    """
    结合波段高低点结构 (Swing Structure) + 均线重心判定大级别 HTF 趋势
    防止单纯均值对比在 V 型反转或结构破位 (BOS) 时滞后
    """
    if len(closes) < 15:
        return "\033[1;33m震荡\033[0m", "RANGE"

    recent_h = highs[-15:]
    recent_l = lows[-15:]
    h_prev = sum(recent_h[:7]) / 7
    h_curr = sum(recent_h[-7:]) / 7
    l_prev = sum(recent_l[:7]) / 7
    l_curr = sum(recent_l[-7:]) / 7

    # 近期波段极值结构 (近5日 vs 前10日)
    swing_h_curr = max(recent_h[-5:])
    swing_h_prev = max(recent_h[:10])
    swing_l_curr = min(recent_l[-5:])
    swing_l_prev = min(recent_l[:10])
    ema20 = sum(closes[-20:]) / len(closes[-20:])
    cur_c = closes[-1]

    is_bull_mean = (h_curr > h_prev) and (l_curr > l_prev)
    is_bear_mean = (h_curr < h_prev) and (l_curr < l_prev)
    is_bull_bos = (swing_h_curr >= swing_h_prev) and (swing_l_curr >= swing_l_prev) and (cur_c > ema20)
    is_bear_bos = (swing_l_curr <= swing_l_prev) and (swing_h_curr <= swing_h_prev) and (cur_c < ema20)

    if is_bear_mean or is_bear_bos:
        return "\033[1;32m空头(LH/LL)\033[0m", "BEAR"
    elif is_bull_mean or is_bull_bos:
        return "\033[1;31m多头(HH/HL)\033[0m", "BULL"
    else:
        return "\033[1;33m箱体震荡\033[0m", "RANGE"


def detect_recent_fvg(highs, lows):
    """检测最近 6 根 15m K 线内的公允价值缺口 (Fair Value Gap / FVG)"""
    if len(highs) < 4 or len(lows) < 4:
        return None, None
    start_idx = max(2, len(highs) - 6)
    for i in range(len(highs) - 1, start_idx - 1, -1):
        # 多头 FVG: 第 i 根的最低价 > 第 i-2 根的最高价
        if lows[i] > highs[i - 2]:
            return "BULL_FVG", (highs[i - 2], lows[i])
        # 空头 FVG: 第 i 根的最高价 < 第 i-2 根的最低价
        if highs[i] < lows[i - 2]:
            return "BEAR_FVG", (highs[i], lows[i - 2])
    return None, None


def calculate_smc_zones(opens, highs, lows, closes, vols):
    """
    SMC 空间状态与订单流特征计算：
    - 使用真实 Open 价格计算实体与上下影线，修复跳空导致的假影线 Bug
    - 识别 0.382 / 0.50 / 0.618 折溢价区间
    - 识别 BSL/SSL 流动性扫荡 (Sweep)、高位天量派发套牢 (Trapped Buyers) 与 FVG 失衡区
    """
    if len(closes) < 15:
        return {"setup_state": "NONE"}

    cur_p = closes[-1]
    s_high = max(highs[-20:])
    s_low = min(lows[-20:])
    rng = s_high - s_low if s_high > s_low else 0.01

    eq = s_low + rng * 0.50
    fib_618 = s_low + rng * 0.618
    fib_382 = s_low + rng * 0.382

    valid_vols = [v for v in vols[-10:-1] if v and v > 0]
    cur_vol = vols[-1] if (vols and vols[-1]) else 1
    avg_vol = sum(valid_vols) / len(valid_vols) if valid_vols else 1
    vol_ratio = cur_vol / avg_vol if avg_vol > 0 else 1.0

    last_open = opens[-1] if opens else (closes[-2] if len(closes) >= 2 else closes[-1])
    last_high = highs[-1]
    last_low = lows[-1]
    last_close = closes[-1]
    bar_range = last_high - last_low if last_high > last_low else 0.01

    upper_wick = max(0.0, last_high - max(last_close, last_open))
    lower_wick = max(0.0, min(last_close, last_open) - last_low)

    if cur_p >= fib_618:
        zone_str = f"\033[1;31m溢价(>{fib_618:.2f})\033[0m"
        in_premium = True
        in_discount = False
    elif cur_p <= fib_382:
        zone_str = f"\033[1;32m折价(<{fib_382:.2f})\033[0m"
        in_premium = False
        in_discount = True
    else:
        zone_str = f"\033[0;37m平衡({fib_382:.2f}-{fib_618:.2f})\033[0m"
        in_premium = False
        in_discount = False

    is_bsl_sweep = (last_high >= s_high * 0.998) and (upper_wick >= bar_range * 0.4) and (last_close < last_high)
    is_trapped_buyers = (
        (vol_ratio >= 1.6)
        and (upper_wick >= bar_range * 0.35)
        and (last_close <= (last_open + bar_range * 0.3))
    )
    is_ssl_sweep = (last_low <= s_low * 1.002) and (lower_wick >= bar_range * 0.4) and (last_close > last_low)

    fvg_type, fvg_bounds = detect_recent_fvg(highs, lows)

    # 三锚 VWAP 压制 & 量比计算 (基于近20根15m K线)
    vwap_num, vwap_den = 0.0, 0.0
    for h_i, l_i, c_i, v_i in zip(highs[-20:], lows[-20:], closes[-20:], vols[-20:]):
        if v_i and v_i > 0:
            tp = (h_i + l_i + c_i) / 3.0
            vwap_num += tp * v_i
            vwap_den += v_i
    vwap = (vwap_num / vwap_den) if vwap_den > 0 else eq

    if cur_p < vwap and vol_ratio < 1.0:
        vwap_state = "VWAP压制/缩量"
    elif cur_p > vwap and vol_ratio >= 1.15:
        vwap_state = "站稳VWAP/放量"
    elif cur_p < vwap:
        vwap_state = "VWAP下方"
    else:
        vwap_state = "VWAP上方"

    return {
        "s_high": s_high,
        "s_low": s_low,
        "eq": eq,
        "fib_618": fib_618,
        "fib_382": fib_382,
        "zone_str": zone_str,
        "in_premium": in_premium,
        "in_discount": in_discount,
        "is_bsl_sweep": is_bsl_sweep,
        "is_trapped_buyers": is_trapped_buyers,
        "is_ssl_sweep": is_ssl_sweep,
        "fvg_type": fvg_type,
        "fvg_bounds": fvg_bounds,
        "vwap": vwap,
        "vol_ratio": vol_ratio,
        "vwap_state": vwap_state,
    }


def get_action_confluence(code, raw_htf, cur_p, smc, extra_note=""):
    if smc.get("setup_state") == "NONE":
        return "等待数据", "---"

    s_h = smc["s_high"]
    s_l = smc["s_low"]
    f618 = smc["fib_618"]
    f382 = smc["fib_382"]

    fvg_suffix = ""
    if smc.get("fvg_type") == "BULL_FVG" and smc.get("fvg_bounds"):
        b_low, b_high = smc["fvg_bounds"]
        fvg_suffix = f" | 多头FVG:{b_low:.2f}-{b_high:.2f}"
    elif smc.get("fvg_type") == "BEAR_FVG" and smc.get("fvg_bounds"):
        b_low, b_high = smc["fvg_bounds"]
        fvg_suffix = f" | 空头FVG:{b_low:.2f}-{b_high:.2f}"

    if smc.get("vwap") is not None:
        fvg_suffix += f" | VWAP:{smc['vwap']:.2f}({smc.get('vwap_state', '')},量比{smc.get('vol_ratio', 1.0):.2f})"

    if extra_note:
        fvg_suffix += f" | {extra_note}"

    if raw_htf == "BEAR":
        if smc["in_discount"] or cur_p < smc["eq"]:
            target_short = f"反弹至 {f618:.2f}-{s_h:.2f}"
            action = f"\033[0;32m【折价低位·勿追空】等待 {target_short}\033[0m"
            levels = f"做空区: {f618:.2f}-{s_h:.2f} | 止损: >{s_h + (s_h - s_l) * 0.1:.2f}{fvg_suffix}"
            return action, levels
        elif smc["in_premium"]:
            if smc["is_bsl_sweep"] or smc["is_trapped_buyers"]:
                play_alert_sound(code, "short")
                sl = s_h * 1.005
                tp = s_l
                action = "\033[1;42;37m【BSL扫荡+多头被套·立即开空】\033[0m 🔔"
                levels = f"空单入场: {cur_p:.2f} | 止损: {sl:.2f} | 目标: {tp:.2f}{fvg_suffix}"
                return action, levels
            else:
                action = "\033[1;33m【进入溢价区·准备猎杀】等待15m冲高回落信号\033[0m"
                levels = f"观察阻力: {f618:.2f}-{s_h:.2f} | 止损参考: >{s_h:.2f}{fvg_suffix}"
                return action, levels
        else:
            action = "\033[0;37m【平衡中轴震荡】等待拉升入溢价区\033[0m"
            levels = f"阻力区: {f618:.2f} | 支撑: {f382:.2f}{fvg_suffix}"
            return action, levels

    elif raw_htf == "BULL":
        if smc["in_discount"]:
            if smc["is_ssl_sweep"]:
                play_alert_sound(code, "long")
                sl = s_l * 0.995
                tp = s_h
                action = "\033[1;41;37m【SSL假摔收回·立即做多】\033[0m 🔔"
                levels = f"多单入场: {cur_p:.2f} | 止损: {sl:.2f} | 目标: {tp:.2f}{fvg_suffix}"
                return action, levels
            else:
                action = "\033[1;33m【进入折价买区】等待15m止跌大单吸收\033[0m"
                levels = f"支撑区: {s_l:.2f}-{f382:.2f} | 止损参考: <{s_l:.2f}{fvg_suffix}"
                return action, levels
        elif smc["in_premium"]:
            action = "\033[0;37m【多头高位溢价·勿追高】等待回踩\033[0m"
            levels = f"回踩观察: {f382:.2f}-{smc['eq']:.2f}{fvg_suffix}"
            return action, levels
        else:
            action = "\033[1;31m【多头趋势延续】持仓跟踪\033[0m"
            levels = f"支撑中轴: {smc['eq']:.2f}{fvg_suffix}"
            return action, levels

    else:
        action = "\033[0;37m【大级别箱体】高空低吸区间套利\033[0m"
        levels = f"上空: >{f618:.2f} | 下多: <{f382:.2f}{fvg_suffix}"
        return action, levels


def _parse_sina_kline(symbol, scale, datalen=40):
    """拉取新浪财经 A 股 K 线数据 (scale=240 为日线, scale=15 为15分钟线)"""
    url = (
        f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_data=/"
        f"CN_MarketDataService.getKLineData?symbol={symbol}&scale={scale}&ma=no&datalen={datalen}"
    )
    r = GLOBAL_SESSION.get(url, timeout=3)
    text = r.text
    start = text.find("(")
    end = text.rfind(")")
    if start != -1 and end != -1 and end > start:
        arr = json.loads(text[start + 1 : end])
        if isinstance(arr, list) and arr:
            opens = [float(x["open"]) for x in arr]
            highs = [float(x["high"]) for x in arr]
            lows = [float(x["low"]) for x in arr]
            closes = [float(x["close"]) for x in arr]
            vols = [float(x.get("volume", 0)) for x in arr]
            return opens, highs, lows, closes, vols
    return [], [], [], [], []


def fetch_cn_stock(code):
    """A 股实时行情 + 动态日线/15m SMC 计算（含硬止损纪律底线守护）"""
    url = f"https://hq.sinajs.cn/list={code}"
    headers = {"Referer": "https://finance.sina.com.cn"}
    try:
        r = GLOBAL_SESSION.get(url, headers=headers, timeout=3)
        text = r.text
        if '="' not in text:
            return {"status": "NODATA"}

        data = text.split('="')[1].split(",")
        if len(data) <= 30:
            return {"status": "NODATA"}

        prev_close = float(data[2])
        price = float(data[3])
        if price <= 0 and prev_close > 0:
            price = prev_close
        pct = round((price - prev_close) / prev_close * 100, 2) if prev_close else 0.0

        # 尝试拉取真实日线与 15m K 线进行动态 SMC 分析
        try:
            _, d_highs, d_lows, d_closes, _ = _parse_sina_kline(code, scale=240, datalen=40)
            m_opens, m_highs, m_lows, m_closes, m_vols = _parse_sina_kline(code, scale=15, datalen=40)
            if len(d_closes) >= 15 and len(m_closes) >= 15:
                m_closes[-1] = price  # 用最新实时tick修正最后一根K线现价
                htf_tag, raw_htf = analyze_htf_trend(d_highs, d_lows, d_closes)
                smc_data = calculate_smc_zones(m_opens, m_highs, m_lows, m_closes, m_vols)
                extra_note = "防守底线:20.80" if code == "sz300766" else ""
                action, levels = get_action_confluence(code, raw_htf, price, smc_data, extra_note=extra_note)
                mom_4w = (d_closes[-1] - d_closes[-20]) / d_closes[-20] * 100 if len(d_closes) >= 20 else 0.0
                return {
                    "price": price,
                    "change_pct": pct,
                    "htf": htf_tag,
                    "zone": smc_data.get("zone_str", "---"),
                    "action": action,
                    "levels": levels,
                    "mom_4w": mom_4w,
                    "vwap": smc_data.get("vwap"),
                    "vol_ratio": smc_data.get("vol_ratio"),
                    "vwap_state": smc_data.get("vwap_state"),
                    "status": "OK",
                }
        except Exception:
            pass

        # 若 K 线接口受限则回退至防守策略
        return {
            "price": price,
            "change_pct": pct,
            "htf": "\033[1;33m箱体磨底\033[0m",
            "zone": "\033[1;32m折价支撑\033[0m",
            "action": "\033[1;33m【底仓防守】以20.8为硬止损不动\033[0m",
            "levels": "强支撑: 20.78 | 第一阻力: 21.80",
            "mom_4w": 0.0,
            "status": "OK",
        }
    except Exception:
        pass
    return {"status": "NODATA"}


def _extract_aligned_ohlcv(quote_dict):
    """按时间戳严格对齐过滤 OHLCV，防止某字段单独为 None 导致数组错位"""
    opens = quote_dict.get("open", [])
    highs = quote_dict.get("high", [])
    lows = quote_dict.get("low", [])
    closes = quote_dict.get("close", [])
    vols = quote_dict.get("volume", [])

    aligned_o, aligned_h, aligned_l, aligned_c, aligned_v = [], [], [], [], []
    for o, h, l, c, v in zip(opens, highs, lows, closes, vols):
        if o is not None and h is not None and l is not None and c is not None:
            aligned_o.append(float(o))
            aligned_h.append(float(h))
            aligned_l.append(float(l))
            aligned_c.append(float(c))
            aligned_v.append(float(v) if v is not None else 0.0)
    return aligned_o, aligned_h, aligned_l, aligned_c, aligned_v


def fetch_yahoo_stock(code):
    try:
        url_d = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}?interval=1d&range=3mo"
        url_m = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}?interval=15m&range=5d"

        r_d = GLOBAL_SESSION.get(url_d, timeout=3).json()
        r_m = GLOBAL_SESSION.get(url_m, timeout=3).json()

        res_d = r_d.get("chart", {}).get("result")
        res_m = r_m.get("chart", {}).get("result")

        if res_d and res_m:
            meta = res_m[0].get("meta", {})
            price = meta.get("regularMarketPrice")
            prev_close = meta.get("chartPreviousClose")
            pct = round((price - prev_close) / prev_close * 100, 2) if price and prev_close else 0.0

            qd = res_d[0]["indicators"]["quote"][0]
            _, d_highs, d_lows, d_closes, _ = _extract_aligned_ohlcv(qd)
            htf_tag, raw_htf = analyze_htf_trend(d_highs, d_lows, d_closes)

            # 计算近 4 周(约20个交易日)动量供顶部三大宏观雷达直接复用
            if len(d_closes) >= 20 and d_closes[-20] > 0:
                mom_4w = (d_closes[-1] - d_closes[-20]) / d_closes[-20] * 100
            elif len(d_closes) >= 2 and d_closes[0] > 0:
                mom_4w = (d_closes[-1] - d_closes[0]) / d_closes[0] * 100
            else:
                mom_4w = 0.0

            qm = res_m[0]["indicators"]["quote"][0]
            m_opens, m_highs, m_lows, m_closes, m_vols = _extract_aligned_ohlcv(qm)

            smc_data = calculate_smc_zones(m_opens, m_highs, m_lows, m_closes, m_vols)
            action, levels = get_action_confluence(code, raw_htf, price, smc_data)

            return {
                "price": price,
                "change_pct": pct,
                "htf": htf_tag,
                "zone": smc_data.get("zone_str", "---"),
                "action": action,
                "levels": levels,
                "mom_4w": mom_4w,
                "vwap": smc_data.get("vwap"),
                "vol_ratio": smc_data.get("vol_ratio"),
                "vwap_state": smc_data.get("vwap_state"),
                "status": "OK",
            }
    except Exception:
        pass
    return {"status": "NODATA", "mom_4w": 0.0}


def fetch_all_watchlist_concurrently():
    """使用线程池并发拉取全部监视池标的，耗时从 ~12s 降至 <1s"""
    results_map = {}

    def _worker(item):
        code = item["code"]
        if item["type"] == "cn":
            return code, fetch_cn_stock(code)
        return code, fetch_yahoo_stock(code)

    with ThreadPoolExecutor(max_workers=len(WATCHLIST)) as executor:
        futures = [executor.submit(_worker, item) for item in WATCHLIST]
        for fut in as_completed(futures):
            try:
                code, info = fut.result()
                results_map[code] = info
            except Exception:
                pass
    return results_map


def render_dashboard(refresh_interval=4):
    import shutil
    is_oneshot = getattr(render_dashboard, "oneshot", False)

    # 紧凑列宽设计 (单行集成点位与指令，总高度仅22行，坚决不超屏)
    W_NAME = 10
    W_ROLE = 10
    W_PRICE = 8
    W_PCT = 8
    W_ZONE = 13
    W_LEVELS = 26
    LINE_WIDTH = 102

    ai_agent = TitanAnalystAgent() if TitanAnalystAgent else None
    count = 0

    try:
        while True:
            count += 1
            t_start = time.time()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            # 动态感知终端尺寸
            term_cols = shutil.get_terminal_size((105, 25)).columns
            cur_width = max(80, min(term_cols - 2, LINE_WIDTH))

            # 并发拉取数据
            results_map = fetch_all_watchlist_concurrently()
            r1_optical, r2_semi, r3_liquidity = analyze_three_macro_radars(results_map)

            # 触发 AI 中枢研报
            if ai_agent:
                has_smc_sweep = any("扫损" in (results_map.get(k, {}).get("action") or "") for k in results_map)
                trigger_reason = "COLD_BOOT" if count == 1 else ("SMC_SWEEP" if has_smc_sweep else "PERIODIC")
                ai_agent.trigger_analysis(results_map, r1_optical, r2_semi, r3_liquidity, reason=trigger_reason)

            output_lines = []
            # 标准终端清屏（彻底杜绝滚轮乱码与残影）
            output_lines.append("\033[H\033[2J")
            output_lines.append("=" * cur_width)
            output_lines.append(
                f" ⚡ TITAN-PULSE ULTIMATE v2.5 | 机构SMC量化终端 | 轮次: #{count} | {now_str}"
            )
            output_lines.append("=" * cur_width)
            output_lines.append(f" ⏱️ 【光通信】: {r1_optical}")
            output_lines.append(f" 🏭 【半导体】: {r2_semi}")
            output_lines.append(f" 🌊 【流动性】: {r3_liquidity}")
            output_lines.append("=" * cur_width)

            header_line = (
                f"{pad_display('标的', W_NAME)} | "
                f"{pad_display('定位', W_ROLE)} | "
                f"{pad_display('现价', W_PRICE)} | "
                f"{pad_display('涨跌', W_PCT)} | "
                f"{pad_display('空间状态', W_ZONE)} | "
                f"{pad_display('核心关键位', W_LEVELS)} | "
                f"战术指令"
            )
            output_lines.append(header_line)
            output_lines.append("-" * cur_width)

            for item in WATCHLIST:
                name = item["name"].split("(")[0]  # 精简名称
                code = item["code"]
                role = item["role"]
                info = results_map.get(code, {})

                if info.get("status") == "OK" and info.get("price") is not None:
                    price_str = f"{info['price']:.2f}"
                    pct = info["change_pct"]
                    pct_raw = f"{'+' if pct > 0 else ''}{pct:.2f}%"
                    color_code = "\033[1;31m" if pct > 0 else ("\033[1;32m" if pct < 0 else "\033[0;37m")
                    colored_pct = f"{color_code}{pct_raw}\033[0m"

                    zone = info["zone"]
                    act = info["action"]
                    # 精炼点位文本
                    raw_levels = info.get("levels", "")
                    clean_lv = raw_levels.replace("做空区: ", "空:").replace("支撑区: ", "支:").replace("止损参考: ", "损:").replace("观察阻力: ", "阻:").replace("防守底线:", "守:")
                    if len(clean_lv) > W_LEVELS:
                        clean_lv = clean_lv[:W_LEVELS-2] + ".."

                    row = (
                        f"{pad_display(name, W_NAME)} | "
                        f"{pad_display(role, W_ROLE)} | "
                        f"{pad_display(price_str, W_PRICE)} | "
                        f"{pad_display(colored_pct, W_PCT)} | "
                        f"{pad_display(zone, W_ZONE)} | "
                        f"\033[0;36m{pad_display(clean_lv, W_LEVELS)}\033[0m | "
                        f"{act}"
                    )
                    output_lines.append(row)
                else:
                    output_lines.append(f"{pad_display(name, W_NAME)} | {pad_display(role, W_ROLE)} | --- | --- | 等待中 | --- | 通道连接中")

            # AI 智能体决策中枢看板组件
            if ai_agent:
                output_lines.extend(ai_agent.get_dashboard_lines(width=cur_width))
            else:
                output_lines.append("=" * cur_width)

            # 精炼 1 行核心军规，全屏高度刚好严格控制在 22 行内！
            output_lines.append(" 💡 军规: 光链顺时针传导 | AMAT卖铲人先行 | 垃圾股暴拉逃顶 | 溢价区做空 | 每日互动守20.8")
            output_lines.append("=" * cur_width)

            sys.stdout.write("\n".join(output_lines) + "\n")
            sys.stdout.flush()

            if is_oneshot:
                if ai_agent and ai_agent._is_updating:
                    for _ in range(30):
                        if not ai_agent._is_updating:
                            break
                        time.sleep(0.1)
                break

            time.sleep(refresh_interval)

    except KeyboardInterrupt:
        pass
    finally:
        # 恢复光标并正常退出
        sys.stdout.write("\033[?25h\n")
        sys.stdout.flush()
        print("[Titan-Pulse Ultimate] 终极系统已安全休眠。猎杀者长存。")


if __name__ == "__main__":
    if "--report" in sys.argv or "--once" in sys.argv:
        render_dashboard.oneshot = True
        render_dashboard(refresh_interval=0)
    else:
        render_dashboard(refresh_interval=4)
