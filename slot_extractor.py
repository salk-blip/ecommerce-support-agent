"""槽位校验和纯内存合并；所有来源编号均由业务调用方提供。"""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SlotCandidate(StrictModel):
    value: str | None
    evidence: str | None
    option_index: int | None = Field(default=None, ge=1)


class ExtractedSlot(StrictModel):
    value: str
    evidence: str
    source_message_id: int = Field(gt=0)
    source_kind: Literal["user_text", "user_option"]
    option_index: int | None = None
    correction: bool = False
    source_retained: bool = True


class ClarificationOption(StrictModel):
    slot: str
    value: str
    label: str


# 仅对有明确词语依据的规范值放行；无法可靠规范化时应返回 null。
ALIASES = {
    "vpn": ["VPN", "vpn"],
    "wifi": ["Wi-Fi", "WiFi", "wifi", "无线网", "无线网络"],
    "printer": ["打印机", "打印"],
    "computer": ["电脑", "计算机"],
    "account": ["账号", "账户"],
    "connection_timeout": ["连接超时", "连接时超时", "提示超时", "connection_timeout"],
    "cannot_connect": ["无法连接", "连不上", "连接失败", "cannot_connect"],
    "cannot_access_resources": [
        "无法访问内部资源", "无法访问公司系统", "访问不了内网",
        "进不了公司系统", "打不开公司系统", "cannot_access_resources",
    ],
    "connected_no_internet": ["连接后无法上网", "已连接但无法上网", "已连接但不能上网", "连上但不能上网", "connected_no_internet"],
    "cannot_print": ["无法打印", "不能打印", "打印不了", "cannot_print"],
    "queue_stuck": ["队列卡住", "任务卡住", "queue_stuck"],
    "slow": ["很卡", "运行缓慢", "速度慢", "卡顿", "slow"],
    "forgot_password": ["忘记密码", "忘记了密码", "忘记公司账号密码", "forgot_password"],
    "locked": ["账号锁定", "账号被锁", "账户被锁", "locked"],
    "login_failed": ["登录失败", "无法登录", "login_failed"],
    "security_concern": ["密码泄露", "账号安全", "security_concern"],
    "online": ["能上网", "网络正常", "online"],
    "offline": ["不能上网", "网络断开", "offline"],
    "accessible": ["其他网站能打开", "其他网站正常", "accessible"],
    "inaccessible": ["其他网站也打不开", "其他网站也无法访问", "inaccessible"],
    "self_only": ["只有我", "只有我的电脑", "self_only"],
    "multiple_users": ["其他同事也", "大家都", "multiple_users"],
    "connected": ["已连接", "连接正常", "connected"],
    "disconnected": ["没连接", "连接断开", "disconnected"],
    "high_usage": ["占用很高", "占用率高", "high_usage"],
    "normal": ["正常", "normal"],
    "low_space": ["空间不足", "磁盘满", "low_space"],
    "enough_space": ["空间充足", "enough_space"],
}
SLOT_RULES = {
    "vpn_troubleshooting": {
        "system": ["vpn"], "problem_type": ["connection_timeout", "cannot_connect", "cannot_access_resources"],
        "error_message": None, "network_status": ["online", "offline"],
    },
    "wifi_troubleshooting": {
        "system": ["wifi"], "problem_type": ["cannot_connect", "connected_no_internet"],
        "other_sites_accessible": ["accessible", "inaccessible"],
        "network_scope": ["self_only", "multiple_users"], "error_message": None,
    },
    "printer_troubleshooting": {
        "system": ["printer"], "problem_type": ["cannot_print", "queue_stuck"],
        "connection_status": ["connected", "disconnected"], "error_message": None,
    },
    "computer_performance": {
        "system": ["computer"], "problem_type": ["slow"],
        "cpu_memory_status": ["high_usage", "normal"], "disk_status": ["low_space", "enough_space"],
    },
    "account_access": {
        "system": ["account"], "problem_type": ["forgot_password", "locked", "login_failed", "security_concern"],
        "error_message": None,
    },
    "general_it_knowledge": {}, "unknown": {},
}


