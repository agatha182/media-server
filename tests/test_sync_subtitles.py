#!/usr/bin/env python3
"""
Unit and regression tests for sync_subtitles.py.
"""

import os
import sys
import unittest

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sync_subtitles import (
    align_subtitles,
    estimate_coarse_offset,
    is_credit,
    is_onscreen_text,
    is_sdh_only,
    ms_to_srt,
    parse_srt,
    to_ms,
    write_srt,
)


class TestSubtitleHelpers(unittest.TestCase):
    def test_ms_conversions(self):
        self.assertEqual(to_ms("00:00:00,000"), 0)
        self.assertEqual(to_ms("00:01:02,345"), 62345)
        self.assertEqual(to_ms("01:23:45,678"), 5025678)

        self.assertEqual(ms_to_srt(0), "00:00:00,000")
        self.assertEqual(ms_to_srt(62345), "00:01:02,345")
        self.assertEqual(ms_to_srt(5025678), "01:23:45,678")

    def test_is_sdh_only(self):
        self.assertTrue(is_sdh_only("[crowd clamoring]"))
        self.assertTrue(is_sdh_only("♪ tense music plays ♪"))
        self.assertTrue(is_sdh_only("(screaming in distance)"))
        self.assertTrue(is_sdh_only("[in Spanish]"))
        self.assertFalse(is_sdh_only("Hello!"))
        self.assertFalse(is_sdh_only("-Stay still. [tenant screams]"))
        self.assertFalse(is_sdh_only("[Hen] All right."))

    def test_cue_classification(self):
        self.assertTrue(is_onscreen_text("TRÊS DIAS ANTES"))
        self.assertTrue(is_onscreen_text("30 HORAS ANTES"))
        self.assertTrue(is_onscreen_text("DESCONECTADO"))
        self.assertTrue(is_onscreen_text("PERIGO NÃO ENTRE"))
        self.assertFalse(is_onscreen_text("O que está acontecendo?"))
        self.assertFalse(is_onscreen_text("- Sim, senhor."))

        self.assertTrue(is_credit("Legenda: Airton Oliveira"))
        self.assertTrue(is_credit("ADAPTAÇÃO REVISÃO SINCRONIA: E-MAIL loschulosteam@gmail.com"))
        self.assertFalse(is_credit("Bombeiros, protejam-se no caminhão."))


class TestSyntheticAlignment(unittest.TestCase):
    def test_exact_1_to_1(self):
        pt = [
            {"index": 1, "start": "00:00:05,000", "end": "00:00:08,000", "text": "Olá mundo!"},
            {"index": 2, "start": "00:00:10,000", "end": "00:00:12,000", "text": "Tudo bem?"},
        ]
        en = [
            {"index": 1, "start": "00:00:05,200", "end": "00:00:08,100", "text": "Hello world!"},
            {"index": 2, "start": "00:00:10,150", "end": "00:00:12,050", "text": "How are you?"},
        ]
        aligned, report = align_subtitles(pt, en)
        self.assertEqual(aligned[0]["start"], "00:00:05,200")
        self.assertEqual(aligned[0]["end"], "00:00:08,100")
        self.assertEqual(aligned[1]["start"], "00:00:10,150")
        self.assertEqual(aligned[1]["end"], "00:00:12,050")

    def test_merged_cue_1_to_2(self):
        # PT has 1 merged line for 2 EN cues
        pt = [
            {
                "index": 1,
                "start": "00:02:31,000",
                "end": "00:02:35,000",
                "text": "- O desemprego cai bem em você.\n- São férias remuneradas.",
            }
        ]
        en = [
            {"index": 1, "start": "00:02:31,276", "end": "00:02:33,612", "text": "-Unemployment looks good on you.\n-Hey, not unemployed,"},
            {"index": 2, "start": "00:02:33,695", "end": "00:02:35,447", "text": "paid personal leave for now."},
        ]
        aligned, report = align_subtitles(pt, en)
        # Should span from start of first EN cue to end of second EN cue!
        self.assertEqual(aligned[0]["start"], "00:02:31,276")
        self.assertEqual(aligned[0]["end"], "00:02:35,447")

    def test_split_cue_2_to_1(self):
        # PT split 1 EN line into 2 cues
        pt = [
            {"index": 1, "start": "00:04:08,000", "end": "00:04:11,000", "text": "Você desce comigo"},
            {"index": 2, "start": "00:04:11,100", "end": "00:04:13,000", "text": "e te dou um balão."},
        ]
        en = [
            {
                "index": 1,
                "start": "00:04:09,541",
                "end": "00:04:13,462",
                "text": "You come down with me, and I'll get you a nice new balloon.",
            }
        ]
        aligned, report = align_subtitles(pt, en)
        self.assertEqual(aligned[0]["start"], "00:04:09,541")
        self.assertEqual(aligned[1]["end"], "00:04:13,462")
        self.assertTrue(to_ms(aligned[0]["end"]) <= to_ms(aligned[1]["start"]))
        self.assertGreaterEqual(to_ms(aligned[0]["end"]) - to_ms(aligned[0]["start"]), 800)
        self.assertGreaterEqual(to_ms(aligned[1]["end"]) - to_ms(aligned[1]["start"]), 800)

    def test_coarse_offset_detection(self):
        # Reference is shifted by +2500ms
        pt = [
            {"index": 1, "start": "00:01:00,000", "end": "00:01:03,000", "text": "Linha um"},
            {"index": 2, "start": "00:01:05,000", "end": "00:01:08,000", "text": "Linha dois"},
            {"index": 3, "start": "00:01:12,000", "end": "00:01:15,000", "text": "Linha três"},
        ]
        en = [
            {"index": 1, "start": "00:01:02,500", "end": "00:01:05,500", "text": "Line one"},
            {"index": 2, "start": "00:01:07,500", "end": "00:01:10,500", "text": "Line two"},
            {"index": 3, "start": "00:01:14,500", "end": "00:01:17,500", "text": "Line three"},
        ]
        offset, slope = estimate_coarse_offset(pt, en)
        self.assertAlmostEqual(offset, 2500, delta=100)
        self.assertAlmostEqual(slope, 1.0, delta=0.01)

        aligned, report = align_subtitles(pt, en)
        self.assertEqual(aligned[0]["start"], "00:01:02,500")
        self.assertEqual(aligned[1]["start"], "00:01:07,500")
        self.assertEqual(aligned[2]["start"], "00:01:14,500")

    def test_onscreen_text_not_snapped_to_dialogue(self):
        pt = [
            {"index": 1, "start": "00:01:00,000", "end": "00:01:02,000", "text": "Olá."},
            {"index": 2, "start": "00:01:07,000", "end": "00:01:09,000", "text": "TRÊS DIAS ANTES"},
            {"index": 3, "start": "00:01:15,000", "end": "00:01:18,000", "text": "Como vai?"},
        ]
        en = [
            {"index": 1, "start": "00:01:00,500", "end": "00:01:02,500", "text": "Hello."},
            {"index": 2, "start": "00:01:15,500", "end": "00:01:18,500", "text": "How is it going?"},
        ]
        aligned, report = align_subtitles(pt, en)
        # Cue 2 is on-screen text; it should not be snapped to Cue 1 or Cue 3 dialogue
        # It should be locally shifted by +500ms
        self.assertEqual(aligned[0]["start"], "00:01:00,500")
        self.assertEqual(aligned[1]["text"], "TRÊS DIAS ANTES")
        self.assertEqual(aligned[1]["start"], "00:01:07,500")
        self.assertEqual(aligned[1]["end"], "00:01:09,500")
        self.assertEqual(aligned[2]["start"], "00:01:15,500")


