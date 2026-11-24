from copy import deepcopy
from .openai_compatible import OpenAICompatibleProvider
from ..capabilities import Capabilities
from ..exceptions import configuration_error


class QwenProvider(OpenAICompatibleProvider):
    def __init__(self, create, config, capabilities=None):
        # 当前 qwen3.8-max 工具调用已由项目实际使用验证；其他能力没有可靠资料，保持 unknown。
        super().__init__(create, config, capabilities or Capabilities(
            supports_tool_call=True if config.model == 'qwen3.8-max' else None,
        ))

    def map_options(self, options, operation):
        options = deepcopy(options)
        body = options.pop('extra_body', None)
        mapped = super().map_options(options, operation)
        if body is not None and (not isinstance(body, dict) or set(body) - {'enable_thinking'} or type(body.get('enable_thinking')) is not bool):
            raise configuration_error()
        # 仅这两种已有操作关闭 thinking；不改变其他业务的模型参数或增加 JSON mode。
        if operation in ('reranker', 'workflow_plan'):
            mapped['extra_body'] = {'enable_thinking': False}
        elif body is not None:
            mapped['extra_body'] = body
        return mapped
