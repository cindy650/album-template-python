# Image Map Headless Renderer

这是从 `CatalogTemplate-web/src/image-map-editor` 摘出的最小绘图模块。它不包含
React、Ant Design、编辑交互、属性面板、接口请求和状态管理，只负责：

1. 接收 image-map-editor 导出的完整 Fabric JSON；
2. 在无头 Chromium 中用 Fabric `7.4.0` 还原图层；
3. 按 `id === "workarea"` 裁切画布；
4. JPG/PNG 位图导出不绘制打印辅助线；
5. 导出 JPG、PNG、可编辑 SVG 和转曲 SVG。

运行时不依赖 React 或现有页面；`browser/editor-svg-export.js` 是从编辑器当前 SVG 导出源码生成的独立 bundle，本目录可整体复制到其他服务。

## Python

浏览器里的绘图代码仍然是同一个原生 JS，Python 只负责启动无头浏览器和写文件：

```powershell
cd image-map-headless-renderer
pip install -r python/requirements.txt
python python/render.py D:\data\layout.json --dpi 300
```

未指定输出参数时，会在 JSON 所在目录生成同名的 `.jpg`、`.png`、`.svg` 和 `.text-to-svg.svg`。

```powershell
python python/render.py D:\data\layout.json `
  --jpg D:\output\preview.jpg `
  --png D:\output\preview.png `
  --svg D:\output\preview.svg `
  --text-to-svg D:\output\preview-converted.svg `
  --output-json D:\output\layout-fitted.json `
  --dpi 300
```

## 浏览器原生 API

### 复用页面时的画布生命周期

后端继续使用 Python 单线程队列复用 Chromium 和页面，不为每张图片重新启动浏览器。
每次 `render()` 创建的 Fabric 画布必须在 `finally` 中执行并等待 `await canvas.dispose()`，
无论成功、资源加载异常、安全区阻止导出，还是 JPG/PNG/SVG/转曲 SVG 导出失败，都不能跳过清理。
导出用的高分辨率临时画布也会清空宽高以释放像素缓冲区。
原始渲染错误仍交给调用方处理，不能把业务失败当作成功或对所有错误盲目重试。

如果线上出现 `Trying to initialize a canvas that has already been initialized`，
可能是先前异常遗留了未释放的画布；应先查看更早的首次渲染错误。
部署此修复后需重启后端渲染进程，清掉旧页面并加载新脚本；只替换磁盘文件不会更新已打开的页面。

回归测试：在项目根目录执行 `python -m unittest tests.test_image_map_canvas_lifecycle -v`，
使用已安装的 Chromium/Chrome/Edge 验证失败后同一页面仍可连续产图，以及异步释放完成后才返回。

### 调用方式

`browser/runner.html` 加载后会提供：

```js
const result = await globalThis.ImageMapHeadlessRenderer.render({
  json: layoutObject,
  formats: ['jpg', 'png', 'svg', 'text-to-svg'],
  dpi: 300,
  quality: 0.95,
});

result.images.jpg; // data:image/jpeg;base64,...
result.images.png; // data:image/png;base64,...
result.images.svg; // XML string
result.images.textToSvg; // XML string，文字已转为路径
result.json; // 克隆后的完整 JSON，包含安全区检查后的最终 fontSize
```

产品安全距离由后端从产品接口/记录读取后作为参数传入，单位为毫米，不会把配置写回返回的 JSON：

```js
await globalThis.ImageMapHeadlessRenderer.render({
  json: layoutObject,
  useSafeDistance: true, // 对应产品的 use_safe_distance 开关
  safeDistances: {
    coverSafeDistance: { top: 6, right: 6, bottom: 6, left: 6 },
    spineSafeDistance: { top: 3, right: 3, bottom: 3, left: 3 },
    backCoverSafeDistance: { top: 6, right: 6, bottom: 6, left: 6 },
  },
  formats: ['jpg', 'svg', 'text-to-svg'],
});
```

