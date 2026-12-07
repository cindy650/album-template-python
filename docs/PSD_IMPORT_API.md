# PSD/SVG 导入为编辑器图层

`POST /api/v1/template-imports/psd`

用途：上传 PSD 或 SVG 后只转换，不保存模板、不写业务数据库、不上传 OSS、不调用 AI。文件名为 `.psd` 时使用 PSD 解析器；文件名为 `.svg` 时使用项目自带的 Fabric 7.4/Chromium 解析文字、基本形状、路径和内嵌图片。CorelDRAW 导出的 SVG 建议保留文字，不要全部转曲，否则文字会作为路径导入。旧的
`/template-imports/analyze` 返回旧版草稿，不是这个接口。

请求为 `multipart/form-data`：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `file` | 是 | PSD 或 SVG 文件 |
| `include_hidden` | 否 | 仅 PSD 生效，默认 `false`；传 `true` 时也导入隐藏对象，保持 `visible:false`。SVG 跳过隐藏对象 |

```js
const body = new FormData();
body.append('file', file);
body.append('include_hidden', 'false');
const response = await fetch('/api/v1/template-imports/psd', {
  method: 'POST', body,
  // 如项目启用了 API Key，沿用现有公共请求封装的认证头。
});
const result = await response.json();
if (!response.ok || !result.success) throw new Error(result.message);
const { layers, canvas, source, summary, warnings, fonts } = result.data;
// 加载 fonts 中的全部 fontFamily/fontUrl 后再创建文字对象。
// layers 就是现有编辑器的图层文档，含 workarea。
// 由前端按现有编辑器加载流程加载；确认后用原有模板/规格保存接口保存。
```

不要手动设置 `Content-Type`，浏览器会添加 multipart boundary。

成功响应仍使用 `success/code/message/data/error` 公共包装。`data`：

```json
{
  "layers": {
    "objects": [
      {"id": "workarea", "type": "Rect", "left": 0, "top": 0,
       "originX": "left", "originY": "top", "width": 2022.72, "height": 727.04,
       "workareaWidth": 2022.72, "workareaHeight": 727.04, "scaleX": 1, "scaleY": 1,
       "layout": "fixed", "fill": "#ffffff", "selectable": false, "evented": false},
      {"id": "示例UUID", "type": "IText", "text": "OLIVIA\n&\nDAVID",
       "fontFamily": "Eras Light ITC", "fontUrl": "https://字体文件地址",
       "fontSize": 101.588824, "left": 1492.48, "top": 301.28,
       "originX": "center", "originY": "center", "angle": 0}
    ],
    "animations": [], "styles": [], "dataSources": []
  },
  "canvas": {"width": 2022.72, "height": 727.04, "unit": "px", "dpi": 96},
  "source": {"width": 6321, "height": 2272, "dpi": 300, "color_mode": "CMYK", "depth": 8},
  "summary": {"text_layers": 3, "image_layers": 2, "skipped_layers": 1},
  "warnings": []
}
```

以上对象只展示部分字段。图片对象为 `type: Image`，`src` 是 PNG Data URL，
可立即预览，无需新增下载接口。若不希望把 Base64 保存到数据库，前端可把图片
转为 File 调用现有 `POST /api/v1/uploads/images`，将 `src` 替换为返回链接后再保存。
转换接口自身不会偷偷上传。

## 转换约定

- 保留顺序、名称、可见性、透明度。普通分组展开，带蒙版/效果的分组栅格化。
- 可解析文字转换为可编辑 `IText`；混合字体、字号、颜色写入字符 `styles`。
- 图层 ID 根据原文件和图层位置稳定生成，同一文件重复导入 ID 不变。
- 字体按 PSD PostScript 名称等匹配启用的字体库，返回 `fontFamily/fontUrl`。
  `data.fonts` 是去重后的字体列表，前端必须先加载全部字体，尤其是一个文字层使用多种字体时。
  找不到远程字体 URL 时保留原字体名，返回 `FONT_NOT_RESOLVED`，不替换字体。
