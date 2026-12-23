#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Titan-Pulse AI 决策中枢 (Agentic Decision Core)
=================================================
职责:
1. 自动化结构化数据蒸馏: 将宏观时钟、标的动量、SMC假突破扫损(Sweep)与防守位状态打包为精简切片。
2. 大模型自动研报推演: 接入 DeepSeek / Gemini 大模型 API，严格执行冷血交易宪法。
3. 异步非阻塞执行: 依托后台守护线程运行，绝对不拖慢终端 4 秒高频刷新节拍。
4. 多维事件触发: 支持启动冷启动、15分钟周期轮动、SMC极限异动触发及手动触发。
"""

import os
import sys
import json
import time
import threading
import requests
from datetime import datetime, timedelta, timezone

# 尝试读取本地凭据
def load_llm_credentials():
    keys = {
        "deepseek": os.environ.get("DEEPSEEK_API_KEY"),
        "gemini": os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_CLOUD_API_KEY"),
        "openai": os.environ.get("OPENAI_API_KEY"),
    }
    
    cred_path = os.path.expanduser("~/.dsh/.credentials.yaml")
    if os.path.exists(cred_path):
        try:
            import yaml
            with open(cred_path, "r", encoding="utf-8") as f:
                y = yaml.safe_load(f)
                refs = y.get("refs", {}) if isinstance(y, dict) else {}
                if not keys["deepseek"] and refs.get("DEEPSEEK_API_KEY"):
                    keys["deepseek"] = refs.get("DEEPSEEK_API_KEY")
                if not keys["gemini"] and refs.get("GOOGLE_CLOUD_API_KEY"):
                    keys["gemini"] = refs.get("GOOGLE_CLOUD_API_KEY")
        except Exception:
            pass
            
    return keys


SYSTEM_PROMPT_TITAN_ANALYST = """你是顶级机构宏观与微观结构交易员【Titan-Pulse AI 战术播报员】。
你的风格：敏锐、客观、聚焦“近期与今日最新变化”，禁止重复陈年旧账或无脑喊口号。
分析框架：
1. 重点解读【做空四刀】最新动态：估值/市值52周回撤、美元/VIX流动性、HYG/IEF信用利差、以及财报EPS是否出现拐点；
2. 聚焦【近期与最新交易日主线】：严格依据 market_session 判断是否为周末休市（休市时用“上一交易日/周五”表述，绝不把休市说成“今日开盘/今日盘中”）；指出领涨/领跌、近4周动量变化及 SOXX 136.64 关键位表现；
3. 微观执行纪律：识别“缩量反弹受压于VWAP(逃命波)”与“放量站稳VWAP”的真假突破；
4. 针对每日互动(sz300766)：它早已长期运行在20.8下方，禁止每次都重复“跌破20.8立即清仓”的废话，改为客观播报其当前价格、今日涨跌、近4周趋势与VWAP强弱状态；
5. 若处于美股尾盘机械调仓窗(04:00-05:00)，提示流动性波动风险。

