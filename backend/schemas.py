from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class SSEMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    msg: str | None = Field(
        default=None,
        description="可选的人类可读消息；可以只发送结构化 data",
    )
    event_type: str = Field(
        default="message",
        validation_alias=AliasChoices("event_type", "type"),
        description="SSE 事件类型，例如 message 或 order.saved",
    )
    data: dict[str, Any] = Field(
        default_factory=dict,
        description="需要放入 SSE 事件 data 的自定义字段",
    )
    status: int | str | None = Field(
        default=None,
        description="可选的订单状态值，例如 0 或 3",
    )
    status_text: str | None = Field(
        default=None,
        description="可选的订单状态文本，例如生产中",
    )
    order_id: int | str | None = Field(
        default=None,
        description="可选的订单 ID",
    )

    @field_validator("msg")
    @classmethod
    def validate_msg(cls, value: str | None):
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("msg 不能为空")
        return value

    @field_validator("event_type")
    @classmethod
    def validate_event_type(cls, value: str):
        value = str(value or "").strip()
        if not value:
            raise ValueError("event_type 不能为空")
        return value

    @model_validator(mode="after")
    def validate_payload(self):
        if (
            self.msg is None
            and not self.data
            and self.status is None
            and self.status_text is None
            and self.order_id is None
        ):
            raise ValueError("msg、data、status、status_text、order_id 至少传一个")
        return self

class ParseOrderRequest(BaseModel):
    subject: str = Field(description="邮件标题")
    body: str = Field(description="已解码的纯文本邮件正文")
    email_date: str = Field(default="", description="邮件原始 Date 请求头")
    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="邮件来源、发件人等附加元数据",
    )
    uid: int | None = Field(default=None, description="邮箱中的邮件 UID")


class OrderData(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    order_number: str = Field(default="", alias="订单号", description="订单号")
    shop: str = Field(default="", alias="店铺", description="店铺唯一标识")
    shop_name: str = Field(default="", alias="店铺名", description="店铺名称")
    product: str = Field(default="", alias="产品", description="订单商品名称")
    product_information: dict[str, str] = Field(
        default_factory=dict,
        alias="商品信息",
        description="订单商品的规格、定制文字等信息；HTML 邮件商品缩略图地址使用 product_image 字段",
    )
    payment_method: str = Field(default="", alias="付款方式", description="付款方式")
    shipping_address: str = Field(default="", alias="邮寄地址", description="收货地址")
    transaction_id: str = Field(default="", alias="交易编号", description="交易编号")
    quantity: int | str = Field(default="", alias="数量", description="商品数量")
    price: str = Field(default="", alias="价格", description="订单价格")


class PublishResult(BaseModel):
    order: OrderData = Field(description="已处理的结构化订单")
    local_order: dict[str, Any] | None = Field(
        default=None,
        description="MySQL 订单库写入结果",
    )


class JobAccepted(BaseModel):
    task_id: str = Field(description="后台任务 ID")
    status: str = Field(description="后台任务状态")
    name: str = Field(description="后台任务名称")


class ListenerStatus(BaseModel):
    status: str = Field(description="邮箱监听状态")
    running: bool = Field(description="邮箱监听是否正在运行")
    stop_requested: bool = Field(description="是否已请求停止监听")
    started_at: str | None = Field(default=None, description="最近启动时间")
    stopped_at: str | None = Field(default=None, description="最近停止时间")
    last_error: str | None = Field(default=None, description="最近一次错误信息")
    last_uid: int = Field(description="最后处理的邮件 UID")


class OrderStatusUpdate(BaseModel):
    status: Literal[0, 1, 2, 3, 4, 5] = Field(
        description=(
            "订单状态值：0 新订单、1 示意图已发送/客户确认中、2 待生产、"
            "3 生产中、4 待发货、5 订单已完成"
        ),
    )


class OrderPrintImageRequest(BaseModel):
    order_id: int = Field(gt=0, description="本地订单 ID")
    order_number: str = Field(min_length=1, description="订单号")


class OrderStatusAdvanceRequest(OrderPrintImageRequest):
    """将订单推进到下一个生产流程状态。"""


class OrderStatusRollbackRequest(OrderPrintImageRequest):
    """将订单回退到当前状态之前的指定状态。"""

    status: Literal[0, 1, 2, 3, 4, 5] = Field(
        description="目标历史状态值，只能小于订单当前状态",
    )


class OrderTemplateJsonUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")
    template_json: dict[str, Any] = Field(
        description="前端编辑后的完整订单模板 JSON，按原值保存",
    )
    thumbnail: str | None = Field(default=None, description="可选画布缩略图 DataURL")
    template_name: str | None = Field(default=None, description="可选模板名称")


class OrderTemplateHistoryRecordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")
    template_json: dict[str, Any] = Field(description="当前画布模板 JSON")
    source_action: str = Field(default="export_png", description="触发来源，例如 export_png / export_svg")
    thumbnail: str | None = Field(default=None, description="可选画布缩略图 DataURL")
    template_name: str | None = Field(default=None, description="可选模板名称")


class OrderTemplateHistorySetFinalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")


class OrderTemplateHistoryBatchDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")
    history_ids: list[int] = Field(min_length=1, description="待删除的历史版本 ID 列表")


class OrderTemplateHistoryThumbnailBackfillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")
    template_json: dict[str, Any] = Field(description="当前画布模板 JSON")
    thumbnail: str = Field(min_length=1, description="画布缩略图 DataURL")


class OrderApplyFontLayoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")
    font_layout_id: int = Field(gt=0, description="目标字体布局模板 ID")
    current_objects: list[dict[str, Any]] | None = Field(
        default=None,
        description="当前画布上的图层对象，用于在规则未覆盖时保留客户文字",
    )


class OrderTemplateAssociationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")
    product_id: int = Field(gt=0, description="前端选择的产品分类 ID")
    size_template_id: int = Field(gt=0, description="前端选择的尺寸模板 ID")
    size_option_id: str = Field(
        min_length=1,
        description="尺寸模板中的规格业务 ID，例如 10x8",
    )


class OrderAutoAssociateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, description="订单号")


