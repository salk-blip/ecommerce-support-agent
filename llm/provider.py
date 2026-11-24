from .config import ProviderConfig
from .exceptions import configuration_error
from .adapters.openai_compatible import OpenAICompatibleProvider
from .adapters.qwen import QwenProvider


def get_provider(create, *, config=None, capabilities=None):
    config = config or ProviderConfig.from_env()
    adapters = {'qwen': QwenProvider, 'openai_compatible': OpenAICompatibleProvider}
    adapter = adapters.get(config.provider)
    if adapter is None:
        raise configuration_error()
    return adapter(create, config, capabilities)


def create_client(**options):
    """兼容的唯一 SDK 客户端工厂，复用旧配置/测试注入点，不额外创建 Provider 客户端。"""
    ProviderConfig.from_env()  # 未知 Provider 拒绝，不能静默回落。
    from openai import OpenAI
    return OpenAI(**options)


def legacy_completion(create, *, operation='model', validate_content=True, **options):
    # 兼容所有原 call_ai 调用；输出已经是项目内 Completion。
    return get_provider(create).legacy_complete(operation=operation, validate_content=validate_content, **options)
