"""Safe Git workspace manager for `/git` interactive console & AI synergy."""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
from typing import Any, Dict, List, Optional, Tuple

_SECRET_URL_RE = re.compile(r"(https?://)([^/\s:@]+:[^/\s@]+|[^/\s@]+)@", re.IGNORECASE)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|gho_[A-Za-z0-9]{16,}|glpat-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{16,})\b"
)
_VALID_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,119}$")


def redact_git_output(text: str) -> str:
    """Mask embedded credentials and PAT tokens from git stdout/stderr."""
    if not text:
        return ""
    masked = _SECRET_URL_RE.sub(r"\1***@", text)
    masked = _SECRET_TOKEN_RE.sub("***REDACTED***", masked)
    return masked


def is_valid_branch_name(name: str) -> bool:
    """Validate branch name to prevent flag injection and malformed git refs."""
    s = (name or "").strip()
    if not s or s.startswith("-") or ".." in s or "//" in s or s.endswith("/") or s.endswith(".lock"):
        return False
    return bool(_VALID_BRANCH_RE.match(s))


def run_git_sync(
    workspace_dir: str,
    args: List[str],
    *,
    timeout: float = 15.0,
) -> Tuple[int, str, str]:
    """Execute a git command safely without shell=True or interactive credential prompts."""
    if not workspace_dir or not os.path.isdir(workspace_dir):
        return 1, "", f"工作区目录不存在: {workspace_dir}"
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "echo"
    env.setdefault("LC_ALL", "C.UTF-8")
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=workspace_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, redact_git_output(proc.stdout or ""), redact_git_output(proc.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "", f"git {' '.join(args[:2])} 执行超时（>{int(timeout)}s）"
    except FileNotFoundError:
        return 127, "", "系统未安装 git 命令"
    except Exception as exc:
        return 1, "", redact_git_output(str(exc))


async def run_git_async(
    workspace_dir: str,
    args: List[str],
    *,
    timeout: float = 15.0,
) -> Tuple[int, str, str]:
    return await asyncio.to_thread(run_git_sync, workspace_dir, args, timeout=timeout)


def get_git_status_snapshot(workspace_dir: str) -> Dict[str, Any]:
    """Return structured status snapshot for a workspace directory."""
    snap: Dict[str, Any] = {
        "is_repo": False,
        "workspace_dir": workspace_dir,
        "repo_root": "",
        "repo_name": os.path.basename(os.path.abspath(workspace_dir)) if workspace_dir else "Workspace",
        "branch": "",
        "upstream": "",
        "ahead": 0,
        "behind": 0,
        "head_hash": "",
        "head_subject": "",
        "staged": [],
        "unstaged": [],
        "untracked": [],
        "conflicts": [],
        "stash_count": 0,
        "error": "",
    }
    if not workspace_dir or not os.path.isdir(workspace_dir):
        snap["error"] = f"工作区目录不存在：`{workspace_dir}`"
        return snap

    rc_top, top_out, top_err = run_git_sync(workspace_dir, ["rev-parse", "--show-toplevel"], timeout=5.0)
    if rc_top != 0 or not top_out.strip():
        snap["error"] = top_err.strip() or "当前工作区不是 Git 仓库"
        return snap

    repo_root = top_out.strip()
    snap["is_repo"] = True
    snap["repo_root"] = repo_root
    snap["repo_name"] = os.path.basename(repo_root) or repo_root

    rc_st, st_out, st_err = run_git_sync(repo_root, ["status", "--porcelain=v2", "--branch"], timeout=8.0)
    if rc_st != 0:
        snap["error"] = st_err.strip() or "读取 git status 失败"
        return snap

    for line in st_out.splitlines():
        if line.startswith("# branch.head "):
            snap["branch"] = line[len("# branch.head "):].strip()
        elif line.startswith("# branch.upstream "):
            snap["upstream"] = line[len("# branch.upstream "):].strip()
        elif line.startswith("# branch.ab "):
            m = re.search(r"\+(\d+)\s+-(\d+)", line)
            if m:
                snap["ahead"] = int(m.group(1))
                snap["behind"] = int(m.group(2))
        elif line.startswith("? "):
            snap["untracked"].append(line[2:].strip())
        elif line.startswith("u "):
            parts = line.split(None, 10)
            if len(parts) >= 11:
                snap["conflicts"].append(parts[10].strip())
        elif line.startswith(("1 ", "2 ")):
            parts = line.split(None, 8 if line.startswith("1 ") else 9)
            xy = parts[1] if len(parts) > 1 else ".."
            path_str = parts[-1].strip() if parts else ""
            if len(xy) >= 2 and path_str:
                if xy[0] != ".":
                    snap["staged"].append((xy[0], path_str))
                if xy[1] != ".":
                    snap["unstaged"].append((xy[1], path_str))

    rc_log, log_out, _ = run_git_sync(repo_root, ["log", "-1", "--format=%h%x1f%s"], timeout=5.0)
    if rc_log == 0 and log_out.strip():
        h_parts = log_out.strip().split("\x1f", 1)
        snap["head_hash"] = h_parts[0].strip()
        snap["head_subject"] = h_parts[1].strip() if len(h_parts) > 1 else ""

    rc_stash, stash_out, _ = run_git_sync(repo_root, ["stash", "list"], timeout=5.0)
    if rc_stash == 0 and stash_out.strip():
        snap["stash_count"] = len(stash_out.strip().splitlines())

    return snap


def list_git_branches(workspace_dir: str) -> List[Dict[str, Any]]:
    """Return local branches sorted with current branch first."""
    rc, out, _ = run_git_sync(
        workspace_dir,
        [
            "for-each-ref",
            "--sort=-committerdate",
            "--format=%(HEAD)%09%(refname:short)%09%(objectname:short)%09%(committerdate:relative)%09%(contents:subject)",
            "refs/heads",
        ],
        timeout=8.0,
    )
    if rc != 0 or not out.strip():
        return []
    branches: List[Dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split("\t", 4)
        if len(parts) < 2:
            continue
        is_current = parts[0].strip() == "*"
        branches.append({
            "name": parts[1].strip(),
            "current": is_current,
            "hash": parts[2].strip() if len(parts) > 2 else "",
            "rel_time": parts[3].strip() if len(parts) > 3 else "",
            "subject": parts[4].strip() if len(parts) > 4 else "",
        })
    branches.sort(key=lambda b: (0 if b["current"] else 1))
    return branches


def list_git_commits(workspace_dir: str, limit: int = 40) -> List[Dict[str, Any]]:
    """Return recent commits for paginated history view."""
    rc, out, _ = run_git_sync(
        workspace_dir,
        ["log", f"-n{max(1, min(limit, 80))}", "--format=%h%x1f%H%x1f%an%x1f%cr%x1f%s"],
        timeout=8.0,
    )
    if rc != 0 or not out.strip():
        return []
    commits: List[Dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) >= 5:
            commits.append({
                "short_hash": parts[0].strip(),
                "full_hash": parts[1].strip(),
                "author": parts[2].strip(),
                "rel_time": parts[3].strip(),
                "subject": parts[4].strip(),
            })
    return commits


def get_commit_detail(workspace_dir: str, commit_hash: str) -> str:
    """Return bounded stat + message summary for a single commit."""
    h = (commit_hash or "").strip()
    if not h or not re.match(r"^[0-9a-fA-F]{4,40}$", h):
        return "无效的提交哈希"
    rc, out, err = run_git_sync(
        workspace_dir,
        ["show", "--stat", "--no-color", "--format=%h · %an · %ci%n%s%n", h],
        timeout=8.0,
    )
    if rc != 0:
        return err.strip() or "读取提交详情失败"
    txt = out.strip()
    return txt[:1800] + ("\n…(已截断)" if len(txt) > 1800 else "")


def get_git_diff_preview(workspace_dir: str, max_chars: int = 2400) -> str:
    """Return combined staged + unstaged diff preview for card or AI synergy."""
    chunks: List[str] = []
    rc_c, out_c, _ = run_git_sync(workspace_dir, ["diff", "--cached", "--stat", "--no-color"], timeout=8.0)
    if rc_c == 0 and out_c.strip():
        chunks.append("[已暂存变更统计]\n" + out_c.strip())
    rc_u, out_u, _ = run_git_sync(workspace_dir, ["diff", "--stat", "--no-color"], timeout=8.0)
    if rc_u == 0 and out_u.strip():
        chunks.append("[未暂存变更统计]\n" + out_u.strip())
    rc_d, out_d, _ = run_git_sync(workspace_dir, ["diff", "--no-color"], timeout=8.0)
    if rc_d == 0 and out_d.strip():
        chunks.append("[未暂存 Diff 片段]\n" + out_d.strip()[:1400])
    elif not chunks:
        rc_dc, out_dc, _ = run_git_sync(workspace_dir, ["diff", "--cached", "--no-color"], timeout=8.0)
        if rc_dc == 0 and out_dc.strip():
            chunks.append("[已暂存 Diff 片段]\n" + out_dc.strip()[:1400])
    combined = "\n\n".join(chunks).strip()
    if not combined:
        return "当前工作区没有可展示的文本 Diff。"
    return combined[:max_chars] + ("\n…(已截断)" if len(combined) > max_chars else "")


def git_pull(workspace_dir: str) -> Tuple[bool, str, bool]:
    """Run `git pull`. Returns (ok, message, has_conflicts)."""
    rc, out, err = run_git_sync(workspace_dir, ["pull"], timeout=30.0)
    combined = (out + "\n" + err).strip()
    snap = get_git_status_snapshot(workspace_dir)
    has_conflicts = bool(snap.get("conflicts")) or ("CONFLICT" in combined)
    if rc == 0:
        summary = combined.splitlines()[-1] if combined else "Already up to date."
        return True, f"Pull 成功：{summary[:180]}", False
    if has_conflicts:
        return False, f"Pull 发生合并冲突（{len(snap.get('conflicts', []))} 个文件），可点击「🛠️ AI 协助解决冲突」处理。", True
    return False, f"Pull 失败：{combined[:220] or f'exit={rc}'}", False


def git_push(workspace_dir: str) -> Tuple[bool, str]:
    """Run safe `git push` (never force)."""
    rc, out, err = run_git_sync(workspace_dir, ["push"], timeout=30.0)
    combined = (out + "\n" + err).strip()
    if rc == 0:
        summary = combined.splitlines()[-1] if combined else "推送成功"
        return True, f"Push 成功：{summary[:180]}"
    return False, f"Push 失败：{combined[:220] or f'exit={rc}'}"


def git_commit_all(workspace_dir: str, message: str, *, push_after: bool = False) -> Tuple[bool, str]:
    """Stage all changes, commit with message, and optionally push."""
    msg = (message or "").strip()
    if not msg:
        return False, "提交信息（Commit Message）不能为空"
    rc_add, _, err_add = run_git_sync(workspace_dir, ["add", "-A"], timeout=15.0)
    if rc_add != 0:
        return False, f"git add 失败：{err_add[:180]}"
    rc_cm, out_cm, err_cm = run_git_sync(workspace_dir, ["commit", "-m", msg], timeout=15.0)
    combined = (out_cm + "\n" + err_cm).strip()
    if rc_cm != 0:
        return False, f"Commit 失败：{combined[:220]}"
    first_line = combined.splitlines()[0] if combined else "已提交"
    if push_after:
        ok_p, p_msg = git_push(workspace_dir)
        if not ok_p:
            return False, f"已提交（{first_line[:80]}），但 {p_msg}"
        return True, f"已提交并推送：{first_line[:120]}"
    return True, f"提交成功：{first_line[:140]}"


def git_checkout_branch(workspace_dir: str, branch_name: str, *, create: bool = False) -> Tuple[bool, str]:
    """Switch to or create a local branch safely."""
    name = (branch_name or "").strip()
    if not is_valid_branch_name(name):
        return False, f"非法分支名称：`{name}`"
    args = ["checkout", "-b", name] if create else ["checkout", name]
    rc, out, err = run_git_sync(workspace_dir, args, timeout=15.0)
    combined = (out + "\n" + err).strip()
    if rc == 0:
        verb = "已新建并切换至分支" if create else "已切换至分支"
        return True, f"{verb} `{name}`"
    return False, f"切换分支失败：{combined[:220]}"


def git_stash_op(workspace_dir: str, op: str = "push") -> Tuple[bool, str]:
    """Run `git stash push` or `git stash pop`."""
    if op == "pop":
        rc, out, err = run_git_sync(workspace_dir, ["stash", "pop"], timeout=15.0)
        label = "Stash 弹出"
    else:
        rc, out, err = run_git_sync(workspace_dir, ["stash", "push", "-u", "-m", "feishu-bot-stash"], timeout=15.0)
        label = "Stash 暂存"
    combined = (out + "\n" + err).strip()
    if rc == 0:
        line = combined.splitlines()[0] if combined else "完成"
        return True, f"{label}成功：{line[:160]}"
    return False, f"{label}失败：{combined[:220]}"


def git_discard_unstaged(workspace_dir: str) -> Tuple[bool, str]:
    """Discard unstaged tracked file edits (`git checkout -- .`)."""
    rc, out, err = run_git_sync(workspace_dir, ["checkout", "--", "."], timeout=15.0)
    if rc == 0:
        return True, "已放弃工作区未暂存的已跟踪文件改动"
    return False, f"恢复失败：{(out + ' ' + err).strip()[:200]}"