class OrderTemplateExportRequest(OrderPrintImageRequest):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    file_format: Literal["psd", "eps", "svg", "jpg", "png"] | None = Field(
        default=None,
        alias="format",
        deprecated=True,
        description="旧版兼容参数，当前固定生成四个订单文件，不再生成源文件",
    )
    template_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "前端可选传入的模板 JSON。本次导出使用其中的视觉字段覆盖数据库模板；"
            "模板 ID、店铺、商品等数据库关联字段始终保留订单所关联模板中的值。"
            "未传时使用订单关联的数据库模板。"
        ),
        examples=[
            {
                "cover_text": "Wedding Guest Book",
                "cover_names": "Alice & Bob",
                "fields": {"cover_subtitle": "Our Wedding Day"},
            }
        ],
    )


class ImageMapRenderRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    document: dict[str, Any] | list[dict[str, Any]] = Field(
        alias="json",
        description=(
            "image-map-editor 导出的完整 Fabric JSON；支持对象数组、objects 或 layers.objects 结构"
        ),
    )
    file_format: Literal["jpg", "png"] = Field(
        default="png",
        alias="format",
        description="导出图片格式，可选 jpg 或 png",
    )
    dpi: float = Field(
        default=300,
        ge=1,
        le=1200,
        description="输出分辨率，单位为 DPI，默认 300",
    )
    quality: float = Field(
        default=0.95,
        ge=0,
        le=1,
        description="JPG 压缩质量，取值范围 0 到 1；PNG 会忽略该参数",
    )
    background_color: str | None = Field(
        default=None,
        description="可选画布背景色；未传时使用 workarea 的背景色",
    )


class ImageMapExportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    document: dict[str, Any] | list[dict[str, Any]] = Field(
        alias="json",
        description=(
            "image-map-editor 导出的完整 Fabric JSON；支持对象数组、objects 或 layers.objects 结构"
        ),
    )
    file_format: Literal["jpg", "png", "svg", "text-to-svg"] = Field(
        default="text-to-svg",
        alias="format",
        description="导出格式：jpg、png、svg 或 text-to-svg（同源矢量转曲 SVG）",
    )
    dpi: float = Field(
        default=300,
        ge=1,
        le=1200,
        description="输出分辨率，单位为 DPI，默认 300",
    )
    quality: float = Field(
        default=0.95,
        ge=0,
        le=1,
        description="JPG 压缩质量，取值范围 0 到 1",
    )
    background_color: str | None = Field(
        default=None,
        description="可选画布背景色；未传时使用 workarea 的背景色",
    )
    use_safe_distance: bool | None = Field(
        default=False,
        description="编辑器导出默认关闭安全区自动缩字号，严格按画布现状输出",
    )
    safe_distances: dict[str, Any] | None = Field(
        default=None,
        description="可选产品安全距离配置",
    )


class ShopCreate(BaseModel):
    shop: str = Field(description="店铺唯一标识")
    shop_name: str = Field(default="", description="店铺名")
    settlement_currency: str = Field(default="CAD", description="店铺结算币种（CAD/USD 等）")
    wecom_robot_webhook_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "wecom_robot_webhook_url",
            "wecom_robot",
            "企业微信机器人",
        ),
        description="企业微信机器人 Webhook 地址",
    )
    products: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("products", "product_names"),
        description="需要关联到店铺的商品名数组",
    )


class ShopUpdate(BaseModel):
    shop: str | None = Field(default=None, description="店铺唯一标识")
    shop_name: str | None = Field(default=None, description="店铺名")
    settlement_currency: str | None = Field(default=None, description="店铺结算币种；传空表示不修改")
    wecom_robot_webhook_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "wecom_robot_webhook_url",
            "wecom_robot",
            "企业微信机器人",
        ),
        description="企业微信机器人 Webhook 地址；传空字符串表示清除",
    )
    products: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("products", "product_names"),
        description="店铺关联的完整商品名数组；传入时替换原有关联",
    )


