from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Code = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=2, max_length=32,
                                         pattern=r"^[A-Za-z0-9][-A-Za-z0-9]*$")]
Username = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=50,
                                             pattern=r"^[A-Za-z0-9_.-]+$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
OrderID = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[Oo][Dd]-[A-Za-z0-9]{4,24}$")]
CaseID = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[Aa][Ss]-[A-Za-z0-9]{4,24}$")]
OperationID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
TrackingState = Literal["shipped", "in_transit", "delivered"]
CaseKind = Literal["refund", "return_refund", "exchange"]
CaseAction = Literal["approve", "reject", "receive_return", "complete"]
KIND_LABELS = {"refund": "仅退款", "return_refund": "退货退款", "exchange": "换货"}
STATUS_LABELS = {
    "cancelled": "已取消", "completed": "已完成",
    "paid": "待发货", "shipped": "已发货", "in_transit": "运输中", "delivered": "已签收",
    "submitted": "已提交", "approved": "已审核", "waiting_return": "待退货",
    "processing": "处理中", "rejected": "已驳回", "refunded": "已退款", "exchanged": "已换货",
}
ACTION_LABELS = {"approve": "通过审核", "reject": "驳回申请", "receive_return": "确认收到退货", "complete": "登记完成"}


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProductDraft(Payload):
    sku: Code
    name: ShortText
    category: Literal["服饰", "美妆", "家电", "其他"]
    price_cents: int = Field(strict=True, gt=0, le=10_000_000)
    description: Note = ""
    active: bool = True
    spu: Code | None = None
    color: Note = ""
    size: Note = ""


class LineDraft(Payload):
    sku: Code
    quantity: int = Field(strict=True, ge=1, le=100)


class OrderDraft(Payload):
    owner: Username
    items: list[LineDraft] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_items(self):
        if len({item.sku for item in self.items}) != len(self.items):
            raise ValueError("同一商品请合并数量")
        return self


class TrackingDraft(Payload):
    carrier: ShortText
    tracking_number: ShortText
    status: TrackingState
    note: Note = ""


class AttachmentSelection(Payload):
    attachment_ids: list[OperationID] = Field(default_factory=list, max_length=3)


class CaseDraft(AttachmentSelection):
    order_id: OrderID
    sku: Code
    kind: CaseKind
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=300)]
    replacement_sku: Code | None = None

    @model_validator(mode="after")
    def replacement_type(self):
        if self.replacement_sku and self.kind != "exchange":
            raise ValueError("只有换货申请可指定替换商品")
        return self


class CaseUpdate(Payload):
    action: CaseAction
    note: Note = ""
    reference: ShortText | None = None


class Actor(Payload):
    username: Username
    role: Literal["user", "admin"]


class Product(ProductDraft):
    updated_at: str
    stock_initialized: bool = False
    on_hand: int | None = None
    reserved: int = 0
    available: int | None = None
    stock_version: int = 0


class Line(LineDraft):
    name: str
    unit_price_cents: int


class Tracking(TrackingDraft):
    created_at: str


class Order(Payload):
    id: OrderID
    owner: Username
    status: Literal["paid", "shipped", "in_transit", "delivered", "cancelled", "completed"]
    created_at: str
    delivered_at: str | None = None
    total_cents: int
    items: list[Line]
    tracking: list[Tracking]
    fulfillment: Literal["held", "closed"] | None = None
    merchant: ShortText | None = None
    channel: ShortText | None = None
    version: int = 1
    fulfillment_stage: str = "pending"
    cancellation_status: str | None = None
    cancellation_reason: str | None = None
    address: "ShippingAddress | None" = None
    allowed_actions: list[str] = Field(default_factory=list)
    inventory_managed: bool = False


class ShippingAddress(Payload):
    recipient: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    phone: Annotated[str, StringConstraints(pattern=r"^1[3-9][0-9]{9}$")]
    province: ShortText
    city: ShortText
    district: ShortText
    detail: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]


class OrderChange(Payload):
    action: Literal["cancel", "address", "spec"]
    expected_version: int = Field(strict=True, ge=1)
    address: ShippingAddress | None = None
    sku: Code | None = None
    target_sku: Code | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""

    @model_validator(mode="after")
    def required_change(self):
        if self.action == "address" and self.address is None:
            raise ValueError("请填写完整地址")
        if self.action == "spec" and (not self.sku or not self.target_sku or self.sku == self.target_sku):
            raise ValueError("请选择原规格和不同的目标规格")
        if self.action != "address" and self.address is not None:
            raise ValueError("此操作无需地址")
        return self


class ChangePreview(Payload):
    session_id: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    change: OrderChange


class StockAdjustment(Payload):
    on_hand: int = Field(strict=True, ge=0, le=1000000)
    expected_version: int = Field(strict=True, ge=0)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]


class OrderEvent(Payload):
    action: Literal["pick", "complete", "retry_cancel", "abort_cancel", "adopt_stock"]
    expected_version: int = Field(strict=True, ge=1)
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class Eligibility(Payload):
    eligible: bool
    reason: str
    amount_cents: int


class CaseMilestone(Payload):
    action: str
    stage: str
    created_at: str


class Case(AttachmentSelection):
    id: CaseID
    order_id: OrderID
    owner: Username
    sku: Code
    kind: CaseKind
    reason: str
    status: Literal["submitted", "approved", "waiting_return", "processing", "rejected", "refunded", "exchanged"]
    amount_cents: int
    public_note: str
    reference: str | None = None
    created_at: str
    updated_at: str
    version: int
    automation_stage: str | None = None
    exception_reason: str | None = None
    return_tracking: str | None = None
    replacement_sku: Code | None = None
    reconciliation_pending: bool = False
    timeline: list[CaseMilestone] = Field(default_factory=list)


class Audit(Payload):
    actor: str
    action: str
    previous_status: str | None
    new_status: str
    created_at: str
