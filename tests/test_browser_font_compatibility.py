import base64
import importlib.util
from pathlib import Path
import struct
import unittest


SPEC = importlib.util.spec_from_file_location(
    'font_compat_runtime', Path(__file__).resolve().parents[1]/'image-map-headless-renderer/python/render.py',
)
RUNTIME = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNTIME)


def sample_font(platform=3, fmt=4, language=1):
    sub = (struct.pack('>HHH', fmt, 6, language) if fmt == 4
           else struct.pack('>HHII', fmt, 0, 12, language))
    cmap = struct.pack('>HHHHI', 0, 1, platform, 1, 12) + sub
    return (struct.pack('>IHHHH', 0x10000, 2, 0, 0, 0)
            + struct.pack('>4sIII', b'head', 0, 44, 12)
            + struct.pack('>4sIII', b'cmap', 0, 56, len(cmap))
            + bytes(12) + cmap)


class BrowserFontCompatibilityTests(unittest.TestCase):
    def test_normalizes_unicode_language_and_updates_checksums(self):
        for platform in (0, 3):
            for fmt in (4, 12):
                original = sample_font(platform, fmt)
                repaired = RUNTIME.normalize_browser_font(original)
                self.assertNotEqual(original, repaired)
                language_offset = 68 + (4 if fmt == 4 else 8)
                size = 2 if fmt == 4 else 4
                self.assertEqual(repaired[language_offset:language_offset + size], bytes(size))
                padded = repaired + bytes(-len(repaired) % 4)
                self.assertEqual(sum(struct.unpack(f'>{len(padded)//4}I', padded)) & 0xffffffff, 0xb1b0afba)
                self.assertEqual(RUNTIME.normalize_browser_font(repaired), repaired)
                allowed = set(range(16, 20)) | set(range(32, 36)) | set(range(52, 56)) | set(range(language_offset, language_offset + size))
                self.assertTrue(all(a == b or index in allowed for index, (a, b) in enumerate(zip(original, repaired))))

    def test_valid_fonts_mac_language_and_other_formats_stay_unchanged(self):
        for original in (sample_font(language=0), sample_font(platform=1), b'wOF2other-data', b'', sample_font()[:20]):
            self.assertIs(RUNTIME.normalize_browser_font(original), original)

    def test_embedding_also_repairs_fonts_in_character_styles(self):
        content = sample_font()
        class Loader:
            def load(self, *_args, **_kwargs):
                return content, 'font/ttf'
        style = {'fontFamily': 'Bell MT', 'fontUrl': 'https://example.test/BELL.TTF'}
        document = {'objects': [{'type': 'IText', 'styles': {'0': {'0': style}}}]}
        RUNTIME.embed_resources(document, Path.cwd(), resource_loader=Loader())
        self.assertEqual(style['fontUrl'], 'https://example.test/BELL.TTF')
        self.assertEqual(base64.b64decode(style['fontDataUrl'].split(',')[1]), RUNTIME.normalize_browser_font(content))


if __name__ == '__main__':
    unittest.main()
