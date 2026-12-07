# 订单邮件处理与模板匹配流程

本文记录当前邮件订单从接收、商品分类、订单入库到模板匹配和产图的实际流程。
代码变更后应同步更新本文，避免实现规则只存在于代码或聊天记录中。

### 模板规格与页数判定（2026-09-16）

产品通过 `template_marker` 唯一匹配模板后，读取 `specification_field` 对应的订单值：

- 能在该模板规格子表中命中：按匹配规格处理。
- 字段有值但未命中规格：按业务约定保留为页数信息，使用该模板默认规格，不能清空已匹配的模板 ID。例如 `Quantity of sheets = 40 sheets` 不应阻止模板关联；原始字段保留供后续页数和背脊计算使用。
- 未配置 `specification_field`：使用模板默认规格。
- 配置了字段但订单缺失该值：仍保持未关联，不把缺失值当作页数。

该规则适用于已有商品名、`product_identifiers` 和 DeepSeek 分类后的模板匹配。
只有模板名称唯一命中才允许上述默认规格处理，不能用页数回退跨模板猜测。

## 1. 总体流程

```text
IMAP 新邮件
  -> 主题过滤
  -> 读取邮件头和正文
  -> 解析店铺、订单组、商品项
  -> 店铺匹配
  -> 每个商品项匹配 product_names / 产品分类 / 规格
  -> 写入 orders（无论分类是否成功）
  -> 异步发送店铺订单摘要
  -> 有 size_template_id：模板解析、DeepSeek 图层文字、产图和图片通知
  -> 无 size_template_id：保留新订单，等待前端人工关联
```

入口主要位于 `qq_idleCopy.py:process_new_messages`，服务处理位于
`backend/orders/service.py`，商品分类位于
`backend/catalog/mail_product_resolver.py`。

## 2. 邮件解析与店铺匹配

1. 监听器处理 Etsy 销售主题（如 `You made a sale on Etsy`）以及 Etsy 新版订单确认主题（如 `Etsy Order confirmation for: ... (订单号)`）；普通对话、营销和买家通知邮件仍会跳过。
2. 先读取 `RFC822.HEADER`，再读取完整 `RFC822` 邮件。
3. 从邮件头保存 `Date` 对应的 `email_sent_at`。
4. 解析店铺原始名称、店铺显示名、订单号、订单总计、收货地址、客户姓名、国家等订单组字段。
5. 一个邮件包含多个 `Transaction ID` 时，按交易块拆成多个商品项；每个商品项独立执行后续商品匹配。
6. 商品信息拆分以邮件中的商品块边界为准，不使用固定字段白名单。每个商品项都会保留自己的商品标题、商品信息、数量、价格和交易编号；标题左侧的 Etsy 商品缩略图会以 `product_image` 字段写入该商品项的 `商品信息` JSON。Etsy 将图片和标题放在两个链接中时，解析器按相同 `Transaction ID` 绑定；`spacer-trans.gif` 等占位图会被忽略；如果真实图片位于标题锚点之后，会回填到刚结束的商品项。多商品邮件按各自交易编号及商品块顺序对应图片，不能共用第一件商品的图片。
7. 店铺按 `shops.shop`、`shops.shop_name` 匹配；还会尝试斜杠分隔店铺名称的组成部分。
8. 店铺匹配失败时跳过该邮件，不写入订单；店铺匹配成功后才进入商品处理。

订单组统计金额优先读取 `订单总计.subtotal`；该字段缺失、为 `null` 或空白字符串时，
兼容读取 `订单总计.item_total`。两者同时存在时，以 `subtotal` 为准，包括明确的零金额。
金额和运费按店铺的 `settlement_currency` 校验，并在订单组首次入库时计入日/月统计；
同一订单的多个商品项共享这份总计，只累计一次。历史订单的缺失金额和统计需要显式补录，
不会在服务启动时自动回填。

订单列表只返回轻量订单字段，不读取或返回 `resolved_layers_json` 对应的 `template_json`。
订单编辑页通过 `GET /api/v1/orders/{order_id}/template-json` 按需读取完整模板快照，
避免分页查询被大体积图层 JSON 阻塞。

## 3. 商品分类流程

对邮件中的每一个商品项，调用 `MailProductResolver.resolve()`：

### 3.1 精确命中已有商品名

先按当前店铺和商品标题，在规范化表中查询：

```text
shops -> product_shops -> products -> product_names
```

