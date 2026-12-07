import importlib.util
import io
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from psd_tools import PSDImage

from backend.templates import psd_import as importer


def header(width=20, height=10, version=1):
    return b"8BPS" + struct.pack(">H6sHIIHH", version, bytes(6), 3, height, width, 8, 3)


def pixel_psd():
    psd = PSDImage.new(mode="RGB", size=(20, 10))
    psd.create_pixel_layer(Image.new("RGBA", (4, 3), (255, 0, 0, 128)),
                           name="red", left=5, top=2)
    hidden = psd.create_pixel_layer(Image.new("RGBA", (2, 2), "blue"), name="hidden")
    hidden.visible = False
    out = io.BytesIO()
    psd.save(out)
    return out.getvalue()


class PsdConversionTests(unittest.TestCase):
    def test_svg_converts_basic_editable_layers(self):
        content = b'''<svg xmlns="http://www.w3.org/2000/svg" width="210" height="297">
          <rect id="background" width="210" height="297" fill="#fff"/>
          <text x="10" y="20" font-family="Arial" font-size="12">Hello</text>
          <path d="M0 0 L10 10"/>
        </svg>'''
        result = importer.convert_svg(content)
        self.assertEqual(result["summary"]["text_layers"], 1)
        self.assertEqual(result["summary"]["path_layers"], 1)
        self.assertEqual(result["layers"]["objects"][0]["id"], "workarea")
        self.assertEqual(result["layers"]["objects"][-1]["type"], "Path")
        self.assertEqual(result["summary"]["skipped_layers"], 0)

    def test_svg_corel_units_css_and_group_transform(self):
        content = b'''<svg xmlns="http://www.w3.org/2000/svg" width="25.4mm" height="25.4mm"
            viewBox="0 0 1000 1000"><defs>
            <font><missing-glyph d="M0 0L10 10"/><glyph unicode="A" d="M0 0L5 5"/></font>
            <style>.ink {fill:#222222;stroke:#332c2b;stroke-width:2}
            .letter {font-size:100px;font-family:Arial}</style></defs>
            <g transform="translate(100 200)"><rect class="ink" width="200" height="100"/>
            <g transform="rotate(90 300 300)"><text class="ink letter" x="300" y="300">A</text></g></g>
            </svg>'''
        result = importer.convert_svg(content)
        self.assertAlmostEqual(result["canvas"]["width"], 96)
        self.assertEqual(len(result["layers"]["objects"]), 3)
        rect, text = result["layers"]["objects"][1:]
        self.assertEqual(rect["fill"].lower(), "#222222")
        self.assertEqual(text["fontFamily"], "Arial")
        self.assertAlmostEqual(abs(text["angle"]), 90)
        self.assertAlmostEqual(text["fontSize"] * text["scaleX"], 9.6)
        self.assertAlmostEqual(rect["width"] * rect["scaleX"], 19.2)
        self.assertEqual(result["warnings"], [])

    def test_svg_retains_small_scales_and_normalizes_text_stroke(self):
        result = importer.convert_svg(b'''<svg xmlns="http://www.w3.org/2000/svg"
            width="100" height="100" viewBox="0 0 1000000 1000000">
            <rect width="800000" height="900000"/>
            <text x="10000" y="500000" font-size="200000" stroke="#000" stroke-width="500">A</text>
            </svg>''')
        rect, text = result["layers"]["objects"][1:]
        self.assertAlmostEqual(rect["width"] * rect["scaleX"], 80)
        self.assertAlmostEqual(text["strokeWidth"] * text["scaleY"], .05)
        self.assertAlmostEqual(text["fontSize"] * text["scaleY"], 20)

    def test_svg_rejects_entities_excess_layers_and_blocks_external_resources(self):
        with self.assertRaisesRegex(ValueError, "实体"):
            importer.convert_svg(b'<!DOCTYPE svg [<!ENTITY x "x">]><svg/>')
        with self.assertRaisesRegex(ValueError, "200"):
            importer.convert_svg(b'<svg width="10" height="10">' + b'<rect width="1" height="1"/>' * 201 + b'</svg>')
        from backend.templates.svg_import import prepare_svg
        svg, _, _, warnings, skipped = prepare_svg(b'''<svg width="10" height="10">
            <image href="http://127.0.0.1/private.png"/>
            <rect width="10" height="10" style="fill:url(https://example.com/fill)"/>
            </svg>''')
        self.assertNotIn('http', svg)
        self.assertEqual(skipped, 1)
        self.assertEqual(len(warnings), 2)

    def test_parser_uses_512_mb_allocation_budget(self):
        class StopAfterOpen(Exception):
            pass

        with patch.object(Path, "read_bytes", return_value=header()), patch.object(
            PSDImage, "open", side_effect=StopAfterOpen
        ) as open_psd:
            with self.assertRaises(StopAfterOpen):
                importer.parse_psd(Path("test.psd"))
        self.assertEqual(open_psd.call_args.kwargs["max_alloc_bytes"], 512 * 1024 * 1024)

    def test_rgb_cmyk_and_gray_text_colors(self):
        self.assertEqual(importer._color((1,0,1,1,0)),"rgba(255,0,0,1)")
        self.assertEqual(importer._color((1,1)),"rgba(255,255,255,1)")
        self.assertEqual(importer._color((0.5,0,1,0)),"rgba(0,255,0,0.5)")

    def test_rejects_invalid_header_psb_and_oversized_canvas(self):
        for value in (b"", b"not a psd", header(version=2), header(width=4000000)):
            with self.assertRaises(ValueError):
                importer.validate_header(value)

    def test_real_pixel_psd_converts_and_keeps_stable_ids(self):
        content = pixel_psd()
        first = importer.convert_psd(content)
        second = importer.convert_psd(content)
        self.assertEqual(first, second)
        objects = first["layers"]["objects"]
        self.assertEqual(objects[0]["id"], "workarea")
        self.assertEqual(objects[1]["name"], "red")
        self.assertTrue(objects[1]["src"].startswith("data:image/png;base64,"))
        self.assertEqual(first["summary"]["image_layers"], 1)
        self.assertEqual(first["summary"]["skipped_layers"], 1)
        included = importer.convert_psd(content, True)
        self.assertEqual(len(included["layers"]["objects"]), 3)
        self.assertFalse(included["layers"]["objects"][2]["visible"])

    def test_busy_request_is_rejected_and_timeout_releases_slot(self):
        importer._IMPORT_SLOT.acquire()
        try:
            with self.assertRaises(importer.ImportBusyError):
                importer.convert_psd(header())
        finally:
            importer._IMPORT_SLOT.release()
        with patch.object(importer.subprocess, "run", side_effect=subprocess.TimeoutExpired("psd",60)):
            with self.assertRaises(TimeoutError):
                importer.convert_psd(header())
        self.assertTrue(importer._IMPORT_SLOT.acquire(blocking=False))
        importer._IMPORT_SLOT.release()

    def test_rotated_editable_text_styles(self):
        style = SimpleNamespace(font_name="Test-Regular", font_size=100, fill_color=(1,1,0,0),
                                fill_flag=True, faux_bold=False,faux_italic=False,underline=False,
                                strikethrough=False,tracking=50,auto_leading=True,leading=0,
                                horizontal_scale=1,vertical_scale=1,stroke_flag=False,baseline_shift=0)
        paragraph = [SimpleNamespace(text="Hi\rthere", style=style)]
        class Paragraph(list):
            pass
        paragraph = Paragraph(paragraph)
        paragraph.style = SimpleNamespace(justification=2,auto_leading=1.2)
        layer = SimpleNamespace(text="Hi\rthere", typesetting=[paragraph],name="rotated",
                                bbox=(10,20,30,120),transform=(0,1,-1,0,0,0))
        warnings=[]
        result=importer.text_object(layer,{"id":"test"},0.32,warnings)
        self.assertEqual(result["type"],"IText")
        self.assertEqual(result["text"],"Hi\nthere")
        self.assertAlmostEqual(result["angle"],90)
        self.assertEqual(result["fontSize"],32)
        self.assertAlmostEqual(result["width"],32)
        self.assertEqual(result["styles"]["1"]["0"]["charSpacing"],50)
        self.assertEqual(result["fill"],"rgba(255,0,0,1)")

    def test_faux_bold_does_not_force_browser_bold(self):
        style = SimpleNamespace(font_name="FeelingTogetherPersonalUse", font_size=20,
                                fill_color=(1, 0, 0, 0), fill_flag=True, faux_bold=True,
                                faux_italic=False, underline=False, strikethrough=False,
                                tracking=0, auto_leading=True, leading=0, horizontal_scale=1,
                                vertical_scale=1, stroke_flag=False, baseline_shift=0)
        paragraph = [SimpleNamespace(text="Hello", style=style)]
        paragraph = type("Paragraph", (list,), {})(paragraph)
        paragraph.style = SimpleNamespace(justification=0, auto_leading=1.2)
        layer = SimpleNamespace(text="Hello", typesetting=[paragraph], name="script",
                                bbox=(0, 0, 100, 30), transform=(1, 0, 0, 1, 0, 0))
        warnings = []
        result = importer.text_object(layer, {"id": "test"}, 1, warnings)
        self.assertEqual(result["fontWeight"], "normal")
        self.assertTrue(any(item["code"] == "TEXT_FAUX_BOLD_NOT_APPLIED" for item in warnings))

    def test_font_matching_is_read_only_and_missing_is_reported(self):
        obj={"type":"IText","fontFamily":"Test-Regular","styles":{"0":{"0":{"fontFamily":"Missing"}}}}
        data={"layers":{"objects":[obj]},"warnings":[]}
        fonts=[{"enabled":True,"post_script_name":"Test-Regular","font_family":"Test",
                "file_path":"https://example.com/test.otf"}]
        result=importer.match_fonts(data,fonts)
        self.assertEqual(obj["fontUrl"],"https://example.com/test.otf")
        self.assertEqual(obj["fontFamily"],"Test")
        self.assertNotIn("fontUrl",obj["styles"]["0"]["0"])
        self.assertEqual(result["warnings"][0]["code"],"FONT_NOT_RESOLVED")


class PsdImportRouteTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        self.catalog=Mock()
        self.catalog.list_fonts.return_value={"items":[]}
        self.context=SimpleNamespace(template_import_service=Mock(), catalog_repository=self.catalog)
        self.context_patch=patch.dict(sys.modules,{"backend.context":self.context})
        self.context_patch.start()
        self.addCleanup(self.context_patch.stop)
        path=Path(__file__).resolve().parents[1]/"backend/api/routes/template_imports.py"
        spec=importlib.util.spec_from_file_location("test_psd_import_routes",path)
        self.routes=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.routes)
        app=FastAPI()
        app.include_router(self.routes.router,prefix="/api/v1")
        self.client=TestClient(app)

    def post(self,name="test.psd",content=b"invalid",**data):
        return self.client.post("/api/v1/template-imports/psd",files={"file":(name,content)},data=data)

    def test_extension_empty_and_oversize_validation(self):
        self.assertEqual(self.post(name="test.png").status_code,400)
        self.assertEqual(self.post(content=b"").status_code,422)
        with patch.object(self.routes,"MAX_PSD_BYTES",3):
            self.assertEqual(self.post(content=b"1234").status_code,413)
        self.catalog.list_fonts.assert_not_called()

    def test_response_uses_current_layers_and_passes_hidden_flag(self):
        output={"layers":{"objects":[{"id":"workarea","type":"Rect"}]},"warnings":[]}
        with patch.object(self.routes,"convert_psd",return_value=output) as convert:
            result=self.post(content=b"fixture",include_hidden="true")
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()["success"])
        self.assertEqual(result.json()["data"]["layers"],output["layers"])
        convert.assert_called_once_with(b"fixture",True)

    def test_svg_uses_same_endpoint_without_hidden_argument(self):
        output={"layers":{"objects":[{"id":"workarea","type":"Rect"}]},"warnings":[]}
        with patch.object(self.routes,"convert_svg",return_value=output) as convert:
            result=self.post(name="fixture.svg",content=b"fixture")
        self.assertEqual(result.status_code,200,result.text)
        convert.assert_called_once_with(b"fixture")

    def test_busy_and_timeout_response(self):
        for error,code in ((importer.ImportBusyError("busy"),429),(TimeoutError("timeout"),408)):
            with patch.object(self.routes,"convert_psd",side_effect=error):
                self.assertEqual(self.post().status_code,code)


if __name__ == "__main__":
    unittest.main()
