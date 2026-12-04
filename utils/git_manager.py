"""Safe Git workspace manager for `/git` interactive console & AI synergy."""
from __future__ import annotations

import asyncio
import inspect
import os
import re
import subprocess
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union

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


# ---------------------------------------------------------------------------
# Streaming `--progress` runner & real-time progress parser (for Pull / Push)
# ---------------------------------------------------------------------------

_PROGRESS_PCT_RE = re.compile(
    r"^(?:remote:\s*)?(Enumerating objects|Counting objects|Compressing objects|Writing objects|Receiving objects|Resolving deltas|Unpacking objects|Updating files|Checking out files)\s*:\s*(?:(\d{1,3})%\s*)?(.*)$",
    re.IGNORECASE,
)

_STAGE_LABELS: Dict[str, str] = {
    "enumerating objects": "枚举对象",
    "counting objects": "统计对象",
    "compressing objects": "压缩对象",
    "writing objects": "上传对象",
    "receiving objects": "拉取对象",
    "resolving deltas": "解析差异",
    "unpacking objects": "解包对象",
    "updating files": "更新文件",
    "checking out files": "检出文件",
}

# Monotonic overall progress bands (start_pct, end_pct) per stage
_PUSH_STAGE_BANDS: Dict[str, Tuple[int, int]] = {
    "enumerating objects": (8, 15),
    "counting objects": (15, 25),
    "compressing objects": (25, 42),
    "writing objects": (42, 85),
    "resolving deltas": (85, 95),
}

_PULL_STAGE_BANDS: Dict[str, Tuple[int, int]] = {
    "enumerating objects": (8, 14),
    "counting objects": (14, 20),
    "compressing objects": (20, 28),
    "receiving objects": (28, 76),
    "unpacking objects": (76, 86),
    "resolving deltas": (86, 93),
    "updating files": (93, 98),
    "checking out files": (93, 98),
}


def parse_git_progress_line(raw_line: str, *, op_type: str = "pull") -> Dict[str, Any]:
    """Parse a single redacted git `--progress` line into structured stage/percent/detail."""
    line = redact_git_output(raw_line or "").strip()
    if not line:
        return {}

    low = line.lower()
    m = _PROGRESS_PCT_RE.match(line)
    if m:
        stage_key = m.group(1).strip().lower()
        pct_raw = m.group(2)
        tail = (m.group(3) or "").strip()
        is_done = "done." in tail.lower()
        stage_pct: Optional[int] = int(pct_raw) if pct_raw is not None else (100 if is_done else None)
        if stage_pct is not None:
            stage_pct = max(0, min(100, stage_pct))

        bands = _PUSH_STAGE_BANDS if op_type == "push" else _PULL_STAGE_BANDS
        lo, hi = bands.get(stage_key, (15, 90))
        if stage_pct is not None:
            overall = lo + int(round((hi - lo) * (stage_pct / 100.0)))
        else:
            overall = lo

        # Strip trailing ", done." for concise detail display
        clean_detail = re.sub(r",?\s*done\.?$", "", tail, flags=re.IGNORECASE).strip(" ,")
        return {
            "stage": _STAGE_LABELS.get(stage_key, m.group(1).strip()),
            "stage_pct": stage_pct,
            "overall_pct": overall,
            "detail": clean_detail[:72],
            "line": line,
        }

    if "already up to date" in low or "everything up-to-date" in low:
        return {"stage": "已是最新", "stage_pct": 100, "overall_pct": 100, "detail": "", "line": line}
    if low.startswith(("from ", "to ")):
        return {"stage": "同步远端引用", "stage_pct": None, "overall_pct": 94 if op_type == "push" else 20, "detail": "", "line": line}
    if low.startswith(("updating ", "fast-forward", "merge made by", "auto-merging ")):
        return {"stage": "合并更新工作区", "stage_pct": None, "overall_pct": 95, "detail": "", "line": line}
    if "conflict" in low:
        return {"stage": "检测到合并冲突", "stage_pct": None, "overall_pct": 96, "detail": "", "line": line}
    return {"line": line}


ProgressCallback = Callable[[Dict[str, Any]], Union[None, Awaitable[None]]]