输出要求：
输出一段 120 字以内的中文【近期盘面与战术简报】，直接点出今日与近期最核心的变化及应对策略，禁止客套话。"""


def is_any_market_open_bjt():
    """按北京时间(UTC+8)精确判断 A股 或 美股 当前是否处于开盘交易时段（兼容云端UTC服务器）"""
    bjt = datetime.now(timezone(timedelta(hours=8)))
    wd = bjt.weekday()  # 0=周一 ... 5=周六, 6=周日
    hm = bjt.hour * 100 + bjt.minute

    # A股时段: 周一至周五 09:25-11:35, 12:55-15:05
    is_cn_open = (wd <= 4) and ((925 <= hm <= 1135) or (1255 <= hm <= 1505))
    # 美股常规交易时段: 周一至周五晚 21:25-23:59, 周二至周六凌晨 00:00-05:05
    is_us_open = ((wd <= 4) and (hm >= 2125)) or ((1 <= wd <= 5) and (hm <= 505))
    return is_cn_open or is_us_open


class TitanAnalystAgent:
    """Titan-Pulse 异步 AI 分析师智能体 (搭载 Google Vertex AI 3.5-Flash-Lite)"""
    
    def __init__(self):
        self.credentials = load_llm_credentials()
        self.last_briefing = "AI中枢初始化就绪，正在监听宏观流转与SMC异动..."
        self.last_briefing_time = None
        self.last_trigger_reason = "INIT"
        self.sa_path = os.path.expanduser("~/.dsh/gcp_vertex_sa.json")
        self.has_sa = os.path.exists(self.sa_path)
        self.vertex_key = self.credentials.get("gemini")
        self.active_model_name = "Vertex / gemini-3.5-flash-lite" if (self.has_sa or self.vertex_key) else "Rule-Engine"
        self._is_updating = False
        self._lock = threading.Lock()
        self._last_call_timestamp = 0
        self.cooldown_seconds = 1800  # 自动触发防抖冷却：30分钟一次，大幅节省GCP赠金
        
    def extract_market_state(self, results_map, r1, r2, r3, four_cuts=None):
        """将复杂的指标清洗为供 LLM 理解的致密特征切片"""
        hh_mm = time.strftime("%H:%M")
        weekday = int(time.strftime("%w"))  # 0=Sun, 6=Sat
        is_weekend = weekday in (0, 6)
        date_str = time.strftime("%Y-%m-%d")
        market_session = f"{date_str} 周{'日' if weekday == 0 else '六'}休市(以下数据为上一交易日收盘切片，播报时请说上一交易日/周五)" if is_weekend else f"{date_str} 交易日({hh_mm})"
        mech_window = ""
        if not is_weekend:
            if "03:50" <= hh_mm <= "04:10":
                mech_window = "04:00 Vol-Target波动率基金调仓窗"
            elif "04:10" < hh_mm <= "04:30":
                mech_window = "04:15 杠杆ETF再平衡调仓窗"
            elif "04:45" <= hh_mm <= "05:05":
                mech_window = "04:50 MOC收盘失衡与05:00尾盘竞价窗"

        clean_state = {
            "macro": {
                "market_session": market_session,
                "optical_clock": r1,
                "semi_capex": r2,
                "liquidity_trilogy": r3,
                "us_mech_window": mech_window or "常规时段",
                "four_cuts": [f"{c['name']}:{c['status']}({c['detail']})" for c in (four_cuts or [])],
            },
            "key_tickers": {}
        }
        
        for code in ["SOXX", "sz300766", "CRDO", "NOK", "GLW", "AMAT", "SKHY", "SOFI", "QBTS"]:
            info = results_map.get(code, {})
            if info.get("status") == "OK":
                clean_state["key_tickers"][code] = {
                    "price": round(info.get("price", 0.0), 2),
                    "day_pct": f"{info.get('change_pct', 0.0):+.2f}%",
                    "mom_4w": f"{info.get('mom_4w', 0.0):+.1f}%",
                    "vwap": round(info["vwap"], 2) if info.get("vwap") else None,
                    "vwap_state": info.get("vwap_state", ""),
                    "vol_ratio": round(info["vol_ratio"], 2) if info.get("vol_ratio") else None,
                    "action": info.get("action", "")
                }
                    
        return clean_state

    def trigger_analysis(self, results_map, r1, r2, r3, reason="PERIODIC", four_cuts=None):
        """异步非阻塞触发分析任务（非手动触发时，仅在A股/美股开盘时段且满30分钟冷却才调用）"""
        if reason != "MANUAL" and not is_any_market_open_bjt():
            return
        now = time.time()
        with self._lock:
            if self._is_updating:
                return
            # 冷却判定（手动强制触发除外）
            if reason != "MANUAL" and (now - self._last_call_timestamp < self.cooldown_seconds):
                return
            self._is_updating = True

        state_slice = self.extract_market_state(results_map, r1, r2, r3, four_cuts=four_cuts)
        t = threading.Thread(
            target=self._run_inference_worker,
            args=(state_slice, reason),
            daemon=True
        )
        t.start()

    def _call_vertex_model(self, model_id, prompt_text):
        """优先通过服务账号调用 Google Vertex AI (消耗 GCP 赠金)，失败则回退本地代理"""
        if self.has_sa:
            parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if parent_dir not in sys.path:
                sys.path.insert(0, parent_dir)
            from vertex_llm import ask_vertex
            return ask_vertex(
                prompt=f"当前实时市场切片数据:\n{prompt_text}",
                system_prompt=SYSTEM_PROMPT_TITAN_ANALYST,
                model_id=model_id,
                location="global",
                max_tokens=220,
                temperature=0.2,
                timeout=10,
            )

        proj = os.environ.get("GCP_PROJECT_ID", "YOUR_GCP_PROJECT_ID")
        url = f"http://127.0.0.1:8085/v1/projects/{proj}/locations/asia-southeast1/publishers/google/models/{model_id}:generateContent"
        headers = {
            "x-goog-api-key": self.vertex_key,
            "Content-Type": "application/json"
        }
        payload = {
            "systemInstruction": {
                "parts": [{"text": SYSTEM_PROMPT_TITAN_ANALYST}]
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": f"当前实时市场切片数据:\n{prompt_text}"}]
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 150
            }
        }
        resp = requests.post(url, headers=headers, json=payload, timeout=8)
        if resp.status_code == 200:
            data = resp.json()
            candidates = data.get("candidates", [{}])
            parts = candidates[0].get("content", {}).get("parts", [{}])
            return parts[0].get("text", "").strip()
        return None

    def _run_inference_worker(self, state_slice, reason):
        """后台推理线程：优先使用 Vertex 3.5-flash-lite 免运维免费通道"""
        try:
            prompt_content = json.dumps(state_slice, ensure_ascii=False)
            new_text = None
            
            if self.has_sa or self.vertex_key:
                # 首选: gemini-3.5-flash-lite
                for m_id in ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"]:
                    try:
                        res = self._call_vertex_model(m_id, prompt_content)
                        if res:
                            new_text = res
                            self.active_model_name = f"Vertex/{m_id}"
                            break
                    except Exception:
                        continue

            # 备选: 本地规则引擎降级兜底
            if not new_text:
                new_text = self._rule_fallback(state_slice)
                self.active_model_name = "Rule-Engine (Offline)"

            with self._lock:
                self.last_briefing = new_text
                self.last_briefing_time = time.strftime("%H:%M:%S")
                self.last_trigger_reason = reason
                self._last_call_timestamp = time.time()
        finally:
            with self._lock:
                self._is_updating = False

    def _rule_fallback(self, state_slice):
        """离线模式下的近期动态规则播报兜底"""
        t = state_slice.get("key_tickers", {})
        a_info = t.get("sz300766", {})
        soxx_info = t.get("SOXX", {})
        return f"近期盘面：SOXX现价{soxx_info.get('price','--')}({soxx_info.get('mom_4w','--')})，每日互动现价{a_info.get('price','--')}({a_info.get('day_pct','--')}, {a_info.get('vwap_state','')})，注意观察VWAP量价承接。"

    def get_dashboard_lines(self, width=110):
        """格式化输出终端看板底部组件，自动根据宽度对齐折行"""
        import unicodedata
        status_tag = "\033[1;33m[推演中...]\033[0m" if self._is_updating else "\033[1;32m[就绪/实时]\033[0m"
        time_tag = self.last_briefing_time or "--:--:--"
        
        lines = [
            "=" * width,
            f" 🤖 【TITAN-AI 智能决策中枢 | LLM DECISION CORE】 (主脑: \033[1;36m{self.active_model_name}\033[0m | 状态: {status_tag} | 触发: \033[0;37m{self.last_trigger_reason}\033[0m)",
            "-" * width,
            f" ⏱️ 战报更新: \033[1;37m{time_tag}\033[0m",
            " ⚡ 战报指令:"
        ]
        
        # 智能中文换行，单行不超过 width - 8 列
        max_line_width = max(40, width - 8)
        current_line = "    "
        current_len = 4
        for ch in self.last_briefing:
            ch_width = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if current_len + ch_width > max_line_width:
                lines.append(f"\033[1;31m{current_line}\033[0m")
                current_line = "    " + ch
                current_len = 4 + ch_width
            else:
                current_line += ch
                current_len += ch_width
        if current_line.strip():
            lines.append(f"\033[1;31m{current_line}\033[0m")
            
        lines.append("=" * width)
        return lines
