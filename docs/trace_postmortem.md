# 脱敏真实故障 Trace 排查复盘（Failure Trace Postmortems）

本文档记录项目在真实开发与云端部署中遇到的 **3 起典型故障 Trace**（已脱敏项目编号、IP 与凭据），按 **现象 → 原始 Trace → 根因定位 → 修复方案 → 防复发门禁** 五步复盘。

---

## Trace #1：Vertex AI 认证与模型路由四连报错（402 → 403 → 404 → 200）

### 1. 现象
接入 Google Cloud 月度赠金通道调用 Gemini 模型时，连续出现 3 种不同 HTTP 错误码，AI 决策中枢被迫长期降级为离线规则引擎。

### 2. 脱敏 Trace
```text
[Attempt 1] POST generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent
  -> HTTP 402: "Your prepayment credits are depleted."

[Attempt 2] POST aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash-lite:generateContent?key=AQ.***
  -> HTTP 403: "Requests to this API aiplatform.googleapis.com ... are blocked."

[Attempt 3] POST us-central1-aiplatform.googleapis.com/v1/projects/<PROJECT_ID>/.../gemini-2.5-flash-lite:generateContent
  Header: Authorization: Bearer <SA_OAUTH2_TOKEN>
  -> HTTP 403: {"reason": "IAM_PERMISSION_DENIED", "metadata": {"permission": "aiplatform.endpoints.predict"}}

[Attempt 4] (After granting roles/aiplatform.user)
  -> HTTP 404: "Publisher model `.../models/gemini-2.5-flash-lite` was not found or your project does not have access to it."

[Attempt 5] POST aiplatform.googleapis.com/v1/projects/<PROJECT_ID>/locations/global/publishers/google/models/gemini-3.5-flash-lite:generateContent
  -> HTTP 200: {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
```

### 3. 根因定位
1. **结算隔离**：AI Studio 预付费通道（`generativelanguage`）与 GCP 赠金（Vertex AI `aiplatform`）计费池分离；
2. **鉴权模型差异**：网页生成的 API Key 默认受限且不具备 `aiplatform.endpoints.predict` 身份权限，生产级调用必须使用 **Service Account + OAuth2 JWT**；
3. **IAM 授权与生效延迟**：新建服务账号后需显式绑定 `roles/aiplatform.user`（繁体中文控制台显示名差异导致初次搜索未命中），且权限同步需约 15–60s；
4. **节点与模型名**：目标项目在 `global` 区域开放的可用模型为 `gemini-3.5-flash-lite`。

### 4. 修复与防复发
* 封装独立鉴权模块 `radar/vertex_llm.py`，使用 `PyJWT` + `cryptography` 签发 RS256 JWT 换取 OAuth2 Token，并做 **50 分钟内存缓存**，避免每次推理重复握手；
* 统一默认 `location="global"` 与 `model_id="gemini-3.5-flash-lite"`，保留规则引擎作为离线降级兜底。

---

## Trace #2：Prompt 陈旧规则复读 + 周末休市时间幻觉

### 1. 现象
1. A 股标的 `sz300766` 已长期运行在 `20.80` 下方多周，但 AI 播报每次仍报警：“现价 19.1 已跌破 20.8 绝对生命绳，立即清仓斩仓！”；
2. 在**周日休市**期间，AI 播报将周五收盘涨幅误报为“**今日**放量站稳 VWAP”；
3. `maxOutputTokens=150` 导致中文战术播报尾句被截断（`"美股盯紧反弹受压于VW"`）。

### 2. 根因定位
* `SYSTEM_PROMPT_TITAN_ANALYST` 硬编码了静态阈值指令与 `"defense_level": 20.80`，LLM 缺乏历史状态感知，每次推理都误判为“刚刚跌破”；
* 喂给 LLM 的 `state_slice` JSON 缺少 `market_session`（日期 / 星期 / 是否休市）字段，且美区云主机默认系统时区为 **UTC**，进一步加剧时间错位；
* `max_tokens=150` 对中文 + JSON 数值混合简报偏紧。

### 3. 修复与防复发
* 移除静态 `20.80` 强指令，在 `extract_market_state()` 中显式注入 `mom_4w`（近 4 周动量）、`vwap_state`、`four_cuts`（真实宏观/信用/EPS）与 **显式 `UTC+8` 北京时间 `market_session`**；
* 将 `max_tokens` 由 `150` 调整至 `220`；
* 在 `eval/dataset.jsonl` 中固化 **20 条跨时区开闭市边界用例**（`scheduling_tz`），由 CI/离线脚本强制回归验证。

---

## Trace #3：Nginx 反向代理引入的内网鉴权绕过风险

### 1. 现象与隐患
最初 `/traffic` VPS 探针页在 Python 代码中通过 `self.client_address[0]` 判断是否为 Tailscale 网段（`100.64.0.0/10`）或 `127.0.0.1`，以禁止公网访问。但迁移至 **Nginx (`:80`) → `Titan-Pulse` (`127.0.0.1:8888`)** 反向代理架构后，所有公网请求经过 Nginx 转发到达 Python 时，源 IP 均变为 `127.0.0.1`——**将导致公网访问者绕过 IP 白名单校验**。

### 2. 根因与修复
* **根因**：在代理后端用 `client_address` 做来源鉴权属于经典的 Trust-Boundary 错位。
* **修复**：将网络访问控制**前移至 Nginx 网关层**，精确匹配 `/traffic`：
  ```nginx
  location = /traffic {
      allow 100.64.0.0/10;
      allow 127.0.0.1;
      deny all;
      error_page 403 =404 /__not_found__;
      proxy_pass http://127.0.0.1:8888;
  }
  ```
* **实测回归**：
  * 公网 IP 请求 `/traffic` → **`HTTP 404`**（彻底隐身）；
  * Tailscale 内网无凭据请求 `/traffic` → **`HTTP 401`**；
  * Tailscale 内网携带独立账号 `net` 请求 `/traffic` → **`HTTP 200`**。
* 同步将 `100.64.0.0/10` 边界用例纳入 `eval/run_eval.py`（`TC-041` ~ `TC-047`）。
