"""Bom Dia, Brasil: generate today's Brazilian Portuguese lesson (A1-A2).

    python generate.py                 # generate today's lesson (skips if it already exists)
    python generate.py --date 2026-12-09 --force
    python generate.py --send          # email today's lesson (run after the commit is pushed)
    python generate.py --preview       # write email preview to out/email.html, don't send

Env: ANTHROPIC_API_KEY, RESEND_API_KEY, TO_EMAIL, optional SITE_URL, DESTINATION.
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
import feedparser
import yaml

ROOT = Path(__file__).parent
LESSONS = ROOT / "lessons"
SEEN = ROOT / "state" / "seen.json"
SITE_URL = os.environ.get("SITE_URL", "https://aronzsembery.github.io/bom-dia-brasil").rstrip("/")
DESTINATION = os.environ.get("DESTINATION", "Brazil")
MODEL = "claude-sonnet-5-5"
UA = {"User-Agent": "Mozilla/5.0 (BomDiaBrasil lesson bot)"}

NEWS_FEEDS = {
    "Agência Brasil": "https://agenciabrasil.ebc.com.br/rss/ultimasnoticias/feed.xml",
    "G1": "https://g1.globo.com/rss/g1/",
    "BBC News Brasil": "https://feeds.bbci.co.uk/portuguese/rss.xml",
}
CULTURE_FEEDS = {
    "Agência Brasil (Cultura)": "https://agenciabrasil.ebc.com.br/rss/cultura/feed.xml",
    "G1 Turismo e Viagem": "https://g1.globo.com/rss/g1/turismo-e-viagem/",
    "BBC News Brasil": "https://feeds.bbci.co.uk/portuguese/rss.xml",
}


# ---------- helpers ----------

def load_json(path, default):
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", " ", s or "")).replace("\xa0", " ").strip()


def load_verbs():
    """Verb Passport's verb list: {inf: {meaning, pres}}."""
    page = (ROOT / "verb_passport.html").read_text("utf-8")
    raw = re.search(r'<script id="verb-data" type="application/json">(.*?)</script>', page, re.S).group(1)
    return {v["inf"]: v for cat in json.loads(raw) for v in cat["verbs"]}


