"""Voice synthesis and native Feishu voice message reply service."""
import os
import re
import uuid
import tempfile
import asyncio
import subprocess
import io
import wave
import threading
from typing import Optional, Tuple

import edge_tts
from config import TTS_VOICE, ENABLE_VOICE_REPLY
from logger import log
from lark_client import upload_file_sdk, upload_file_bytes_sdk, reply_voice_sdk, send_voice_to_chat_sdk

# Serialize TTS + ffmpeg conversion to prevent CPU saturation on Raspberry Pi / edge nodes
_TTS_SEMAPHORE = asyncio.Semaphore(1)
_WHISPER_MODEL = None
_WHISPER_MODEL_LOCK = threading.Lock()


def clean_text_for_speech(text: str, max_chars: int = 180) -> str:
    """Prepares markdown/raw LLM text for natural Chinese TTS speech."""
    if not text:
        return ""

    s = text

    # Remove think blocks / system blocks if any
    s = re.sub(r'<think>.*?</think>', '', s, flags=re.DOTALL)

    # Replace fenced code blocks with spoken placeholder
    s = re.sub(r'```[\w]*\n[\s\S]*?```', '，相关代码内容已在消息卡片中列出。', s)

    # Remove inline code `...`
    s = re.sub(r'`([^`]+)`', r'\1', s)

    # Remove markdown images ![alt](url) and links [text](url) -> text
    s = re.sub(r'!\[.*?\]\(.*?\)', '', s)
    s = re.sub(r'\[(.*?)\]\(.*?\)', r'\1', s)

    # Remove URLs
    s = re.sub(r'https?://\S+', '', s)

    # Remove headers (#, ##), bold (**), italic (*), strike (~~), blockquotes (>)
    s = re.sub(r'^[ \t]*#{1,6}\s*', '', s, flags=re.MULTILINE)
    s = re.sub(r'\*\*(.*?)\*\*', r'\1', s)
    s = re.sub(r'\*(.*?)\*', r'\1', s)
    s = re.sub(r'~~(.*?)~~', r'\1', s)
    s = re.sub(r'^[ \t]*>\s*', '', s, flags=re.MULTILINE)

    # Remove bullet markers (- , * , 1. )
    s = re.sub(r'^[ \t]*[-*+]\s+', '', s, flags=re.MULTILINE)
    s = re.sub(r'^[ \t]*\d+\.\s+', '', s, flags=re.MULTILINE)

    # Remove emojis and common non-speech symbols
    emoji_pattern = re.compile(
        r'[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF\U0001F900-\U0001F9FF\U0001FA70-\U0001FAFF\U00002600-\U000027BF]+'
    )
    s = emoji_pattern.sub('', s)


    # Normalize whitespace
    s = re.sub(r'\n+', '，', s)
    s = re.sub(r'\s+', ' ', s).strip()
    s = re.sub(r'[，,]{2,}', '，', s)
    s = s.strip('，, ')

    if not s:
        return ""

    # Truncate if speech is overly long
    if len(s) > max_chars:
        # Try cutting at nearest punctuation mark
        cut_idx = max_chars
        for p in ['。', '！', '？', '；', '，', ' ']:
            idx = s.rfind(p, int(max_chars * 0.7), max_chars)
            if idx != -1:
                cut_idx = idx + 1
                break
        s = s[:cut_idx].rstrip('，, ') + "。更多详细内容请在卡片中查看。"

    return s