def contains_secret(text: str) -> bool:
    """保守拦截带凭据赋值的输入；不尝试保存或发送其中的秘密。"""
    return bool(re.search(
        r"(?i)(?:\b(?:password|passwd|api[_ -]?key|token|secret|authorization|otp)\b|"
        r"密码|验证码|动态口令|密钥)\s*(?:[:：=]|是|为)\s*\S+|"
        r"\bsk-[a-zA-Z0-9_-]{8,}|\bBearer\s+\S+|"
        r"\beyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+", text))


def selection_index(text: str):
    match = re.fullmatch(r"\s*第?([一二三四五六七八九]|[1-9][0-9]*)(?:种|个|项)?[。.!！]?\s*", text)
    if not match:
        return None
    value = match.group(1)
    return "一二三四五六七八九".index(value) + 1 if value in "一二三四五六七八九" else int(value)


def has_direct_evidence(evidence, text):
    # 防止将“不是 VPN”中的 VPN 或“并非连接超时”中的连接超时作为肯定事实。
    matches = re.finditer(re.escape(evidence), text)
    return any(not re.search(r"(?:不是|并非|并不是|不再是)\s*$", text[:match.start()])
               for match in matches)


def validate_slot_value(intent, name, value):
    rules = SLOT_RULES[intent]
    if name not in rules:
        raise ValueError("未知槽位。")
    if rules[name] is not None and value not in rules[name]:
        raise ValueError("槽位枚举无效。")


def extract_slots(intent, relation, candidates, user_text, source_message_id, *, existing=None, options=()):
    existing = existing or {}
    result = {}
    for name, candidate in candidates.items():
        if name not in SLOT_RULES[intent]:
            raise ValueError("未知槽位。")
        if candidate.value is None:
            if candidate.evidence is not None or candidate.option_index is not None:
                raise ValueError("空槽位不能携带证据。")
            continue
        if relation == "unclear":
            raise ValueError("问题关系不明确时不能填充槽位。")
        validate_slot_value(intent, name, candidate.value)
        evidence = candidate.evidence
        if not evidence or not evidence.strip() or not has_direct_evidence(evidence, user_text) or contains_secret(evidence):
            raise ValueError("槽位证据无效。")
        source_kind = "user_text"
        if candidate.option_index is not None:
            index = selection_index(user_text)
            if index != candidate.option_index or index > len(options):
                raise ValueError("用户选项无效。")
            option = options[index - 1]
            if option.slot != name or option.value != candidate.value or evidence != user_text.strip():
                raise ValueError("选项映射与用户选择不一致。")
            source_kind = "user_option"
        elif SLOT_RULES[intent][name] is None:
            if candidate.value != evidence:
                raise ValueError("自由文本槽位必须保留原始证据。")
        elif evidence.casefold() not in {alias.casefold() for alias in ALIASES[candidate.value]}:
            raise ValueError("规范槽位值缺少直接词语依据。")
        previous = existing.get(name)
        changed = relation != "new_topic" and previous is not None and previous.value != candidate.value
        if changed and relation != "correction":
            raise ValueError("覆盖既有槽位必须明确标记 correction。")
        result[name] = ExtractedSlot(
            value=candidate.value, evidence=evidence, source_message_id=source_message_id,
            source_kind=source_kind, option_index=candidate.option_index,
            correction=relation == "correction",
        )
    return result


def merge_slots(existing: dict[str, ExtractedSlot], analysis):
    """只合并校验后的槽位；null 不会清除旧值，切换问题时从空状态开始。"""
    merged = {} if analysis.relation == "new_topic" else dict(existing)
    if analysis.relation != "unclear":
        merged.update(analysis.slots)
    return merged
