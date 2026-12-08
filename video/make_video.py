#!/usr/bin/env python3
"""Dựng video phân tích 3–5 phút cho Trang Quảng Trị Vươn Mình.

Đầu vào: job.json (xem video/example_job.json). Đầu ra: out/video.mp4 + out/result.json.
Dự phòng theo tầng:
  - Giọng đọc: gTTS; lỗi một đoạn → đoạn đó chạy im lặng, vẫn hiện chữ.
  - Chuyển động: zoom chậm; lỗi → ảnh tĩnh.
  - Nhạc nền: video/music/bg.mp3 nếu có; không có → âm nền tổng hợp.
  - Đăng: chỉ đăng khi DRY_RUN=0 và có token; lỗi đăng → result.json ghi lỗi, video vẫn còn trong artifact.
"""
import json, os, re, shutil, subprocess, sys, tempfile, textwrap
from pathlib import Path

W, H, FPS = 1280, 720, 25
HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("OUT_DIR", HERE / "out"))
TEMPO = float(os.environ.get("TEMPO", "1.2"))  # tốc độ đọc (mặc định 1.2)

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]
EMOJI_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
]


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nk=1:nw=1", str(path)],
        capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


def first_existing(paths):
    return next((p for p in paths if os.path.exists(p)), None)


def tts_edge(text, dest, voice, rate):
    """Giọng Microsoft (edge-tts), tự nhiên hơn; trả về True nếu thành công."""
    import asyncio
    import edge_tts

    async def _go():
        await edge_tts.Communicate(text, voice, rate=rate).save(str(dest))

    import time
    for attempt in range(1, 4):  # dịch vụ hay ngắt kết nối tạm thời: thử lại có nghỉ
        try:
            asyncio.run(_go())
            if dest.exists() and dest.stat().st_size > 1000:
                return True
        except Exception as e:
            print(f"[edge-tts] lần {attempt} lỗi: {e}", file=sys.stderr)
        time.sleep(3 * attempt)
    return False


def tts_gtts(text, dest):
    """Giọng Google (gTTS) — dự phòng."""
    try:
        from gtts import gTTS
        gTTS(text=text, lang="vi", slow=False).save(str(dest))
        return dest.exists() and dest.stat().st_size > 1000
    except Exception as e:  # mạng hoặc dịch vụ lỗi
        print(f"[gtts] lỗi: {e}", file=sys.stderr)
        return False


def tts(text, dest, voice, rate):
    """Trả về (ok, engine). Thứ tự: edge-tts → gTTS → im lặng (xử lý ở build)."""
    if tts_edge(text, dest, voice, rate):
        return True, "edge"
    if tts_gtts(text, dest):
        return True, "gtts"
    return False, "none"


def emoji_clean(text):
    return re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", text).strip()


def render_emoji(ch, size):
    """Vẽ emoji màu bằng Noto Color Emoji (bitmap 109px), trả về ảnh RGBA hoặc None."""
    from PIL import Image, ImageDraw, ImageFont
    fpath = first_existing(EMOJI_FONT_CANDIDATES)
    if not fpath or not ch:
        return None
    try:
        font = ImageFont.truetype(fpath, 109)
        canvas = Image.new("RGBA", (136, 128), (0, 0, 0, 0))
        ImageDraw.Draw(canvas).text((0, 0), ch, font=font, embedded_color=True)
        bbox = canvas.getbbox()
        if not bbox:
            return None
        return canvas.crop(bbox).resize((size, size))
    except Exception:
        return None


def draw_frame(section, path, bg):
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)
    fpath = first_existing(FONT_CANDIDATES)
    bold = ImageFont.truetype(fpath, 58) if fpath else ImageFont.load_default()
    body = ImageFont.truetype(fpath, 38) if fpath else ImageFont.load_default()
    # Vùng vàng nhận diện
    draw.rectangle([0, H - 14, W, H], fill=(255, 193, 7))
    emo = section.get("emoji", "")
    head = emoji_clean(section.get("heading", ""))
    x0 = 70
    emo_img = render_emoji(emo, 64) if emo else None
    if emo_img is not None:
        img.paste(emo_img, (x0, 66), emo_img)
        x0 += 84
    elif emo:
        head = head  # máy không có font emoji: bỏ biểu tượng, giữ chữ
    draw.text((x0, 70), head, font=bold, fill=(255, 255, 255))
    lines = []
    for para in str(section.get("text", "")).split("\n"):
        lines += textwrap.wrap(emoji_clean(para), width=44) or [""]
    y = 210
    for ln in lines[:10]:
        draw.text((70, y), ln, font=body, fill=(255, 255, 255))
        y += 54
    draw.text((70, H - 96), "Quảng Trị Vươn Mình", font=body, fill=(255, 220, 120))
    img.save(path)


def motion_clip(png, seconds, dest, motion=True):
    frames = max(1, int(seconds * FPS))
    if motion:
        vf = (f"zoompan=z='min(zoom+0.0006,1.08)':d={frames}:s={W}x{H}:fps={FPS},"
              f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(0, seconds - 0.4):.2f}:d=0.4")
    else:
        vf = (f"fps={FPS},fade=t=in:st=0:d=0.4,fade=t=out:st={max(0, seconds - 0.4):.2f}:d=0.4")
    run(["ffmpeg", "-y", "-loop", "1", "-i", str(png), "-vf", vf,
         "-t", f"{seconds:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-preset", "veryfast", str(dest)])