async def text_to_opus(text: str, voice: Optional[str] = None) -> Tuple[Optional[str], int]:
    """Generates an OPUS voice file using edge-tts streaming pipe -> ffmpeg stdin.
    Eliminates intermediate MP3 disk write/read and serial wait latency.
    Returns (opus_file_path, duration_ms).
    """
    clean_text = clean_text_for_speech(text)
    if not clean_text:
        return None, 0

    voice = voice or TTS_VOICE or "zh-CN-XiaoxiaoNeural"
    temp_dir = tempfile.gettempdir()
    file_id = uuid.uuid4().hex[:10]
    mp3_path = os.path.join(temp_dir, f"tts_{file_id}.mp3")
    opus_path = os.path.join(temp_dir, f"tts_{file_id}.opus")

    def _parse_ffmpeg_duration_ms(stderr_text: str, approx_bytes: int = 0) -> int:
        matches = re.findall(r'time=(\d+):(\d+):(\d+(?:\.\d+)?)', stderr_text or "")
        if matches:
            h, m, s = matches[-1]
            sec = float(h) * 3600.0 + float(m) * 60.0 + float(s)
            return max(1000, int(sec * 1000))
        if approx_bytes > 0:
            # 24kHz 48kbps MP3 stream from edge-tts is ~6000 bytes/sec
            return max(1000, int((approx_bytes / 6000.0) * 1000))
        return 0

    try:
        async with _TTS_SEMAPHORE:
            communicate = edge_tts.Communicate(clean_text, voice)

            # Fast path: zero-temp-MP3 streaming pipe directly into ffmpeg stdin
            if hasattr(communicate, "stream"):
                ff_proc = None
                try:
                    ff_proc = await asyncio.create_subprocess_exec(
                        "ffmpeg", "-y", "-f", "mp3", "-i", "pipe:0",
                        "-c:a", "libopus", "-b:a", "32k", "-vbr", "on",
                        opus_path,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stderr_task = asyncio.create_task(ff_proc.stderr.read())
                    total_audio_bytes = 0

                    async def _pump_tts_to_ffmpeg():
                        nonlocal total_audio_bytes
                        async for chunk in communicate.stream():
                            if isinstance(chunk, dict) and chunk.get("type") == "audio":
                                data = chunk.get("data")
                                if data and ff_proc.stdin and not ff_proc.stdin.is_closing():
                                    total_audio_bytes += len(data)
                                    ff_proc.stdin.write(data)
                                    await ff_proc.stdin.drain()
                        if ff_proc.stdin and not ff_proc.stdin.is_closing():
                            ff_proc.stdin.close()
                            try:
                                await ff_proc.stdin.wait_closed()
                            except Exception:
                                pass
                        await ff_proc.wait()

                    await asyncio.wait_for(_pump_tts_to_ffmpeg(), timeout=30.0)
                    stderr_raw = await asyncio.wait_for(stderr_task, timeout=5.0)
                    stderr_str = stderr_raw.decode("utf-8", errors="ignore")

                    if total_audio_bytes > 0 and ff_proc.returncode == 0 and os.path.exists(opus_path) and os.path.getsize(opus_path) > 0:
                        duration_ms = _parse_ffmpeg_duration_ms(stderr_str, approx_bytes=total_audio_bytes)
                        return opus_path, max(1000, duration_ms)
                    log.warning(
                        f"[VoiceService] Streaming pipe fallback triggered (bytes={total_audio_bytes}, rc={ff_proc.returncode})"
                    )
                except Exception as stream_err:
                    log.warning(f"[VoiceService] Streaming TTS pipe error, falling back to file mode: {stream_err}")
                finally:
                    if ff_proc is not None and ff_proc.returncode is None:
                        try:
                            ff_proc.kill()
                            await ff_proc.wait()
                        except Exception:
                            pass

            # Fallback path: file-based save + ffmpeg (also supports mocks that only implement .save)
            communicate_fb = edge_tts.Communicate(clean_text, voice)
            await asyncio.wait_for(communicate_fb.save(mp3_path), timeout=25.0)

            if not os.path.exists(mp3_path) or os.path.getsize(mp3_path) == 0:
                log.error("[VoiceService] edge-tts output file is empty")
                return None, 0

            mp3_size = os.path.getsize(mp3_path)
            loop = asyncio.get_running_loop()
            cmd_convert = [
                "ffmpeg", "-y", "-i", mp3_path,
                "-c:a", "libopus", "-b:a", "32k", "-vbr", "on",
                opus_path
            ]
            proc = await loop.run_in_executor(
                None,
                lambda: subprocess.run(cmd_convert, capture_output=True, text=True, timeout=25)
            )
            if proc.returncode != 0 or not os.path.exists(opus_path):
                log.error(f"[VoiceService] ffmpeg conversion failed: {proc.stderr}")
                return None, 0

            duration_ms = _parse_ffmpeg_duration_ms(proc.stderr or "", approx_bytes=mp3_size)
            if duration_ms <= 0:
                cmd_probe = [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", opus_path
                ]
                probe_res = await loop.run_in_executor(
                    None,
                    lambda: subprocess.run(cmd_probe, capture_output=True, text=True, timeout=15)
                )
                duration_sec = 0.0
                try:
                    duration_sec = float(probe_res.stdout.strip())
                except Exception:
                    pass
                duration_ms = max(1000, int(duration_sec * 1000))

            return opus_path, duration_ms

    except Exception as e:
        log.error(f"[VoiceService] text_to_opus failed: {e}")
        if os.path.exists(opus_path):
            try:
                os.remove(opus_path)
            except Exception:
                pass
        return None, 0
    finally:
        if os.path.exists(mp3_path):
            try:
                os.remove(mp3_path)
            except Exception:
                pass


async def text_to_opus_bytes(text: str, voice: Optional[str] = None) -> Tuple[Optional[bytes], int]:
    """Synthesize and encode directly through memory pipes for Feishu upload."""
    clean_text = clean_text_for_speech(text)
    if not clean_text:
        return None, 0
    voice = voice or TTS_VOICE or "zh-CN-XiaoxiaoNeural"
    communicate = edge_tts.Communicate(clean_text, voice)
    if not hasattr(communicate, "stream"):
        return None, 0

    ff_proc = None
    try:
        async with _TTS_SEMAPHORE:
            ff_proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-f", "mp3", "-i", "pipe:0",
                "-c:a", "libopus", "-b:a", "32k", "-vbr", "on",
                "-f", "opus", "pipe:1",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_task = asyncio.create_task(ff_proc.stdout.read())
            stderr_task = asyncio.create_task(ff_proc.stderr.read())

            async def _feed():
                async for chunk in communicate.stream():
                    if isinstance(chunk, dict) and chunk.get("type") == "audio" and chunk.get("data"):
                        ff_proc.stdin.write(chunk["data"])
                        await ff_proc.stdin.drain()
                ff_proc.stdin.close()
                await ff_proc.stdin.wait_closed()
                await ff_proc.wait()

            await asyncio.wait_for(_feed(), timeout=35.0)
            opus_data, stderr_raw = await asyncio.gather(stdout_task, stderr_task)
            if ff_proc.returncode != 0 or not opus_data:
                log.warning(f"[VoiceService] In-memory ffmpeg conversion failed: {stderr_raw[-400:]!r}")
                return None, 0
            stderr_text = stderr_raw.decode("utf-8", errors="ignore")
            matches = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", stderr_text)
            duration_ms = 0
            if matches:
                h, m, sec = matches[-1]
                duration_ms = int((int(h) * 3600 + int(m) * 60 + float(sec)) * 1000)
            if duration_ms <= 0:
                duration_ms = max(1000, int(len(opus_data) / 4000 * 1000))
            return opus_data, max(1000, duration_ms)
    except Exception as e:
        log.warning(f"[VoiceService] In-memory TTS failed: {e}")
        return None, 0
    finally:
        if ff_proc is not None and ff_proc.returncode is None:
            try:
                ff_proc.kill()
                await ff_proc.wait()
            except Exception:
                pass


async def send_native_voice_reply(message_id: str, chat_id: str, text: str, api_client=None) -> bool:
    """Generates voice for `text` and delivers it to Feishu as a native audio voice message."""
    if not ENABLE_VOICE_REPLY:
        log.info("[VoiceService] Native voice reply is disabled in config")
        return False

    opus_data, duration_ms = await text_to_opus_bytes(text)
    opus_path = None
    if not opus_data or duration_ms <= 0:
        # Compatibility fallback for edge-tts implementations without stream().
        opus_path, duration_ms = await text_to_opus(text)
        if not opus_path or duration_ms <= 0:
            return False

    loop = asyncio.get_running_loop()
    try:
        # Step 1: Upload OPUS file to Lark via Lark OpenAPI
        file_key = await loop.run_in_executor(
            None,
            lambda: (
                upload_file_bytes_sdk(opus_data, "reply.opus", file_type="opus", duration_ms=duration_ms)
                if opus_data else upload_file_sdk(opus_path, file_type="opus", duration_ms=duration_ms)
            )
        )
        if not file_key:
            log.error("[VoiceService] Failed to upload opus file to Feishu")
            return False

        log.info(f"[VoiceService] Voice uploaded successfully (key={file_key}, duration={duration_ms}ms)")

        # Step 2: Send native voice reply (msg_type='audio')
        ok = False
        if message_id and str(message_id).startswith("om_"):
            ok = await loop.run_in_executor(
                None,
                lambda: reply_voice_sdk(message_id, file_key)
            )

        if not ok and chat_id:
            ok = await loop.run_in_executor(
                None,
                lambda: send_voice_to_chat_sdk(chat_id, file_key)
            )

        if ok:
            log.info(f"[VoiceService] Native voice message sent to Feishu (chat={chat_id}, reply_to={message_id})")
        return ok

    except Exception as e:
        log.error(f"[VoiceService] send_native_voice_reply error: {e}")
        return False
    finally:
        opus_data = None
        if opus_path and os.path.exists(opus_path):
            try:
                os.remove(opus_path)
            except Exception:
                pass


def transcribe_audio_file(audio_path: str) -> str:
    """Prefer local INT8 faster-whisper; fall back to Google speech recognition if unavailable."""
    if not audio_path or not os.path.exists(audio_path):
        return ""
    try:
        # Decode to mono 16kHz PCM in memory; avoid an intermediate WAV on disk.
        res = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", audio_path, "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "pipe:1"],
            capture_output=True, timeout=20,
        )
        if res.returncode != 0 or not res.stdout:
            log.error(f"[VoiceService] ASR ffmpeg conversion failed: {res.stderr.decode('utf-8', errors='ignore')}")
            return ""

        try:
            import numpy as np
            from faster_whisper import WhisperModel
            global _WHISPER_MODEL, _WHISPER_MODEL_LOCK
            if _WHISPER_MODEL is None:
                model_name = os.environ.get("FASTER_WHISPER_MODEL", "base")
                with _WHISPER_MODEL_LOCK:
                    if _WHISPER_MODEL is None:
                        _WHISPER_MODEL = WhisperModel(
                            model_name,
                            device=os.environ.get("FASTER_WHISPER_DEVICE", "cpu"),
                            compute_type=os.environ.get("FASTER_WHISPER_COMPUTE_TYPE", "int8"),
                        )
            audio = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
            with _WHISPER_MODEL_LOCK:
                segments, _ = _WHISPER_MODEL.transcribe(audio, language="zh", beam_size=1, vad_filter=True)
                text = "".join(segment.text for segment in segments).strip()
            if text:
                return text
        except ImportError:
            log.info("[VoiceService] faster-whisper unavailable; using Google ASR fallback")
        except Exception as whisper_err:
            log.warning(f"[VoiceService] Local faster-whisper failed; using Google ASR fallback: {whisper_err}")

        import speech_recognition as sr
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes(res.stdout)
        wav_buffer.seek(0)
        recognizer = sr.Recognizer()
        with sr.AudioFile(wav_buffer) as source:
            audio_data = recognizer.record(source)
        text = recognizer.recognize_google(audio_data, language="zh-CN")
        return text.strip() if text else ""
    except Exception as e:
        log.error(f"[VoiceService] ASR transcription error: {e}")
        return ""
