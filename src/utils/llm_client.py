# src/utils/llm_client.py
"""大模型客户端。
走真实 DeepSeek（OpenAI 兼容）。加载本地 .env / 环境变量，凭据由
langchain 从 DEEPSEEK_API_KEY 读取。源码不包含密钥值。
"""
from langchain.chat_models import init_chat_model
import os
from src.utils.config_loader import ENV_PATH
from dotenv import load_dotenv

load_dotenv(ENV_PATH)
_options = {
    "model_provider": "deepseek",
    "api_base": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    "timeout": float(os.getenv("DEEPSEEK_TIMEOUT", "60")),
}

#: 模型单例。构造时 init_chat_model 会自动去环境变量里找 DEEPSEEK_API_KEY。
model = init_chat_model(
    model=os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
    **_options,
    max_retries=1,
    max_tokens=4096,
    # ★ 工业诊断要求**同一窗口、同一数据、同一结论**（可复现 =
    #   报告能溯源、测试不 flaky）。0.7 会让同一窗口每次描述长度在 765~1031 字
    #   之间跳动，字数断言必然时好时坏。改 0 后同样输入得到同样输出。
    temperature=0,
    extra_body={"thinking": {"type": "disabled"}},
)

#: Step 3 多模态。与文本网关分开，避免视觉请求污染 Step 2。
vision_model = init_chat_model(
    model=os.getenv("DEEPSEEK_VISION_MODEL", "deepseek-flash"),
    **_options,
    max_tokens=4096,
    temperature=0,
    max_retries=0,
    extra_body={"thinking": {"type": "disabled"}},
)

