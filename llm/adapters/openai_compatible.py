from copy import deepcopy
from ..base import LLMProvider, Completion, Choice, Message, ToolCall, Function
from ..capabilities import Capabilities
from ..exceptions import configuration_error, invalid_response
from commerce.telemetry import span
import os


class OpenAICompatibleProvider(LLMProvider):
    def __init__(self, create, config, capabilities=None):
        self.create = create
        self.config = config
        self._capabilities = capabilities or Capabilities()

    def capabilities(self):
        return self._capabilities

    def map_options(self, options, operation):
        options = deepcopy(options)
        # 旧 Qwen 调用点的兼容提示只在 Qwen Adapter 生效，绝不泄漏到其他供应商。
        body = options.pop('extra_body', None)
        if body is not None and (not isinstance(body, dict) or set(body) - {'enable_thinking'}):
            raise configuration_error()
        if options.get('stream') and operation != 'chat_answer_stream':
            raise configuration_error()
        return options

    def _request(self, *, operation='model', validate_content=True, **options):
        from errors import _call_ai_transport
        on_delta = options.pop('_stream_delta', None)
        kwargs = self.map_options(options, operation)
        if on_delta is not None:
            kwargs['_stream_delta'] = on_delta
        if 'model' not in kwargs and self.config.model:
            kwargs['model'] = self.config.model
        if kwargs.get('tools') and self.capabilities().supports_tool_call is False:
            self.capabilities().require('supports_tool_call')
        if kwargs.get('response_format'):
            self.capabilities().require('supports_json_mode')
        # 传入原绑定方法，而不是包装后的 SDK 请求；保留 sdk_attempt 的 timeout/重试视图检测。
        with span("llm", operation=operation, model=kwargs.get("model")) as event:
            raw = _call_ai_transport(self.create, operation=operation, validate_content=validate_content, **kwargs)
            usage = getattr(raw, "usage", None)
            for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = getattr(usage, name, None)
                if isinstance(value, int) and value >= 0:
                    event[name] = value
            prices = [os.getenv(name) for name in ("LLM_INPUT_PRICE_PER_MILLION", "LLM_OUTPUT_PRICE_PER_MILLION")]
            if all(prices) and "prompt_tokens" in event and "completion_tokens" in event:
                try:
                    event["estimated_cost"] = (event["prompt_tokens"] * float(prices[0])
                                               + event["completion_tokens"] * float(prices[1])) / 1_000_000
                except ValueError:
                    pass
            return raw

    def complete(self, *, messages, operation='model', validate_content=True, **options):
        return self.normalize(self._request(messages=messages, operation=operation, validate_content=validate_content, **options))

    def stream_text(self, *, messages, on_delta, **options):
        return self._request(messages=messages, operation='chat_answer_stream',
                             validate_content=False, stream=True, _stream_delta=on_delta, **options)

    def legacy_complete(self, *, operation='model', validate_content=True, **options):
        raw = self._request(operation=operation, validate_content=validate_content, **options)
        # 原 request_agent_tool_call 明确关闭验证并对返回对象有 identity 契约。
        # 仅这一旧接口保留原对象；现代 Provider API 始终返回项目类型。
        return self.normalize(raw) if validate_content else raw

    @staticmethod
    def normalize(raw):
        try:
            choices = []
            for choice in getattr(raw, 'choices', ()) or ():
                message = choice.message
                content = getattr(message, 'content', None)
                if content is not None and not isinstance(content, str):
                    raise ValueError()
                calls = []
                for call in getattr(message, 'tool_calls', None) or ():
                    if not all(isinstance(value, str) for value in (call.id, call.function.name, call.function.arguments)):
                        raise ValueError()
                    calls.append(ToolCall(call.id, Function(call.function.name, call.function.arguments)))
                choices.append(Choice(Message(content, tuple(calls) if calls else None)))
            usage = getattr(raw, "usage", None)
            counts = {key: getattr(usage, key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                      if isinstance(getattr(usage, key, None), int)}
            return Completion(tuple(choices), counts or None)
        except (AttributeError, TypeError, ValueError):
            raise invalid_response() from None
