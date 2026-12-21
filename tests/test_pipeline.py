from __future__ import annotations

import datetime
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fibber.main import (
    approve_puzzle,
    fallback_puzzle,
    format_puzzle_preview_markdown,
    prune_archive,
    run_pipeline,
)
from fibber.validate import assert_valid_puzzle


class TestPipeline(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.pending_path = os.path.join(self.test_dir, "pending", "today.json")
        self.public_path = os.path.join(self.test_dir, "public", "today.json")
        self.root_path = os.path.join(self.test_dir, "today.json")
        self.archive_dir = os.path.join(self.test_dir, "archive")
        self.backlog_dir = os.path.join(self.test_dir, "backlog")
        self.used_file = os.path.join(self.test_dir, "used.json")

        os.makedirs(self.backlog_dir, exist_ok=True)

        # Seed sample backlog puzzle
        self.sample_backlog = {
            "date": "2026-01-01",
            "rounds": [
                [
                    {"t": "Town elects stray cat as honorary mayor for two decades", "real": True, "s": "Talkeetna, Alaska."},
                    {"t": "Library rents out retired librarians as search engines", "real": False, "s": "Invented for this puzzle."},
                    {"t": "A penguin receives military knighthood and promotion", "real": True, "s": "Edinburgh Zoo, Scotland."},
                    {"t": "Quebec maple syrup reserve loses millions in heist", "real": True, "s": "Quebec, Canada."},
                ],
                [
                    {"t": "Residents dance uncontrollably in street during epidemic", "real": True, "s": "Strasbourg, 1518."},
                    {"t": "Town fines residents who do not wave at snowplows", "real": False, "s": "Invented for this puzzle."},
                    {"t": "Laughter epidemic forces region schools to close down", "real": True, "s": "Tanzania, 1962."},
                    {"t": "Soldiers fight emus with machine guns and lose war", "real": True, "s": "Western Australia, 1932."},
                ],
                [
                    {"t": "Driver throws live alligator through fast food window", "real": True, "s": "Lake City, Florida, 2016."},
                    {"t": "Railway offers free tickets for bringing sourdough", "real": False, "s": "Invented for this puzzle."},
                    {"t": "Town elects Great Pyrenees dog as mayor repeatedly", "real": True, "s": "Cormorant, Minnesota."},
                    {"t": "Massive sewer fatberg gets displayed in city museum", "real": True, "s": "London, 2017."},
                ],
            ],
        }
        with open(os.path.join(self.backlog_dir, "puzzle_01.json"), "w", encoding="utf-8") as f:
            json.dump(self.sample_backlog, f)

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_dry_run_pipeline_end_to_end(self):
        target_date = "2026-11-08"
        puzzle = run_pipeline(
            date_str=target_date,
            dry_run=True,
            pending_path=self.pending_path,
            archive_dir=self.archive_dir,
            used_file=self.used_file,
        )

        # 1. Output structure check
        self.assertEqual(puzzle["date"], target_date)
        self.assertEqual(len(puzzle["rounds"]), 3)

        for round_items in puzzle["rounds"]:
            self.assertEqual(len(round_items), 4)
            fake_count = sum(1 for item in round_items if not item["real"])
            self.assertEqual(fake_count, 1)
            for item in round_items:
                self.assertLessEqual(len(item["t"]), 110)
                self.assertTrue(item["t"].strip())
                self.assertTrue(item["s"].strip())
                if not item["real"]:
                    self.assertEqual(item["s"], "Invented for this puzzle.")

        # 2. File written checks
        self.assertTrue(os.path.exists(self.pending_path))
        with open(self.pending_path, "r", encoding="utf-8") as f:
            saved_pending = json.load(f)
        assert_valid_puzzle(saved_pending)

        archive_path = os.path.join(self.archive_dir, f"{target_date}.json")
        self.assertTrue(os.path.exists(archive_path))

        self.assertTrue(os.path.exists(self.used_file))

    def test_approve_puzzle(self):
        # Create valid pending file
        os.makedirs(os.path.dirname(self.pending_path), exist_ok=True)
        with open(self.pending_path, "w", encoding="utf-8") as f:
            json.dump(self.sample_backlog, f)

        approve_puzzle(
            pending_path=self.pending_path,
            public_path=self.public_path,
            root_path=self.root_path,
        )

        self.assertTrue(os.path.exists(self.public_path))
        self.assertTrue(os.path.exists(self.root_path))
        with open(self.public_path, "r", encoding="utf-8") as f:
            pub_data = json.load(f)
        assert_valid_puzzle(pub_data)

    def test_fallback_puzzle(self):
        fallback_date = "2026-11-09"
        fallback_puzzle(
            date_str=fallback_date,
            backlog_dir=self.backlog_dir,
            public_path=self.public_path,
            root_path=self.root_path,
        )

        self.assertTrue(os.path.exists(self.public_path))
        with open(self.public_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["date"], fallback_date)
        assert_valid_puzzle(data)

    def test_fallback_rotates_through_backlog_by_date(self):
        # Seed two more backlog puzzles, distinguishable by headline
        for index in (2, 3):
            variant = json.loads(json.dumps(self.sample_backlog))
            variant["rounds"][0][0]["t"] = f"Backlog variant number {index} headline"
            variant_path = os.path.join(self.backlog_dir, f"puzzle_0{index}.json")
            with open(variant_path, "w", encoding="utf-8") as f:
                json.dump(variant, f)

        headlines = []
        for offset in range(3):
            fallback_date = (datetime.date(2026, 11, 9) + datetime.timedelta(days=offset)).isoformat()
            fallback_puzzle(
                date_str=fallback_date,
                backlog_dir=self.backlog_dir,
                public_path=self.public_path,
                root_path=self.root_path,
                pending_path=self.pending_path,
            )
            with open(self.public_path, "r", encoding="utf-8") as f:
                headlines.append(json.load(f)["rounds"][0][0]["t"])

        # Three consecutive fallback days serve three different puzzles
        self.assertEqual(len(set(headlines)), 3)

        # A rerun on the same date picks the same puzzle again
        fallback_puzzle(
            date_str="2026-11-09",
            backlog_dir=self.backlog_dir,
            public_path=self.public_path,
            root_path=self.root_path,
            pending_path=self.pending_path,
        )
        with open(self.public_path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["rounds"][0][0]["t"], headlines[0])

    def test_prune_archive(self):
        now = datetime.datetime(2026, 11, 20, 12, 0, 0, tzinfo=datetime.timezone.utc)
        os.makedirs(self.archive_dir, exist_ok=True)

        recent_file = os.path.join(self.archive_dir, "2026-11-15.json")
        old_file = os.path.join(self.archive_dir, "2026-11-01.json")  # 19 days old

        with open(recent_file, "w") as f:
            f.write("{}")
        with open(old_file, "w") as f:
            f.write("{}")

        prune_archive(self.archive_dir, keep_days=14, now=now)

        self.assertTrue(os.path.exists(recent_file))
        self.assertFalse(os.path.exists(old_file))

    def test_format_puzzle_preview_markdown(self):
        preview = format_puzzle_preview_markdown(self.sample_backlog)
        self.assertIn("Fibber Daily Puzzle Review", preview)
        self.assertIn("Round 1", preview)
        self.assertIn("Round 2", preview)
        self.assertIn("Round 3", preview)
        self.assertIn("[FAKE]", preview)
        self.assertIn("[REAL]", preview)



    def test_filter_refuses_mock_outside_dry_run_without_key(self):
        from fibber.filter import filter_and_rewrite_stories
        env = {k: "" for k in (
            "AI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY", "META_API_KEY", "GROQ_API_KEY",
        )}
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaises(RuntimeError):
                filter_and_rewrite_stories([], dry_run=False)

    def test_filter_ai_failure_raises_instead_of_mock(self):
        from fibber import filter as filter_module
        with patch.object(
            filter_module, "call_anthropic_filter",
            side_effect=RuntimeError("model_not_found"),
        ):
            with self.assertRaises(RuntimeError):
                filter_module.filter_and_rewrite_stories(
                    [], dry_run=False, api_key="test-key"
                )

    def _candidate(self, title):
        from fibber.collect import CandidateStory
        return CandidateStory(
            title=title,
            url="https://example.com/story",
            source="Test Feed",
            published_at="2026-12-20",
            summary="",
        )

    def test_post_filter_guard_rejects_off_candidate_story(self):
        from fibber.filter import assert_stories_grounded
        candidates = [
            self._candidate("Town council debates naming new bridge after local goose"),
            self._candidate("Baker wins award for croissant shaped like a tractor"),
        ]
        # A famous story recalled from memory, never collected as a candidate
        stories = [{
            "t": "Ducks in Osaka use a pedestrian crossing to reach a pond",
            "real": True,
            "s": "Osaka, Japan. Widely reported.",
            "original_title": "Osaka ducks use crosswalk to reach pond",
        }]
        with self.assertRaises(RuntimeError):
            assert_stories_grounded(stories, candidates, used_history=[])

    def test_post_filter_guard_rejects_missing_original_title(self):
        from fibber.filter import assert_stories_grounded
        candidates = [self._candidate("Baker wins award for croissant shaped like a tractor")]
        stories = [{
            "t": "Baker wins award for tractor-shaped croissant",
            "real": True,
            "s": "Somewhere, 2026.",
        }]
        with self.assertRaises(RuntimeError):
            assert_stories_grounded(stories, candidates, used_history=[])

    def test_post_filter_guard_rejects_repeat_of_used_headline(self):
        from fibber.filter import assert_stories_grounded
        candidates = [
            self._candidate("Man paddles down river in boat made from giant pumpkins"),
        ]
        stories = [{
            "t": "Man builds fully functional rowboat out of fifty hollowed giant pumpkins",
            "real": True,
            "s": "Missouri River, 2022.",
            "original_title": "Man paddles down river in boat made from giant pumpkins",
        }]
        used_history = [{
            "t": "Man builds fully functional rowboat out of fifty hollowed giant pumpkins",
        }]
        with self.assertRaises(RuntimeError):
            assert_stories_grounded(stories, candidates, used_history=used_history)

    def test_post_filter_guard_accepts_grounded_fresh_story(self):
        from fibber.filter import assert_stories_grounded
        candidates = [
            self._candidate("Town council debates naming new bridge after local goose"),
        ]
        stories = [{
            "t": "Town council debates naming its new bridge after a local goose",
            "real": True,
            "s": "Somewhere, 2026.",
            "original_title": "Town council debates naming new bridge after local goose",
        }]
        used_history = [{"t": "A penguin is knighted by the Norwegian King's Guard"}]
        # Must not raise
        assert_stories_grounded(stories, candidates, used_history=used_history)

    def test_filter_ai_output_off_candidate_raises(self):
        # End-to-end through call_anthropic_filter: model returns 9
        # stories whose original_titles match no candidate.
        from fibber import filter as filter_module
        candidates = [
            self._candidate(f"Candidate story number {i} about a village fete")
            for i in range(12)
        ]
        model_output = json.dumps([
            {
                "original_title": f"Famous recalled story {i} that was never collected",
                "t": f"Recalled headline number {i} from model memory",
                "s": "Somewhere, 2020. Widely reported.",
            }
            for i in range(9)
        ])
        with patch.object(
            filter_module, "generate_completion", return_value=model_output
        ):
            with self.assertRaises(RuntimeError):
                filter_module.call_anthropic_filter(
                    candidates, api_key="test-key", used_history=[]
                )

    def test_fake_generation_failure_raises_instead_of_fixture(self):
        from fibber import generate as generate_module
        real = [{"t": f"Real story {i}", "real": True, "s": "Somewhere."} for i in range(3)]
        with patch.object(
            generate_module, "call_anthropic_generate_fake",
            side_effect=RuntimeError("model_not_found"),
        ):
            with self.assertRaises(RuntimeError):
                generate_module.generate_fake_for_round(
                    real, round_number=1, dry_run=False, api_key="test-key"
                )


if __name__ == "__main__":
    unittest.main()