class SafeDistanceValues(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top: float = Field(default=0, ge=0, description="上安全距离")
    right: float = Field(default=0, ge=0, description="右安全距离")
    bottom: float = Field(default=0, ge=0, description="下安全距离")
    left: float = Field(default=0, ge=0, description="左安全距离")


class ProductSpineWidthFormula(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit: Literal["in", "mm", "cm"] = Field(
        default="cm",
        description="公式数值单位；公式计算结果会换算为规格使用单位",
    )
    paper_thickness: float = Field(
        default=0.5,
        ge=0,
        description="每页纸张厚度；公式计算项为 page_count * paper_thickness",
    )
    fixed_width: float = Field(
        default=10,
        ge=0,
        description="公式固定背脊宽",
    )
    spine_bleed: float = Field(
        default=0,
        ge=0,
        description="使用产品公式时的背脊出血；照片留言册为 0",
    )


class ProductSpineWidthPageRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_count: int = Field(ge=0, description="页数节点")
    spine_width: float = Field(ge=0, description="该页数对应的背脊宽度")
    spine_bleed: float = Field(default=0, ge=0, description="该页数对应的背脊出血")


class ProductSpineWidthPageRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit: Literal["in", "mm", "cm"] = Field(
        default="cm",
        description="分段背脊宽度和出血的单位；结果会换算为规格使用单位",
    )
    match_strategy: Literal["ceil", "exact", "linear"] = Field(
        default="ceil",
        description="页数不完全匹配时的策略；默认向上取最近页数节点",
    )
    items: list[ProductSpineWidthPageRule] = Field(
        default_factory=list,
        description="按页数升序配置的背脊宽度节点",
    )


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="所属店铺 ID；产品仅属于一个店铺")
    page_count: int | None = Field(default=None, gt=0, description="产品默认页数，可独立于常用规格保存")
    page_count_options: list[int] = Field(default_factory=list, description="产品共用页数选项，可为空数组")
    name: str = Field(min_length=1, description="产品分类名称，例如婚礼签到册")
    sku: str = Field(default="", description="产品 SKU，可选")
    product_identifiers: list[str] = Field(default_factory=list, description="产品标识标签数组")
    template_marker: str = Field(default="", description="模板匹配标识")
    inner_page_field: str = Field(default="", description="内页字段")
    description: str = Field(default="", description="产品说明")
    product_names: list[str] = Field(
        min_length=1,
        description="用于匹配订单的商品名数组；可同时填写多个商品名",
    )
    specifications: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("specifications", "specifications_json"),
        description="邮件订单规格字段中允许匹配的规格片段数组；为空时按关联模板规格匹配",
    )
    specification_field: str | None = Field(
        default=None,
        description="从订单商品信息中读取规格值的字段名；为空时使用 template_marker",
    )
    paper_thickness: float = Field(
        default=0.5,
        ge=0,
        description="每页纸张厚度；公式计算项为 page_count * paper_thickness",
    )
    fixed_width: float = Field(
        default=10,
        ge=0,
        description="公式固定背脊宽",
    )
    common_spec_values: list[dict[str, Any]] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "common_spec_values",
            "common_specifications",
            "常用规格值",
        ),
        description="常用规格值对象数组；由前端填写并按原值保存，可为空",
    )
    spine_width_formula: ProductSpineWidthFormula | None = Field(
        default=None,
        description="产品级按页数背脊宽公式；spine_width_mode=formula 时使用",
    )
    spine_width_mode: Literal["range", "formula", "page_count_table"] | None = Field(
        default=None,
        description="产品背脊模式：range 固定范围、formula 产品公式、page_count_table 按页数分段",
    )
    spine_width_page_rules: ProductSpineWidthPageRules | None = Field(
        default=None,
        description="按页数分段的背脊配置；spine_width_mode=page_count_table 时必填",
    )
    cover_safe_distance: SafeDistanceValues = Field(
        default_factory=SafeDistanceValues,
        validation_alias=AliasChoices(
            "cover_safe_distance",
            "cover_safe_distance_json",
        ),
        description="封面安全距离，包含 top、right、bottom、left，单位固定为毫米",
    )
    spine_safe_distance: SafeDistanceValues = Field(
        default_factory=SafeDistanceValues,
        validation_alias=AliasChoices(
            "spine_safe_distance",
            "spine_safe_distance_json",
        ),
        description="背脊安全距离，包含 top、right、bottom、left，单位固定为毫米",
    )
    back_cover_safe_distance: SafeDistanceValues = Field(
        default_factory=SafeDistanceValues,
        validation_alias=AliasChoices(
            "back_cover_safe_distance",
            "back_cover_safe_distance_json",
        ),
        description="封底安全距离，包含 top、right、bottom、left，单位固定为毫米",
    )
    font_ids: list[int] = Field(default_factory=list, description="绑定的字体库字体 ID 列表")
    shop_ids: list[int] = Field(default_factory=list, description="单店铺数组；最多一个 ID，推荐提交 shop_id")
    use_safe_distance: bool = Field(default=True, description="是否使用安全距离")
    enabled: bool = Field(default=True, description="是否启用")

    @field_validator("product_names", mode="before")
    @classmethod
    def validate_product_names(cls, value):
        if not isinstance(value, list):
            raise ValueError("product_names 必须是数组")
        return value

    @field_validator("specifications", mode="before")
    @classmethod
    def validate_specifications(cls, value):
        if not isinstance(value, list):
            raise ValueError("specifications 必须是数组")
        return value