也接受 snake_case 和 `*_safe_distance_json` 字段。配置读取优先级为渲染参数
`safeDistances`、JSON 的 `safeDistances`、JSON 顶层、`workarea`；缺少产品安全距离配置时
保留后端兼容默认距离。`useSafeDistance: false` 跳过安全区检测和字号缩小。

Python Playwright、Selenium 或其他无头浏览器都可以直接调用这一个 JS API。

## 输入契约

支持三种结构：

```js
[{ id: 'workarea' }, ...]
{ objects: [{ id: 'workarea' }, ...] }
{ layers: { objects: [{ id: 'workarea' }, ...] } }
```

- 必须包含 `id === "workarea"`。
- 内容对象保持编辑器导出的原始 Fabric 场景坐标，不使用 `workarea-local`。
- 对象中的 `fontUrl` 会先通过浏览器 `FontFace` 加载。
- Python 启动器会把本地或远程图片转为 data URL；字体保留原始 `fontUrl`，并在内部增加 `fontDataUrl` 供无头加载和转曲使用。
- 支持 Fabric 标准对象及编辑器的 SVG、Arrow、Cube、wordSpacing。
- 支持编辑器自定义 `lines` / `Lines` 多线条图层，包含分组内的线条。`lineCount`、`lineThickness`、`lineSpacing`、`lineColor` 及最小高度修正与编辑器 `canvas/objects/Lines.ts` 一致，位置、缩放、旋转、翻转、透明度和裁剪由 Fabric 统一处理。线条以对象局部坐标居中排列，`lineSpacing` 是相邻两条线之间的空白距离；缺省粗细 `0.7`、间距 `12`、数量 `3`、颜色 `#7f7f7f`。JPG/PNG 绘制实际线条，两种 SVG 则导出对应的独立矩形条，不使用普通 Rect 的整块矩形导出。
- `Textbox` 在渲染时使用自然文字宽度，只有 JSON 文本中的显式换行符才会换行；不会因文本框宽度自动换行。
- Chart、Element、Iframe、Video 是编辑器 DOM 覆盖层，本来就不是 Fabric 静态像素，导出时忽略并返回 warning。
- JPG/PNG 位图和两种 SVG 导出都不会绘制 `workarea.printGuides` 中的打印辅助线；这些线仍保留在返回 JSON 中供编辑器使用。需要出现在成品中的线条应保存为实际图层。
- 单排画布且 `spineWidth > 0` 时，产图前会在本次 Fabric JSON 的 `workarea` 后插入背脊顶部、底部两个黑色 `Rect` 图层；宽度等于实际背脊宽度，高度固定为 `5mm`。固定图层 ID 会在每次生成时先删除再重建，避免重复，并随最终图层 JSON 保存回订单。JPG、PNG、SVG 和转曲 SVG 统一使用这份 JSON。
- `svg` 使用编辑器当前完整的可编辑 SVG 导出逻辑；`text-to-svg` 使用编辑器当前的 `text-to-svg` 路径转换逻辑。两者都包含工作区裁剪、背景、图层名称、CorelDRAW XML 头和格式化缩进，不绘制 `workarea.printGuides` 打印辅助线。
- 转曲时忽略 `U+FE0E/U+FE0F` 文字变体选择符；`❤` 优先使用内置 `Segoe UI Symbol`、`&` 优先使用内置 `Microsoft YaHei` 的回退字形子集。其他字符先检查当前字体，缺失时查找可用的回退字形；仍无法找到的字符保留为文字，避免生成 `.notdef` 方框或直接丢失。回退字体由 Python 启动器以内嵌 data URL 传入，并在进程内缓存。
- SVG 导出会将图片祖先分组的 transform 合并到图片自身，并在图片未指定时设置 `preserveAspectRatio="none"`，避免 CorelDRAW 导入时重复解析分组变换导致图片内容缩小。
- `workarea.canvasRows === 2` 时使用双排画布：总高度为两倍单排高度加 `canvasRowGap` 分隔缝，未提供该字段时默认无分隔缝（`0px`）；双排是封面/封底两面结构，不包含背脊或背脊出血，宽度为两面单面宽加左右出血；竖向辅助线贯穿整个工作区，每排分别生成横向辅助线。仍只渲染一套内容图层，不会复制图层。
- 双排 JSON 会按 `unit`、`sideWidth`、`sideHeight` 和出血字段重新核准工作区几何及辅助线，并将 `spineWidth/spineBleed` 归零。旧 JSON 未提供 `canvasRows` 时继续按单排原样渲染。
- 内容图层带有 `horizontalCentered: true` 或 `verticalCentered: true` 时，渲染器会执行两次对应的居中：第一次在创建 Fabric 对象前应用标识，作为安全区检测和字号缩小的初始位置；第二次在字号调整完成后再次按标识归位，确保最终文字几何居中。两个标识独立生效；没有对应标识的轴两次都不会移动。居中只修改本次渲染使用的克隆 JSON，调用方传入的原始 JSON 不会被修改，四种导出格式使用同一份最终归位结果。
- 文字图层导出前会检查其真实边界是否超出所属产品的安全范围，处理顺序固定为“标识居中 → 安全区检测 → 必要时缩小字号 → 再次按标识居中”：有 `horizontalCentered`/`verticalCentered` 标识的轴先居中，没有标识的轴保持原位置；随后根据对象所在区域的安全边界测量文字真实外框。若越界，每次固定减小 `0.5px` 并重新测量，直到实际边界合规后才生成文件；字号缩到 `1` 后仍越界则中止导出。安全距离由后端从产品接口/产品记录读取后注入 `workarea.safeDistances`，包含 `cover_safe_distance`、`spine_safe_distance`、`back_cover_safe_distance` 四边数值，产品接口保存的数值单位固定为毫米，再转换为 CSS 像素。请求参数 `useSafeDistance: false` 会完全跳过安全区检测、字号自动缩小和越界阻止；未显式关闭时才使用产品安全距离配置，缺少产品配置时才使用兼容默认值（单排封面/封底 `0.4in`、背脊 `0.05in`，双排封面/封底 `6mm`）。最终字号和两次归位后的结果会写入返回的 `result.json`，调整结果会在 `warnings` 中报告图层名称、所属区域、是否移动以及调整前后的字号。Python 启动器可通过 `--output-json` 写出该结果，不会覆盖原始输入文件。
- 当 `workarea.separateBleed === true` 时，宽度和竖向辅助线使用 `horizontalBleed`，高度和横向辅助线使用 `verticalBleed`；否则继续使用原来的统一 `bleed`。

