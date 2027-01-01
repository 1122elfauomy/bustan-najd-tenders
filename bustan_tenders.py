#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
مناقصات بستان نجد — نسخة GitHub المستقلة والمجانية.
يجلب مناقصات اعتماد العامة للزوار، يحلّل المنافسين، يولّد لوحة HTML،
وينبّه تيليجرام بالجديد وقرب الإغلاق. مكتبة Python القياسية فقط.
لا كلمات مرور، لا دخول آلي، لا أسرار في الكود (تيليجرام من متغيرات بيئة).
"""
import csv
import hashlib
import html
import http.cookiejar
import json
import os
import re
import statistics
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
DOCS_DIR = os.path.join(ROOT, "docs")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
ARCHIVE_FILE = os.path.join(DATA_DIR, "awards-archive.json")
SA_TZ = timezone(timedelta(hours=3))

SEARCH_TERMS = ["إنارة", "طاقة شمسية", "كهرباء", "أثاث حضري", "ملاعب", "كشافات"]
CATEGORIES = {
    "إنارة شوارع": ["إنارة", "انارة", "أعمدة إنارة", "كشافات", "إنارة الشوارع"],
    "طاقة شمسية": ["طاقة شمسية", "ألواح شمسية", "خلايا شمسية", "منظومة شمسية"],
    "كهرباء": ["كهرباء", "كهربائية", "محولات", "مولدات"],
    "أثاث شوارع": ["أثاث حضري", "أثاث الشوارع", "مقاعد", "مظلات"],
    "إنارة ملاعب": ["ملاعب"],
}
ALERT_CLOSING_DAYS = [3, 1]
MAX_PAGES = 2          # صفحتان لكل كلمة: توازن بين الشمول وعدم إثقال اعتماد
AWARD_CAP = 10

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
BASE_HEADERS = {
    "User-Agent": UA,
    "Referer": "https://tenders.etimad.sa/Tender/AllTendersForVisitor",
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "ar-SA,ar;q=0.9,en;q=0.8",
}

_opener = None


def fmt_date(x):
    m=re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", str(x or ""))
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)} الساعة {m.group(4)}:{m.group(5)}" if m else str(x or "")

def parse_deadline(x):
    m=re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", str(x or ""))
    if not m: return None
    return datetime(int(m.group(1)),int(m.group(2)),int(m.group(3)),int(m.group(4)),int(m.group(5)),tzinfo=SA_TZ)

def remaining_text(t):
    dl=parse_deadline(t.get("deadline")); now=datetime.now(SA_TZ)
    if not dl: return f"متبقي {t.get('remaining')} يوم"
    sec=(dl-now).total_seconds()
    if sec<=0: return "أُغلقت"
    if sec<86400: return f"متبقي {max(1,int(sec//3600))} ساعة"
    return f"متبقي {int(sec//86400)} يوم"

def opener():
    global _opener
    if _opener is None:
        jar = http.cookiejar.CookieJar()
        _opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    return _opener


def log(msg):
    print(f"[{datetime.now(SA_TZ):%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def get_text(url, timeout=60):
    req = urllib.request.Request(url, headers=BASE_HEADERS)
    with opener().open(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def normalize(s):
    if not s:
        return ""
    t = "".join(c for c in str(s) if unicodedata.category(c) != "Mn")
    t = t.replace("ـ", "")
    for a, b in [("إ", "ا"), ("أ", "ا"), ("آ", "ا"), ("ة", "ه"), ("ى", "ي"), ("ؤ", "و"), ("ئ", "ي")]:
        t = t.replace(a, b)
    return t


NORM_CATEGORIES = {c: [normalize(k) for k in kws] for c, kws in CATEGORIES.items()}


def category_of(name, activity):
    text = normalize(f"{name or ''} {activity or ''}")
    for cat, kws in NORM_CATEGORIES.items():
        if any(kw and kw in text for kw in kws):
            return cat
    return None


def parse_price(v):
    if v is None:
        return None
    t = re.sub(r"[^\d.\-]", "", str(v))
    try:
        n = float(t)
        return n if n > 0 else None
    except ValueError:
        return None


def warm_session():
    try:
        get_text("https://tenders.etimad.sa/Tender/AllTendersForVisitor")
        log("Warm-up visitor page OK (session cookies saved)")
    except Exception as e:
        log(f"Warm-up failed: {e}")


def fetch_term(term, tender_category=""):
    rows, page, total = [], 1, 9999
    while page <= MAX_PAGES and len(rows) < total + 24:
        q = urllib.parse.urlencode({
            "MultipleSearch": term, "TenderAreasIdString": "", "TenderTypeId": "",
            "TenderActivityId": "", "TenderSubActivityId": "", "AgencyCode": "",
            "SortDirection": "DESC", "Sort": "SubmitionDate", "PageSize": 24,
            "IsSearch": "true", "PublishDateId": 5, "TenderCategory": tender_category,
            "PageNumber": page,
        })
        url = "https://tenders.etimad.sa/Tender/AllSupplierTendersForVisitorAsync?" + q
        parsed = None
        for attempt in (1, 2):
            try:
                text = get_text(url)
                if not text.lstrip().startswith("{"):
                    log(f"Term '{term}' cat '{tender_category}' page {page}: NOT JSON (protection?)")
                    time.sleep(5)
                    continue
                parsed = json.loads(text)
                log(f"Term '{term}' cat '{tender_category}' page {page}: "
                    f"totalCount={parsed.get('totalCount')}, rows={len(parsed.get('data') or [])}")
                break
            except Exception as e:
                log(f"Term '{term}' page {page} try {attempt} ERROR: {e}")
                time.sleep(5)
        if not parsed or not parsed.get("data"):
            break
        total = int(parsed.get("totalCount") or 0)
        rows += parsed["data"]
        page += 1
        time.sleep(1)
    return rows


def to_tender(t, cat):
    try:
        rem = int(t.get("remainingDays"))
    except (TypeError, ValueError):
        rem = 999
    tid = str(t.get("tenderIdString") or "")
    return {
        "ref": str(t.get("referenceNumber") or ""), "name": t.get("tenderName"),
        "agency": t.get("agencyName"), "branch": t.get("branchName"), "category": cat,
        "activity": t.get("tenderActivityName"), "status": t.get("tenderStatusName"),
        "type": t.get("tenderTypeName"), "published": t.get("submitionDate"),
        "enquiriesDeadline": t.get("lastEnqueriesDate"),
        "deadline": t.get("lastOfferPresentationDate"),
        "deadlineHijri": t.get("lastOfferPresentationDateHijri"),
        "opening": t.get("offersOpeningDate"), "remaining": rem,
        "booklet": t.get("condetionalBookletPrice"), "tenderIdString": tid,
        "link": "https://tenders.etimad.sa/Tender/DetailsForVisitor?STenderId="
                + urllib.parse.quote(tid),
    }


def fetch_open():
    found = {}
    for term in SEARCH_TERMS:
        for t in fetch_term(term, ""):
            cat = category_of(t.get("tenderName"), t.get("tenderActivityName"))
            if not cat:
                continue
            obj = to_tender(t, cat)
            dl = parse_deadline(obj.get("deadline"))
            if obj["remaining"] < 0 or (dl and dl <= datetime.now(SA_TZ)) or not obj["ref"] or obj["ref"] in found:
                continue
            found[obj["ref"]] = obj
        time.sleep(1)
    return sorted(found.values(), key=lambda x: x["remaining"])


def fetch_awards(today):
    found = {}
    for term in SEARCH_TERMS:
        for t in fetch_term(term, "6"):
            cat = category_of(t.get("tenderName"), t.get("tenderActivityName"))
            if not cat:
                continue
            obj = to_tender(t, cat)
            if not obj["ref"] or obj["ref"] in found:
                continue
            found[obj["ref"]] = obj
            if len(found) >= AWARD_CAP:
                break
        if len(found) >= AWARD_CAP:
            break
        time.sleep(1)
    log(f"Award-category matched tenders: {len(found)}")
    awards = []
    for obj in list(found.values())[:AWARD_CAP]:
        try:
            url = ("https://tenders.etimad.sa/Tender/GetAwardingResultsForVisitorViewComponenet"
                   "?tenderIdStr=" + urllib.parse.quote(obj["tenderIdString"]))
            frag = html.unescape(get_text(url))
            bidders = []
            for row in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", frag):
                cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
                         for c in re.findall(r"(?s)<td[^>]*>(.*?)</td>", row)]
                if len(cells) >= 3 and cells[0] and "المورد" not in cells[0]:
                    dup = any(b["bidder"] == cells[0] and b["price"] == cells[1] for b in bidders)
                    if not dup and "مطابق" in cells[2]:
                        bidders.append({"bidder": cells[0], "price": cells[1],
                                        "priceNum": parse_price(cells[1]),
                                        "technical": cells[2]})
            if bidders:
                awards.append({"ref": obj["ref"], "name": obj["name"], "agency": obj["agency"],
                               "category": obj["category"], "booklet": obj["booklet"],
                               "deadline": obj["deadline"], "published": obj["published"],
                               "fetchedAt": today, "link": obj["link"], "bidders": bidders})
                log(f"Awards for {obj['ref']}: {len(bidders)} bidders")
        except Exception as e:
            log(f"Awards fetch failed for {obj['ref']}: {e}")
        time.sleep(1)
    return awards


def competitor_analysis(archive):
    comp = {}
    for a in archive:
        priced = sorted([b for b in a["bidders"] if b.get("priceNum")],
                        key=lambda b: b["priceNum"])
        if not priced:
            continue
        lowest = priced[0]["priceNum"]
        for i, b in enumerate(priced, 1):
            key = normalize(b["bidder"])
            c = comp.setdefault(key, {"name": b["bidder"], "appearances": 0,
                                      "lowestCount": 0, "ranks": [], "diffs": [],
                                      "prices": [], "agenciesLowest": {}})
            c["appearances"] += 1
            c["ranks"].append(i)
            if lowest > 0:
                c["diffs"].append(round(100 * (b["priceNum"] - lowest) / lowest, 1))
            if i == 1:
                c["lowestCount"] += 1
                if a.get("agency"):
                    c["agenciesLowest"][a["agency"]] = c["agenciesLowest"].get(a["agency"], 0) + 1
            c["prices"].append(b["priceNum"])
    out = []
    for c in comp.values():
        out.append({
            "name": c["name"], "appearances": c["appearances"],
            "lowestCount": c["lowestCount"],
            "lowestRate": round(100 * c["lowestCount"] / c["appearances"]) if c["appearances"] else 0,
            "avgRank": round(statistics.mean(c["ranks"]), 2) if c["ranks"] else None,
            "avgDiffPct": round(statistics.mean(c["diffs"]), 1) if c["diffs"] else None,
            "medianPrice": statistics.median(c["prices"]) if c["prices"] else None,
            "agenciesLowest": "، ".join(
                f"{k} ({v})" for k, v in sorted(c["agenciesLowest"].items(),
                                                key=lambda x: -x[1])[:3]),
        })
    return sorted(out, key=lambda x: (-x["lowestCount"], -x["appearances"]))


def opportunity(t, archive_agencies):
    score, reasons = 40, []
    rem = t["remaining"]
    if 4 <= rem <= 21:
        score += 20; reasons.append("وقت تجهيز مناسب")
    elif rem <= 3:
        score += 5; reasons.append("قرب الإغلاق")
    elif rem > 45:
        score += 10; reasons.append("مهلة طويلة")
    booklet = parse_price(t.get("booklet")) or 0
    if 0 < booklet <= 3000:
        score += 15; reasons.append("قيمة وثائق منخفضة")
    elif booklet <= 10000:
        score += 8; reasons.append("قيمة وثائق متوسطة")
    if t.get("agency") in archive_agencies:
        score += 15; reasons.append("جهة ظهرت في ترسيات سابقة")
    if t["category"] in ("إنارة شوارع", "طاقة شمسية"):
        score += 10; reasons.append("صلب مجال بستان نجد")
    return min(score, 100), reasons


def esc(s):
    return html.escape("" if s is None else str(s), quote=True)


def fmt_num(n):
    try:
        return f"{float(n):,.0f}"
    except (TypeError, ValueError):
        return esc(n)


def dashboard_html(tenders, archive, competitors, now_str):
    archive_agencies = {a.get("agency") for a in archive}
    cards = []
    for t in tenders:
        score, reasons = opportunity(t, archive_agencies)
        t["_score"] = score
        urgent = ' class="card urgent"' if t["remaining"] <= 3 else ' class="card"'
        cards.append(f"""<article{urgent} data-cat="{esc(t['category'])}">