class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="所属店铺 ID；编辑时不得更换店铺")
    page_count: int | None = Field(default=None, gt=0, description="产品默认页数；不传保留，null 清空")
    page_count_options: list[int] | None = Field(default=None, description="产品共用页数选项；不传保留，空数组清空")
    name: str | None = Field(default=None, min_length=1, description="产品分类名称")
    sku: str | None = Field(default=None, description="产品 SKU，可选")
    product_identifiers: list[str] | None = Field(default=None, description="产品标识标签数组")
    template_marker: str | None = Field(default=None, description="模板匹配标识")
    inner_page_field: str | None = Field(default=None, description="内页字段")
    description: str | None = Field(default=None, description="产品说明")
    product_names: list[str] | None = Field(
        default=None,
        description="用于匹配订单的商品名数组；传入时替换全部商品名",
    )
    specifications: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("specifications", "specifications_json"),
        description="邮件订单规格字段中允许匹配的规格片段数组；传空数组表示该产品无独立规格",
    )
    specification_field: str | None = Field(
        default=None,
        description="从订单商品信息中读取规格值的字段名；传空字符串时使用默认字段",
    )
    common_spec_values: list[dict[str, Any]] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "common_spec_values",
            "common_specifications",
            "常用规格值",
        ),
        description="常用规格值对象数组；传入时替换全部值，可传空数组清空",
    )
    spine_width_formula: ProductSpineWidthFormula | None = Field(
        default=None,
        description="产品级按页数背脊宽公式；spine_width_mode=formula 时使用，传 range 可恢复范围算法",
    )
    spine_width_mode: Literal["range", "formula", "page_count_table"] | None = Field(
        default=None,
        description="产品背脊模式：range 固定范围、formula 产品公式、page_count_table 按页数分段",
    )
    spine_width_page_rules: ProductSpineWidthPageRules | None = Field(
        default=None,
        description="按页数分段的背脊配置；spine_width_mode=page_count_table 时必填",
    )
    cover_safe_distance: SafeDistanceValues | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "cover_safe_distance",
            "cover_safe_distance_json",
        ),
        description="封面安全距离，包含 top、right、bottom、left，单位固定为毫米；不传则保持原值",
    )
    spine_safe_distance: SafeDistanceValues | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "spine_safe_distance",
            "spine_safe_distance_json",
        ),
        description="背脊安全距离，包含 top、right、bottom、left，单位固定为毫米；不传则保持原值",
    )
    back_cover_safe_distance: SafeDistanceValues | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "back_cover_safe_distance",
            "back_cover_safe_distance_json",
        ),
        description="封底安全距离，包含 top、right、bottom、left，单位固定为毫米；不传则保持原值",
    )
    shop_ids: list[int] | None = Field(default=None, description="仅允许当前所属店铺，不允许多店铺共享")
    use_safe_distance: bool | None = Field(default=None, description="是否使用安全距离")
    font_ids: list[int] | None = Field(default=None, description="绑定的字体库字体 ID 列表；传入时替换，传空数组清空")
    enabled: bool | None = Field(default=None, description="是否启用")

    @field_validator("product_names", mode="before")
    @classmethod
    def validate_product_names(cls, value):
        if value is not None and not isinstance(value, list):
            raise ValueError("product_names 必须是数组")
        return value

    @field_validator("specifications", mode="before")
    @classmethod
    def validate_specifications(cls, value):
        if value is not None and not isinstance(value, list):
            raise ValueError("specifications 必须是数组")
        return value

class SizeTemplateCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    shop_id: int = Field(description="所属店铺 ID")
    template_name: str | None = Field(
        default=None,
        description="尺寸模板名称，例如 婚礼签到册",
    )
    background_color: str = Field(default="", description="背景色")
    max_spine_bleed: float = Field(
        default=0,
        ge=0,
        description="最大背脊出血，必须大于或等于 0",
    )
    min_spine_bleed: float = Field(
        default=0,
        ge=0,
        description="最小背脊出血，必须大于或等于 0",
    )
    product_names: list[str] = Field(
        min_length=1,
        description="一个或多个可匹配订单商品名的商品名",
    )
    size_option: str | None = Field(
        default=None,
        description="当前选中的尺寸方案 ID；不传时默认第一个方案",
    )
    size_unit: Literal["in", "mm", "cm"] | None = Field(
        default=None,
        description="表单当前显示单位；新增默认 in",
    )
    page_count: int | None = Field(
        default=None,
        ge=0,
        description="模板默认页数；不属于单个尺寸方案",
    )
    page_count_arr: list[int] = Field(
        default_factory=list,
        description="模板可选页数列表，例如 [20, 40, 50, 80, 100]",
    )
    size_options: list[dict[str, Any]] = Field(
        default_factory=list,
        description="扁平尺寸方案数组；数值按 size_unit 原样保存",
    )
    fields: dict[str, Any] = Field(
        default_factory=dict,
        description="前端传回的动态尺寸字段",
    )


class SizeTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    shop_id: int | None = Field(default=None, description="所属店铺 ID")
    template_name: str | None = Field(
        default=None,
        description="尺寸模板名称，例如 婚礼签到册",
    )
    background_color: str | None = Field(default=None, description="背景色")
    max_spine_bleed: float | None = Field(
        default=None,
        ge=0,
        description="最大背脊出血，必须大于或等于 0",
    )
    min_spine_bleed: float | None = Field(
        default=None,
        ge=0,
        description="最小背脊出血，必须大于或等于 0",
    )
    product_names: list[str] | None = Field(
        default=None,
        description="一个或多个可匹配订单商品名的商品名",
    )
    size_option: str | None = Field(
        default=None,
        description="当前选中的尺寸方案 ID",
    )
    size_unit: Literal["in", "mm", "cm"] | None = Field(
        default=None,
        description="表单当前显示单位",
    )
    page_count: int | None = Field(
        default=None,
        ge=0,
        description="模板默认页数；不属于单个尺寸方案",
    )
    page_count_arr: list[int] | None = Field(
        default=None,
        description="模板可选页数列表，例如 [20, 40, 50, 80, 100]",
    )
    size_options: list[dict[str, Any]] | None = Field(
        default=None,
        description="扁平尺寸方案数组；数值按 size_unit 原样保存",
    )
    fields: dict[str, Any] | None = Field(
        default=None,
        description="前端传回的动态尺寸字段",
    )


class SizeTemplateSelectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size_option: str = Field(min_length=1, description="当前选中的尺寸方案 ID")
    size_unit: Literal["in", "mm", "cm"] = Field(description="表单显示单位")


class SizeTemplateOptionCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = Field(default=None, description="尺寸方案唯一标识；不传时由名称生成")
    value: str | None = Field(default=None, description="尺寸方案唯一标识，等同 id")
    label: str = Field(min_length=1, description="前端显示的尺寸名称，例如 9*6")
    size_unit: Literal["in", "mm", "cm"] = Field(
        default="in",
        description="当前尺寸值使用的单位",
    )
    single_side_width: float | None = Field(default=None, gt=0, description="单面宽")
    single_side_height: float | None = Field(default=None, gt=0, description="单面高")
    bleed: float | None = Field(default=None, ge=0, description="出血")
    spine_width: float | None = Field(default=None, ge=0, description="背脊宽")
    spine_bleed: float | None = Field(default=None, ge=0, description="背脊出血")
    spine_width_mode: Literal["fixed", "by_page_count"] = Field(
        default="fixed",
        description="背脊宽固定或按页数计算",
    )
    spine_width_formula: dict[str, Any] | None = Field(
        default=None,
        description="按页数计算背脊宽时使用的公式参数",
    )
    select: bool = Field(default=False, description="新增后是否立即选中")


class SizeTemplateOptionUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    label: str | None = Field(default=None, min_length=1, description="尺寸名称")
    size_unit: Literal["in", "mm", "cm"] | None = Field(
        default=None,
        description="尺寸单位",
    )
    single_side_width: float | None = Field(default=None, gt=0, description="单面宽")
    single_side_height: float | None = Field(default=None, gt=0, description="单面高")
    bleed: float | None = Field(default=None, ge=0, description="出血")
    spine_width: float | None = Field(default=None, ge=0, description="背脊宽")
    spine_bleed: float | None = Field(default=None, ge=0, description="背脊出血")
    spine_width_mode: Literal["fixed", "by_page_count"] | None = Field(
        default=None,
        description="背脊宽计算方式",
    )
    spine_width_formula: dict[str, Any] | None = Field(
        default=None,
        description="按页数计算背脊宽时使用的公式参数",
    )
    select: bool = Field(default=False, description="修改后是否切换为当前方案")


class SizeTemplateOptionV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, description="尺寸方案 ID，例如 9x6")
    label: str = Field(min_length=1, description="尺寸方案名称，例如 9*6")
    select: bool = Field(default=False, description="是否为当前选中的尺寸方案")
    size_unit: Literal["in", "mm", "cm"] = Field(description="该方案数值的单位")
    single_side_width: float = Field(gt=0, description="单面宽")
    single_side_height: float = Field(gt=0, description="单面高")
    bleed: float = Field(ge=0, description="出血")
    spine_width: float = Field(ge=0, description="背脊宽")
    spine_bleed: float = Field(ge=0, description="背脊出血")
    layers: dict[str, Any] | None = Field(
        default=None,
        description="该规格独立图层文档；可直接编辑，也可由字体布局同步复制",
    )


class SizeOptionLayersReplace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size_option_id: str = Field(min_length=1, max_length=255)
    layers: dict[str, Any]

    @field_validator("layers")
    @classmethod
    def validate_layer_document(cls, value):
        objects = value.get("objects")
        if not isinstance(objects, list) or any(not isinstance(obj, dict) for obj in objects):
            raise ValueError("layers.objects 必须是图层对象数组")
        return value


class LayerRuleSyncItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=255, description="来源规格中已保存的图层 ID")
    rules: str = Field(description="当前编辑的生成规则；空白规则跳过")


