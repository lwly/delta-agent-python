"""Provider 实现注册出口（Anthropic / OpenAI 兼容；DeepSeek/Qwen 参数化属 T06）。"""

from __future__ import annotations

from .anthropic import AnthropicProvider
from .openai_compat import OpenAICompatProvider

__all__ = ["AnthropicProvider", "OpenAICompatProvider"]