<h3>{esc(t['name'])}</h3>
<p class="meta">{esc(t['category'])} | {esc(t['agency'])} | مرجع {esc(t['ref'])}</p>
<p>آخر موعد تقديم: <b>{esc(fmt_date(t['deadline']))}</b> ({esc(t['deadlineHijri'])}) — <b>{remaining_text(t)}</b></p>
<p>قيمة الوثائق: {fmt_num(t['booklet'])} ريال | درجة الفرصة: <b>{score}/100</b> ({esc('، '.join(reasons))})</p>
<p><a href="{esc(t['link'])}" target="_blank" rel="noopener">فتح المنافسة في اعتماد</a></p>
<p class="note">جدول الكميات والكراسة داخل المنافسة بعد تسجيل دخول المورد في اعتماد.</p>
</article>""")
    comp_rows = "".join(
        f"<tr><td>{esc(c['name'])}</td><td>{c['appearances']}</td><td>{c['lowestCount']}</td>"
        f"<td>{c['lowestRate']}%</td><td>{esc(c['avgRank'])}</td><td>{esc(c['avgDiffPct'])}%</td>"
        f"<td>{fmt_num(c['medianPrice'])}</td><td>{esc(c['agenciesLowest'])}</td></tr>"
        for c in competitors)
    bidder_rows = sum(len(a["bidders"]) for a in archive)
    cats = "".join(f'<button onclick="filterCat(\'{c}\')">{c}</button>' for c in CATEGORIES)
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>مناقصات بستان نجد</title>
<style>
body{{font-family:Tahoma,Arial,sans-serif;background:#f7f2e7;color:#14213d;margin:0}}
header{{background:#0b1f3a;color:#f5e9c9;padding:20px;text-align:center;border-bottom:6px solid #c9a227}}
.sadu{{height:14px;background:repeating-linear-gradient(45deg,#c9a227 0 10px,#0b1f3a 10px 20px,#8a3324 20px 30px)}}
main{{max-width:1000px;margin:auto;padding:16px}}
.filters button{{margin:4px;padding:8px 14px;border:1px solid #c9a227;background:#fff;border-radius:20px;cursor:pointer}}
.card{{background:#fff;border:1px solid #ddd;border-right:6px solid #c9a227;border-radius:10px;padding:14px;margin:12px 0}}
.card.urgent{{border-right-color:#b3261e}}
.meta{{color:#555}} .note{{color:#777;font-size:.85em}}
table{{width:100%;border-collapse:collapse;background:#fff;font-size:.9em}}
td,th{{border:1px solid #ddd;padding:6px;text-align:right}}
a{{color:#0b1f3a;font-weight:bold}}
</style></head><body>
<header><h1>مناقصات بستان نجد</h1>
<p>PS | إنارة شوارع - طاقة شمسية - كهرباء - أثاث شوارع - إنارة ملاعب | بريدة، القصيم</p>
<p>آخر فحص: {esc(now_str)} (بتوقيت السعودية) | مناقصات مفتوحة مطابقة: {len(tenders)}</p><p>البرنامج يعمل تلقائيًا خلف هذه اللوحة على GitHub ويفحص اعتماد كل 5 دقائق تقريبًا، وينبّهك تيليجرام بالجديد وقرب الإغلاق. كل بطاقة منافسة: اضغط «فتح المنافسة في اعتماد» للدخول بحساب المورد وتنزيل جدول الكميات والكراسة.</p></header>
<div class="sadu"></div><main>
<div class="filters"><button onclick="filterCat('')">الكل</button>{cats}</div>
{''.join(cards) if cards else '<p>لا توجد مناقصات مطابقة مفتوحة حاليًا.</p>'}
<h2>تحليل المنافسين من نتائج الترسية</h2>
<p class="note">العينة الحالية: {len(archive)} منافسة مرساة و{bidder_rows} عرضًا في الأرشيف المتراكم.
«الأقل سعرًا» لا يعني فوزًا مؤكدًا، والتحليل للاسترشاد في التسعير فقط ويقوى كلما كبر الأرشيف.</p>
<table><tr><th>المورد</th><th>مرات التقدم</th><th>مرات الأقل سعرًا</th><th>نسبتها</th>
<th>متوسط الترتيب</th><th>متوسط الفرق عن الأقل</th><th>وسيط أسعاره</th><th>جهات كان الأقل عندها</th></tr>
{comp_rows}</table>
<footer><p class="note">المصدر: منصة اعتماد الحكومية (tenders.etimad.sa) — بيانات عامة للزوار فقط.
تأكد دائمًا من التفاصيل والمواعيد داخل اعتماد قبل التقديم.</p></footer>
</main><script>
function filterCat(c){{document.querySelectorAll('.card').forEach(function(el){{
el.style.display=(!c||el.dataset.cat===c)?'':'none';}});}}
</script></body></html>"""


