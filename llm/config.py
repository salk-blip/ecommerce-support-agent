import os
from dataclasses import dataclass
from .exceptions import configuration_error


@dataclass(frozen=True)
class ProviderConfig:
    provider: str = 'qwen'
    model: str | None = None

    @classmethod
    def from_env(cls):
        # .env 仍由原应用启动流程读取；此处只消费进程环境，不触碰密钥。
        config = cls(os.getenv('LLM_PROVIDER', 'qwen').strip().lower(), os.getenv('LLM_MODEL'))
        if config.provider not in ('qwen', 'openai_compatible'):
            raise configuration_error()
        return config
