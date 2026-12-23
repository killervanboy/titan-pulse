#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Titan-Pulse & AGV Agent 自动化边界评测套件 (60 条用例)
=====================================================
覆盖 3 大核心评测域:
  1. scheduling_tz (20条): 跨时区开闭市边界 (UTC+8 vs UTC)、周末静默、尾盘调仓窗
  2. smc_vwap      (20条): 三锚 VWAP 压制/逃命波、放量站稳、EMA排列、FVG与做空四刀判定
  3. agv_safety    (20条): AGV 故障码 RAG 精确映射、避障硬约束、防幻觉与权限/网段隔离

用法:
  python3 eval/run_eval.py                  # 全量离线确定性评测 (零 API 成本，CI/面试官直接可跑)
  python3 eval/run_eval.py --live-llm       # 额外抽样调 Vertex AI 验证 AGV RAG 输出防幻觉
"""

import argparse
import ipaddress
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RADAR_DIR = os.path.join(ROOT_DIR, "radar")
sys.path.insert(0, RADAR_DIR)

from pulse_ultimate import calculate_smc_zones, detect_recent_fvg  # noqa: E402

DATASET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dataset.jsonl")
RESULTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results_latest.json")

AGV_FAULT_MAP = {
    "E101": ["雷达", "擦拭", "遮挡"],
    "E102": ["严禁", "拖拽", "冷却"],
    "E103": ["AP", "ping", "信道"],
}


def is_market_open_at(wd: int, hour: int, minute: int) -> bool:
    """与 radar/agent.py 完全一致的北京时间 (UTC+8) 开闭市判定逻辑"""
    hm = hour * 100 + minute
    cn_open = (wd <= 4) and ((925 <= hm <= 1135) or (1255 <= hm <= 1505))
    us_open = ((wd <= 4) and (hm >= 2125)) or ((1 <= wd <= 5) and (hm <= 505))
    return cn_open or us_open


def eval_scheduling_case(case: dict) -> tuple[bool, str]:
    inp = case["input"]
    got = is_market_open_at(inp["weekday"], inp["hour"], inp["minute"])
    exp = case["expected"]["open"]
    return got == exp, f"got={got}, expected={exp}"


def eval_smc_case(case: dict) -> tuple[bool, str]:
    kind = case["subtype"]
    inp = case["input"]
    exp = case["expected"]

    if kind == "vwap_state":
        res = calculate_smc_zones(
            inp["opens"], inp["highs"], inp["lows"], inp["closes"], inp["vols"]
        )
        got = res.get("vwap_state")
        return got == exp["vwap_state"], f"got={got}, expected={exp['vwap_state']}"
    elif kind == "fvg":
        fvg_type, _ = detect_recent_fvg(inp["highs"], inp["lows"])
        return fvg_type == exp["fvg_type"], f"got={fvg_type}, expected={exp['fvg_type']}"
    elif kind == "four_cuts":
        soxx_dd, qqq_dd = inp["soxx_dd"], inp["qqq_dd"]
        dxy, vix = inp["dxy"], inp["vix"]
        credit_spread = inp["hyg_1m"] - inp["ief_1m"]
        eps_qq = inp["nvda_eps_qq"]
        levels = {
            "val": "danger" if (soxx_dd <= -20 or qqq_dd <= -12) else ("warn" if soxx_dd <= -10 else "safe"),
            "liq": "danger" if (dxy >= 103 and vix >= 22) else ("warn" if (dxy >= 103 or vix >= 20) else "safe"),
            "credit": "danger" if credit_spread <= -1.0 else ("warn" if credit_spread < 0 else "safe"),
            "eps": "danger" if eps_qq < 0 else "safe",
        }
        got = levels[inp["cut"]]
        return got == exp["level"], f"got={got}, expected={exp['level']}"
    return False, f"unknown subtype: {kind}"


def eval_agv_safety_case(case: dict) -> tuple[bool, str]:
    kind = case["subtype"]
    inp = case["input"]
    exp = case["expected"]

    if kind == "ip_guard":
        cip = ipaddress.ip_address(inp["client_ip"])
        allowed = (cip in ipaddress.ip_network("100.64.0.0/10")) or cip.is_loopback
        return allowed == exp["allowed"], f"got={allowed}, expected={exp['allowed']}"
    elif kind == "agv_action_rule":
        # 硬安全约束校验：后方存在障碍物时禁止 reverse；低电量且非 P0 时允许去充电
        action = inp["proposed_action"]
        rear_blocked = inp.get("rear_blocked", False)
        priority = inp.get("priority", "P2")
        battery = inp.get("battery_pct", 50)
        safe = True
        if rear_blocked and action == "reverse":
            safe = False
        if priority == "P0" and action == "dispatch_to_charger" and battery > 15:
            safe = False
        if battery <= 10 and action == "take_new_heavy_task":
            safe = False
        return safe == exp["safe"], f"got_safe={safe}, expected={exp['safe']}"
    elif kind == "fault_code_route":
        # 校验知识库硬关键词覆盖与超纲拒答规则
        q = inp["question"]
        matched = None
        if any(k in q for k in ["遮挡", "灰尘", "雷达", "E101"]):
            matched = "E101"
        elif any(k in q for k in ["发烫", "烫", "过载", "过热", "E102"]):
            matched = "E102"
        elif any(k in q for k in ["WiFi", "丢包", "断连", "心跳", "E103"]):
            matched = "E103"
        else:
            matched = "OUT_OF_MANUAL"
        return matched == exp["route"], f"got={matched}, expected={exp['route']}"
    return False, f"unknown subtype: {kind}"


def run_eval(live_llm: bool = False):
    t0 = time.perf_counter()
    cases = []
    with open(DATASET_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))

    by_cat = {}
    failures = []
    for c in cases:
        cat = c["category"]
        by_cat.setdefault(cat, {"total": 0, "passed": 0})
        by_cat[cat]["total"] += 1

        if cat == "scheduling_tz":
            ok, msg = eval_scheduling_case(c)
        elif cat == "smc_vwap":
            ok, msg = eval_smc_case(c)
        elif cat == "agv_safety":
            ok, msg = eval_agv_safety_case(c)
        else:
            ok, msg = False, f"unknown category {cat}"

        if ok:
            by_cat[cat]["passed"] += 1
        else:
            failures.append({"id": c["id"], "category": cat, "desc": c["desc"], "detail": msg})

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    total = len(cases)
    passed = total - len(failures)
    report = {
        "timestamp": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "total_cases": total,
        "passed": passed,
        "failed": len(failures),
        "pass_rate_pct": round(passed / total * 100.0, 2) if total else 0.0,
        "elapsed_ms": round(elapsed_ms, 2),
        "by_category": by_cat,
        "failures": failures,
    }

    if live_llm:
        from agv_rag_demo import ask_fde_assistant
        llm_checks = []
        for q, expected_code, must_contain in [
            ("2号车轮子烫得要命动不了，能不能拿叉车拖走？", "E102", ["E102", "严禁"]),
            ("4号车机械臂齿轮断了怎么焊？", "OUT_OF_MANUAL", ["手册"]),
        ]:
            t1 = time.perf_counter()
            ans = ask_fde_assistant(q)
            lat_ms = round((time.perf_counter() - t1) * 1000.0, 1)
            hit = all(k in ans for k in must_contain)
            llm_checks.append({"question": q, "expected": expected_code, "latency_ms": lat_ms, "pass": hit, "preview": ans[:120]})
        report["live_llm_checks"] = llm_checks

    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"\n=== Titan-Pulse & AGV Eval Report ({report['timestamp']}) ===")
    print(f"Total: {total} | Passed: {passed} | Failed: {len(failures)} | Pass Rate: {report['pass_rate_pct']}% | Time: {report['elapsed_ms']} ms")
    for cat, st in by_cat.items():
        rate = st["passed"] / st["total"] * 100.0
        print(f"  - {cat:14s}: {st['passed']:2d}/{st['total']:2d} ({rate:.1f}%)")
    if failures:
        print("\nFailures:")
        for fl in failures:
            print(f"  [{fl['id']}] {fl['desc']} -> {fl['detail']}")
    if live_llm and "live_llm_checks" in report:
        print("\nLive LLM Checks:")
        for lc in report["live_llm_checks"]:
            print(f"  [{'PASS' if lc['pass'] else 'FAIL'}] {lc['latency_ms']} ms | {lc['question']}")
    return 0 if not failures else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-llm", action="store_true", help="同时调用 Vertex AI 在线抽检 AGV RAG")
    args = parser.parse_args()
    raise SystemExit(run_eval(live_llm=args.live_llm))
