# Changelog

All notable changes to **Titan-Pulse & AGV Field Agent** follow [Semantic Versioning](https://semver.org/) and Conventional Commits.

## [v4.3.0] - 2026-12-23
### Changed
- **Domain split**: Extracted industrial AGV prototype and safety Eval cases into standalone repository `agv-field-agent`.
- **Single Source of Truth Eval**: `eval/run_eval.py` now imports `is_any_market_open_bjt` directly from `radar/agent.py` instead of duplicating test logic.
- **Security & Robustness Audit Fixes**:
  - Replaced `User=root` with non-root `${SUDO_USER:-$USER}` on `127.0.0.1:8888` in `radar/deploy_cloud.sh`.
  - Used constant-time `hmac.compare_digest` for Basic Auth verification in `radar/gui_server.py`.
  - Added strict whitelist/range validation (`HTTP 400`) for `/api/chart` and `/api/backtest`, plus `GET /healthz` probe endpoint.
  - Replaced dead `127.0.0.1:8085` proxy fallback and `sys.path` hack in `radar/agent.py` with clean local import and structured `logging`.
  - Removed duplicate `radar/requirements.txt`.
  - Added `escapeHtml()` XSS protection and ECharts CDN load fallback in `radar/web/index.html`.

## [v4.2.0] - 2026-12-23
### Added
- **60-case automated Eval suite** (`eval/dataset.jsonl`, `eval/run_eval.py`) covering cross-timezone scheduling (`UTC+8`), SMC/VWAP/Four Cuts logic, and AGV safety / CIDR access boundaries.
- **Failure trace postmortems** (`docs/trace_postmortem.md`) documenting Vertex AI `402→403→404→200`, Prompt staleness / weekend hallucination, and Nginx loopback auth bypass fixes.
- **Latency & cost benchmark** (`bench/bench_pipeline.py`, `docs/benchmark_latency_cost.md`) verifying `96.49%` LLM call reduction.
- **GitHub Actions CI** (`.github/workflows/eval.yml`) running `py_compile`, 60-case Eval, and secret hygiene checks on every push / PR.

### Security
- Scrubbed all real IPs, project IDs, and default credentials; enforced `.gitignore` secret isolation.

## [v4.1.0] - 2026-11-29 ~ 2026-12-16 (Pre-Git Baseline)
- Bright White-Gold Pro UI (`radar/web/index.html`) with ECharts candlestick, EMA/VWAP overlays, Martin Screener, and bidirectional backtest.
- Integrated `SOXX` anchor, real macro/credit/EPS Four Cuts indicators, `UTC+8` open-hours scheduling, and Nginx reverse-proxy Tailscale-only `/traffic` probe.
