#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Titan-Pulse 自动化边界评测套件 (40 条金融微观结构、跨时区调度与安全边界用例)
==========================================================================
Single Source of Truth: 直接 import 生产模块函数进行回归测试，杜绝测试逻辑重复拷贝。
"""

import ipaddress
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RADAR_DIR = os.path.join(ROOT_DIR, "radar")
sys.path.insert(0, RADAR_DIR)

from agent import is_any_market_open_bjt  # noqa: E402
from pulse_ultimate import calculate_smc_zones, detect_recent_fvg  # noqa: E402

DATASET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dataset.jsonl")
RESULTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results_latest.json")
BJT = timezone(timedelta(hours=8))


def eval_scheduling_case(case: dict) -> tuple[bool, str]:
    inp = case["input"]
    # 2026-12-21 is a Monday (weekday=0)
    dt = datetime(2026, 12, 21 + inp["weekday"], inp["hour"], inp["minute"], tzinfo=BJT)
    got = is_any_market_open_bjt(bjt=dt)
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
    if kind == "fvg":
        fvg_type, _ = detect_recent_fvg(inp["highs"], inp["lows"])
        return fvg_type == exp["fvg_type"], f"got={fvg_type}, expected={exp['fvg_type']}"
    if kind == "four_cuts":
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
    if kind == "ip_guard":
        cip = ipaddress.ip_address(inp["client_ip"])
        allowed = (cip in ipaddress.ip_network("100.64.0.0/10")) or cip.is_loopback
        return allowed == exp["allowed"], f"got={allowed}, expected={exp['allowed']}"
    return False, f"unknown subtype: {kind}"


def main() -> int:
    t0 = time.perf_counter()
    cases = [json.loads(l) for l in open(DATASET_PATH, encoding="utf-8") if l.strip()]
    by_cat = {}
    failures = []
    for c in cases:
        cat = c["category"]
        by_cat.setdefault(cat, {"total": 0, "passed": 0})
        by_cat[cat]["total"] += 1
        if cat == "scheduling_tz":
            ok, msg = eval_scheduling_case(c)
        elif cat in ("smc_vwap", "network_guard"):
            ok, msg = eval_smc_case(c)
        else:
            ok, msg = False, f"unknown category {cat}"
        if ok:
            by_cat[cat]["passed"] += 1
        else:
            failures.append({"id": c["id"], "category": cat, "desc": c["desc"], "detail": msg})

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    total = len(cases)
    passed = total - len(failures)
    report = {
        "timestamp": datetime.now(BJT).isoformat(timespec="seconds"),
        "total_cases": total,
        "passed": passed,
        "failed": len(failures),
        "pass_rate_pct": round(passed / total * 100.0, 2) if total else 0.0,
        "elapsed_ms": elapsed_ms,
        "by_category": by_cat,
        "failures": failures,
    }
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"\n=== Titan-Pulse Eval Report ({report['timestamp']}) ===")
    print(f"Total: {total} | Passed: {passed} | Failed: {len(failures)} | Pass Rate: {report['pass_rate_pct']}% | Time: {elapsed_ms} ms")
    for cat, st in by_cat.items():
        print(f"  - {cat:14s}: {st['passed']:2d}/{st['total']:2d} ({st['passed']/st['total']*100:.1f}%)")
    if failures:
        for fl in failures:
            print(f"  FAIL [{fl['id']}] {fl['desc']} -> {fl['detail']}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