匹配条件为产品启用且 `product_names.name` 与邮件商品标题不区分大小写、去除首尾空格后完全相等。

如果命中，直接得到 `product_id` 和店铺信息，不调用 DeepSeek。

### 3.2 未命中时添加店铺商品名

如果没有命中已有 `product_names`：

1. 将邮件商品标题写入当前店铺的 `shops.product_names_json`（去重）。
2. 查询当前店铺启用的产品分类候选。
3. 如果没有候选产品，直接返回“待人工关联”，但订单仍必须入库。

### 3.3 DeepSeek 产品语义分类

存在候选产品时，DeepSeek 只负责：

1. 将 listing title 翻译成中文。
2. 判断它与候选产品的产品类型是否相同。
3. 只能返回候选列表内的 `product_id`，不确定时返回 `null`。

DeepSeek 不负责判断尺寸、页数或其他规格。调用失败、返回空结果或未匹配到候选产品时，订单仍入库，等待人工关联。

### 3.4 产品规格判断

匹配到产品后读取产品的 `specification_field`，默认值为：

```text
Book Size | Page Count
```

然后在订单的商品信息对象中按字段名（规范化后不区分大小写）查找字段值。

- 产品配置了 `specifications`：按配置数组逐项判断，订单字段值包含某个规格即视为命中；较长的规格值优先判断。
- 产品没有配置 `specifications`：读取该产品在当前店铺下的尺寸模板选项，使用 `size_option_id` 或选项 `label` 做包含判断。
- 没有订单字段值或没有命中规格：订单仍入库，但不自动关联产品模板。

规格命中后，邮件商品标题才会写入规范化 `product_names` 表，建立商品标题到产品分类的关联。

## 4. 订单入库

商品分类结果不会阻断订单入库。`OrderRepository.upsert()` 会为每个商品项写入一条 `orders` 记录；同一订单号的多个商品项通过 `order_group_id` 归组。

入库保存的关键字段包括：

- `shop_id`、`shop`、`shop_name`
- `product`、`product_information`
- `quantity`、`price`、`transaction_id`
- `order_group_id`、`email_sent_at`
- `size_template_id`
- `status=0`（新订单）

订单成功入库后，订单摘要通知与模板处理相互独立。没有产品分类或没有模板，不影响订单摘要通知。

## 5. `size_template_id` 的当前实际匹配方法

### 5.1 入库时使用的入口

订单入库在 `OrderRepository.upsert()` 中调用 `_resolve_product_link()`，使用：

```text
店铺 + 商品标题 + 商品信息
```

查询商品和模板关联。

### 5.2 优先使用规范化关联表

当以下表都存在时，优先执行规范化查询：

```text
products
product_shops
product_names
```

查询要求：

- 店铺与 `shops.shop` 或 `shops.shop_name` 相等。
- 商品标题与 `product_names.name` 完全匹配（忽略大小写和首尾空格）。
- `products.enabled = 1`。
- 模板通过 `size_templates.product_id = products.id` 且 `size_templates.shop_id = shops.id` 关联。

### 5.3 兼容旧 JSON 关联

如果规范化表不完整，则回退读取：

- `shops.product_names_json`
- `size_templates.product_names_json`（旧字段名为 `product_names` 时兼容读取）

店铺和商品标题仍需匹配，模板按店铺和商品名包含关系筛选。

### 5.4 模板样式编号选择

查询出候选模板后，`_select_template_for_style()` 根据商品信息中的字体样式字段选择模板：

1. 查找字段名规范化后等于 `fontstyleletteringcolor`，或同时包含 `font` 和 `lettering` 的字段。
2. 从字段值中提取样式编号：优先提取 `#数字`，否则提取独立数字。
3. 将候选模板名末尾的 `-#数字`、`_#数字`、`/#数字` 等后缀与样式编号比较。
4. 后缀编号一致时，返回该模板的 `size_template_id`。
5. 没有样式编号或没有找到同编号模板时，返回商品关联结果，但将 `size_template_id` 置为 `NULL`，等待人工处理。

示例：

```text
订单商品信息：Font Style & Lettering color = "#3 and Silver"
模板名称：婚礼签到册-#3
结果：size_template_id = 该模板 ID
```

### 5.5 当前实现的注意事项

商品分类阶段在 `MailProductResolver` 中得到的 `size_template_id` 会显式写入当前商品项，再传给 `upsert()`；入库阶段优先保留该结果，不再用旧的固定字段匹配器覆盖。入库仍会校验店铺、产品和模板归属。