def telegram_send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        log("Telegram secrets not set; skipping notification")
        return False
    data = urllib.parse.urlencode({
        "chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            ok = json.loads(r.read().decode()).get("ok", False)
        log(f"Telegram notification sent: {ok}")
        return ok
    except Exception as e:
        log(f"Telegram send failed: {e}")
        return False


def load_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return fallback


def save_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(DOCS_DIR, exist_ok=True)
    now = datetime.now(SA_TZ)
    today = now.strftime("%Y-%m-%d")
    log("--- check started (GitHub edition) ---")
    warm_session()
    tenders = fetch_open()
    log(f"RESULT matched open={len(tenders)}")
    awards = fetch_awards(today)

    archive_map = {a["ref"]: a for a in load_json(ARCHIVE_FILE, []) if a.get("ref")}
    for a in awards:
        archive_map[a["ref"]] = a
    archive = sorted(archive_map.values(), key=lambda a: str(a.get("deadline")), reverse=True)
    competitors = competitor_analysis(archive)
    log(f"Awards archive: {len(archive)} tenders; competitors: {len(competitors)}")

    state = load_json(STATE_FILE, {})
    known = set(state.get("known", []))
    alerted = state.get("alerted", {})
    first_run = not known
    new = [t for t in tenders if t["ref"] not in known]
    closing = []
    for t in tenders:
        for d in ALERT_CLOSING_DAYS:
            if t["remaining"] <= d:
                done = alerted.get(t["ref"], [])
                if d not in done:
                    closing.append((t, d))
                    alerted[t["ref"]] = done + [d]
                break

    # لا تنبيه في أول تشغيل حتى لا يغرق بالقديم؛ يُزرع الأساس فقط
    if not first_run and (new or closing):
        lines = ["🏗️ مناقصات بستان نجد — تنبيه جديد"]
        for t in new[:10]:
            lines.append(f"\n🆕 {t['name']}\n{t['agency']} | {t['category']} | "
                         f"آخر موعد {fmt_date(t['deadline'])} (متبقي {t['remaining']} يوم) | "
                         f"وثائق {fmt_num(t['booklet'])} ريال\n{t['link']}")
        for t, d in closing[:10]:
            if t not in new:
                lines.append(f"\n⏰ قرب إغلاق ({t['remaining']} يوم): {t['name']}\n"
                             f"{t['agency']} | آخر موعد {fmt_date(t['deadline'])}\n{t['link']}")
        telegram_send("\n".join(lines))
    elif first_run:
        log(f"First run: seeding baseline with {len(tenders)} tenders, no alerts")

    # توقيع البيانات: لا نعيد كتابة الملفات إن لم يتغير شيء، حتى لا تمتلئ
    # المستودع بكوميت كل 5 دقائق
    signature = hashlib.sha256(json.dumps(
        {"t": [(t["ref"], t["deadline"], t["booklet"], remaining_text(t)) for t in tenders],
         "a": [(k, len(v.get("bidders", []))) for k, v in sorted(archive_map.items())]},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    last_check = state.get("lastCheck")
    heartbeat_due = True
    try:
        heartbeat_due = True  # تحديث اللوحة وآخر فحص مع كل تشغيل (كل 5 دقائق) بطلب محمود
    except Exception:
        heartbeat_due = True
    if signature == state.get("signature") and not heartbeat_due and os.path.exists(os.path.join(DOCS_DIR, "index.html")):
        # احفظ حالة التنبيهات حتى لا يتكرر تنبيه قرب الإغلاق كل فحص
        save_json(STATE_FILE, {**state, "known": [t["ref"] for t in tenders], "alerted": alerted})
        log("No data change since last check; dashboard heartbeat not due")
        return 0

    save_json(ARCHIVE_FILE, archive)
    save_json(os.path.join(DATA_DIR, "tenders.json"), tenders)
    save_json(os.path.join(DATA_DIR, "competitors.json"), competitors)
    save_json(STATE_FILE, {"known": [t["ref"] for t in tenders], "alerted": alerted,
                           "signature": signature, "lastChange": now.isoformat(),
                           "lastCheck": now.isoformat()})
    with open(os.path.join(DOCS_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(dashboard_html(tenders, archive, competitors,
                               now.strftime("%d/%m/%Y الساعة %H:%M")))
    with open(os.path.join(DATA_DIR, "tenders.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["المرجع", "الاسم", "الجهة", "المجال", "آخر موعد", "متبقي يوم",
                    "قيمة الوثائق", "الرابط"])
        for t in tenders:
            w.writerow([t["ref"], t["name"], t["agency"], t["category"], t["deadline"],
                        t["remaining"], t["booklet"], t["link"]])
    log("Files updated: docs/index.html, data/*.json, data/tenders.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
