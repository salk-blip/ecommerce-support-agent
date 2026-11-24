from dataclasses import dataclass
from .exceptions import ProviderError


@dataclass(frozen=True)
class Capabilities:
    # None 表示 unknown；没有已验证信息时不推测供应商的能力或窗口大小。
    supports_tool_call: bool | None = None
    supports_json_mode: bool | None = None
    supports_vision: bool | None = None
    max_context: int | None = None

    def require(self, name):
        if name not in ('supports_tool_call', 'supports_json_mode', 'supports_vision'):
            raise ProviderError('AI_CAPABILITY_UNKNOWN', '无法确认所需模型能力。', 503)
        value = getattr(self, name)
        if value is not True:
            code = 'AI_CAPABILITY_UNKNOWN' if value is None else 'AI_CAPABILITY_UNSUPPORTED'
            raise ProviderError(code, '当前模型尚未声明支持所需能力。', 503)
