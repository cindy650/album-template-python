# 尺寸模板图层规则同步接口

`POST /api/v1/size-templates/{template_id}/sync-layer-rules`

将来源规格的图层生成规则同步到同一尺寸模板下的指定规格。仅更新图层 `rules`，递归匹配组合子图层；文字、位置、字体、尺寸、图片和其他图层字段保持原值。无需修改数据库结构。

认证与其他模板接口一致；配置访问密钥时使用 `X-API-Key`。

## 请求

```json
{
  "source_size_option_id": "9*6",
  "target_size_option_ids": ["10*8", "12*12"],
  "layer_rules": [
    {"id": "text-name", "rules": "从订单定制内容中提取姓名"}
  ]
}
```

| 字段 | 必填 | 含义 |
| --- | --- | --- |
| 路径 `template_id` | 是 | 正整数，尺寸模板 ID |
| `source_size_option_id` | 是 | 已保存的来源规格 ID，1–255 字符 |
| `target_size_option_ids` | 是 | 1–500 个目标规格 ID，各 1–255 字符，不重复且不包含来源规格 |
| `layer_rules` | 否 | 1–1000 条当前编辑的图层规则，`id` 为 1–255 字符，`rules` 为字符串；不接受其他图层字段 |

传入 `layer_rules` 时，仅处理提交的图层，并将有效的非空规则同时保存到来源规格对应图层。图层必须已保存在来源规格中；本接口不创建图层。

编辑页的“同步规则”按钮提交当前规格画布中全部图层的非空规则，包含组合内的子图层和尚未单独保存的规则修改；不受当前选中哪个图层影响。请求只携带图层 ID 和规则，不提交完整图层 JSON。来源画布或已保存数据中重复的图层 ID 会跳过并返回 `source_duplicate_id`。

省略 `layer_rules` 或传 `null` 时，使用来源规格已保存的全部非空规则；不会更新来源规格。空字符串和纯空白规则始终跳过，不清空任何规则。有效规则会覆盖目标图层已有的规则。

匹配条件为来源和目标规格内图层 `id` 各自唯一，且 `type` 一致（忽略大小写）；`workarea` 不参与匹配。不会按名称、位置或图层顺序猜测对应关系。

## 成功响应

```json
{
  "success": true,
  "code": "OK",
  "message": "已同步 1 处图层规则，更新 1 处，跳过 1 项",
  "data": {
    "size_template_id": 75,
    "source_size_option_id": "9*6",
    "source_saved_count": 1,
    "source_skipped": [],
    "synced_count": 1,
    "updated_count": 1,
    "skipped_count": 1,
    "results": [
      {
        "size_option_id": "10*8",
        "synced_count": 1,
        "updated_count": 1,
        "unchanged_count": 0,
        "synced_layer_ids": ["text-name"],
        "skipped": []
      },
      {
        "size_option_id": "12*12",
        "synced_count": 0,
        "updated_count": 0,
        "unchanged_count": 0,
        "synced_layer_ids": [],
        "skipped": [{"layer_id": "text-name", "reason": "target_layer_not_found"}]
      }
    ]
  },
  "error": null
}
```

- `synced_count`：目标规格中成功匹配的图层数量总和，包含规则原本相同的图层；同一图层同步到两个规格计两处。
- `updated_count`：目标规格中规则实际发生变化的数量。
- `source_saved_count`：来源规格中规则实际发生变化的数量，不计入上述目标数量。
- `source_skipped`：来源图层跳过明细，每个来源图层计一次。
- `skipped_count`：`source_skipped` 与各目标 `skipped` 数量之和。
- `results`：各目标的匹配、更新、原值相同数量、成功图层 ID 和跳过明细。来源被跳过的图层不再逐个目标重复统计。

所有图层均无法匹配时仍返回 `200`，通过数量和明细表达结果；不将“请求成功”视为“图层均已同步”。重复提交相同规则不会重复更新数据。

| `reason` | 含义 |
| --- | --- |
| `source_layer_not_found` | 来源没有此图层，或该图层尚未保存 |
| `source_duplicate_id` | 来源规格内 ID 重复，无法确定图层 |
| `source_type_missing` | 来源图层缺少类型 |
| `empty_rules` | 来源规则为空或纯空白 |
| `target_layer_not_found` | 目标没有对应图层 |
| `target_duplicate_id` | 目标规格内 ID 重复 |
| `type_mismatch` | 相同 ID 对应的图层类型不同 |

## 错误

| HTTP 状态 | 含义 |
| --- | --- |
| 400 | 规格图层 JSON 无效，整次操作不保存 |
| 401 | 访问密钥无效 |
| 404 | 模板不存在，或来源/任一目标规格不属于当前模板，整次操作不保存 |
| 422 | 参数类型、数量、重复 ID 或额外字段校验失败 |
| 503 | 数据库暂不可写 |

本接口在事务内锁定模板及规格后读取最新图层，写入异常时整体回滚。未选中的规格、字体布局模板和历史字体布局副本不更新。现有规格保存和 `sync-size-options` 接口继续保留；规格编辑页切换规格时读取最新详情，普通保存仅提交当前编辑规格的图层，其他规格不传 `layers`。

相关接口及规格独立存储说明见 [README](../README.md#尺寸模板与字体布局)。