def build(job):
    OUT.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vid_"))
    bg_default = job.get("bg", "#B71C1C")
    sections = job["sections"]
    warnings = []
    clips, voices, engines = [], [], []
    voice = job.get("voice", "vi-VN-HoaiMyNeural")
    rate = job.get("rate", "+25%")

    for i, sec in enumerate(sections):
        png = work / f"s{i}.png"
        draw_frame(sec, png, sec.get("bg", bg_default))
        raw = work / f"v{i}.mp3"
        # Ghép tiêu đề bằng dấu phẩy để giọng đọc không ngắt quá nhiều
        text = f"{sec.get('heading', '')}, {sec.get('text', '')}"
        text = re.sub(r"[:;—–]", ",", text)
        has_voice, engine = tts(emoji_clean(text), raw, voice, rate)
        engines.append(engine)
        if has_voice:
            sped = work / f"vs{i}.wav"
            tempo_f = "" if engine == "edge" else f"-filter:a atempo={TEMPO} "
            cmd = ["ffmpeg", "-y", "-i", str(raw)]
            if tempo_f:
                cmd += ["-filter:a", f"atempo={TEMPO}"]
            cmd += ["-ar", "44100", "-ac", "2", str(sped)]
            run(cmd)
            secs = duration(sped) + 0.3
            voices.append(sped)
        else:
            warnings.append(f"đoạn {i + 1}: không có giọng đọc, chạy im lặng")
            secs = max(6.0, len(str(sec.get("text", "")).split()) / 3.0)
            silent = work / f"vs{i}.wav"
            run(["ffmpeg", "-y", "-f", "lavfi", "-t", f"{secs:.2f}",
                 "-i", "anullsrc=r=44100:cl=stereo", str(silent)])
            voices.append(silent)
        clip = work / f"c{i}.mp4"
        try:
            motion_clip(png, secs, clip, motion=True)
        except subprocess.CalledProcessError:
            warnings.append(f"đoạn {i + 1}: chuyển động lỗi, dùng ảnh tĩnh")
            motion_clip(png, secs, clip, motion=False)
        clips.append((clip, secs))

    # Ghép hình
    listfile = work / "clips.txt"
    listfile.write_text("".join(f"file '{c.as_posix()}'\n" for c, _ in clips))
    silent_video = work / "video.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
         "-c", "copy", str(silent_video)])

    # Ghép giọng đọc
    vlist = work / "voices.txt"
    vlist.write_text("".join(f"file '{v.as_posix()}'\n" for v in voices))
    narr = work / "narr.wav"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(vlist), str(narr)])
    total = duration(silent_video)
    warnings.append("giọng đọc: " + ", ".join(sorted(set(engines))))

    # Nhạc nền
    music = HERE / "music" / "bg.mp3"
    bgm = work / "bgm.wav"
    if music.exists():
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(music), "-t", f"{total:.2f}",
             "-filter:a", "volume=0.12", "-ar", "44100", "-ac", "2", str(bgm)])
    else:
        warnings.append("không có nhạc nền riêng: dùng âm nền tổng hợp")
        run(["ffmpeg", "-y", "-f", "lavfi", "-t", f"{total:.2f}",
             "-i", "aevalsrc=0.05*sin(2*PI*196*t)+0.03*sin(2*PI*294*t):s=44100",
             "-filter:a", "volume=0.5", "-ac", "2", str(bgm)])

    final = OUT / "video.mp4"
    run(["ffmpeg", "-y", "-i", str(silent_video), "-i", str(narr), "-i", str(bgm),
         "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=first:weights=1 0.5[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
         "-shortest", str(final)])
    secs_total = duration(final)
    if secs_total < 120 or secs_total > 330:
        warnings.append(f"thời lượng {secs_total:.0f}s ngoài khoảng 3–5 phút")
    shutil.rmtree(work, ignore_errors=True)
    return final, secs_total, warnings


def upload(video, job):
    import requests
    token = os.environ.get(job.get("token_secret", "FB_PAGE_TOKEN_KTXH"), "")
    if not token:
        raise RuntimeError("thiếu Page token")
    page = job.get("page_id") or os.environ.get("FB_PAGE_ID", "")
    url = f"https://graph-video.facebook.com/v23.0/{page}/videos"
    with open(video, "rb") as f:
        r = requests.post(url, data={"title": job.get("title", ""),
                                     "description": job.get("description", ""),
                                     "access_token": token},
                          files={"source": f}, timeout=900)
    body = r.json()
    if r.status_code != 200 or "id" not in body:
        raise RuntimeError(f"đăng lỗi: {str(body)[:300]}")
    return body["id"]


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result = {"job": job.get("job", ""), "ok": False, "posted": False, "warnings": []}
    try:
        video, secs, warns = build(job)
        result.update(ok=True, seconds=round(secs), warnings=warns, file=str(video))
        dry = os.environ.get("DRY_RUN", job.get("dry_run", "1")) not in ("0", False, "false")
        if dry:
            result["note"] = "DRY_RUN: chỉ dựng, chưa đăng"
        else:
            result["fb_video_id"] = upload(video, job)
            result["posted"] = True
    except Exception as e:
        result["error"] = str(e)[:500]
        print(f"[lỗi] {e}", file=sys.stderr)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
