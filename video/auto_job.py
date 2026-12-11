#!/usr/bin/env python3
"""Bot tự chọn sự kiện, tự tìm thêm nguồn bằng Gemini (có tìm kiếm web), tự kiểm tra và viết job video.
Không có bước nào do người hoặc Claude làm. Kết quả: video/job.json (nếu đạt) và video/out/auto_status.json.
"""
import json, os, re, time, urllib.parse, xml.etree.ElementTree as ET
from pathlib import Path
import requests

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
JOB = HERE / "job.json"
KEY = os.environ.get("GEMINI_API_KEY", "")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
MIN_SOURCES = 2
PAGE_ID = "1468012176388818"
QUERIES = ["Quảng Trị", "Quảng Trị người dân", "Quảng Trị giá cả", "Quảng Trị thời tiết"]
HEADERS = {"User-Agent": "QuangTriVuonMinh-bot/1.0 (Facebook video; contact via page)"}


class Skip(Exception):
    pass


_endpoint = None


def resolve_endpoint():
    """Chọn model Gemini còn hoạt động: thử MODEL trước, nếu 404 thì lấy model flash đầu tiên của khóa."""
    global _endpoint
    if _endpoint:
        return _endpoint
    base = "https://generativelanguage.googleapis.com/v1beta/models"
    try:
        r = requests.get(f"{base}/{MODEL}", params={"key": KEY}, timeout=30)
        if r.status_code == 200:
            _endpoint = f"{base}/{MODEL}:generateContent"
            return _endpoint
    except Exception:
        pass
    r = requests.get(base, params={"key": KEY, "pageSize": 200}, timeout=30)
    if r.status_code != 200:
        raise Skip(f"không lấy được danh sách model: {r.status_code}")
    names = []
    for m in r.json().get("models", []):
        n = m.get("name", "").replace("models/", "")
        if "generateContent" in m.get("supportedGenerationMethods", []) and "flash" in n \
                and not any(x in n for x in ("lite", "image", "tts", "live", "embedding")):
            names.append(n)
    if not names:
        raise Skip("khóa không có model flash nào")
    names.sort(reverse=True)
    _endpoint = f"{base}/{names[0]}:generateContent"
    return _endpoint


def gemini(prompt, grounded=False):
    if not KEY:
        raise Skip("thiếu GEMINI_API_KEY")
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    if grounded:
        body["tools"] = [{"google_search": {}}]
    last = ""
    for attempt in range(3):
        r = requests.post(resolve_endpoint(), params={"key": KEY}, json=body, timeout=180)
        if r.status_code == 200:
            cand = (r.json().get("candidates") or [{}])[0]
            return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        last = f"{r.status_code}: {r.text[:200]}"
        time.sleep(5 * (attempt + 1))
    raise Skip(f"Gemini lỗi {last}")


def parse_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise Skip("Gemini không trả về JSON")
    return json.loads(m.group(0))


def headlines():
    seen, items = set(), []
    for q in QUERIES:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q + " when:1d", "hl": "vi", "gl": "VN", "ceid": "VN:vi"})
        try:
            root = ET.fromstring(requests.get(url, headers=HEADERS, timeout=30).content)
        except Exception:
            continue
        for it in root.iter("item"):
            title = it.findtext("title", "")
            if title and title not in seen:
                seen.add(title)
                items.append({"title": title, "source": it.findtext("source", "")})
    return items[:60]


def verify(articles):
    ok = []
    for a in articles:
        url = a.get("url", "")
        if not url.startswith("http"):
            continue
        try:
            r = requests.get(url, headers=HEADERS, timeout=25, allow_redirects=True)
            if r.status_code == 200 and len(r.text) > 2000:
                ok.append(a)
        except Exception:
            continue
    outlets = {a.get("outlet", "").strip().lower() for a in ok}
    if len(outlets) < MIN_SOURCES:
        raise Skip(f"chỉ {len(outlets)} báo kiểm chứng được (cần {MIN_SOURCES})")
    return ok


def write_status(status):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "auto_status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a", encoding="utf-8") as f:
            f.write(f"skip={'0' if status.get('ok') else '1'}\n")


