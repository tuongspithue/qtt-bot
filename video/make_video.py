#!/usr/bin/env python3
"""Dựng video phân tích 3–5 phút cho Trang Quảng Trị Vươn Mình.

Đầu vào: job.json (xem video/example_job.json). Đầu ra: out/video.mp4 + out/result.json.
Dự phòng theo tầng:
  - Giọng đọc: edge-tts (thử lại 3 lần) → gTTS → im lặng cho đoạn đó.
  - Ảnh nền: ảnh CC trên Wikimedia Commons (có ghi tác giả, giấy phép); không có → màu nền.
  - Emoji: chuyển động nhẹ (lên xuống); lỗi → emoji đứng yên.
  - Chuyển động: zoom chậm; lỗi → ảnh tĩnh.
  - Nhạc nền: video/music/bg.mp3 nếu có; không có → nhạc pad tổng hợp (không bản quyền).
  - Đăng: chỉ đăng khi DRY_RUN=0 và có token.
"""
import array, json, math, os, re, shutil, subprocess, sys, tempfile, textwrap, time, wave
from pathlib import Path

W, H, FPS = 1280, 720, 25
HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("OUT_DIR", HERE / "out"))
TEMPO = float(os.environ.get("TEMPO", "1.2"))  # tốc độ đọc giọng gTTS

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


# ---------- giọng đọc ----------
def tts_edge(text, dest, voice, rate):
    import asyncio
    import edge_tts

    async def _go():
        await edge_tts.Communicate(text, voice, rate=rate).save(str(dest))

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
    try:
        from gtts import gTTS
        gTTS(text=text, lang="vi", slow=False).save(str(dest))
        return dest.exists() and dest.stat().st_size > 1000
    except Exception as e:
        print(f"[gtts] lỗi: {e}", file=sys.stderr)
        return False


def tts(text, dest, voice, rate):
    """Trả về (ok, engine)."""
    if tts_edge(text, dest, voice, rate):
        return True, "edge"
    if tts_gtts(text, dest):
        return True, "gtts"
    return False, "none"


def emoji_clean(text):
    return re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", text).strip()


# ---------- hình ảnh ----------
def render_emoji(ch, size):
    """Emoji màu (Noto Color Emoji), trả về ảnh RGBA hoặc None."""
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


LOCAL_KEYS = ["Đồng Hới", "Dong Hoi", "Quảng Bình", "Quang Binh", "Quảng Trị", "Quang Tri"]


def fetch_bg_image(queries, dest):
    """Tìm ảnh JPEG có giấy phép CC/công cộng trên Wikimedia Commons.
    Trả về dòng ghi nguồn (tác giả, giấy phép) hoặc '' nếu không tìm được."""
    import requests
    from html import unescape
    headers = {"User-Agent": "QuangTriVuonMinh-bot/1.0 (Facebook video; contact via page)"}
    for q in queries:
        try:
            r = requests.get("https://commons.wikimedia.org/w/api.php", params={
                "action": "query", "generator": "search", "gsrsearch": q,
                "gsrnamespace": 6, "gsrlimit": 12, "prop": "imageinfo",
                "iiprop": "url|extmetadata|mime", "iiurlwidth": 1280, "format": "json"},
                headers=headers, timeout=30)
            pages = (r.json().get("query") or {}).get("pages") or {}
            for pg in sorted(pages.values(), key=lambda p: p.get("index", 0)):
                title = pg.get("title", "")
                if not any(k.lower() in title.lower() for k in LOCAL_KEYS):
                    continue  # chỉ nhận ảnh có tên liên quan đến địa phương
                info = (pg.get("imageinfo") or [{}])[0]
                if info.get("mime") != "image/jpeg" or not info.get("thumburl"):
                    continue
                meta = info.get("extmetadata") or {}
                lic = (meta.get("LicenseShortName") or {}).get("value", "")
                if not (lic.startswith("CC") or "Public domain" in lic):
                    continue
                artist = re.sub(r"<[^>]+>", "", (meta.get("Artist") or {}).get("value", ""))
                img = requests.get(info["thumburl"], headers=headers, timeout=60)
                if img.status_code != 200 or len(img.content) < 20000:
                    continue
                dest.write_bytes(img.content)
                artist = unescape(artist).split("\n")[0].strip()[:120] or "không rõ tác giả"
                name = re.sub(r"^File:", "", title).rsplit(".", 1)[0]
                return f"Ảnh nền: \"{name}\", {lic}, nguồn Wikimedia Commons"
        except Exception as e:
            print(f"[ảnh] {q}: {e}", file=sys.stderr)
    return ""