async def run_git_streaming(
    workspace_dir: str,
    args: List[str],
    *,
    op_type: str = "pull",
    timeout: float = 120.0,
    on_progress: Optional[ProgressCallback] = None,
) -> Tuple[int, str, List[str]]:
    """Run a git command asynchronously while streaming redacted `--progress` updates."""
    if not workspace_dir or not os.path.isdir(workspace_dir):
        msg = f"工作区目录不存在: {workspace_dir}"
        return 1, msg, [msg]

    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "echo"
    env.setdefault("LC_ALL", "C.UTF-8")

    started = time.monotonic()
    stage = "正在连接远端…"
    overall_pct = 5
    stage_pct: Optional[int] = None
    detail = ""
    committed_lines: List[str] = []
    active_line = ""

    async def _emit(force_stage: Optional[str] = None, force_pct: Optional[int] = None) -> None:
        if not on_progress:
            return
        recent = list(committed_lines[-5:])
        if active_line and (not recent or recent[-1] != active_line):
            recent = (recent + [active_line])[-5:]
        payload = {
            "op": op_type,
            "stage": force_stage or stage,
            "stage_pct": stage_pct,
            "percent": force_pct if force_pct is not None else overall_pct,
            "detail": detail,
            "elapsed": round(time.monotonic() - started, 1),
            "lines": recent,
        }
        try:
            res = on_progress(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=workspace_dir,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError:
        msg = "系统未安装 git 命令"
        return 127, msg, [msg]
    except Exception as exc:
        msg = redact_git_output(str(exc))
        return 1, msg, [msg]

    await _emit()

    buf = ""
    timed_out = False

    def _consume_line(raw: str, is_cr: bool) -> bool:
        nonlocal stage, overall_pct, stage_pct, detail, active_line
        cleaned = redact_git_output(raw).strip()
        if not cleaned:
            return False
        parsed = parse_git_progress_line(cleaned, op_type=op_type)
        if parsed.get("stage"):
            stage = str(parsed["stage"])
        if parsed.get("stage_pct") is not None:
            stage_pct = int(parsed["stage_pct"])
        if parsed.get("overall_pct") is not None:
            overall_pct = max(overall_pct, min(99, int(parsed["overall_pct"])))
        if "detail" in parsed and parsed.get("stage"):
            detail = str(parsed.get("detail") or "")

        if is_cr:
            active_line = cleaned
        else:
            active_line = ""
            if not committed_lines or committed_lines[-1] != cleaned:
                committed_lines.append(cleaned)
                if len(committed_lines) > 80:
                    del committed_lines[:-80]
        return True

    assert proc.stdout is not None
    while True:
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            timed_out = True
            try:
                proc.kill()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                pass
            break

        try:
            chunk = await asyncio.wait_for(proc.stdout.read(512), timeout=min(0.45, remaining))
        except asyncio.TimeoutError:
            # Periodic heartbeat so elapsed time updates smoothly even while waiting on network
            await _emit()
            continue

        if not chunk:
            break

        buf += chunk.decode("utf-8", errors="replace")
        changed = False
        while True:
            idx_r = buf.find("\r")
            idx_n = buf.find("\n")
            if idx_r == -1 and idx_n == -1:
                break
            if idx_r != -1 and (idx_n == -1 or idx_r < idx_n):
                seg = buf[:idx_r]
                # Treat CRLF as newline rather than carriage-return overwrite
                if idx_r + 1 < len(buf) and buf[idx_r + 1] == "\n":
                    buf = buf[idx_r + 2 :]
                    changed = _consume_line(seg, is_cr=False) or changed
                else:
                    buf = buf[idx_r + 1 :]
                    changed = _consume_line(seg, is_cr=True) or changed
            else:
                seg = buf[:idx_n]
                buf = buf[idx_n + 1 :]
                changed = _consume_line(seg, is_cr=False) or changed

        if changed:
            await _emit()

    if buf.strip():
        _consume_line(buf, is_cr=False)
    if active_line and (not committed_lines or committed_lines[-1] != active_line):
        committed_lines.append(active_line)
        active_line = ""

    if timed_out:
        msg = f"git {' '.join(args[:2])} 执行超时（>{int(timeout)}s）"
        committed_lines.append(msg)
        await _emit(force_stage="执行超时")
        return 124, "\n".join(committed_lines), committed_lines

    rc = await proc.wait()
    if rc == 0:
        overall_pct = 100
        await _emit(force_stage="已完成", force_pct=100)
    else:
        await _emit(force_stage="执行失败")

    return rc, "\n".join(committed_lines), committed_lines


async def git_pull_streaming(
    workspace_dir: str,
    *,
    on_progress: Optional[ProgressCallback] = None,
    timeout: float = 120.0,
) -> Tuple[bool, str, bool, str]:
    """Run `git pull --progress` with real-time progress callbacks.
    Returns (ok, summary_message, has_conflicts, full_redacted_log).
    """
    rc, full_log, lines = await run_git_streaming(
        workspace_dir,
        ["pull", "--progress"],
        op_type="pull",
        timeout=timeout,
        on_progress=on_progress,
    )
    snap = await asyncio.to_thread(get_git_status_snapshot, workspace_dir)
    has_conflicts = bool(snap.get("conflicts")) or ("CONFLICT" in full_log)
    if rc == 0:
        summary = lines[-1] if lines else "Already up to date."
        return True, f"Pull 成功：{summary[:180]}", False, full_log
    if has_conflicts:
        return (
            False,
            f"Pull 发生合并冲突（{len(snap.get('conflicts', []))} 个文件），可点击「🛠️ AI 解决冲突」处理。",
            True,
            full_log,
        )
    err_tail = lines[-1] if lines else f"exit={rc}"
    return False, f"Pull 失败：{err_tail[:220]}", False, full_log


async def git_push_streaming(
    workspace_dir: str,
    *,
    on_progress: Optional[ProgressCallback] = None,
    timeout: float = 120.0,
) -> Tuple[bool, str, str]:
    """Run safe `git push --progress` (never force) with real-time progress callbacks.
    Returns (ok, summary_message, full_redacted_log).
    """
    rc, full_log, lines = await run_git_streaming(
        workspace_dir,
        ["push", "--progress"],
        op_type="push",
        timeout=timeout,
        on_progress=on_progress,
    )
    if rc == 0:
        summary = lines[-1] if lines else "推送成功"
        return True, f"Push 成功：{summary[:180]}", full_log
    err_tail = lines[-1] if lines else f"exit={rc}"
    return False, f"Push 失败：{err_tail[:220]}", full_log
