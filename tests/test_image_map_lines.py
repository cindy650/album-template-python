"""Exercise custom editor lines through the real Python/browser renderer."""

from copy import deepcopy
import base64
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree

from PIL import Image, ImageChops, ImageStat

from backend.templates.image_map_renderer import ImageMapHeadlessRenderer


ROOT = Path(__file__).resolve().parents[1]
NAMESPACE = {"svg": "http://www.w3.org/2000/svg"}


class ImageMapLinesTests(unittest.TestCase):
    def test_lines_export_as_separate_bars_in_all_formats(self):
        layer = {
            "id": "e1b6ac57-55af-433a-80a9-13774a7d2f6f",
            "name": "新建线条", "type": "lines",
            "left": 64, "top": 64, "originX": "center", "originY": "center",
            "width": 64, "height": 24, "strokeWidth": 0,
            "lineCount": 3, "lineThickness": 2, "lineSpacing": 6,
            "lineColor": "#ff0000", "fill": "#00ff00",
        }
        document = {"objects": [{
            "id": "workarea", "type": "Image", "left": 64, "top": 64,
            "originX": "center", "originY": "center", "width": 128, "height": 128,
        }, layer]}
        original = deepcopy(document)
        renderer = ImageMapHeadlessRenderer(ROOT, dpi=96, render_retry_attempts=1)
        self.addCleanup(renderer.close)
        with tempfile.TemporaryDirectory(prefix="lines-render-") as directory:
            for fmt in ("png", "jpg"):
                with self.subTest(format=fmt):
                    output = Path(directory) / f"lines.{fmt}"
                    result = renderer.render(
                        output_path=output, layout=document, output_format=fmt,
                        include_svg=True, include_text_to_svg=True, use_safe_distance=False,
                    )
                    with Image.open(output) as image:
                        self.assertEqual(image.size, (128, 128))
                        rgb = image.convert("RGB")
                        if fmt == "png":
                            colored_rows = [y for y in range(128) if rgb.getpixel((64, y)) != (255, 255, 255)]
                            self.assertEqual(colored_rows, [55, 56, 63, 64, 71, 72])
                            self.assertEqual(rgb.getpixel((32, 55)), (255, 0, 0))
                            self.assertEqual(rgb.getpixel((31, 55)), (255, 255, 255))
                            self.assertEqual(rgb.getpixel((96, 55)), (255, 255, 255))
                    for key in ("svg", "text_to_svg"):
                        svg = ElementTree.fromstring(result[key])
                        group = svg.find(f".//*[@id='{layer['id']}']")
                        self.assertIsNotNone(group)
                        self.assertEqual(group.get("data-name"), "新建线条")
                        bars = group.findall(".//svg:rect", NAMESPACE)
                        self.assertEqual(len(bars), 3)
                        self.assertEqual([float(item.get("y")) for item in bars], [-9, -1, 7])
                        for bar in bars:
                            self.assertEqual(float(bar.get("width")), 64)
                            self.assertEqual(float(bar.get("height")), 2)
        self.assertEqual(document, original)

    def test_transformed_grouped_lines_and_clips_match_svg_pixels(self):
        child = {
            "id": "nested-lines", "type": "Lines", "width": 64, "height": 24,
            "left": 0, "top": 0, "originX": "center", "originY": "center",
            "strokeWidth": 1, "stroke": "rgba(0,0,0,0)", "fill": "rgba(0,255,0,0)",
            "lineCount": 3, "lineThickness": 2, "lineSpacing": 6,
            "lineColor": "rgba(255,0,0,0.8)",
            "clipPath": {"type": "Rect", "width": 48, "height": 14,
                         "left": 0, "top": 0, "originX": "center", "originY": "center"},
        }
        document = {"objects": [{
            "id": "workarea", "type": "Image", "width": 128, "height": 128,
            "left": 64, "top": 64, "originX": "center", "originY": "center",
        }, {
            "id": "group", "type": "Group", "width": 64, "height": 24,
            "left": 64, "top": 64, "originX": "center", "originY": "center",
            "angle": 30, "scaleX": 1.3, "scaleY": 1.7, "flipX": True,
            "opacity": 0.7, "objects": [child],
        }]}
        renderer = ImageMapHeadlessRenderer(ROOT, dpi=96, render_retry_attempts=1)
        self.addCleanup(renderer.close)
        with tempfile.TemporaryDirectory(prefix="lines-group-") as directory:
            path = Path(directory) / "preview.png"
            result = renderer.render(
                output_path=path, layout=document, include_svg=True,
                include_text_to_svg=True, use_safe_distance=False,
            )
            with Image.open(path) as image:
                expected = image.convert("RGB")
            self.assertIsNotNone(expected.getbbox())
            self.assertNotEqual(expected.getextrema(), ((255, 255),) * 3)
            for key in ("svg", "text_to_svg"):
                def rasterize():
                    return renderer._session._page.evaluate("""async svg => {
                        const url = URL.createObjectURL(new Blob([svg], {type: 'image/svg+xml'}));
                        try {
                            const image = new Image();
                            image.src = url;
                            await image.decode();
                            const canvas = document.createElement('canvas');
                            canvas.width = 128; canvas.height = 128;
                            canvas.getContext('2d').drawImage(image, 0, 0);
                            return canvas.toDataURL('image/png');
                        } finally { URL.revokeObjectURL(url); }
                    }""", result[key])
                encoded = renderer._executor.submit(rasterize).result(timeout=30)
                with Image.open(BytesIO(base64.b64decode(encoded.split(",", 1)[1]))) as image:
                    actual = image.convert("RGB")
                difference = ImageStat.Stat(ImageChops.difference(expected, actual))
                self.assertLess(max(difference.mean), 1.5, (key, difference.mean))

    def test_order_line_geometry_is_preserved(self):
        # Geometry from order 4243891856, without any customer text/resources.
        layer = {
            "id": "e1b6ac57-55af-433a-80a9-13774a7d2f6f", "type": "lines",
            "left": 1444.228284940945, "top": 538.640683935145,
            "originX": "center", "originY": "center", "width": 240, "height": 80,
            "scaleX": 2.237582127602, "scaleY": 1.345912451829,
            "lineThickness": 5.7, "lineSpacing": 12, "lineCount": 1,
            "lineColor": "rgb(0,0,0)", "fill": "rgba(0,0,0,0)",
            "stroke": "rgba(0,0,0,0)", "strokeWidth": 1, "strokeUniform": True,
        }
        document = {"objects": [{
            "id": "workarea", "type": "Image", "width": 640, "height": 160,
            "left": layer["left"], "top": layer["top"],
            "originX": "center", "originY": "center",
        }, layer]}
        renderer = ImageMapHeadlessRenderer(ROOT, dpi=96, render_retry_attempts=1)
        self.addCleanup(renderer.close)
        with tempfile.TemporaryDirectory(prefix="order-lines-") as directory:
            path = Path(directory) / "preview.png"
            result = renderer.render(
                output_path=path, layout=document, include_svg=True, use_safe_distance=False,
            )
            geometry = result["layer_geometry"][0]
            self.assertAlmostEqual(geometry["left"], 320)
            self.assertAlmostEqual(geometry["top"], 80)
            self.assertEqual(geometry["width"], 240)
            self.assertEqual(geometry["height"], 80)
            self.assertEqual(geometry["scale_x"], layer["scaleX"])
            self.assertEqual(geometry["scale_y"], layer["scaleY"])
            svg = ElementTree.fromstring(result["svg"])
            group = svg.find(f".//*[@id='{layer['id']}']")
            bars = group.findall(".//svg:rect", NAMESPACE)
            self.assertEqual(len(bars), 1)
            self.assertAlmostEqual(float(bars[0].get("height")), 5.7)
            self.assertAlmostEqual(float(bars[0].get("y")), -2.85)
            with Image.open(path) as image:
                rgb = image.convert("RGB")
                self.assertEqual(rgb.getpixel((320, 80)), (0, 0, 0))
                self.assertEqual(rgb.getpixel((320, 73)), (255, 255, 255))


if __name__ == "__main__":
    unittest.main()