## 尺寸

逻辑与当前编辑器 `saveCanvasImage` 保持一致：编辑坐标按 96 CSS px/in，工作区
裁切尺寸先向上取整，默认导出倍率为 `300 / 96`。输入 JSON 不会被修改。

## 自定义图层的同步与验证

前端独立 `image-map-headless-renderer` 目录相同，不代表已经覆盖编辑器新增的自定义对象。
同步时还应核对 `CatalogTemplate-web/src/image-map-editor/canvas/objects/` 中的对象注册、
位图 `_render` 和 SVG 导出行为；只增加创建分支不能覆盖分组内的对象恢复，
只复用 Rect 的 SVG 导出也不能保证多线条与位图一致。

项目根目录执行 `python -m unittest tests.test_image_map_lines -v` 可验证线条像素、
真实订单线条的几何及缩放、分组旋转与裁剪、普通/转曲 SVG 与 PNG 的一致性。
可通过以下命令只读重放某个订单的已存模板：

```powershell
python -m scripts.check_image_map_order 4243891856 --dpi 300 `
  --output-dir image-map-headless-renderer/test-output/order-4243891856
```

脚本在只读事务中查询订单与产品安全距离，随后在本地生成输入 JSON、JPG、PNG、
普通 SVG、转曲 SVG 和结果摘要；不调用订单状态流转、AI 解析、上传或通知流程。
输出按订单项 ID 分目录，默认测试目录已被 Git 忽略。线上更新浏览器脚本后需重启后端进程。