class SizeTemplateLayerRulesSync(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_size_option_id: str = Field(min_length=1, max_length=255)
    target_size_option_ids: list[str] = Field(min_length=1, max_length=500)
    layer_rules: list[LayerRuleSyncItem] | None = Field(
        default=None, min_length=1, max_length=1000,
        description="可选：当前填写的规则，同时仅保存来源图层规则；省略则使用来源已保存的全部非空规则",
    )

    @model_validator(mode="after")
    def validate_sync_selection(self):
        if not self.source_size_option_id.strip() or any(
            not item.strip() or len(item) > 255 for item in self.target_size_option_ids
        ):
            raise ValueError("规格 ID 不能为空或超过 255 个字符")
        if len(set(self.target_size_option_ids)) != len(self.target_size_option_ids):
            raise ValueError("目标规格不能重复")
        if self.source_size_option_id in self.target_size_option_ids:
            raise ValueError("目标规格不能包含来源规格")
        if self.layer_rules is not None:
            ids = [item.id for item in self.layer_rules]
            if any(not item.strip() for item in ids):
                raise ValueError("提交的图层 ID 不能为空")
        return self


class SizeTemplateCreateV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="兼容旧数据的所属店铺 ID")
    product_id: int | None = Field(default=None, gt=0, description="产品分类 ID；新链路优先使用")
    name: str = Field(min_length=1, description="模板名称")
    preview_image: str | None = Field(default=None, description="预览图 OSS 访问链接；也可通过预览图上传接口生成")
    selected_size_option_id: str | None = Field(
        default=None,
        description="当前默认尺寸方案 ID；传 size_options 时可选",
    )
    size_options: list[SizeTemplateOptionV2] | None = Field(
        default=None,
        description="可选的初始尺寸规格；不传则创建后规格为空",
    )
    background_color: str = Field(default="", description="模板背景色")
    paper_thickness_mm: float = Field(
        default=0,
        ge=0,
        description="纸张厚度，单位固定为毫米，不随 display_unit 换算",
    )
    min_spine_width: float = Field(
        default=0,
        ge=0,
        description="最小背脊宽，单位跟随 display_unit",
    )
    max_spine_width: float = Field(
        default=0,
        ge=0,
        description="最大背脊宽，单位跟随 display_unit",
    )
    spine_width_basis: Literal["range", "formula", "page_count_table"] = Field(
        default="range",
        description="背脊模式：range 固定范围、formula 产品公式、page_count_table 按页数分段",
    )
    cover_safe_distance: SafeDistanceValues = Field(
        default_factory=lambda: SafeDistanceValues(),
        validation_alias=AliasChoices(
            "cover_safe_distance",
            "cover_safe_distance_json",
        ),
        description="封面安全距离，包含 top、right、bottom、left",
    )
    spine_safe_distance: SafeDistanceValues = Field(
        default_factory=lambda: SafeDistanceValues(),
        validation_alias=AliasChoices(
            "spine_safe_distance",
            "spine_safe_distance_json",
        ),
        description="背脊安全距离，包含 top、right、bottom、left",
    )
    back_cover_safe_distance: SafeDistanceValues = Field(
        default_factory=lambda: SafeDistanceValues(),
        validation_alias=AliasChoices(
            "back_cover_safe_distance",
            "back_cover_safe_distance_json",
        ),
        description="封底安全距离，包含 top、right、bottom、left",
    )
    display_unit: Literal["in", "mm", "cm"] = Field(
        default="in",
        description="尺寸编辑时的显示单位",
    )
    page_count: int | None = Field(default=None, ge=0, description="默认页数")
    page_count_options: list[int] = Field(
        default_factory=list,
        description="可选页数数组",
    )
    size_template_info: list[dict[str, Any]] = Field(
        default_factory=list,
        description="该模板拥有的尺寸模板信息对象数组",
    )


class SizeTemplateUpdateV2(BaseModel):
    # Ignore stale read-only/legacy fields when an older editor sends a full
    # detail object back. Only the editable contract below reaches storage.
    model_config = ConfigDict(extra="ignore")

    shop_id: int | None = Field(default=None, gt=0, description="所属店铺 ID")
    product_id: int | None = Field(default=None, gt=0, description="产品分类 ID")
    name: str | None = Field(default=None, min_length=1, description="模板名称")
    preview_image: str | None = Field(default=None, description="预览图 OSS 访问链接；传空字符串可清除")
    background_color: str | None = Field(default=None, description="模板背景色")
    paper_thickness_mm: float | None = Field(
        default=None,
        ge=0,
        description="纸张厚度，单位固定为毫米，不随 display_unit 换算",
    )
    min_spine_width: float | None = Field(
        default=None,
        ge=0,
        description="最小背脊宽，单位跟随 display_unit",
    )
    max_spine_width: float | None = Field(
        default=None,
        ge=0,
        description="最大背脊宽，单位跟随 display_unit",
    )
    spine_width_basis: Literal["range", "formula", "page_count_table"] | None = Field(
        default=None,
        description="背脊模式：range 固定范围、formula 产品公式、page_count_table 按页数分段",
    )
    cover_safe_distance: SafeDistanceValues | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "cover_safe_distance",
            "cover_safe_distance_json",
        ),
        description="封面安全距离，包含 top、right、bottom、left",
    )
    spine_safe_distance: SafeDistanceValues | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "spine_safe_distance",
            "spine_safe_distance_json",
        ),
        description="背脊安全距离，包含 top、right、bottom、left",
    )
    back_cover_safe_distance: SafeDistanceValues | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "back_cover_safe_distance",
            "back_cover_safe_distance_json",
        ),
        description="封底安全距离，包含 top、right、bottom、left",
    )
    selected_size_option_id: str | None = Field(
        default=None,
        description="当前默认尺寸方案 ID",
    )
    display_unit: Literal["in", "mm", "cm"] | None = Field(
        default=None,
        description="尺寸编辑时的显示单位",
    )
    page_count: int | None = Field(default=None, ge=0, description="默认页数")
    page_count_options: list[int] | None = Field(
        default=None,
        description="可选页数数组",
    )
    size_options: list[SizeTemplateOptionV2] | None = Field(
        default=None,
        description="完整扁平尺寸方案数组；数值按 size_unit 原样保存",
    )
    size_template_info: list[dict[str, Any]] | None = Field(
        default=None,
        description="完整尺寸模板信息对象数组",
    )


class FontLayoutLibraryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="兼容旧链路的所属店铺 ID")
    product_id: int | None = Field(default=None, gt=0, description="所属产品分类 ID")
    layout_scope: Literal["size", "inner_page"] = Field(default="size", description="布局库用途")
    name: str = Field(min_length=1, description="字体布局模板名称")
    sort_key: str = Field(
        default="",
        description="用于列表排序和搜索的自定义字符串",
    )
    layers: dict[str, Any] = Field(
        default_factory=dict,
        description="完整图层文档",
    )


class FontLayoutLibraryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="所属店铺 ID")
    product_id: int | None = Field(default=None, gt=0, description="所属产品分类 ID")
    layout_scope: Literal["size", "inner_page"] | None = Field(default=None, description="布局库用途")
    name: str | None = Field(default=None, min_length=1, description="模板名称")
    sort_key: str | None = Field(
        default=None,
        description="用于列表排序和搜索的自定义字符串；空字符串表示清除",
    )
    layers: dict[str, Any] | None = Field(
        default=None,
        description="完整图层文档",
    )
    preview_image: str | None = Field(
        default=None,
        description="预览图 OSS 访问链接；传空字符串可清除",
    )


class FontLayoutLibrarySaveAs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="新模板名称")
    shop_id: int | None = Field(default=None, gt=0, description="新模板所属店铺 ID")
    sort_key: str | None = Field(
        default=None,
        description="新模板排序搜索键；不传时继承源模板",
    )


class InnerPageTemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int = Field(gt=0, description="所属店铺 ID")
    product_id: int = Field(gt=0, description="关联产品分类 ID")
    name: str = Field(min_length=1, description="内页模板名称")
    description: str = Field(default="", description="模板说明")
    preview_image: str | None = Field(default=None, description="标识图 OSS 访问链接")
    size_options: list["InnerPageTemplateOption"] = Field(
        min_length=1,
        description="内页规格及其独立图层数组",
    )


class InnerPageTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="所属店铺 ID")
    product_id: int = Field(gt=0, description="关联产品分类 ID；编辑时可修改关联产品")
    name: str | None = Field(default=None, min_length=1, description="内页模板名称")
    description: str | None = Field(default=None, description="模板说明")
    preview_image: str | None = Field(default=None, description="标识图 OSS 访问链接")
    size_options: list["InnerPageTemplateOption"] | None = Field(
        default=None,
        min_length=1,
        description="完整内页规格及其独立图层数组；不传则保留已有规格",
    )


class InnerPageTemplateOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, description="内页规格业务 ID")
    label: str = Field(min_length=1, description="内页规格名称")
    size_unit: Literal["in", "mm", "cm"] = Field(
        description="规格单位；按前端提交值原样保存，不做换算",
    )
    layers: dict[str, Any] = Field(description="该规格完整图层文档")


class InnerPageTemplateOptionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, description="内页规格名称")
    size_unit: Literal["in", "mm", "cm"] | None = Field(
        default=None,
        description="规格单位；按前端提交值原样保存，不做换算",
    )
    layers: dict[str, Any] | None = Field(
        default=None,
        description="该规格完整图层文档；不传则保留已有图层",
    )


class TextGenerationRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="文字生成规则名称")
    description: str = Field(default="", description="文字生成规则描述")


class TextGenerationRuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, description="文字生成规则名称")
    description: str | None = Field(default=None, description="文字生成规则描述")


class FontLayoutSizeVariantItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size_option_id: str = Field(
        min_length=1,
        description="尺寸模板中的规格 ID，例如 9x6",
    )
    layers: dict[str, Any] = Field(
        description="该规格对应的完整图层文档；后端按原值保存",
    )