class TestRealSubtitlesRegression(unittest.TestCase):
    def setUp(self):
        self.scratch = "/home/agatha/.gemini/antigravity-ide/brain/d0adecf3-01d4-4b20-bcfc-adb09ca3e7df/scratch"

    def test_e16_bak_regression(self):
        e16_bak = "media/series/9-1-1/Season 9/9-1-1.S09E16.1080p.x265-ELiTE.pt-BR.srt.bak"
        e16_ref = os.path.join(self.scratch, "e16_internal.srt")
        if not (os.path.exists(e16_bak) and os.path.exists(e16_ref)):
            self.skipTest("E16 test files not present")

        pt = parse_srt(e16_bak)
        en = parse_srt(e16_ref)
        aligned, report = align_subtitles(pt, en)

        # Verify no 500ms squashed cues caused by alignment
        squashed = [p for p in aligned if to_ms(p["end"]) - to_ms(p["start"]) <= 500]
        self.assertEqual(len(squashed), 0, f"Found {len(squashed)} cues squashed to <=500ms")

        # Verify merged cue 43 (- O desemprego cai bem em você...)
        cue_43 = next((p for p in aligned if p["index"] == 43), None)
        self.assertIsNotNone(cue_43)
        self.assertEqual(cue_43["start"], "00:02:31,276")
        self.assertEqual(cue_43["end"], "00:02:35,447")

        # Verify merged cue 89 (- Para trás. Você também senhora...)
        cue_89 = next((p for p in aligned if p["index"] == 89), None)
        self.assertIsNotNone(cue_89)
        self.assertEqual(cue_89["start"], "00:04:38,236")
        self.assertEqual(cue_89["end"], "00:04:40,614")

    def test_e18_bak_regression(self):
        e18_bak = "media/series/9-1-1/Season 9/9-1-1.S09E18.1080p.x265-ELiTE.pt-BR.srt.bak"
        e18_ref = os.path.join(self.scratch, "e18_internal.srt")
        if not (os.path.exists(e18_bak) and os.path.exists(e18_ref)):
            self.skipTest("E18 test files not present")

        pt = parse_srt(e18_bak)
        en = parse_srt(e18_ref)
        aligned, report = align_subtitles(pt, en)

        # Verify no 500ms squashed cues caused by alignment
        squashed = [p for p in aligned if to_ms(p["end"]) - to_ms(p["start"]) <= 500]
        self.assertEqual(len(squashed), 0, f"Found {len(squashed)} cues squashed to <=500ms")


if __name__ == "__main__":
    unittest.main()