- 前端字体加载器及后端 Chromium 渲染会在内存中修正旧 TTF/OTF 的非 Macintosh
  `cmap.language` 非零值，并重算校验和，以兼容浏览器字体校验（例如部分 Bell MT 文件）。
  字形、名称、度量及 OSS 原文件不变；字符 `styles` 中引用的字体也会加载。
- 文件分辨率缺失时按 PSD 的 72 DPI 约定处理；编辑器坐标统一 96 DPI。
  整个画布是 PSD 展开图，不能当成单面尺寸；不推断产品、出血、背脊、订单规则。
- 文字度量/复杂变换、混合/剪贴、栅格化或不支持的文字样式通过 `warnings` 告知。
  字体匹配不代表视觉完全相同，必须预览校对。复杂效果不保证与 Photoshop 一致。
- 图片颜色转换为 RGB(A)，不能将浏览器预览视为 CMYK 印刷色彩校样。
- `canvas` 是独立元数据，不要把它混入 `layers`。不匹配当前规格的画布须由前端
  明确确认如何适配，不能只修改工作区宽高而不同比例变换图层。

## 限制和失败响应

PSD（非 PSB）：灰度/RGB/CMYK，8/16/32 位；最大 32MB、4000 万画布像素（单边不超过30000像素）、
200 个图层、2 万文字字符；转换结果最大 64MB。解析在独立子进程执行，60 秒超时；
库内单次图像分配预算 512MB，结构深度/对象数也有限制，不是整个进程的硬内存上限。
每个 API 进程同时最多执行一次 PSD/SVG 转换。

SVG 规则：

- `mm/cm/in/pt/pc/px` 和 `viewBox` 换算为 96 DPI 的画布坐标，保留 CSS 类样式及分组变换。
- 文字返回可编辑 `IText`；支持矩形、圆、椭圆、线、折线、多边形、`Path`、渐变和裁剪路径。
  内嵌 SVG 字体的 `glyph/missing-glyph` 不作为图层导入；字体仍通过现有字体库匹配。
- Corel 的大数值坐标需要保留精度：后端和配套编辑器使用 12 位小数序列化，
  避免极小的缩放系数在保存后被截断，导致图层变形。
- SVG 图片仅支持内嵌 PNG/JPEG/WebP/GIF Data URL，不下载外部资源，不执行脚本。
  不支持的可见元素返回去重后的 `SVG_ELEMENT_SKIPPED` 提示。
- 分段文字的独立样式/定位、嵌入字体、滤镜/蒙版等复杂效果不能保证完整还原。
  `tspan` 文字返回 `SVG_TEXT_SPANS` 提示；字体度量差异仍需在编辑器中核对。
- 最大 32MB、4000 万画布像素、单边 30000 像素、200 个内容图层、2 万文字字符；
  结构深度最多 32 层、节点最多 20000 个。不支持 XML 实体声明及 `use` 复用。
  转换在独立子进程执行，60 秒超时，结果最大 64MB。

| HTTP 状态 | 含义 |
| --- | --- |
| 400 | 文件扩展名不正确 |
| 413 | 上传超过 32MB |
| 422 | 空文件、损坏文件、PSB、超过图层/画布限制或无法转换 |
| 408 | 转换超时 |
| 429 | 有转换正在执行，稍后重试 |

安装更新后的 `requirements.txt` 并重启后端；SVG 使用与现有订单渲染相同的 Chromium 环境
（`IMAGE_MAP_RENDERER_BROWSER`、`IMAGE_MAP_RENDERER_NO_SANDBOX`）。配套前端需一起更新，
包含 Path/椭圆/折线对象工厂及精度修正。不需要数据库迁移。
线上反向代理也需允许对应上传大小，并让请求超时大于转换超时时间。