class FontLayoutSizeSync(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size_template_id: int = Field(gt=0, description="当前使用的尺寸模板 ID")
    items: list[FontLayoutSizeVariantItem] = Field(
        min_length=1,
        description="需要同步的一个或多个规格图层",
    )


class FontLayoutInnerPageSync(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inner_page_template_id: int = Field(gt=0, description="目标内页模板 ID")
    items: list[FontLayoutSizeVariantItem] = Field(
        min_length=1,
        description="需要同步的一个或多个内页规格图层",
    )


class FontLayoutTemplateCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    shop_id: int = Field(description="所属店铺 ID")
    size_template_id: int = Field(description="所属尺寸模板 ID")
    name: str = Field(default="", description="字体模板名称")
    description: str = Field(default="", description="字体模板描述，由前端定义")
    font_id: int | None = Field(default=None, description="默认字体库 ID")
    font_name: str | None = Field(default=None, description="默认字体名称")
    layout: dict[str, Any] | list[dict[str, Any]] = Field(
        default_factory=dict,
        description="文字位置、字体、坐标等排版信息",
    )
    options: dict[str, Any] = Field(
        default_factory=dict,
        description="下拉项、选项、特殊排版规则",
    )
    fields: dict[str, Any] = Field(
        default_factory=dict,
        description="前端传回的动态字体模板字段",
    )


class FontLayoutTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    shop_id: int | None = Field(default=None, description="所属店铺 ID")
    size_template_id: int | None = Field(default=None, description="所属尺寸模板 ID")
    name: str | None = Field(default=None, description="字体模板名称")
    description: str | None = Field(default=None, description="字体模板描述，由前端定义")
    font_id: int | None = Field(default=None, description="默认字体库 ID")
    font_name: str | None = Field(default=None, description="默认字体名称")
    layout: dict[str, Any] | list[dict[str, Any]] | None = Field(
        default=None,
        description="文字位置、字体、坐标等排版信息",
    )
    options: dict[str, Any] | None = Field(
        default=None,
        description="下拉项、选项、特殊排版规则",
    )
    fields: dict[str, Any] | None = Field(
        default=None,
        description="前端传回的动态字体模板字段",
    )


class FontTemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int = Field(gt=0, description="所属店铺 ID")
    size_template_id: int = Field(gt=0, description="所属尺寸模板 ID")
    name: str = Field(default="", description="字体布局模板名称")
    description: str = Field(default="", description="字体布局模板描述")
    safe_distance: float = Field(
        default=0,
        ge=0,
        description="安全距离，数值类型，必须大于或等于 0",
    )
    elements: list[dict[str, Any]] = Field(
        default_factory=list,
        description="完整字体布局元素数组",
    )
    options: dict[str, Any] = Field(
        default_factory=dict,
        description="字体布局选项",
    )


class FontTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0, description="所属店铺 ID")
    size_template_id: int | None = Field(
        default=None,
        gt=0,
        description="所属尺寸模板 ID",
    )
    name: str | None = Field(default=None, description="字体布局模板名称")
    description: str | None = Field(default=None, description="字体布局模板描述")
    safe_distance: float | None = Field(
        default=None,
        ge=0,
        description="安全距离，数值类型，必须大于或等于 0",
    )
    elements: list[dict[str, Any]] | None = Field(
        default=None,
        description="完整字体布局元素数组",
    )
    options: dict[str, Any] | None = Field(
        default=None,
        description="字体布局选项",
    )


class FontTemplateSizeSync(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size_option: str = Field(
        min_length=1,
        description="当前正在编辑的尺寸方案 ID，作为同步源",
    )
    elements: list[dict[str, Any]] = Field(
        description="当前尺寸方案画布中的完整字体布局元素",
    )
    canvas: dict[str, Any] | None = Field(
        default=None,
        description="可选的设计坐标范围；通常由后端从模板数据自动推导",
    )


class FontCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    font_name: str = Field(description="字体名称")
    font_family: str = Field(default="", description="字体族")
    font_preferred: str = Field(default="", description="CSV 中的首选字体名")
    font_en: str = Field(default="", description="CSV 中的英文字体名")
    font_all_name: str = Field(default="", description="CSV 中的完整字体名称")
    post_script_name: str = Field(default="", description="CSV 中的 PostScript 字体名称")
    file_path: str = Field(default="", description="字体文件路径")
    source: str = Field(default="", description="来源")
    enabled: bool = Field(default=True, description="字体是否启用")
    metadata: dict[str, Any] = Field(default_factory=dict, description="字体扩展信息")


class FontUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    font_name: str | None = Field(default=None, description="字体名称")
    font_family: str | None = Field(default=None, description="字体族")
    font_preferred: str | None = Field(default=None, description="CSV 中的首选字体名")
    font_en: str | None = Field(default=None, description="CSV 中的英文字体名")
    font_all_name: str | None = Field(default=None, description="CSV 中的完整字体名称")
    post_script_name: str | None = Field(default=None, description="CSV 中的 PostScript 字体名称")
    file_path: str | None = Field(default=None, description="字体文件路径")
    source: str | None = Field(default=None, description="字体来源")
    enabled: bool | None = Field(default=None, description="字体是否启用")
    metadata: dict[str, Any] | None = Field(default=None, description="字体扩展信息")


class TemplateFinalizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_json: dict[str, Any] = Field(
        description="模板识别草稿或前端二次编辑后的完整模板 JSON",
    )
    strict_fonts: bool = Field(
        default=True,
        description="是否要求每个文字元素都已经绑定字体 ID、字体文件或字体名称",
    )
    size_template_id: int | None = Field(
        default=None,
        gt=0,
        description="可选的尺寸模板 ID；提供后会创建字体布局模板库记录并挂载到该尺寸模板",
    )


class TemplateSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_json: dict[str, Any] = Field(
        description="前端完成尺寸、颜色、文字和图片编辑后的模板 JSON",
    )
    shop_id: int = Field(gt=0, description="模板所属店铺 ID")
    product_names: list[str] = Field(
        min_length=1,
        description="需要关联此尺寸模板的商品名列表",
    )
    template_name: str = Field(default="", description="尺寸模板名称")
    strict_fonts: bool = Field(
        default=True,
        description="是否要求每个文字元素都绑定字体文件、字体 ID 或 PostScript 字体名",
    )
    size_template_id: int | None = Field(
        default=None,
        gt=0,
        description="可选的现有尺寸模板 ID；不传则新建尺寸模板",
    )


class ImageMapMissingGlyphCheckItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    font_family: str = Field(default="", alias="fontFamily", description="字体族名称")
    font_url: str = Field(min_length=1, alias="fontUrl", description="字体文件 URL")
    chars: str = Field(default="", description="需要检测的文本字符")


class ImageMapMissingGlyphCheckRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    items: list[ImageMapMissingGlyphCheckItem] = Field(
        default_factory=list,
        max_length=128,
        description="待检测缺字的字体与字符列表",
    )


class ImageMapTraceGlyphItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    key: str = Field(min_length=1, description="唯一字形键（fontFamily|weight|style|char）")
    png_data_url: str = Field(min_length=1, alias="pngDataUrl", description="浏览器高分辨率截取的单字透明底 PNG DataURL")
    origin_x: float = Field(alias="originX", description="字形左起笔在截图中的 X 像素坐标")
    baseline_y: float = Field(alias="baselineY", description="字母基线在截图中的 Y 像素坐标")
    capture_size: float = Field(gt=0, le=2048, alias="captureSize", description="截图时使用的字号（px）")
    advance: float = Field(ge=0, description="浏览器 measureText 测得的归一化步进宽度（advancePx / captureSize）")
    units_per_em: float = Field(default=1000.0, gt=0, alias="unitsPerEm", description="归一化矢量单位（默认 1000）")


class ImageMapTraceGlyphsRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    items: list[ImageMapTraceGlyphItem] = Field(
        default_factory=list,
        max_length=128,
        description="待提取矢量轮廓的缺字位图列表",
    )
