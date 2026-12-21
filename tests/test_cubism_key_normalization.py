# -*- coding: utf-8 -*-
"""模型级 Cubism 动作/表情键归一化回归。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from video_source import PuppetSource


class CubismKeyNormalizationTest(unittest.TestCase):
    def test_soyo_prefixed_ids_map_to_model_bare_keys(self):
        keys = frozenset(("smile03", "nf01"))
        self.assertEqual(PuppetSource._normalize_cubism_key("soyo/smile03", keys),
                         "smile03")
        self.assertEqual(PuppetSource._normalize_cubism_key("soyo/nf01", keys),
                         "nf01")

    def test_existing_character_prefix_is_preserved(self):
        keys = frozenset(("anon/nf01", "tomori/nf01"))
        self.assertEqual(PuppetSource._normalize_cubism_key("anon/nf01", keys),
                         "anon/nf01")
        self.assertEqual(PuppetSource._normalize_cubism_key("tomori/nf01", keys),
                         "tomori/nf01")

    def test_unknown_key_is_passed_through(self):
        self.assertEqual(PuppetSource._normalize_cubism_key(
            "soyo/not_in_model", frozenset(("smile03",))), "soyo/not_in_model")

    def test_set_preset_uses_model_keys_for_both_fields(self):
        source = PuppetSource.__new__(PuppetSource)
        source._l2d_motion_keys = frozenset(("smile03", "anon/nf01"))
        source._l2d_expression_keys = frozenset(("happy",))
        source.set_preset("soyo/smile03", "soyo/happy")
        self.assertEqual(source._motion_id, "smile03")
        self.assertEqual(source._expression_id, "happy")
        source.set_preset("anon/nf01", "unknown/expression")
        self.assertEqual(source._motion_id, "anon/nf01")
        self.assertEqual(source._expression_id, "unknown/expression")

    def test_reads_flat_and_file_references_key_shapes(self):
        model = {
            "motions": {"nf01": [{"file": "nf01.mtn"}]},
            "expressions": [{"Name": "smile03"}],
            "FileReferences": {
                "Motions": [{"Name": "anon/nf01", "File": "nf01.motion3.json"}],
                "Expressions": [{"Name": "anon/smile03", "File": "smile.exp3.json"}],
            },
        }
        self.assertEqual(PuppetSource._cubism_keys(model, "motions"),
                         frozenset(("nf01", "anon/nf01")))
        self.assertEqual(PuppetSource._cubism_keys(model, "expressions"),
                         frozenset(("smile03", "anon/smile03")))


if __name__ == "__main__":
    unittest.main()