## 6. 模板解析与产图

当订单写入后存在 `size_template_id` 时：

1. 读取该店铺、产品对应的 `size_templates`。
2. `OrderTemplateResolver` 根据订单商品信息匹配尺寸选项和页数。
3. 按页数和模板配置计算背脊宽度等渲染参数。模板级页数背脊范围先按模板/显示单位解释，再转换到选中规格的 `size_unit`；例如 `1.397 cm` 在英寸规格中必须保存为 `0.55 in`，不能直接当成 `1.397 in`。
4. 读取选中规格的图层，在调用 DeepSeek 和产图之前，先将匹配模板信息及原始图层分别保存到订单的 `matched_template_json` 和 `resolved_layers_json`。已有人工关联或已保存的图层不会被初始快照覆盖。如果规格没有可用图层，仍无法生成图片。
5. 图层存在自然语言 `rule` / `rules` 时调用 DeepSeek；没有规则时跳过 DeepSeek，直接使用图层原文字。
6. DeepSeek 漏返回某个规则图层，或返回空文字且规则没有要求置空时，该图层保留原文字；其他成功返回的图层仍正常替换。规则明确要求未匹配置空且 DeepSeek 返回空文字时，删除该图层。回退的原文字可能是模板示例，发送前应检查。
7. 规则解析成功后，在产图前保存处理后的图层；保存时检查订单快照是否已被修改，避免覆盖人工编辑。DeepSeek 调用本身异常时仍按异常流程处理，但已保存的初始快照保留。
8. 生成预览图、企业微信辅助图和生产文件，并按店铺机器人配置发送。
9. 预览图发送成功后写入 `orders.wecom_preview_sent=1`，但不修改订单状态；前端单独调用 `POST /api/v1/orders/status/advance`，按状态表顺序推进，支持 `0` → `1`。

生产单（A4）会从订单 `product_information.product_image` 读取商品缩略图；
图片成功加载后按比例缩放并放在商品信息栏左侧，同时绘制边框。该字段不会作为
商品文字或翻译内容输出；图片地址失效时记录 `[生产单] 商品图片加载失败`，其余文字仍照常生成。

没有 `size_template_id` 的订单不会自动产图，保留为新订单，前端关联商品/模板后可再次执行发送示意图流程。

## 7. 新订单手动关联产品和规格模板

当订单状态为 `0` 且自动分类没有得到模板时，前端使用订单返回的 `shop_id` 作为当前店铺，
依次查询产品和尺寸模板，最后调用：

```http
PUT /api/v1/orders/{order_id}/template-association
```

请求体：

```json
{
  "order_number": "4162641089",
  "product_id": 4,
  "size_template_id": 12,
  "size_option_id": "10x8"
}
```

该接口在一个事务中校验订单状态、订单店铺、产品店铺关联、尺寸模板产品关联和规格归属，
然后按以下优先级读取图层：

```text
size_template_options.layers_json
-> font_layout_size_variants.layers_json
-> font_layout_library.layers_json
```

成功后更新 `orders.size_template_id`、`matched_template_json` 和 `resolved_layers_json`，
状态仍为 `0`，响应只返回一次完整模板 JSON，字段名为 `template_json`。

前端随后调用 `/api/v1/orders/preview-images/send`。发送示意图流程会识别手动关联快照，
保留前端选择的模板和规格，不再被自动模板匹配覆盖；图片发送不修改状态，由前端单独调用状态推进接口。

订单需要回退时调用 `POST /api/v1/orders/status/rollback`，请求体包含订单 ID、订单号和目标状态。
目标状态必须小于当前状态。接口会清理本地订单文件夹、OSS 订单文件夹、旧 ZIP 以及
`order_artifacts` 数据库记录，清理完成后才更新订单状态；`wecom_preview_sent` 保留原值，表示历史企业微信发送事实。

## 8. 相关代码索引

- 邮件监听与多商品拆分：`qq_idleCopy.py`
- 店铺/商品分类：`backend/catalog/mail_product_resolver.py`
- 商品、模板和规格查询：`backend/catalog/repository.py`
- 订单入库和 `size_template_id` 关联：`backend/orders/repository.py`
- 订单状态、摘要和产图编排：`backend/orders/service.py`
- 尺寸选项、页数和字体布局解析：`backend/templates/order_resolver.py`
