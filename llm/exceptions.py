from errors import ServiceError


class ProviderError(ServiceError):
    """继续使用应用的错误响应、HTTP 状态和 request_id。"""


def configuration_error():
    return ProviderError('LLM_CONFIGURATION_ERROR', '模型 Provider 配置无效，请联系管理员。', 500)


def invalid_response():
    return ProviderError('AI_INVALID_RESPONSE', 'AI 服务返回结构异常，请稍后重试。', 502)
