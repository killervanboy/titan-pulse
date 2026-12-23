# Titan-Pulse & AGV Field Agent

[![Eval CI](https://github.com/killervanboy/titan-pulse/actions/workflows/eval.yml/badge.svg)](https://github.com/killervanboy/titan-pulse/actions/workflows/eval.yml)
![Version](https://img.shields.io/badge/version-v4.2.0-blue)
![Eval](https://img.shields.io/badge/eval-60%2F60%20passed-brightgreen)

面向 **AI 工程 / FDE（前线部署工程师）** 实战场景的轻量化、可复现双层智能体系统：**确定性规则状态机兜底 + 异步 LLM 认知推演**，并配套完整的云端生产部署（GCP + Nginx + Tailscale）与三大硬核工程交付物。

---

## 核心工程交付物（Quick Review for Recruiters）

| 交付物 | 文件位置 | 核心结果 |
| :--- | :--- | :--- |
| **1. 60 条边界用例自动化评测（Eval）** | [`eval/dataset.jsonl`](eval/dataset.jsonl) · [`eval/run_eval.py`](eval/run_eval.py) · [`eval/results_latest.json`](eval/results_latest.json) | 覆盖跨时区开闭市边界、SMC/VWAP/四刀状态判定、AGV 避障安全红线与内网鉴权，实测 **`60/60 (100.0%)` · `3.27 ms`** |
| **2. 脱敏真实故障 Trace 排查复盘** | [`docs/trace_postmortem.md`](docs/trace_postmortem.md) | 完整复盘 Vertex AI `402→403→404→200` 鉴权链、Prompt 静态阈值复读与周末时间幻觉、Nginx 反代源 IP 绕过风险 |
| **3. 端到端延迟与成本压测表** | [`docs/benchmark_latency_cost.md`](docs/benchmark_latency_cost.md) · [`bench/bench_pipeline.py`](bench/bench_pipeline.py) | SMC 计算 `P95 = 0.0368 ms`，11 标的并发拉取 `P50 = 885.6 ms`；开市调度将 Vertex AI 调用量降低 **`96.49%`**（月估费用 `¥1,905 → ¥66.9 JPY`） |

---

## 系统架构

```text
User / Mobile
     │
     ▼
Nginx (:80 Reverse Proxy)
 ├── /traffic  ── Tailscale CIDR (100.64.0.0/10) 门禁 + 独立账号 ──▶ VPS 探针面板
 └── /         ── Basic Auth ──▶ Titan-Pulse (127.0.0.1:8888, ThreadingHTTPServer)
                                   ├── 并发数据引擎 (ThreadPoolExecutor + Connection Pool)
                                   ├── 确定性规则层 (SMC / FVG / 三锚 VWAP / 宏观四刀)
                                   ├── 双向回测与 Martin 4 级选股扫描器
                                   └── 异步 AI 决策中枢 (Vertex AI OAuth2 JWT + 开市 30m 调度)
```

---

## 目录结构

```text
titan-pulse/
├── radar/
│   ├── gui_server.py       # 多线程 Web 服务、60s K线缓存、回测/选股/四刀 API
│   ├── pulse_ultimate.py   # 11 标的并发拉取、SMC/FVG/VWAP 微观结构计算
│   ├── agent.py            # UTC+8 跨时区开闭市调度与异步 LLM 推演
│   ├── vertex_llm.py       # Service Account OAuth2 JWT 签发与 50min Token 缓存
│   ├── agv_rag_demo.py     # 工业 AGV 故障诊断 RAG 最小原型（防幻觉低温度约束）
│   ├── deploy_cloud.sh     # systemd 守护进程一键部署模板
│   └── web/index.html      # 亮白金专业版 ECharts K 线与回测前端
├── eval/                   # 60 条自动化边界评测集与运行脚本
├── bench/                  # 延迟与成本压测脚本
└── docs/                   # 真实故障 Trace 复盘与压测报告
```

---

## 快速运行（零 API 密钥可复现评测）

```bash
pip install -r requirements.txt

# 1. 运行 60 条自动化边界评测
python3 eval/run_eval.py

# 2. 运行本地计算与实时并发拉取压测
python3 bench/bench_pipeline.py

# 3. 启动 Web 量化工作站 (http://127.0.0.1:8888)
cd radar && ./start_gui.sh
```

> 如需启用 Vertex AI 在线推理，请自行将 GCP Service Account JSON 放置于 `~/.dsh/gcp_vertex_sa.json`（已加入 `.gitignore`，严禁提交任何密钥至仓库）。
