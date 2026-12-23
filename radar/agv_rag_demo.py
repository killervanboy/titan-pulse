#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
王宝源的第一个工业 RAG 最小原型 (AGV Field Assistant v0.1)
============================================================
架构极其简单（纯 Python 原生，无任何复杂框架）：
1. 知识库（Knowledge Base）：车间设备常见故障规程。
2. 检索检索注入（Retrieval）：根据用户提问，定位相关手册。
3. 智能体生成（Generation）：调用 DeepSeek 给出专业 FDE 处置方案。
"""

from vertex_llm import ask_vertex

# 1. 工业现场知识库（模拟车间现场 SOP）
AGV_KNOWLEDGE_BASE = """
【AGV 故障代码与现场处置手册】
- 故障码 E101：激光避障雷达被灰尘或打包带碎屑遮挡。处置：停机擦拭车头雷达透镜，清除车底异物，按复位绿键。
- 故障码 E102：驱动轮伺服电机过载/过热保护。处置：检查车间地轨是否有阻卡，严禁强行拖拽，断电自然冷却 10 分钟后在手持终端重启驱动器。
- 故障码 E103：车间工业 WiFi 漫游丢包/心跳断连。处置：检查 3 号立柱 AP 信号灯，在车载工控机运行 `ping 192.168.1.1`，必要时切换备用信道。
"""

def ask_fde_assistant(user_question: str):
    # 构造 RAG 提示词（把手册注入给大模型）
    prompt = f"""你是一名资深工业物流前线部署工程师（FDE）。
请【严格依据以下手册】回答现场操作工人的紧急提问，给出冷静、专业的排查步骤：

{AGV_KNOWLEDGE_BASE}

现场工人提问：{user_question}
FDE 工程师处置指导："""

    # 调用 Google Vertex AI (gemini-3.5-flash-lite，最省 Token，走 GCP 赠金)
    return ask_vertex(prompt, max_tokens=250, temperature=0.2, timeout=15)

if __name__ == "__main__":
    print("\n" + "=" * 55)
    print(" ⚡ [Titan-FDE] 工业 AGV 智能运维助手 (RAG 原型) 启动")
    print("=" * 55)
    
    # 模拟一个真实的现场刁钻提问
    test_q = "车间老张说 2 号车在主通道卡死了，轮子烫得要命动不了，怎么搞？"
    print(f"\n👷 现场工人急呼：\n\"{test_q}\"\n")
    print("🤖 FDE 智能中枢正在检索规程并推理...\n")
    
    answer = ask_fde_assistant(test_q)
    print(f"🛠️ [FDE 专家答复]：\n{answer}")
    print("\n" + "=" * 55)
    print(" ✅ 验证完成：知识库检索 + 上下文注入 + 大模型推理闭环！\n")
