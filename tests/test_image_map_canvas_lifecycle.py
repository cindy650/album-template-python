"""Real-browser regression tests for the reusable renderer page."""

import importlib.util
from pathlib import Path
import tempfile
import unittest

from playwright.sync_api import Error as PlaywrightError


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "image_map_lifecycle_runtime",
    ROOT / "image-map-headless-renderer/python/render.py",
)
RUNTIME = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNTIME)


class ImageMapCanvasLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.session = RUNTIME.ImageMapRendererSession(render_retry_attempts=1)
        self.addCleanup(self.session.close)
        self.directory = tempfile.TemporaryDirectory(prefix="canvas-lifecycle-")
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "preview.png"
        self.document = {"objects": [{
            "id": "workarea", "type": "Image",
            "originX": "center", "originY": "center",
            "left": 48, "top": 48, "width": 96, "height": 96,
            "backgroundColor": "#ffffff",
        }]}
        self.session._ensure_started()
        self.page = self.session._page
        self.browser = self.session._browser

    def render(self):
        return self.session.render_document(
            self.document, png_path=self.output, dpi=96,
        )

    def test_failed_export_does_not_poison_reused_page(self):
        # Fail once after StaticCanvas construction, without network/fonts or
        # process crashes. The next request must reuse this same healthy page.
        self.page.evaluate("""() => {
            const original = HTMLCanvasElement.prototype.toDataURL;
            HTMLCanvasElement.prototype.toDataURL = function (...args) {
                HTMLCanvasElement.prototype.toDataURL = original;
                throw new Error('injected image export failure');
            };
        }""")
        with self.assertRaisesRegex(PlaywrightError, "injected image export failure"):
            self.render()
        self.assertFalse(self.output.exists())
        for _ in range(3):
            result = self.render()
            self.assertEqual((result["width"], result["height"]), (96, 96))
            self.assertTrue(self.output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIs(self.session._page, self.page)
        self.assertIs(self.session._browser, self.browser)

    def test_render_waits_for_async_disposal(self):
        self.page.evaluate("""() => {
            const original = fabric.StaticCanvas.prototype.dispose;
            globalThis.lifecycleDisposals = 0;
            fabric.StaticCanvas.prototype.dispose = async function () {
                await new Promise(resolve => setTimeout(resolve, 100));
                const result = await original.call(this);
                globalThis.lifecycleDisposals += 1;
                return result;
            };
        }""")
        self.render()
        self.assertEqual(self.page.evaluate("globalThis.lifecycleDisposals"), 1)

    def test_failed_text_to_svg_releases_canvas(self):
        self.page.evaluate("""() => {
            const original = globalThis.ImageMapEditorSvgExport;
            globalThis.ImageMapEditorSvgExport = {
                ...original,
                exportTextToSvg: async () => {
                    globalThis.ImageMapEditorSvgExport = original;
                    throw new Error('injected text-to-svg failure');
                },
            };
        }""")
        with self.assertRaisesRegex(PlaywrightError, "injected text-to-svg failure"):
            self.session.render_document(
                self.document, png_path=self.output, include_text_to_svg=True, dpi=96,
            )
        self.assertFalse(self.output.exists())
        result = self.render()
        self.assertEqual(result["width"], 96)
        self.assertIs(self.session._page, self.page)

    def test_safe_area_rejection_still_releases_canvas(self):
        rejected = {"objects": [self.document["objects"][0], {
            "id": "outside", "type": "Textbox", "text": "X",
            "left": -1000, "top": -1000, "fontSize": 12,
        }]}
        with self.assertRaisesRegex(PlaywrightError, "已阻止导出"):
            self.session.render_document(
                rejected, png_path=self.output, dpi=96, use_safe_distance=True,
            )
        self.assertFalse(self.output.exists())
        result = self.render()
        self.assertEqual(result["width"], 96)
        self.assertIs(self.session._page, self.page)


if __name__ == "__main__":
    unittest.main()