def fetch_article_text(url, limit=2500):
    """Rough article body: the page's <p> paragraphs. Good enough to rewrite from."""
    try:
        req = urllib.request.Request(url, headers=UA)
        page = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
    except Exception as e:
        print(f"  ! could not fetch {url}: {e}")
        return ""
    paras = [strip_tags(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", page, re.S)]
    text = "\n".join(p for p in paras if len(p) > 60)
    return text[:limit]


def candidates(feeds, used_urls, per_feed=3):
    out = []
    for name, url in feeds.items():
        feed = feedparser.parse(url, agent=UA["User-Agent"])
        picked = 0
        for e in feed.entries:
            link = e.get("link", "")
            if not link or link in used_urls or picked >= per_feed or "Previsão do Tempo" in e.get("title", ""):
                continue
            body = fetch_article_text(link)
            if len(body) < 400:
                continue
            out.append({"source": name, "url": link, "title": strip_tags(e.get("title")),
                        "summary": strip_tags(e.get("summary"))[:300], "body": body})
            picked += 1
    return out


# ---------- the Claude call ----------

S = {"type": "string"}
def arr(items): return {"type": "array", "items": items}
def obj(**props): return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

LESSON_SCHEMA = obj(
    source_url=S, title=S, text_pt=S, text_en=S,
    glossary=arr(obj(pt=S, en=S, example=S)),
    mc=arr(obj(prompt=S, options=arr(S), answer={"type": "integer"}, explain=S)),
    tf=obj(prompt=S, answer={"type": "boolean"}, explain=S),
    open=arr(obj(prompt=S, model_answers_pt=arr(S), model_answers_en=arr(S),
                 key_ideas=arr(obj(idea=S, keywords=arr(S))))),
    say_it=obj(prompt=S, example_answers=arr(obj(pt=S, en=S)), useful_words=arr(S)),
    grammar=obj(title=S, explanation=S, examples=arr(obj(pt=S, en=S))),
    verb_of_day=S, verbs_in_text=arr(S),
    culture_note=S, trip_phrase=obj(pt=S, en=S, when_to_use=S),
)

SYSTEM = f"""You write a daily Brazilian Portuguese reading lesson for an adult A1-A2 learner who reads English.
They travel to {DESTINATION} in January 2027. Always Brazilian Portuguese (você, a gente, tá, beleza), never European.

Rules for the lesson:
- Pick ONE article from the candidates and REWRITE it (never copy sentences) as an A1-A2 text of 120-180 words:
  mostly present tense, short sentences, high-frequency words, a little ir + infinitive or simple past is fine.
  Facts must come from the article; don't invent numbers or quotes. Put source_url = the chosen article's url, exactly.
- Avoid grim crime/violence stories when a lighter candidate exists.
- glossary: 8-10 key words or short phrases from the text with English meanings and a short new example sentence.
  Each glossary "pt" must appear in text_pt wrapped in **double asterisks**, with exactly the same spelling.
  About 30% of the glossary may reuse words the learner already saw (listed below) for review; the rest must be new.
- text_en: a natural, full English translation, no asterisks.
- mc: exactly 2 comprehension questions in Portuguese, 3-4 options each, answer = 0-based index of the correct option.
- tf: 1 true/false statement in Portuguese about the text.
- open: exactly 2 short-answer questions in Portuguese. The learner may answer in Portuguese OR English, so give
  2-3 short model answers in each language, and 1-3 key_ideas. Each key idea has keywords in BOTH languages where
  ANY ONE keyword alone proves the learner got that idea, so use distinctive words, never generic ones
  (e.g. ["praia", "praias", "beach", "beaches"]; for a number: ["500", "quinhentos", "five hundred"]).
- say_it: a personal "say it yourself" prompt in English tied to the topic and useful in Brazil
  (e.g. "Write 1-2 sentences: what would you order at a padaria?"), 2 example answers, 4-6 useful words.
- grammar: one point that actually occurs in the text (ser vs estar, gostar de, a gente, ir + infinitive, plurals,
  contractions no/na/do/da, etc.). Explanation in English, 2-4 sentences. 2-3 examples, one quoted from the text.
- verb_of_day: an infinitive from the Verb Passport list that is used in the text. verbs_in_text: every infinitive
  from that list whose forms appear in the text.
- culture_note: 2-3 English sentences, a practical tip connected to the topic.
- trip_phrase: one useful informal Brazilian expression for the trip.
- explanations ("explain") are in English, one sentence."""


def build_prompt(date, kind, topic, cands, seen, verbs):
    parts = [f"Date: {date}. Lesson type: {kind}."]
    if topic:
        parts.append(f"Culture topic hint: {topic}. Choose the candidate that fits it best; if none fits, choose the "
                     "most useful culture/travel article and connect the culture note to the hint.")
    parts.append("Words the learner has already seen (reuse ~30%): " + ", ".join(seen["vocab"][-250:]))
    parts.append("Verb Passport infinitives: " + ", ".join(verbs))
    for i, c in enumerate(cands, 1):
        parts.append(f"--- Candidate {i} ({c['source']})\nurl: {c['url']}\ntitle: {c['title']}\n{c['body']}")
    return "\n\n".join(parts)


def validate(lesson, cands, verbs):
    errs = []
    urls = {c["url"] for c in cands}
    if lesson["source_url"] not in urls:
        errs.append("source_url must be exactly one of the candidate urls")
    n = len(re.findall(r"\w+", lesson["text_pt"].replace("**", "")))
    if not 100 <= n <= 210:
        errs.append(f"text_pt has {n} words; it must be 120-180")
    if not 8 <= len(lesson["glossary"]) <= 10:
        errs.append("glossary needs 8-10 items")
    bold = {b.lower() for b in re.findall(r"\*\*(.+?)\*\*", lesson["text_pt"])}
    missing = [g["pt"] for g in lesson["glossary"] if g["pt"].lower() not in bold]
    if missing:
        errs.append(f"these glossary words are not bolded in text_pt exactly as written: {missing}")
    if len(lesson["mc"]) != 2 or any(not 0 <= q["answer"] < len(q["options"]) for q in lesson["mc"]):
        errs.append("mc needs exactly 2 questions with a valid 0-based answer index")
    if len(lesson["open"]) != 2:
        errs.append("open needs exactly 2 questions")
    if lesson["verb_of_day"] not in verbs:
        errs.append(f"verb_of_day '{lesson['verb_of_day']}' is not in the Verb Passport list")
    return errs


def ask_claude(prompt, retry_note=None):
    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": prompt}]
    if retry_note:
        messages[0]["content"] += "\n\nYour previous attempt had these problems, fix them:\n- " + "\n- ".join(retry_note)
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=32000,
        system=SYSTEM,
        messages=messages,
        output_config={"format": {"type": "json_schema", "schema": LESSON_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # if a safety classifier declines, the API retries on a fallback model
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"Claude stopped early: {msg.stop_reason}")
    text = next(b.text for b in msg.content if b.type == "text")
    return json.loads(text)


def generate(date, force=False):
    out = LESSONS / f"{date}.json"
    if out.exists() and not force:
        print(f"{out.name} already exists; use --force to regenerate")
        return json.loads(out.read_text("utf-8"))

    index = load_json(LESSONS / "index.json", [])
    seen = load_json(SEEN, {"vocab": [], "sources": []})
    verbs = load_verbs()
    kind = "news" if dt.date.fromisoformat(date).toordinal() % 2 == 0 else "culture"
    topic = None
    if kind == "culture":
        topics = yaml.safe_load((ROOT / "topics.yaml").read_text("utf-8"))["topics"]
        topic = topics[sum(1 for l in index if l["type"] == "culture") % len(topics)]

    print(f"Fetching {kind} candidates...")
    cands = candidates(NEWS_FEEDS if kind == "news" else CULTURE_FEEDS, set(seen["sources"]))
    if not cands:
        sys.exit("No usable articles found in the feeds.")
    prompt = build_prompt(date, kind, topic, cands, seen, sorted(verbs))

    print(f"Asking {MODEL} ({len(cands)} candidates)...")
    lesson, errs = None, None
    for attempt in range(2):  # first try + one retry
        try:
            lesson = ask_claude(prompt, errs)
            errs = validate(lesson, cands, verbs)
        except (json.JSONDecodeError, StopIteration, KeyError, TypeError) as e:
            errs = [f"output was not valid lesson JSON: {e}"]
        if not errs:
            break
        print(f"  attempt {attempt + 1} problems: {errs}")
    if errs:
        sys.exit(f"Lesson still invalid after retry: {errs}")

    src = next(c for c in cands if c["url"] == lesson["source_url"])
    v = verbs[lesson["verb_of_day"]]
    result = {
        "date": date, "type": kind, "topic": topic, "title": lesson["title"],
        "source": {"name": src["source"], "url": src["url"], "title": src["title"]},
        "text_pt": lesson["text_pt"], "text_en": lesson["text_en"],
        "glossary": lesson["glossary"],
        "questions": (
            [{"id": f"q{i}", "type": "mc", **q} for i, q in enumerate(lesson["mc"], 1)]
            + [{"id": "q3", "type": "tf", **lesson["tf"]}]
            + [{"id": f"q{i}", "type": "open", **q} for i, q in enumerate(lesson["open"], 4)]
            + [{"id": "q6", "type": "say", **lesson["say_it"]}]
        ),
        "grammar": lesson["grammar"],
        "verb_of_day": {"inf": v["inf"], "meaning": v["meaning"], "pres": v["pres"]},
        "verbs_in_text": [x for x in lesson["verbs_in_text"] if x in verbs],
        "culture_note": lesson["culture_note"], "trip_phrase": lesson["trip_phrase"],
    }
    save_json(out, result)

    index = [l for l in index if l["date"] != date] + [{
        "date": date, "type": kind, "title": result["title"],
        "verb_of_day": v["inf"], "verbs": result["verbs_in_text"]}]
    save_json(LESSONS / "index.json", sorted(index, key=lambda l: l["date"], reverse=True))

    known = set(seen["vocab"])
    seen["vocab"] += [g["pt"] for g in result["glossary"] if g["pt"] not in known]
    seen["sources"].append(src["url"])
    save_json(SEEN, seen)
    print(f"Saved {out.relative_to(ROOT)}: {result['title']}")
    return result


# ---------- email ----------

def bold_md(s):
    return re.sub(r"\*\*(.+?)\*\*", r'<b style="color:#C96A21">\1</b>', html.escape(s))


def render_email(L):
    e = html.escape
    link = f"{SITE_URL}/lesson.html?date={L['date']}"
    vp = f"{SITE_URL}/verb_passport.html?verb={L['verb_of_day']['inf']}"
    card = "background:#F5EFE0;color:#2B2117;border-radius:16px;padding:20px 22px;margin:0 0 14px"
    h2 = "font-family:Georgia,serif;font-size:19px;margin:0 0 10px;color:#2B2117"
    paras = "".join(f'<p style="margin:0 0 10px;line-height:1.6;font-size:16px">{bold_md(p)}</p>'
                    for p in L["text_pt"].split("\n") if p.strip())
    gloss = "".join(f'<tr><td style="padding:4px 10px 4px 0;font-weight:600">{e(g["pt"])}</td>'
                    f'<td style="padding:4px 0;color:#5C503E">{e(g["en"])}</td></tr>' for g in L["glossary"])
    qs = []
    for i, q in enumerate(L["questions"], 1):
        extra = ""
        if q["type"] == "mc":
            extra = "<br>" + "<br>".join(f"&nbsp;&nbsp;{'abcd'[j]}) {e(o)}" for j, o in enumerate(q["options"]))
        elif q["type"] == "tf":
            extra = " <i>(verdadeiro ou falso?)</i>"
        elif q["type"] == "open":
            extra = ' <i style="color:#5C503E">(answer in PT or EN)</i>'
        qs.append(f'<li style="margin:0 0 10px">{e(q["prompt"])}{extra}</li>')
    persons = ["eu", "você / ele / ela", "nós", "vocês / eles / elas"]
    vtable = "".join(f'<tr><td style="padding:3px 14px 3px 0;color:#5C503E">{p}</td><td style="font-weight:600">{e(f)}</td></tr>'
                     for p, f in zip(persons, L["verb_of_day"]["pres"]))
    ex = "".join(f'<li><b>{e(a["pt"])}</b> <span style="color:#5C503E">· {e(a["en"])}</span></li>' for a in L["grammar"]["examples"])
    btn = f'display:inline-block;background:#E8873A;color:#fff;text-decoration:none;font-weight:600;padding:12px 22px;border-radius:999px'
    tp = L["trip_phrase"]
    return f"""<!doctype html><html><body style="margin:0;background:#0E2233;font-family:Helvetica,Arial,sans-serif">
<div style="max-width:620px;margin:0 auto;padding:24px 14px">
 <div style="color:#EDE6D6;margin:0 0 16px">
  <div style="font-family:Georgia,serif;font-style:italic;font-size:26px;font-weight:600">Bom Dia, Brasil ☀️</div>
  <div style="color:#93AABF;font-size:13px;letter-spacing:.06em;text-transform:uppercase">{L['date']} · {e(L['type'])}{' · ' + e(L['topic']) if L.get('topic') else ''}</div>
 </div>
 <div style="{card}">
  <h1 style="font-family:Georgia,serif;font-size:24px;margin:0 0 12px">{e(L['title'])}</h1>
  {paras}
  <p style="font-size:13px;color:#5C503E;margin:12px 0 0">Source: <a href="{e(L['source']['url'])}" style="color:#C96A21">{e(L['source']['name'])}: {e(L['source']['title'])}</a> (rewritten in simple Portuguese)</p>
 </div>
 <div style="text-align:center;margin:18px 0"><a href="{link}" style="{btn}">Open the interactive lesson →</a></div>
 <div style="{card}"><h2 style="{h2}">Glossário</h2><table style="font-size:15px;border-collapse:collapse">{gloss}</table></div>
 <div style="{card}"><h2 style="{h2}">Perguntas</h2><ol style="padding-left:20px;margin:0;font-size:15px;line-height:1.5">{''.join(qs)}</ol>
  <p style="font-size:13px;color:#5C503E;margin:8px 0 0">Answers and friendly feedback are on the <a href="{link}" style="color:#C96A21">lesson page</a>.</p></div>
 <div style="{card}"><h2 style="{h2}">Grammar bite: {e(L['grammar']['title'])}</h2>
  <p style="margin:0 0 8px;line-height:1.5">{e(L['grammar']['explanation'])}</p><ul style="margin:0;padding-left:20px;line-height:1.6">{ex}</ul></div>
 <div style="{card}"><h2 style="{h2}">Verb of the day: {e(L['verb_of_day']['inf'])} <span style="font-weight:400;font-size:15px;color:#5C503E">({e(L['verb_of_day']['meaning'])})</span></h2>
  <table style="font-size:15px">{vtable}</table>
  <p style="margin:10px 0 0"><a href="{vp}" style="color:#C96A21;font-weight:600">Practise it in Verb Passport →</a></p></div>
 <div style="{card}"><h2 style="{h2}">Culture note</h2><p style="margin:0 0 12px;line-height:1.5">{e(L['culture_note'])}</p>
  <div style="border-left:4px solid #E8873A;padding:4px 12px"><b style="font-size:17px">“{e(tp['pt'])}”</b><br>
  <span style="color:#5C503E">{e(tp['en'])} · {e(tp['when_to_use'])}</span></div></div>
 <p style="color:#93AABF;font-size:12px;text-align:center">Boa leitura! · <a href="{SITE_URL}/" style="color:#93AABF">all lessons</a></p>
</div></body></html>"""


def send_email(L):
    body = json.dumps({
        "from": "Bom Dia Brasil <onboarding@resend.dev>",
        "to": [os.environ["TO_EMAIL"]],
        "subject": f"☀️ Bom dia! {L['title']}",
        "html": render_email(L),
    }).encode()
    req = urllib.request.Request("https://api.resend.com/emails", data=body, method="POST", headers={
        "Authorization": f"Bearer {os.environ['RESEND_API_KEY']}", "Content-Type": "application/json", **UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("Email sent:", r.read().decode())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.datetime.now(ZoneInfo("Europe/Zurich")).date().isoformat())
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--send", action="store_true", help="email the existing lesson for --date")
    ap.add_argument("--preview", action="store_true", help="write out/email.html for the existing lesson")
    a = ap.parse_args()
    if a.send or a.preview:
        lesson = json.loads((LESSONS / f"{a.date}.json").read_text("utf-8"))
        if a.preview:
            (ROOT / "out").mkdir(exist_ok=True)
            (ROOT / "out" / "email.html").write_text(render_email(lesson), "utf-8")
            print("Wrote out/email.html")
        if a.send:
            send_email(lesson)
    else:
        generate(a.date, a.force)
