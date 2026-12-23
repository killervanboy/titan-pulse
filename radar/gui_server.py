#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Titan-Pulse Pro v4.0 (Binance Dark Terminal Edition)
====================================================
- ThreadingHTTPServer 多线程并发无阻塞架构
- 内置 KLINE_CACHE (60s TTL) + _SINA_SESSION (trust_env=False 绕过代理超时)
- 提供 /api/data, /api/chart, /api/backtest, /api/screener, /api/ai_refresh
- 集成 SOXX 半导总锚、三锚 VWAP 压制识别、Martin Luk 选股战力榜与 SMC+VWAP 回测引擎
"""

import base64
import hmac
import json
import logging
import os
import re
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import requests

try:
    from pulse_ultimate import (
        WATCHLIST,
        analyze_three_macro_radars,
        fetch_all_watchlist_concurrently,
        _extract_aligned_ohlcv,
    )
    from agent import TitanAnalystAgent
except ImportError:
    from radar.pulse_ultimate import (
        WATCHLIST,
        analyze_three_macro_radars,
        fetch_all_watchlist_concurrently,
        _extract_aligned_ohlcv,
    )
    from radar.agent import TitanAnalystAgent

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("titan.server")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML_PATH = os.path.join(BASE_DIR, "web", "index.html")

_SINA_SESSION = requests.Session()
_SINA_SESSION.trust_env = False
_SINA_SESSION.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) TitanPulse/4.0"})

_YAHOO_SESSION = requests.Session()
_YAHOO_SESSION.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) TitanPulse/4.0"})

_KLINE_CACHE = {}
_KLINE_LOCK = threading.Lock()
KLINE_CACHE_TTL = 60

_MACRO_CACHE = {"ts": 0, "data": {}}
_MACRO_LOCK = threading.Lock()
_FUND_CACHE = {"ts": 0, "data": {}}
_FUND_LOCK = threading.Lock()


def fetch_broad_drawdown_and_eps():
    """拉取广谱市值52周高点回撤 (QQQ, SOXX) 与真实财报盈利数据 (NVDA, AMD, AMAT)，缓存5分钟"""
    now = time.time()
    with _FUND_LOCK:
        if _FUND_CACHE["data"] and (now - _FUND_CACHE["ts"] < 300):
            return _FUND_CACHE["data"]

    out = {"drawdown": {}, "eps": {}}
    for sym in ["QQQ", "SOXX"]:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=1y"
            r = _YAHOO_SESSION.get(url, timeout=5).json()
            res = r.get("chart", {}).get("result")
            if res:
                p = res[0]["meta"]["regularMarketPrice"]
                highs = [h for h in res[0]["indicators"]["quote"][0].get("high", []) if h is not None]
                h52 = max(highs) if highs else p
                dd = ((p - h52) / h52 * 100.0) if h52 > 0 else 0.0
                out["drawdown"][sym] = {"cur": p, "h52": h52, "dd_pct": dd}
        except Exception:
            pass

    for sym in ["NVDA", "AMD", "AMAT"]:
        try:
            r = _YAHOO_SESSION.get(
                f"https://finviz.com/quote.ashx?t={sym}",
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"},
                timeout=6,
            )
            html = r.text
            pairs = re.findall(
                r'>(P/E|Forward P/E|EPS \(ttm\)|EPS next Y|EPS Q/Q|Sales Q/Q)<.*?<td[^>]*>(.*?)</td>',
                html,
                re.S,
            )
            clean = {re.sub(r"<[^>]+>", "", k).strip(): re.sub(r"<[^>]+>", "", v).strip() for k, v in pairs}
            if clean:
                out["eps"][sym] = clean
        except Exception:
            pass

    if out["drawdown"] or out["eps"]:
        with _FUND_LOCK:
            _FUND_CACHE["ts"] = now
            _FUND_CACHE["data"] = out
    return out


def fetch_macro_credit_metrics():
    """拉取真实宏观流动性与信用违约利差代理数据 (^TNX, ^VIX, DX-Y.NYB, HYG, IEF)"""
    now = time.time()
    with _MACRO_LOCK:
        if _MACRO_CACHE["data"] and (now - _MACRO_CACHE["ts"] < 60):
            return _MACRO_CACHE["data"]

    out = {}
    for sym in ["^TNX", "^VIX", "DX-Y.NYB", "HYG", "IEF"]:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=1mo"
            r = _YAHOO_SESSION.get(url, timeout=4).json()
            res = r.get("chart", {}).get("result")
            if res:
                price = res[0].get("meta", {}).get("regularMarketPrice")
                closes = [c for c in res[0]["indicators"]["quote"][0].get("close", []) if c is not None]
                chg_1m = ((closes[-1] - closes[0]) / closes[0] * 100.0) if len(closes) >= 2 and closes[0] > 0 else 0.0
                out[sym] = {"price": price, "chg_1m": chg_1m}
        except Exception:
            pass

    if out:
        with _MACRO_LOCK:
            _MACRO_CACHE["ts"] = now
            _MACRO_CACHE["data"] = out
    return out


def calc_ema(values, period):
    """计算指数移动平均线 (EMA)"""
    if not values:
        return []
    k = 2.0 / (period + 1)
    ema = [round(values[0], 3)]
    for v in values[1:]:
        ema.append(round(v * k + ema[-1] * (1.0 - k), 3))
    return ema


def calc_vwap_series(highs, lows, closes, vols, window=20):
    """计算滚动 VWAP 均价线"""
    out = []
    for idx in range(len(closes)):
        start = max(0, idx - window + 1)
        num, den = 0.0, 0.0
        for h, l, c, v in zip(highs[start:idx + 1], lows[start:idx + 1], closes[start:idx + 1], vols[start:idx + 1]):
            if v and v > 0:
                num += ((h + l + c) / 3.0) * v
                den += v
        out.append(round(num / den, 3) if den > 0 else round(closes[idx], 3))
    return out


def fetch_kline_series(code, scale="240", datalen=80):
    """带 60 秒缓存的 K 线拉取器，兼容 A 股新浪与美股 Yahoo"""
    cache_key = (code, str(scale), int(datalen))
    now = time.time()
    with _KLINE_LOCK:
        cached = _KLINE_CACHE.get(cache_key)
        if cached and (now - cached["ts"] < KLINE_CACHE_TTL):
            return cached["data"]

    dates, opens, highs, lows, closes, vols = [], [], [], [], [], []
    is_cn = code.startswith("sz") or code.startswith("sh")

    try:
        if is_cn:
            url = (
                "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_data=/"
                f"CN_MarketDataService.getKLineData?symbol={code}&scale={scale}&ma=no&datalen={datalen}"
            )
            r = _SINA_SESSION.get(url, timeout=5)
            text = r.text
            if "=(" in text:
                raw_json = text.split("=(", 1)[1].rsplit(");", 1)[0]
                bars = json.loads(raw_json)
                for b in bars:
                    dates.append(b["day"])
                    opens.append(float(b["open"]))
                    highs.append(float(b["high"]))
                    lows.append(float(b["low"]))
                    closes.append(float(b["close"]))
                    vols.append(float(b.get("volume", 0)))
        else:
            interval = "1d" if str(scale) == "240" else "15m"
            rng = "6mo" if interval == "1d" else "5d"
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}?interval={interval}&range={rng}"
            r = _YAHOO_SESSION.get(url, timeout=5).json()
            res = r.get("chart", {}).get("result")
            if res:
                ts_list = res[0].get("timestamp", [])
                q = res[0]["indicators"]["quote"][0]
                raw_o = q.get("open", [])
                raw_h = q.get("high", [])
                raw_l = q.get("low", [])
                raw_c = q.get("close", [])
                raw_v = q.get("volume", [])
                for ts, o, h, l, c, v in zip(ts_list, raw_o, raw_h, raw_l, raw_c, raw_v):
                    if o is not None and h is not None and l is not None and c is not None:
                        fmt = "%m-%d" if interval == "1d" else "%m-%d %H:%M"
                        dates.append(datetime.fromtimestamp(ts).strftime(fmt))
                        opens.append(float(o))
                        highs.append(float(h))
                        lows.append(float(l))
                        closes.append(float(c))
                        vols.append(float(v) if v is not None else 0.0)
                if len(dates) > datalen:
                    dates = dates[-datalen:]
                    opens = opens[-datalen:]
                    highs = highs[-datalen:]
                    lows = lows[-datalen:]
                    closes = closes[-datalen:]
                    vols = vols[-datalen:]
    except Exception:
        pass

    if not closes:
        return None

    ema9 = calc_ema(closes, 9)
    ema21 = calc_ema(closes, 21)
    vwap_line = calc_vwap_series(highs, lows, closes, vols, window=20)
    ohlc = [[round(o, 3), round(c, 3), round(l, 3), round(h, 3)] for o, h, l, c in zip(opens, highs, lows, closes)]

    payload = {
        "code": code,
        "dates": dates,
        "ohlc": ohlc,
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "volumes": vols,
        "ema9": ema9,
        "ema21": ema21,
        "vwap_line": vwap_line,
    }
    with _KLINE_LOCK:
        _KLINE_CACHE[cache_key] = {"ts": now, "data": payload}
    return payload


def run_smc_vwap_backtest(code, scale="240"):
    """双向顺势回测引擎：多头缩量回踩低吸 + 空头三锚VWAP压制做空"""
    kdata = fetch_kline_series(code, scale=scale, datalen=90)
    if not kdata or len(kdata["closes"]) < 25:
        return {"error": "K线样本不足，无法回测"}

    dates = kdata["dates"]
    opens = kdata["opens"]
    highs = kdata["highs"]
    lows = kdata["lows"]
    closes = kdata["closes"]
    vols = kdata["volumes"]
    ema9 = kdata["ema9"]
    ema21 = kdata["ema21"]
    vwap = kdata["vwap_line"]

    pos_side = None  # "LONG" or "SHORT"
    entry_price = 0.0
    entry_date = ""
    entry_reason = ""
    equity = 1.0
    peak_eq = 1.0
    max_dd = 0.0
    equity_curve = []
    equity_dates = []
    trades = []

    for i in range(21, len(closes)):
        c = closes[i]
        o = opens[i]
        h = highs[i]
        l = lows[i]
        bar_rng = h - l if h > l else 0.001
        v_prev = sum(vols[max(0, i - 10):i]) / max(1, min(10, i))
        vol_ratio = vols[i] / v_prev if v_prev > 0 else 1.0

        if pos_side is None:
            # 多头：9EMA > 21EMA，价格回踩靠近 21EMA/VWAP 下沿企稳收回 (低吸不追高)
            near_support = (l <= max(ema21[i], vwap[i]) * 1.015) and (c >= ema21[i] * 0.985)
            bull_candle = (c > o) or ((min(c, o) - l) >= bar_rng * 0.35)
            if ema9[i] > ema21[i] and near_support and bull_candle:
                pos_side = "LONG"
                entry_price = c
                entry_date = dates[i]
                entry_reason = "多头回踩21EMA低吸"
            # 空头 (太空之王规则)：9EMA < 21EMA，反弹测试 VWAP/21EMA 受压收阴或上影线
            elif ema9[i] < ema21[i]:
                tested_res = (h >= min(vwap[i], ema21[i]) * 0.99)
                vwap_reject = (c < vwap[i]) and ((c < o) or ((h - max(c, o)) >= bar_rng * 0.35))
                if tested_res and vwap_reject:
                    pos_side = "SHORT"
                    entry_price = c
                    entry_date = dates[i]
                    entry_reason = "空头VWAP压制开空"
        else:
            if pos_side == "LONG":
                pnl = (c - entry_price) / entry_price
                stop_hit = pnl <= -0.05 or (c < ema21[i] * 0.975)
                take_profit = pnl >= 0.14 or (c > ema9[i] * 1.08 and c < o)
                exit_flag = stop_hit or take_profit or (i == len(closes) - 1)
                reason = "跌破21EMA止损" if stop_hit else ("波段止盈" if take_profit else "期末平仓")
            else:
                pnl = (entry_price - c) / entry_price
                stop_hit = pnl <= -0.05 or (c > ema21[i] * 1.025 and vol_ratio >= 1.1)
                take_profit = pnl >= 0.14 or (ema9[i] > ema21[i])
                exit_flag = stop_hit or take_profit or (i == len(closes) - 1)
                reason = "放量站上21EMA止损(伯里条款)" if stop_hit else ("空单止盈/趋势反转" if take_profit else "期末平仓")

            if exit_flag:
                equity *= (1.0 + pnl)
                trades.append({
                    "side": pos_side,
                    "entry_date": entry_date,
                    "exit_date": dates[i],
                    "entry_price": entry_price,
                    "exit_price": c,
                    "pnl_pct": pnl * 100.0,
                    "reason": f"{entry_reason} → {reason}",
                })
                pos_side = None

        if pos_side == "LONG":
            cur_eq = equity * (c / entry_price)
        elif pos_side == "SHORT":
            cur_eq = equity * (1.0 + (entry_price - c) / entry_price)
        else:
            cur_eq = equity

        peak_eq = max(peak_eq, cur_eq)
        dd = (peak_eq - cur_eq) / peak_eq * 100.0 if peak_eq > 0 else 0.0
        max_dd = max(max_dd, dd)
        equity_curve.append(round(cur_eq, 4))
        equity_dates.append(dates[i])

    wins = [t for t in trades if t["pnl_pct"] > 0]
    losses = [t for t in trades if t["pnl_pct"] <= 0]
    win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    avg_win = sum(t["pnl_pct"] for t in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(t["pnl_pct"] for t in losses) / len(losses)) if losses else 1.0
    pf = (avg_win / avg_loss) if avg_loss > 0 else avg_win

    return {
        "code": code,
        "total_return_pct": (equity - 1.0) * 100.0,
        "win_rate": win_rate,
        "max_drawdown_pct": max_dd,
        "profit_factor": pf,
        "trade_count": len(trades),
        "trades": trades[::-1],
        "equity_curve": equity_curve,
        "equity_dates": equity_dates,
    }


def run_martin_screener(latest_data):
    """Martin Luk 4 级选股扫描引擎 (ADR% + 9/21 EMA + 距60日高点 + VWAP)"""
    items = []
    for w in WATCHLIST:
        code = w["code"]
        kdata = fetch_kline_series(code, scale="240", datalen=60)
        if not kdata or len(kdata["closes"]) < 21:
            continue
        closes = kdata["closes"]
        highs = kdata["highs"]
        lows = kdata["lows"]
        ema9 = kdata["ema9"][-1]
        ema21 = kdata["ema21"][-1]
        cur = closes[-1]

        # 20日 ADR%
        adr_list = [((h - l) / l * 100.0) for h, l in zip(highs[-20:], lows[-20:]) if l > 0]
        adr_pct = sum(adr_list) / len(adr_list) if adr_list else 0.0

        # 距60周期高点距离
        h60 = max(highs)
        dist_high_pct = (cur - h60) / h60 * 100.0 if h60 > 0 else 0.0

        ema_aligned = (cur > ema9 > ema21)
        risk_1r_pct = max(0.5, (cur - lows[-1]) / cur * 100.0) if cur > 0 else 2.0

        score = 40
        if adr_pct >= 4.0:
            score += 25
        elif adr_pct >= 3.0:
            score += 10
        if ema_aligned:
            score += 20
        if dist_high_pct >= -15.0:
            score += 15
        elif dist_high_pct >= -25.0:
            score += 8

        info = latest_data.get(code, {})
        vwap_state = info.get("vwap_state", "")
        if "站稳" in vwap_state:
            score += 5
        elif "压制" in vwap_state:
            score -= 10

        score = max(0, min(100, score))
        if score >= 80:
            tier = "TIER_1"
        elif score >= 60:
            tier = "TIER_2"
        else:
            tier = "TIER_3"

        items.append({
            "code": code,
            "name": w["name"],
            "tier": tier,
            "score": score,
            "adr_pct": adr_pct,
            "ema_aligned": ema_aligned,
            "dist_high_pct": dist_high_pct,
            "vwap_state": vwap_state or "--",
            "risk_1r_pct": risk_1r_pct,
        })

    items.sort(key=lambda x: x["score"], reverse=True)
    return {"items": items}


class GuiState:
    def __init__(self):
        self.lock = threading.Lock()
        self.agent = TitanAnalystAgent()
        self.latest_data = {}
        self.r1 = "初始化中..."
        self.r2 = "初始化中..."
        self.r3 = "初始化中..."
        self.last_update = "--:--:--"
        self.count = 0
        self.is_fetching = False

    def update_snapshot(self):
        with self.lock:
            if self.is_fetching:
                return
            self.is_fetching = True
        try:
            results_map = fetch_all_watchlist_concurrently()
            r1, r2, r3 = analyze_three_macro_radars(results_map)
            with self.lock:
                self.count += 1
                self.latest_data = results_map
                self.r1 = r1
                self.r2 = r2
                self.r3 = r3
                self.last_update = datetime.now().strftime("%H:%M:%S")

            has_sweep = any("扫损" in (results_map.get(k, {}).get("action") or "") for k in results_map)
            reason = "COLD_BOOT" if self.count == 1 else ("SMC_SWEEP" if has_sweep else "PERIODIC")
            self.agent.trigger_analysis(results_map, r1, r2, r3, reason=reason, four_cuts=self._build_four_cuts(results_map))
        finally:
            with self.lock:
                self.is_fetching = False

    def _build_four_cuts(self, data_map):
        macro_m = fetch_macro_credit_metrics()
        fund_m = fetch_broad_drawdown_and_eps()
        dd_map = fund_m.get("drawdown", {})
        eps_map = fund_m.get("eps", {})

        qqq_dd = dd_map.get("QQQ", {}).get("dd_pct", 0.0)
        soxx_dd = dd_map.get("SOXX", {}).get("dd_pct", 0.0)
        tnx_p = macro_m.get("^TNX", {}).get("price") or 0.0
        vix_p = macro_m.get("^VIX", {}).get("price") or 0.0
        dxy_p = macro_m.get("DX-Y.NYB", {}).get("price") or 0.0
        dxy_1m = macro_m.get("DX-Y.NYB", {}).get("chg_1m") or 0.0
        hyg_1m = macro_m.get("HYG", {}).get("chg_1m") or 0.0
        ief_1m = macro_m.get("IEF", {}).get("chg_1m") or 0.0
        credit_spread_chg = hyg_1m - ief_1m

        nvda_eps = eps_map.get("NVDA", {})
        amd_eps = eps_map.get("AMD", {})
        nvda_qq = nvda_eps.get("EPS Q/Q", "--")
        nvda_fpe = nvda_eps.get("Forward P/E", "--")
        amd_qq = amd_eps.get("EPS Q/Q", "--")

        try:
            eps_contracting = float(str(nvda_qq).replace("%", "").strip()) < 0
        except Exception:
            eps_contracting = False

        return [
            {
                "name": "第一刀 · 市值/估值刀 (52周回撤)",
                "status": "广谱市值大幅回撤" if (soxx_dd <= -20 or qqq_dd <= -12) else ("局部回撤" if soxx_dd <= -10 else "高点附近"),
                "level": "danger" if (soxx_dd <= -20 or qqq_dd <= -12) else ("warn" if soxx_dd <= -10 else "safe"),
                "detail": f"QQQ距高点 {qqq_dd:+.1f}% · SOXX距高点 {soxx_dd:+.1f}% (10Y {tnx_p:.2f}%)"
            },
            {
                "name": "第二刀 · 流动性刀 (美元/VIX)",
                "status": "流动性收紧抽血" if (dxy_p >= 103 and vix_p >= 22) else ("局部收紧" if (dxy_p >= 103 or vix_p >= 20) else "流动性充裕"),
                "level": "danger" if (dxy_p >= 103 and vix_p >= 22) else ("warn" if (dxy_p >= 103 or vix_p >= 20) else "safe"),
                "detail": f"DXY {dxy_p:.2f}({dxy_1m:+.1f}%) · VIX {vix_p:.1f}"
            },
            {
                "name": "第三刀 · 信用刀 (违约利差)",
                "status": "违约利差走阔" if credit_spread_chg <= -1.0 else ("信用边际走弱" if credit_spread_chg < 0 else "信用稳定"),
                "level": "danger" if credit_spread_chg <= -1.0 else ("warn" if credit_spread_chg < 0 else "safe"),
                "detail": f"垃圾债HYG {hyg_1m:+.2f}% vs 国债IEF {ief_1m:+.2f}% (利差{credit_spread_chg:+.2f}%)"
            },
            {
                "name": "第四刀 · 盈利刀 (财报EPS)",
                "status": "盈利负增长/下杀" if eps_contracting else "EPS仍高增(刀未劈下)",
                "level": "danger" if eps_contracting else "safe",
                "detail": f"NVDA EPS同比 {nvda_qq} (Fwd PE {nvda_fpe}) · AMD {amd_qq}"
            },
        ]

    def get_json_payload(self):
        clean_ansi = lambda s: re.sub(r"\033\[[0-9;]*m", "", str(s))
        with self.lock:
            tickers = []
            for item in WATCHLIST:
                code = item["code"]
                info = self.latest_data.get(code, {})
                zone_str = clean_ansi(info.get("zone", ""))
                zone_raw = "PREMIUM" if "溢价" in zone_str else ("DISCOUNT" if "折价" in zone_str else "EQUILIBRIUM")
                htf_str = clean_ansi(info.get("htf", ""))
                htf_raw = "BULL" if "多头" in htf_str else ("BEAR" if "空头" in htf_str else "RANGE")

                tickers.append({
                    "name": item["name"],
                    "code": code,
                    "role": item["role"],
                    "price": round(info["price"], 2) if info.get("price") is not None else None,
                    "change_pct": round(info.get("change_pct", 0.0), 2),
                    "zone": zone_raw,
                    "htf": htf_raw,
                    "vwap": info.get("vwap"),
                    "vol_ratio": info.get("vol_ratio"),
                    "vwap_state": info.get("vwap_state", ""),
                    "action": clean_ansi(info.get("action", "数据同步中")),
                    "levels": clean_ansi(info.get("levels", "")),
                })

            four_cuts = self._build_four_cuts(self.latest_data)

            return {
                "count": self.count,
                "timestamp": self.last_update,
                "optical_clock": clean_ansi(self.r1),
                "semi_clock": clean_ansi(self.r2),
                "liquidity_clock": clean_ansi(self.r3),
                "four_cuts": four_cuts,
                "tickers": tickers,
                "ai": {
                    "model": self.agent.active_model_name,
                    "updating": self.agent._is_updating,
                    "time": self.agent.last_briefing_time or "--:--:--",
                    "briefing": self.agent.last_briefing,
                    "reason": self.agent.last_trigger_reason,
                },
            }


STATE = GuiState()


class TitanGuiHandler(BaseHTTPRequestHandler):
    def _check_auth(self):
        pw = os.environ.get("TITAN_PASS", "").strip()
        if not pw:
            return True
        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
                if ":" in decoded and hmac.compare_digest(decoded.split(":", 1)[1], pw):
                    return True
            except Exception as exc:
                logger.warning("Malformed Authorization header: %s", exc)
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Titan-Pulse Pro"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Authentication required")
        return False

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/healthz":
            self._send_json({"status": "ok", "count": STATE.count})
            return

        if not self._check_auth():
            return

        if path == "/" or path == "/index.html":
            with open(INDEX_HTML_PATH, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content)
        elif path == "/api/data":
            self._send_json(STATE.get_json_payload())
        elif path == "/api/chart":
            code = qs.get("code", ["SOXX"])[0].strip()
            scale = qs.get("scale", ["240"])[0].strip()
            valid_codes = {w["code"] for w in WATCHLIST}
            if code not in valid_codes:
                self._send_json({"error": "不支持的标的"}, status=400)
                return
            if scale not in {"15", "240"}:
                self._send_json({"error": "仅支持 15 或 240 周期"}, status=400)
                return
            try:
                datalen = max(10, min(200, int(qs.get("datalen", ["80"])[0])))
            except ValueError:
                self._send_json({"error": "datalen 必须为整数"}, status=400)
                return
            data = fetch_kline_series(code, scale=scale, datalen=datalen)
            self._send_json(data or {"error": "暂无K线数据"})
        elif path == "/api/backtest":
            code = qs.get("code", ["SOXX"])[0].strip()
            scale = qs.get("scale", ["240"])[0].strip()
            valid_codes = {w["code"] for w in WATCHLIST}
            if code not in valid_codes or scale not in {"15", "240"}:
                self._send_json({"error": "非法的回测参数"}, status=400)
                return
            self._send_json(run_smc_vwap_backtest(code, scale=scale))
        elif path == "/api/screener":
            with STATE.lock:
                snap = dict(STATE.latest_data)
            self._send_json(run_martin_screener(snap))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if not self._check_auth():
            return
        if self.path == "/api/ai_refresh":
            with STATE.lock:
                snap = dict(STATE.latest_data)
                r1, r2, r3 = STATE.r1, STATE.r2, STATE.r3
            STATE.agent.trigger_analysis(snap, r1, r2, r3, reason="MANUAL", four_cuts=STATE._build_four_cuts(snap))
            self._send_json({"status": "ok"})
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


def run_background_worker(interval=3):
    while True:
        try:
            STATE.update_snapshot()
        except Exception:
            pass
        # 周末休市自动降频至 60 秒轮询，节省云端流量
        is_weekend = datetime.now().weekday() >= 5
        time.sleep(60 if is_weekend else interval)


def main():
    host = os.environ.get("TITAN_HOST", "127.0.0.1")
    port = int(os.environ.get("TITAN_PORT", "8888"))
    worker = threading.Thread(target=run_background_worker, args=(3,), daemon=True)
    worker.start()

    STATE.update_snapshot()

    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((host, port), TitanGuiHandler)
    url = f"http://{host}:{port}"
    print("\n=======================================================")
    print(" 🚀 [Titan-Pulse Pro v4.0] 币安暗黑专业版量化终端已就绪!")
    print(f" 🌐 本地访问地址: {url}")
    print(" 🕯️ K线图谱: ECharts 蜡烛图 + 9/21 EMA + VWAP 均价线")
    print(" 🎯 选股与回测: Martin Luk 四级战力榜 + SMC/VWAP 回测")
    print(" 🧠 AI 决策主脑: Google Vertex AI (gemini-3.5-flash-lite)")
    print("=======================================================\n")

    try:
        webbrowser.open(url)
    except Exception:
        pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Titan-Pulse Pro] 工作站已安全关闭。")


if __name__ == "__main__":
    main()
