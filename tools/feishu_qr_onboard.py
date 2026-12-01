#!/usr/bin/env python3
"""Feishu / Lark Open Platform QR-code onboarding CLI.

Uses the official `https://accounts.feishu.cn/oauth/v1/app/registration` flow
(`action=init` -> `action=begin` -> terminal QR code -> `action=poll`) to create
a Feishu bot app with Bot capability enabled and obtain `FEISHU_APP_ID` / `FEISHU_APP_SECRET`
automatically without manual Developer Console clicking.

Includes a zero-dependency pure-Python ISO/IEC 18004 QR encoder (Version 1-12, Byte mode, ECC-L)
so QR rendering works immediately before `pip install` runs.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

REGISTRATION_ENDPOINTS = {
    "feishu": "https://accounts.feishu.cn/oauth/v1/app/registration",
    "lark": "https://accounts.larksuite.com/oauth/v1/app/registration",
}

# ---------------------------------------------------------------------------
# Pure-Python Zero-Dependency QR Code Encoder (ISO/IEC 18004, Versions 1..12, ECC-L)
# ---------------------------------------------------------------------------

# (version, total_codewords, ecc_per_block, blocks_g1, data_cw_g1, blocks_g2, data_cw_g2, alignment_centers)
_QR_VER_TABLE: List[Tuple[int, int, int, int, int, int, int, Tuple[int, ...]]] = [
    (1, 26, 7, 1, 19, 0, 0, ()),
    (2, 44, 10, 1, 34, 0, 0, (6, 18)),
    (3, 70, 15, 1, 55, 0, 0, (6, 22)),
    (4, 100, 20, 1, 80, 0, 0, (6, 26)),
    (5, 134, 26, 1, 108, 0, 0, (6, 30)),
    (6, 172, 18, 2, 68, 0, 0, (6, 34)),
    (7, 196, 20, 2, 78, 0, 0, (6, 22, 38)),
    (8, 242, 24, 2, 97, 0, 0, (6, 24, 42)),
    (9, 292, 30, 2, 116, 0, 0, (6, 26, 46)),
    (10, 346, 18, 2, 68, 2, 69, (6, 28, 50)),
    (11, 404, 20, 4, 81, 0, 0, (6, 30, 54)),
    (12, 466, 24, 2, 92, 2, 93, (6, 32, 58)),
]


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


def _rs_divisor(degree: int) -> List[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: List[int], divisor: List[int]) -> List[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result[0]
        result = result[1:] + [0]
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _encode_qr_matrix_pure(text: str) -> List[List[bool]]:
    raw = text.encode("utf-8")
    # Pick smallest version (1..12) whose capacity fits 4-bit mode + 8/16-bit count + payload
    spec = None
    for row in _QR_VER_TABLE:
        ver = row[0]
        data_cw_total = row[3] * row[4] + row[5] * row[6]
        cc_bits = 8 if ver <= 9 else 16
        bits_needed = 4 + cc_bits + len(raw) * 8
        if bits_needed <= data_cw_total * 8:
            spec = row
            break
    if spec is None:
        raise ValueError("URL exceeds built-in QR Version 12 capacity")

    ver, _tot_cw, ecc_len, g1_blocks, g1_data, g2_blocks, g2_data, align_pos = spec
    data_cap_cw = g1_blocks * g1_data + g2_blocks * g2_data
    cc_bits = 8 if ver <= 9 else 16

    # Bit stream: Byte mode (0100), char count, data bytes, terminator, pad bytes
    bits: List[int] = []

    def _push(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    _push(0b0100, 4)
    _push(len(raw), cc_bits)
    for b in raw:
        _push(b, 8)
    _push(0, min(4, data_cap_cw * 8 - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(bits) < data_cap_cw * 8:
        _push(pad_bytes[pad_idx % 2], 8)
        pad_idx += 1

    data_cws = [
        sum(bits[i + b] << (7 - b) for b in range(8))
        for i in range(0, len(bits), 8)
    ]

    # Split into RS blocks & interleave
    divisor = _rs_divisor(ecc_len)
    blocks_data: List[List[int]] = []
    blocks_ecc: List[List[int]] = []
    pos = 0
    for count, size in ((g1_blocks, g1_data), (g2_blocks, g2_data)):
        for _ in range(count):
            blk = data_cws[pos : pos + size]
            pos += size
            blocks_data.append(blk)
            blocks_ecc.append(_rs_remainder(blk, divisor))

    interleaved: List[int] = []
    max_d = max(len(b) for b in blocks_data)
    for i in range(max_d):
        for blk in blocks_data:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ecc_len):
        for ecc in blocks_ecc:
            interleaved.append(ecc[i])

    # Build matrix
    size = ver * 4 + 17
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set_func(x: int, y: int, val: bool) -> None:
        modules[y][x] = val
        is_func[y][x] = True

    def _draw_finder(cx: int, cy: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                xx, yy = cx + dx, cy + dy
                if 0 <= xx < size and 0 <= yy < size:
                    dist = max(abs(dx), abs(dy))
                    _set_func(xx, yy, dist != 2 and dist != 4)

    _draw_finder(3, 3)
    _draw_finder(size - 4, 3)
    _draw_finder(3, size - 4)

    # Alignment patterns
    for cy in align_pos:
        for cx in align_pos:
            if (cx == 6 and cy == 6) or (cx == 6 and cy == size - 7) or (cx == size - 7 and cy == 6):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    _set_func(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    # Timing patterns & dark module
    for i in range(8, size - 8):
        val = (i % 2 == 0)
        if not is_func[6][i]:
            _set_func(i, 6, val)
        if not is_func[i][6]:
            _set_func(6, i, val)
    _set_func(8, size - 8, True)

    # Reserve format & version info slots
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(8):
        is_func[8][size - 1 - i] = True
        is_func[size - 1 - i][8] = True
    if ver >= 7:
        for a in range(6):
            for b in range(3):
                is_func[a][size - 11 + b] = True
                is_func[size - 11 + b][a] = True

    # Place codewords zig-zag
    all_bits: List[int] = []
    for cw in interleaved:
        for b in range(7, -1, -1):
            all_bits.append((cw >> b) & 1)
    bit_idx = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        upward = (((size - 1 - right) // 2) % 2 == 0) if right > 6 else (((size - 2 - right) // 2) % 2 == 0)
        for vert in range(size):
            y = (size - 1 - vert) if upward else vert
            for j in range(2):
                x = right - j
                if not is_func[y][x] and bit_idx < len(all_bits):
                    modules[y][x] = bool(all_bits[bit_idx])
                    bit_idx += 1
        right -= 2

    def _draw_format_and_version(mask_id: int, grid: List[List[bool]]) -> None:
        # ECC Level L = 01; bit 14 (MSB) -> (8,0) .. bit 0 (LSB) -> (0,8)
        fmt_data = (0b01 << 3) | mask_id
        rem = fmt_data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        fmt_bits = ((fmt_data << 10) | rem) ^ 0x5412
        for i in range(6):
            grid[8][i] = bool((fmt_bits >> (14 - i)) & 1)
        grid[8][7] = bool((fmt_bits >> 8) & 1)
        grid[8][8] = bool((fmt_bits >> 7) & 1)
        grid[7][8] = bool((fmt_bits >> 6) & 1)
        for i in range(6):
            grid[5 - i][8] = bool((fmt_bits >> (5 - i)) & 1)
        for i in range(7):
            grid[size - 1 - i][8] = bool((fmt_bits >> (14 - i)) & 1)
        for i in range(8):
            grid[8][size - 8 + i] = bool((fmt_bits >> (7 - i)) & 1)

        if ver >= 7:
            vrem = ver
            for _ in range(12):
                vrem = (vrem << 1) ^ ((vrem >> 11) * 0x1F25)
            vbits = (ver << 12) | vrem
            for i in range(18):
                val = bool((vbits >> i) & 1)
                a, b = i // 3, i % 3
                grid[a][size - 11 + b] = val
                grid[size - 11 + b][a] = val

    def _apply_mask(mask_id: int) -> List[List[bool]]:
        g = [row[:] for row in modules]
        for y in range(size):
            for x in range(size):
                if is_func[y][x]:
                    continue
                if mask_id == 0:
                    inv = (x + y) % 2 == 0
                elif mask_id == 1:
                    inv = y % 2 == 0
                elif mask_id == 2:
                    inv = x % 3 == 0
                elif mask_id == 3:
                    inv = (x + y) % 3 == 0
                elif mask_id == 4:
                    inv = (y // 2 + x // 3) % 2 == 0
                elif mask_id == 5:
                    inv = ((x * y) % 2 + (x * y) % 3) == 0
                elif mask_id == 6:
                    inv = ((x * y) % 2 + (x * y) % 3) % 2 == 0
                else:
                    inv = ((x + y) % 2 + (x * y) % 3) % 2 == 0
                if inv:
                    g[y][x] = not g[y][x]
        _draw_format_and_version(mask_id, g)
        return g

    def _penalty(g: List[List[bool]]) -> int:
        pen = 0
        for r in range(size):
            run = 1
            for c in range(1, size):
                if g[r][c] == g[r][c - 1]:
                    run += 1
                    if run == 5:
                        pen += 3
                    elif run > 5:
                        pen += 1
                else:
                    run = 1
        for c in range(size):
            run = 1
            for r in range(1, size):
                if g[r][c] == g[r - 1][c]:
                    run += 1
                    if run == 5:
                        pen += 3
                    elif run > 5:
                        pen += 1
                else:
                    run = 1
        for r in range(size - 1):
            for c in range(size - 1):
                col = g[r][c]
                if col == g[r][c + 1] == g[r + 1][c] == g[r + 1][c + 1]:
                    pen += 3
        return pen

    best_grid = _apply_mask(0)
    best_pen = _penalty(best_grid)
    for m_id in range(1, 8):
        cand = _apply_mask(m_id)
        p = _penalty(cand)
        if p < best_pen:
            best_pen = p
            best_grid = cand
    return best_grid


def _matrix_to_half_blocks(matrix: List[List[bool]], border: int = 2) -> str:
    n = len(matrix)
    padded: List[List[bool]] = []
    full_w = n + border * 2
    for _ in range(border):
        padded.append([False] * full_w)
    for row in matrix:
        padded.append([False] * border + row + [False] * border)
    for _ in range(border):
        padded.append([False] * full_w)

    lines: List[str] = []
    for r in range(0, len(padded), 2):
        top_row = padded[r]
        bot_row = padded[r + 1] if r + 1 < len(padded) else [False] * full_w
        chars = []
        for top, bot in zip(top_row, bot_row):
            if top and bot:
                chars.append(" ")
            elif top and not bot:
                chars.append("▄")
            elif not top and bot:
                chars.append("▀")
            else:
                chars.append("█")
        lines.append("".join(chars))
    return "\n".join(lines)


def _post_form(url: str, params: Dict[str, str], *, timeout: float = 10.0) -> Tuple[int, Dict[str, Any]]:
    body = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return int(resp.status), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="ignore") if exc.fp else ""
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {"error": raw or f"http_{exc.code}"}
        return int(exc.code), data


def render_qr_terminal(url: str) -> str:
    """Render a compact Unicode half-block QR code (uses `qrcode`, `qrencode`, or built-in pure-Python encoder)."""
    try:
        import qrcode  # type: ignore

        qr = qrcode.QRCode(border=2)
        qr.add_data(url)
        qr.make(fit=True)
        return _matrix_to_half_blocks(qr.get_matrix(), border=0)
    except Exception:
        pass

    qrencode_bin = shutil.which("qrencode")
    if qrencode_bin:
        try:
            proc = subprocess.run(
                [qrencode_bin, "-t", "ANSIUTF8", "-m", "1", url],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.rstrip()
        except Exception:
            pass

    try:
        matrix = _encode_qr_matrix_pure(url)
        return _matrix_to_half_blocks(matrix, border=2)
    except Exception:
        return ""


def write_env_credentials(env_path: str, app_id: str, app_secret: str, *, flavor: str = "") -> str:
    """Safely upsert FEISHU_APP_ID / FEISHU_APP_SECRET into an env file atomically."""
    abs_path = os.path.abspath(os.path.expanduser(env_path))
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    existing_lines = []
    if os.path.isfile(abs_path):
        with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
            existing_lines = f.read().splitlines()

    updates = {
        "FEISHU_APP_ID": app_id.strip(),
        "FEISHU_APP_SECRET": app_secret.strip(),
    }
    if flavor:
        updates["FEISHU_BOT_FLAVOR"] = flavor.strip()

    seen = set()
    out_lines = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                out_lines.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        out_lines.append(line)

    for k, v in updates.items():
        if k not in seen:
            out_lines.append(f"{k}={v}")

    tmp_path = abs_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write("\n".join(out_lines) + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, abs_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return abs_path


def run_qr_registration(
    *,
    domain: str = "feishu",
    timeout_seconds: int = 300,
    post_fn: Callable[[str, Dict[str, str]], Tuple[int, Dict[str, Any]]] = _post_form,
    sleep_fn: Callable[[float], None] = time.sleep,
    qr_printer: Optional[Callable[[str, str, str], None]] = None,
) -> Dict[str, str]:
    """Execute init -> begin -> poll against Feishu/Lark app registration endpoint."""
    endpoint = REGISTRATION_ENDPOINTS.get(domain.lower(), REGISTRATION_ENDPOINTS["feishu"])

    st1, init_data = post_fn(endpoint, {"action": "init"})
    if st1 != 200 or not init_data.get("nonce"):
        raise RuntimeError(f"初始化扫码会话失败 (HTTP {st1}): {init_data.get('error') or init_data}")

    st2, begin_data = post_fn(
        endpoint,
        {
            "action": "begin",
            "nonce": str(init_data["nonce"]),
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id",
        },
    )
    device_code = str(begin_data.get("device_code") or "").strip()
    verify_url = str(begin_data.get("verification_uri_complete") or begin_data.get("verification_uri") or "").strip()
    user_code = str(begin_data.get("user_code") or "").strip()
    if st2 != 200 or not device_code or not verify_url:
        raise RuntimeError(f"获取扫码链接失败 (HTTP {st2}): {begin_data.get('error') or begin_data}")

    if qr_printer is not None:
        qr_printer(verify_url, user_code, domain)
    else:
        qr_art = render_qr_terminal(verify_url)
        print("\n==========================================")
        print("📱 请使用手机「飞书」App 扫描下方二维码一键创建并配置机器人：")
        print("==========================================")
        if qr_art:
            print(qr_art)
        else:
            print("（可直接复制下方链接到飞书或浏览器打开）")
        print(f"\n🔗 授权链接: {verify_url}")
        if user_code:
            print(f"🔑 确认码: {user_code}")
        print(f"⏳ 等待手机端扫码确认（超时 {timeout_seconds} 秒，按 Ctrl+C 可取消）...\n")

    interval = max(2, int(begin_data.get("interval") or 5))
    expires_in = int(begin_data.get("expires_in") or timeout_seconds)
    deadline = time.monotonic() + min(timeout_seconds, expires_in)

    while time.monotonic() < deadline:
        sleep_fn(interval)
        try:
            st3, poll_data = post_fn(
                endpoint,
                {"action": "poll", "device_code": device_code},
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as net_err:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"等待飞书扫码轮询因网络波动超时: {net_err}") from net_err
            continue
        if st3 == 200 and poll_data.get("client_id") and poll_data.get("client_secret"):
            user_info = poll_data.get("user_info") if isinstance(poll_data.get("user_info"), dict) else {}
            return {
                "app_id": str(poll_data["client_id"]).strip(),
                "app_secret": str(poll_data["client_secret"]).strip(),
                "open_id": str(user_info.get("open_id") or "").strip(),
            }

        err = str(poll_data.get("error") or "").strip()
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval += 5
            continue
        if err in ("access_denied", "expired_token"):
            raise RuntimeError(f"扫码授权未完成: {err}")
        if st3 >= 500:
            continue
        if err:
            raise RuntimeError(f"扫码轮询返回错误 (HTTP {st3}): {err}")

    raise TimeoutError("等待飞书扫码超时，请重试或改为手动输入 App ID / App Secret。")


def main() -> int:
    parser = argparse.ArgumentParser(description="飞书开放平台扫码一键创建并配置机器人凭据")
    parser.add_argument("--env-file", default=".env", help="写入凭据的目标 .env 文件路径")
    parser.add_argument("--domain", choices=["feishu", "lark"], default="feishu", help="平台版本：feishu(国内) 或 lark(海外)")
    parser.add_argument("--flavor", default="", help="可选：写入 FEISHU_BOT_FLAVOR (cli|desktop)")
    parser.add_argument("--timeout", type=int, default=300, help="等待扫码确认的超时秒数")
    args = parser.parse_args()

    try:
        creds = run_qr_registration(domain=args.domain, timeout_seconds=args.timeout)
        saved = write_env_credentials(
            args.env_file,
            creds["app_id"],
            creds["app_secret"],
            flavor=args.flavor,
        )
        masked_id = creds["app_id"][:8] + "…" if len(creds["app_id"]) > 8 else creds["app_id"]
        print(f"✅ 飞书机器人创建并授权成功！App ID: {masked_id}")
        print(f"✅ 已安全写入配置文件: {saved}")
        return 0
    except KeyboardInterrupt:
        print("\n⚠️ 已取消飞书扫码配置。")
        return 130
    except Exception as exc:
        print(f"❌ 飞书扫码配置失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