SCRIPT_RULES = (
    "Viết kịch bản video phân tích 3–5 phút (khoảng 550–700 từ) bằng tiếng Việt, 8–10 đoạn. "
    "Chỉ dùng dữ kiện trong danh sách bài đã cung cấp. Tên người, chức vụ, tên cơ quan, số liệu, ngày tháng phải đúng nguyên văn như trong bài. "
    "Điều bài không nêu thì ghi rõ là 'các báo chưa nêu', không suy đoán. Không kêu gọi like, share, bình luận. "
    "Đoạn đầu heading đúng là 'Hook' và là một câu mở đầu nêu vấn đề lôi cuốn. "
    "Mỗi đoạn có heading (ngắn), text (câu nói tự nhiên, không dùng dấu hai chấm), emoji (một emoji), bg (mã hex tối). "
    "Trả về JSON: {\"title\": \"...\", \"summary\": \"2-3 câu có nguồn\", \"image_queries\": [\"...\"], \"sections\": [...]}. Không trả thêm chữ nào ngoài JSON."
)


def main():
    status = {"ok": False}
    try:
        items = headlines()
        if not items:
            raise Skip("không lấy được tin RSS")
        pick = parse_json(gemini(
            "Dưới đây là tiêu đề tin 24 giờ qua về Quảng Trị (JSON). Chọn MỘT sự kiện có lợi ích thiết thực cho người dân "
            "(giá cả, thủ tục, việc làm, y tế, giáo dục, thời tiết, thiên tai, dự án địa phương). Bỏ qua tin tai nạn cá nhân và tin nhân sự. "
            "Trả về JSON {\"event\": \"...\", \"query\": \"...\"}, hoặc {\"none\": true} nếu không có sự kiện phù hợp. "
            "Không trả thêm chữ nào.\n" + json.dumps(items, ensure_ascii=False)))
        if pick.get("none") or not pick.get("event"):
            raise Skip("hôm nay không có sự kiện phù hợp")
        event = pick["event"]
        status["event"] = event

        found = parse_json(gemini(
            f"Tìm trên web các bài báo tiếng Việt từ nhiều báo chính thống khác nhau về: {event}. "
            "Ưu tiên tin trong 7 ngày gần nhất; có thể dùng tin cũ hơn để làm rõ bối cảnh. Tối đa 6 bài. "
            "Chỉ đưa bài có đường dẫn thật. Trả về JSON {\"articles\": [{\"outlet\": \"tên báo\", \"title\": \"tiêu đề đúng như bài\", "
            "\"url\": \"...\", \"date\": \"dd/mm/yyyy\", \"facts\": [\"dữ kiện bài thực sự nêu\"]}]}. Không trả thêm chữ nào.",
            grounded=True))
        articles = verify(found.get("articles", []))
        status["sources"] = [{"outlet": a.get("outlet"), "title": a.get("title"), "url": a.get("url")} for a in articles]
        facts_text = json.dumps(articles, ensure_ascii=False)

        data = parse_json(gemini(SCRIPT_RULES + "\nDanh sách bài đã kiểm chứng:\n" + facts_text))
        for attempt in range(2):
            check = parse_json(gemini(
                "So sánh kịch bản dưới đây với danh sách bài. Liệt kê mọi tên người, chức vụ, số liệu, ngày tháng, "
                "sự việc không có trong bài. Trả về JSON {\"unsupported\": [\"...\"]} (rỗng nếu đều đúng).\n"
                f"KỊCH BẢN: {json.dumps(data, ensure_ascii=False)}\nBÀI: {facts_text}"))
            bad = check.get("unsupported") or []
            if not bad:
                break
            data = parse_json(gemini(
                SCRIPT_RULES + "\nSửa các chỗ sau, chỉ dùng dữ kiện trong bài: " + json.dumps(bad, ensure_ascii=False)
                + "\nDanh sách bài:\n" + facts_text))
        else:
            raise Skip("kịch bản còn nội dung chưa kiểm chứng sau khi sửa")

        sections = data["sections"]
        sources_lines = "\n".join(f"- {a.get('outlet')}: {a.get('title')}" for a in articles)
        job = {
            "job": "auto-" + time.strftime("%Y-%m-%d"),
            "title": data["title"][:99],
            "description": (f"📌 Mỗi ngày một sự kiện\n\n{data.get('summary','')}\n\nNguồn tham khảo:\n{sources_lines}\n\n"
                            "#QuangTriVuonMinh #MoiNgayMotSuKien"),
            "page_id": PAGE_ID,
            "token_secret": "FB_PAGE_TOKEN_KTXH",
            "voice": "vi-VN-HoaiMyNeural",
            "rate": "+25%",
            "image_queries": data.get("image_queries") or ["Quảng Trị"],
            "category": "Mỗi ngày một sự kiện",
            "dry_run": os.environ.get("DRY_RUN", "1"),
            "sections": sections,
        }
        JOB.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        status["ok"] = True
        status["title"] = job["title"]
    except Skip as e:
        status["skip_reason"] = str(e)
        print(f"[bỏ qua] {e}")
    write_status(status)


if __name__ == "__main__":
    main()
