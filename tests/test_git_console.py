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

        def _assert_no_form_in_collapsible(card_payload: dict) -> None:
            def _walk(node, in_collapsible: bool = False):
                if isinstance(node, dict):
                    tag = node.get("tag")
                    if in_collapsible and tag == "form":
                        self.fail("Feishu Card 2.0 forbids `form` nested inside `collapsible_panel` (ErrCode 200621)")
                    next_in = in_collapsible or (tag == "collapsible_panel")
                    for v in node.values():
                        _walk(v, next_in)
                elif isinstance(node, list):
                    for item in node:
                        _walk(item, in_collapsible)
            _walk(card_payload.get("body", {}))

        snap = git_manager.get_git_status_snapshot(self.repo_dir)
        card = CardBuilder.build_git_panel_card(snap, active_tab="status", can_write=True, is_admin_user=True)
        self.assertEqual(card.get("schema"), "2.0")
        self.assertTrue(card["config"]["update_multi"])
        _assert_no_form_in_collapsible(card)
        body_els = card["body"]["elements"]
        self.assertTrue(any(el.get("tag") == "collapsible_panel" for el in body_els))
        card_json = json.dumps(card, ensure_ascii=False)
        self.assertIn("git_ai_commit", card_json)
        self.assertIn("git_ai_review", card_json)
        self.assertIn("git_toggle_commit_form", card_json)
        self.assertIn('"_card_schema": "2.0"', card_json)

        # Expanded manual commit form renders as top-level `form` (never inside collapsible_panel)
        card_commit = CardBuilder.build_git_panel_card(
            snap, active_tab="status", show_commit_form=True, can_write=True, is_admin_user=True
        )
        _assert_no_form_in_collapsible(card_commit)
        self.assertTrue(any(el.get("tag") == "form" for el in card_commit["body"]["elements"]))
        self.assertIn("git_commit_submit", json.dumps(card_commit, ensure_ascii=False))

        # Conflict snapshot renders AI conflict resolution button
        snap_conf = dict(snap)
        snap_conf["conflicts"] = ["README.md"]
        card_conf = CardBuilder.build_git_panel_card(snap_conf, active_tab="status", can_write=True, is_admin_user=True)
        self.assertEqual(card_conf.get("schema"), "2.0")
        _assert_no_form_in_collapsible(card_conf)
        self.assertIn("git_ai_resolve_conflict", json.dumps(card_conf, ensure_ascii=False))

        # Branches & log tabs render Card 2.0 with top-level create form and full-width expanded commit detail
        branches = git_manager.list_git_branches(self.repo_dir)
        card_br = CardBuilder.build_git_panel_card(
            snap, active_tab="branches", branches=branches, can_write=True, is_admin_user=True
        )
        self.assertEqual(card_br.get("schema"), "2.0")
        _assert_no_form_in_collapsible(card_br)
        self.assertIn("git_toggle_branch_form", json.dumps(card_br, ensure_ascii=False))

        card_br_form = CardBuilder.build_git_panel_card(
            snap, active_tab="branches", branches=branches, show_branch_form=True, can_write=True, is_admin_user=True
        )
        _assert_no_form_in_collapsible(card_br_form)
        self.assertTrue(any(el.get("tag") == "form" for el in card_br_form["body"]["elements"]))
        self.assertIn("git_create_branch_submit", json.dumps(card_br_form, ensure_ascii=False))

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

    def test_git_streaming_progress_bar_and_live_patch(self) -> None:
        from card_builder import CardBuilder
        from cards.git_card import format_square_progress_bar
        from handlers import git_actions
        from utils import git_manager

        # 1. Verify □■ progress bar formatting & boundary guards
        self.assertEqual(format_square_progress_bar(0), "□□□□□□□□□□")
        self.assertEqual(format_square_progress_bar(5), "■□□□□□□□□□")
        self.assertEqual(format_square_progress_bar(60), "■■■■■■□□□□")
        self.assertEqual(format_square_progress_bar(99), "■■■■■■■■■□")
        self.assertEqual(format_square_progress_bar(100), "■■■■■■■■■■")

        # 2. Verify progress line parser & redaction
        p1 = git_manager.parse_git_progress_line(
            "Writing objects:  60% (12/20), 1.24 MiB | 820.00 KiB/s", op_type="push"
        )
        self.assertEqual(p1["stage"], "上传对象")
        self.assertEqual(p1["stage_pct"], 60)
        self.assertGreaterEqual(p1["overall_pct"], 60)
        self.assertIn("1.24 MiB", p1["detail"])

        p2 = git_manager.parse_git_progress_line(
            "To https://u:ghp_1234567890abcdef123456@github.com/org/repo.git", op_type="push"
        )
        self.assertNotIn("ghp_1234567890abcdef123456", p2["line"])
        self.assertIn("https://***@github.com", p2["line"])

        # 3. Verify card progress panel & disabled write buttons while busy
        snap = git_manager.get_git_status_snapshot(self.repo_dir)
        prog_card = CardBuilder.build_git_panel_card(
            snap,
            active_tab="status",
            can_write=True,
            is_admin_user=True,
            progress={
                "op": "push",
                "title": "正在执行 git push…",
                "stage": "上传对象",
                "percent": 60,
                "detail": "12/20 · 1.24 MiB | 820 KiB/s",
                "elapsed": 1.8,
                "lines": ["Writing objects:  60% (12/20), 1.24 MiB | 820.00 KiB/s"],
            },
        )
        self.assertEqual(prog_card.get("schema"), "2.0")
        self.assertEqual(prog_card["header"]["template"], "wathet")
        prog_json = json.dumps(prog_card, ensure_ascii=False)
        self.assertIn("■■■■■■□□□□", prog_json)
        self.assertIn("⏳ Push 中…", prog_json)
        self.assertIn('"disabled": true', prog_json)

        # Completed card includes collapsible execution log drawer
        done_card = CardBuilder.build_git_panel_card(
            snap,
            active_tab="status",
            can_write=True,
            notice="Push 成功（耗时 1.2s）",
            notice_level="success",
            op_log="Writing objects: 100% (3/3), done.",
        )
        done_json = json.dumps(done_card, ensure_ascii=False)
        self.assertIn("本次执行日志", done_json)
        self.assertIn("Writing objects: 100%", done_json)

        # 4. End-to-end streaming push & pull against a real local bare remote repo
        bare_dir = os.path.join(self.tmp.name, "remote.git")
        subprocess.run(["git", "init", "--bare", bare_dir], check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", bare_dir], cwd=self.repo_dir, check=True, capture_output=True)
        subprocess.run(["git", "push", "-u", "origin", "main"], cwd=self.repo_dir, check=True, capture_output=True)

        # Add a new commit and stream push + pull
        with open(os.path.join(self.repo_dir, "stream.txt"), "w", encoding="utf-8") as f:
            f.write("stream content\n")
        subprocess.run(["git", "add", "-A"], cwd=self.repo_dir, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "feat: stream test"],
            cwd=self.repo_dir,
            env=self.git_env,
            check=True,
            capture_output=True,
        )

        async def _run_stream():
            events = []
            ok_p, msg_p, log_p = await git_manager.git_push_streaming(
                self.repo_dir, on_progress=lambda ev: events.append(ev)
            )
            self.assertTrue(ok_p, msg_p)
            self.assertGreaterEqual(len(events), 2)
            self.assertEqual(events[-1]["percent"], 100)
            self.assertTrue(bool(log_p))

            ok_pl, msg_pl, has_conf, _ = await git_manager.git_pull_streaming(self.repo_dir)
            self.assertTrue(ok_pl, msg_pl)
            self.assertFalse(has_conf)

            # Verify streaming coordinator PATCHes final card & enforces concurrent busy lock
            patched = []

            async def _slow_push(ws, on_progress=None, timeout=120.0):
                if on_progress:
                    on_progress({"op": "push", "stage": "上传对象", "percent": 50, "detail": "5/10", "elapsed": 0.2, "lines": ["Writing objects: 50%"]})
                await asyncio.sleep(0.25)
                if on_progress:
                    on_progress({"op": "push", "stage": "已完成", "percent": 100, "detail": "", "elapsed": 0.4, "lines": ["Writing objects: 100%"]})
                return True, "Push 成功：main -> main", "Writing objects: 100%"

            with patch("handlers.git_actions._resolve_chat_workspace", new=AsyncMock(return_value=self.repo_dir)), \
                 patch("handlers.git_actions.is_admin", return_value=True), \
                 patch("handlers.git_actions.git_push_streaming", side_effect=_slow_push), \
                 patch("handlers.git_actions.patch_interactive_card_sdk", side_effect=lambda mid, c: patched.append(c)):
                kind, initial_card = await git_actions._run_streaming_git_op_coroutine(
                    "oc_stream", "om_stream", "push", "正在执行 git push…", wait_grace_sec=0.05
                )
                self.assertEqual(kind, "running")
                self.assertIn("■", json.dumps(initial_card, ensure_ascii=False))

                # Second concurrent push on same repo must return busy immediately
                kind2, busy_op = await git_actions._run_streaming_git_op_coroutine(
                    "oc_stream", "om_stream", "push", "正在执行 git push…", wait_grace_sec=0.05
                )
                self.assertEqual(kind2, "busy")
                self.assertEqual(busy_op, "push")

                # Wait for background worker to finish and deliver final completion PATCH
                await asyncio.sleep(0.65)
                self.assertGreaterEqual(len(patched), 1)
                self.assertIn("Push 成功", json.dumps(patched[-1], ensure_ascii=False))

        asyncio.run(_run_stream())


if __name__ == "__main__":
    unittest.main()
