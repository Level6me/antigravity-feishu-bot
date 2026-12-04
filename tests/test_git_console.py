"""Unit tests for `/git` interactive console, Git manager safety, and AI synergy actions."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


class TestGitConsoleAndSynergy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo_dir = os.path.join(self.tmp.name, "demo_repo")
        os.makedirs(self.repo_dir, exist_ok=True)
        env = os.environ.copy()
        env["GIT_AUTHOR_NAME"] = "Test User"
        env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        env["GIT_COMMITTER_NAME"] = "Test User"
        env["GIT_COMMITTER_EMAIL"] = "test@example.com"
        self.git_env = env

        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo_dir, check=True, capture_output=True)
        with open(os.path.join(self.repo_dir, "README.md"), "w", encoding="utf-8") as f:
            f.write("# Demo\n")
        subprocess.run(["git", "add", "-A"], cwd=self.repo_dir, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "chore: init repo"], cwd=self.repo_dir, env=env, check=True, capture_output=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_git_manager_redaction_branch_validation_and_ops(self) -> None:
        from utils import git_manager

        # 1. Credential & token masking
        raw = "fatal: https://user:ghp_1234567890abcdef123456@github.com/org/repo.git failed with ghp_abcdef1234567890abcd"
        clean = git_manager.redact_git_output(raw)
        self.assertNotIn("ghp_1234567890abcdef123456", clean)
        self.assertNotIn("ghp_abcdef1234567890abcd", clean)
        self.assertIn("https://***@github.com", clean)

        # 2. Branch name validation prevents flag injection
        self.assertTrue(git_manager.is_valid_branch_name("feat/git-console"))
        self.assertFalse(git_manager.is_valid_branch_name("--force"))
        self.assertFalse(git_manager.is_valid_branch_name("a..b"))

        # 3. Dirty status snapshot, commit, branch creation, commit log & detail
        with open(os.path.join(self.repo_dir, "README.md"), "a", encoding="utf-8") as f:
            f.write("line 2\n")
        with open(os.path.join(self.repo_dir, "new_file.txt"), "w", encoding="utf-8") as f:
            f.write("hello\n")

        snap = git_manager.get_git_status_snapshot(self.repo_dir)
        self.assertTrue(snap["is_repo"])
        self.assertEqual(snap["branch"], "main")
        self.assertEqual(len(snap["unstaged"]), 1)
        self.assertEqual(len(snap["untracked"]), 1)

        diff_txt = git_manager.get_git_diff_preview(self.repo_dir)
        self.assertIn("README.md", diff_txt)

        with patch.dict(os.environ, self.git_env):
            ok, msg = git_manager.git_commit_all(self.repo_dir, "feat: add new_file")
        self.assertTrue(ok, msg)

        commits = git_manager.list_git_commits(self.repo_dir, limit=10)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[0]["subject"], "feat: add new_file")
        det = git_manager.get_commit_detail(self.repo_dir, commits[0]["short_hash"])
        self.assertIn("new_file.txt", det)

        ok_br, _ = git_manager.git_checkout_branch(self.repo_dir, "feat/demo", create=True)
        self.assertTrue(ok_br)
        branches = git_manager.list_git_branches(self.repo_dir)
        self.assertEqual(branches[0]["name"], "feat/demo")
        self.assertTrue(branches[0]["current"])

    def test_git_card_builder_and_slash_command_and_ai_synergy(self) -> None:
        import app_state
        import commands
        from card_builder import CardBuilder
        from handlers import git_actions
        from utils import git_manager

        # Make working tree dirty so AI synergy & inline commit form render
        with open(os.path.join(self.repo_dir, "README.md"), "a", encoding="utf-8") as f:
            f.write("dirty line\n")

        snap = git_manager.get_git_status_snapshot(self.repo_dir)
        card = CardBuilder.build_git_panel_card(snap, active_tab="status", can_write=True, is_admin_user=True)
        self.assertEqual(card.get("schema"), "2.0")
        self.assertTrue(card["config"]["update_multi"])
        body_els = card["body"]["elements"]
        self.assertTrue(any(el.get("tag") == "collapsible_panel" for el in body_els))
        card_json = json.dumps(card, ensure_ascii=False)
        self.assertIn("git_ai_commit", card_json)
        self.assertIn("git_ai_review", card_json)
        self.assertIn("git_commit_submit", card_json)
        self.assertIn('"_card_schema": "2.0"', card_json)

        # Conflict snapshot renders AI conflict resolution button
        snap_conf = dict(snap)
        snap_conf["conflicts"] = ["README.md"]
        card_conf = CardBuilder.build_git_panel_card(snap_conf, active_tab="status", can_write=True, is_admin_user=True)
        self.assertEqual(card_conf.get("schema"), "2.0")
        self.assertIn("git_ai_resolve_conflict", json.dumps(card_conf, ensure_ascii=False))

        # Branches & log tabs render Card 2.0 with full-width expanded commit detail
        branches = git_manager.list_git_branches(self.repo_dir)
        card_br = CardBuilder.build_git_panel_card(
            snap, active_tab="branches", branches=branches, can_write=True, is_admin_user=True
        )
        self.assertEqual(card_br.get("schema"), "2.0")
        self.assertIn("git_create_branch_submit", json.dumps(card_br, ensure_ascii=False))

        commits = git_manager.list_git_commits(self.repo_dir, limit=10)
        sh0 = commits[0]["short_hash"]
        card_log = CardBuilder.build_git_panel_card(
            snap,
            active_tab="log",
            commits=commits,
            expanded_commit=sh0,
            commit_detail_text="README.md | 1 +",
            can_write=True,
        )
        self.assertEqual(card_log.get("schema"), "2.0")
        # Expanded commit detail must be a full-width top-level markdown block (not nested inside column_set)
        self.assertTrue(
            any(
                el.get("tag") == "markdown" and "README.md | 1 +" in str(el.get("content", ""))
                for el in card_log["body"]["elements"]
            )
        )

        # Test `/git` slash command sends interactive card
        sent_cards = []
        session_data = {"project": self.repo_dir}

        async def _run_cmd():
            with patch("commands.is_admin", return_value=True), \
                 patch("handlers.git_actions.is_admin", return_value=True), \
                 patch("commands.send_interactive_card_sdk", side_effect=lambda mid, c: sent_cards.append(c)):
                handled, _ = await commands.handle_slash_command("/git", "m1", "oc_git_test", session_data, {}, {}, None)
                self.assertTrue(handled)
                self.assertEqual(len(sent_cards), 1)
                self.assertIn("Git 控制台", sent_cards[0]["header"]["title"]["content"])

            # Test AI synergy callback schedules `_handle_message_async_internal`
            prev_loop = app_state.main_loop
            app_state.main_loop = asyncio.get_running_loop()
            scheduled = []
            try:
                with patch("handlers.git_actions.is_admin", return_value=True), \
                     patch("app_state.schedule_bg_coro", side_effect=lambda fn, **kw: scheduled.append((fn, kw))):
                    resp = git_actions.handle_git_card_action(
                        {"action": "git_ai_review"}, "oc_git_test", "om_git_card", operator_open_id="ou_1"
                    )
                    self.assertIsNotNone(resp)
                    self.assertIn("审查", resp.toast.content)
                    self.assertEqual(len(scheduled), 1)
                    self.assertEqual(scheduled[0][1]["label"], "GitAISynergy:ai_review")
            finally:
                app_state.main_loop = prev_loop

        asyncio.run(_run_cmd())


if __name__ == "__main__":
    unittest.main()
