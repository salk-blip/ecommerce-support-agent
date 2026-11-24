from abc import ABC, abstractmethod
from dataclasses import dataclass
import json
from pydantic import ValidationError
from .exceptions import ProviderError


@dataclass(frozen=True)
class Function:
    name: str
    arguments: str  # 原始 JSON 参数，必须继续通过 ToolSpec/权限/确认，不自动执行。


@dataclass(frozen=True)
class ToolCall:
    id: str
    function: Function

    @property
    def name(self):
        return self.function.name

    @property
    def arguments(self):
        return self.function.arguments


@dataclass(frozen=True)
class Message:
    content: str | None
    tool_calls: tuple[ToolCall, ...] | None = None


@dataclass(frozen=True)
class Choice:
    message: Message


@dataclass(frozen=True)
class Completion:
    # 保留 choices/message 的轻量兼容视图；均为项目类型，不返回 SDK 对象。
    choices: tuple[Choice, ...]
    usage: dict | None = None

    @property
    def text(self):
        return self.choices[0].message.content if self.choices else None

    @property
    def tool_calls(self):
        return (self.choices[0].message.tool_calls or ()) if self.choices else ()


class LLMProvider(ABC):
    @abstractmethod
    def complete(self, *, messages, operation='model', validate_content=True, **options) -> Completion:
        """同步调用，所有请求均须经过现有模型治理。"""

    @abstractmethod
    def capabilities(self):
        pass

    def generate_text(self, messages, **options):
        return self.complete(messages=messages, **options).text

    def generate_tools(self, messages, tools, **options):
        self.capabilities().require('supports_tool_call')
        return self.complete(messages=messages, tools=tools, tool_choice='auto', **options)

    def generate_json(self, messages, *, schema=None, use_json_mode=False, **options):
        if use_json_mode:
            self.capabilities().require('supports_json_mode')
            options['response_format'] = {'type': 'json_object'}
        text = self.complete(messages=messages, **options).text
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate')
                result[key] = value
            return result
        def invalid_constant(value):
            raise ValueError('constant')
        try:
            value = json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)
            return schema.model_validate(value) if schema is not None else value
        except (ValueError, TypeError, RecursionError, ValidationError):
            raise ProviderError('AI_INVALID_JSON', 'AI 服务返回的结构化数据无效，请稍后重试。', 502) from None