def draw_frame(section, path, bg, bgimg=None, baked=False):
    from PIL import Image, ImageDraw, ImageFont
    if bgimg is not None:
        shade = Image.new("RGBA", (W, H), (0, 0, 0, 150))
        img = Image.alpha_composite(bgimg.convert("RGBA"), shade).convert("RGB")
    else:
        img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)
    fpath = first_existing(FONT_CANDIDATES)
    bold = ImageFont.truetype(fpath, 58) if fpath else ImageFont.load_default()
    body = ImageFont.truetype(fpath, 38) if fpath else ImageFont.load_default()
    draw.rectangle([0, H - 14, W, H], fill=(255, 193, 7))
    emo = section.get("emoji", "")
    # Câu "Hook" chỉ là nhãn mở đầu: không hiện lên hình và không đọc thành tiếng
    raw_head = section.get("heading", "")
    head = "" if raw_head.strip().lower() == "hook" else emoji_clean(raw_head)
    x0 = 70
    if emo:
        x0 = 154  # chừa chỗ cho emoji
        if baked:
            emo_img = render_emoji(emo, 64)
            if emo_img is not None:
                img.paste(emo_img, (70, 66), emo_img)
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


def motion_clip(png, seconds, dest, motion=True, emo=None):
    frames = max(1, int(seconds * FPS))
    fade = f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(0, seconds - 0.4):.2f}:d=0.4"
    zoom = f"zoompan=z='min(zoom+0.0006,1.08)':d={frames}:s={W}x{H}:fps={FPS}"
    codec = ["-t", f"{seconds:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "veryfast", str(dest)]
    if not motion:
        run(["ffmpeg", "-y", "-loop", "1", "-i", str(png),
             "-vf", f"fps={FPS},{fade}"] + codec)
        return
    if emo:
        fc = (f"[0:v]{zoom}[bg];[1:v]format=rgba[e];"
              f"[bg][e]overlay=x=70:y='66+8*sin(2*PI*1.2*t)':shortest=1,{fade}[v]")
        run(["ffmpeg", "-y", "-loop", "1", "-i", str(png), "-loop", "1", "-i", str(emo),
             "-filter_complex", fc, "-map", "[v]"] + codec)
    else:
        run(["ffmpeg", "-y", "-loop", "1", "-i", str(png), "-vf", f"{zoom},{fade}"] + codec)


# ---------- nhạc nền tổng hợp (tự tạo, không bản quyền) ----------
def make_music(dest, rate=44100):
    chords = [(261.63, 329.63, 392.00), (220.00, 261.63, 329.63),
              (174.61, 220.00, 261.63), (196.00, 246.94, 293.66)]  # C, Am, F, G
    seg = 4.0
    n = int(4 * seg * rate)
    buf = array.array("h")
    for i in range(n):
        t = i / rate
        k = int(t // seg) % 4
        tt = t - int(t // seg) * seg
        env = min(1.0, tt / 0.8) * min(1.0, (seg - tt) / 0.8)
        pad = sum(math.sin(2 * math.pi * f * t) for f in chords[k]) / 3
        v = 0.06 * env * pad
        step = int(tt / 0.5)
        ts = tt - step * 0.5
        note = chords[k][step % 3] * 2
        v += 0.05 * math.exp(-ts * 6) * math.sin(2 * math.pi * note * ts)
        s = int(max(-1.0, min(1.0, v)) * 30000)
        buf.append(s)
        buf.append(s)
    with wave.open(str(dest), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(buf.tobytes())


# ---------- dựng video ----------
def build(job):
    from PIL import Image, ImageOps
    OUT.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vid_"))
    bg_default = job.get("bg", "#B71C1C")
    sections = job["sections"]
    warnings = []
    clips, voices, engines = [], [], []
    voice = job.get("voice", "vi-VN-HoaiMyNeural")
    rate = job.get("rate", "+25%")

    credit = ""
    bgimg = None
    if job.get("image_queries"):
        photo = work / "bgphoto.jpg"
        credit = fetch_bg_image(job["image_queries"], photo)
        if credit:
            bgimg = ImageOps.fit(Image.open(photo).convert("RGB"), (W, H))
        else:
            warnings.append("không tìm được ảnh nền phù hợp: dùng màu nền")

    for i, sec in enumerate(sections):
        png = work / f"s{i}.png"  # bản có emoji sẵn (dự phòng)
        draw_frame(sec, png, sec.get("bg", bg_default), bgimg, baked=True)
        emo_img = render_emoji(sec.get("emoji", ""), 64) if sec.get("emoji") else None
        emo_path = None
        src = png
        if emo_img is not None:
            emo_path = work / f"e{i}.png"
            emo_img.save(emo_path)
            src = work / f"m{i}.png"  # bản không có emoji, emoji chạy riêng
            draw_frame(sec, src, sec.get("bg", bg_default), bgimg, baked=False)

        raw = work / f"v{i}.mp3"
        head = sec.get("heading", "")
        if head.strip().lower() == "hook":
            head = ""
        text = f"{head}, {sec.get('text', '')}" if head else sec.get("text", "")
        text = re.sub(r"[:;—–]", ",", text)
        has_voice, engine = tts(emoji_clean(text), raw, voice, rate)
        engines.append(engine)
        if has_voice:
            sped = work / f"vs{i}.wav"
            cmd = ["ffmpeg", "-y", "-i", str(raw)]
            if engine != "edge":  # edge-tts đã chỉnh tốc độ qua rate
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
            motion_clip(src, secs, clip, motion=True, emo=emo_path)
        except subprocess.CalledProcessError:
            try:
                warnings.append(f"đoạn {i + 1}: emoji không chuyển động")
                motion_clip(png, secs, clip, motion=True)
            except subprocess.CalledProcessError:
                warnings.append(f"đoạn {i + 1}: chuyển động lỗi, dùng ảnh tĩnh")
                motion_clip(png, secs, clip, motion=False)
        clips.append((clip, secs))

    listfile = work / "clips.txt"
    listfile.write_text("".join(f"file '{c.as_posix()}'\n" for c, _ in clips))
    silent_video = work / "video.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
         "-c", "copy", str(silent_video)])

    vlist = work / "voices.txt"
    vlist.write_text("".join(f"file '{v.as_posix()}'\n" for v in voices))
    narr = work / "narr.wav"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(vlist), str(narr)])
    total = duration(silent_video)
    warnings.append("giọng đọc: " + ", ".join(sorted(set(engines))))

    music = HERE / "music" / "bg.mp3"
    bgm = work / "bgm.wav"
    if music.exists():
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(music), "-t", f"{total:.2f}",
             "-filter:a", "volume=0.12", "-ar", "44100", "-ac", "2", str(bgm)])
    else:
        pad = work / "pad.wav"
        make_music(pad)
        warnings.append("không có nhạc nền riêng: dùng nhạc pad tổng hợp (không bản quyền)")
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(pad), "-t", f"{total:.2f}",
             "-filter:a", "volume=0.6", "-ar", "44100", "-ac", "2", str(bgm)])

    final = OUT / "video.mp4"
    run(["ffmpeg", "-y", "-i", str(silent_video), "-i", str(narr), "-i", str(bgm),
         "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=first:weights=1 0.5[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
         "-shortest", str(final)])
    secs_total = duration(final)
    if secs_total < 180 or secs_total > 330:
        warnings.append(f"thời lượng {secs_total:.0f}s ngoài khoảng 3–5 phút")
    shutil.rmtree(work, ignore_errors=True)
    return final, secs_total, warnings, credit


def upload(video, job, credit):
    import requests
    token = os.environ.get(job.get("token_secret", "FB_PAGE_TOKEN_KTXH"), "")
    if not token:
        raise RuntimeError("thiếu Page token")
    page = job.get("page_id") or os.environ.get("FB_PAGE_ID", "")
    url = f"https://graph-video.facebook.com/v23.0/{page}/videos"
    desc = job.get("description", "") + (f"\n\n{credit}" if credit else "")
    with open(video, "rb") as f:
        r = requests.post(url, data={"title": job.get("title", ""),
                                     "description": desc,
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
        video, secs, warns, credit = build(job)
        result.update(ok=True, seconds=round(secs), warnings=warns, file=str(video))
        if credit:
            result["credit"] = credit
        dry = os.environ.get("DRY_RUN", job.get("dry_run", "1")) not in ("0", False, "false")
        if dry:
            result["note"] = "DRY_RUN: chỉ dựng, chưa đăng"
        else:
            result["fb_video_id"] = upload(video, job, credit)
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
