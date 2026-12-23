#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Google Cloud Vertex AI 轻量鉴权与调用模块
=======================================
- 自动读取 ~/.dsh/gcp_vertex_sa.json 服务账号密钥
- 内存缓存 OAuth2 Access Token（50 分钟复用，避免重复签名）
- 默认调用最省 Token 的 global / gemini-3.5-flash-lite，直接消耗 GCP 赠金
"""

import json
import os
import time
import jwt
import requests

SA_PATH = os.environ.get("GCP_SA_PATH", os.path.expanduser("~/.dsh/gcp_vertex_sa.json"))
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_LOCATION = "global"

_TOKEN_CACHE = {"access_token": None, "expires_at": 0}


def get_vertex_access_token(sa_path: str = SA_PATH):
    """获取并缓存 GCP OAuth2 Access Token，返回 (token, project_id)"""
    if not os.path.exists(sa_path):
        raise FileNotFoundError(f"未找到服务账号密钥文件: {sa_path}")

    with open(sa_path, "r", encoding="utf-8") as f:
        sa = json.load(f)

    now = int(time.time())
    if _TOKEN_CACHE["access_token"] and now < _TOKEN_CACHE["expires_at"] - 300:
        return _TOKEN_CACHE["access_token"], sa["project_id"]

    payload = {
        "iss": sa["client_email"],
        "sub": sa["client_email"],
        "aud": "https://oauth2.googleapis.com/token",
        "iat": now,
        "exp": now + 3600,
        "scope": "https://www.googleapis.com/auth/cloud-platform",
    }
    signed_jwt = jwt.encode(payload, sa["private_key"], algorithm="RS256")
    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": signed_jwt,
        },
        timeout=10,
    )
    resp.raise_for_status()
    token = resp.json()["access_token"]
    _TOKEN_CACHE["access_token"] = token
    _TOKEN_CACHE["expires_at"] = now + 3600
    return token, sa["project_id"]


def ask_vertex(
    prompt: str,
    system_prompt: str = "",
    model_id: str = DEFAULT_MODEL,
    location: str = DEFAULT_LOCATION,
    max_tokens: int = 250,
    temperature: float = 0.2,
    timeout: int = 15,
) -> str:
    """统一调用 Vertex AI Gemini 模型，默认使用最省 Token 的 gemini-3.5-flash-lite"""
    token, project_id = get_vertex_access_token()
    host = "aiplatform.googleapis.com" if location == "global" else f"{location}-aiplatform.googleapis.com"
    url = (
        f"https://{host}/v1/projects/{project_id}/locations/{location}"
        f"/publishers/google/models/{model_id}:generateContent"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        },
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()
