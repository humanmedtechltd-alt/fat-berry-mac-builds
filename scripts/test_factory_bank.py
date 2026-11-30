"""Support plan B-03: a factory bank must ship whole."""
import unittest
from installed_factory_presets import require_complete_bank


class FactoryBank(unittest.TestCase):
    def test_a_product_without_factory_content_records_zero(self):
        self.assertEqual(require_complete_bank([], ['Plugin.vst3/Contents/x86_64-win/Plugin.vst3']), 0)

    def test_every_authored_file_must_ship(self):
        authored = ['presets/Kits/One.vstpreset', 'presets/Kits/Two.vstpreset']
        payload = ['{commonappdata}/VST3 Presets/Fat Berry Audio/Drum Berry/One.vstpreset',
                   '{commonappdata}/VST3 Presets/Fat Berry Audio/Drum Berry/Two.vstpreset']
        self.assertEqual(require_complete_bank(authored, payload), 2)
        with self.assertRaises(ValueError):
            require_complete_bank(authored, payload[:1])


if __name__ == '__main__':
    unittest.main()
