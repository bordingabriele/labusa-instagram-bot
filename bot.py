import html
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "state.json"
PENDING_DIR = BASE_DIR / "pending"
RENDERS_DIR = BASE_DIR / "renders"
TEMPLATE_FILE = BASE_DIR / "template.html"

WP_API = "https://labusa.info/wp-json/wp/v2/posts?_embed&per_page=15"
ROME_TZ = ZoneInfo("Europe/Rome")


def clean_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"since": "2026-12-05T02:00:00", "processed_ids": []}


def save_state(state: dict) -> None:
    state["processed_ids"] = state["processed_ids"][-200:]
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def http_json(url: str, data: dict | None = None, headers: dict | None = None) -> dict | list:
    req_headers = {"User-Agent": "Mozilla/5.0 (LaBusaBot/1.0)"}
    if headers:
        req_headers.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=req_headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def evaluate_and_draft(api_key: str, title: str, url: str, content: str) -> dict:
    prompt = f"""Sei il social media editor di "La Busa", portale di informazione locale dell'Alto Garda e Basso Sarca (Riva del Garda, Arco, Dro, Nago-Torbole, Tenno, Valle di Ledro).

Valuta questo articolo e decidi se è RILEVANTE per un post Instagram territoriale.

CRITERI DI RILEVANZA (rilevante = true):
- Viabilità, lavori stradali, trasporti, parcheggi, chiusure.
- Servizi ai cittadini, scuole, sanità, bandi, tariffe comunali.
- Cronaca locale rilevante o sicurezza del territorio.
- Eventi culturali, sportivi, mercatini o iniziative locali di interesse pubblico.
- Decisioni politiche/amministrative con impatto concreto sui residenti (no polemiche sterili o comunicati minori).

CRITERI DI SCARTO (rilevante = false):
- Notizie nazionali/generiche senza impatto diretto sul territorio.
- Auguri, rubriche generiche, promozioni commerciali o micro-eventi irrilevanti.

REGOLE DI STILE (se rilevante = true):
- Tono diretto, giornalistico ma accessibile. Zero clickbait, zero sensazionalismo, zero frasi fatte da AI.
- Massimo 2-3 emoji sobrie nella caption.
- titolo: max 7 parole, breve e leggibile su immagine.
- sottotitolo: max 12 parole con dettaglio concreto (luogo/data/cosa cambia).
- categoria: 1-2 parole in MAIUSCOLO (es. VIABILITÀ, ATTUALITÀ, TERRITORIO, CULTURA, SPORT, SCUOLA).
- caption: BREVISSIMA per spingere a cliccare sul sito (NON raccontare tutti i dettagli!). Scrivi UNA sola frase introduttiva di max 15-20 parole che finisce con "...", seguita da una riga vuota, poi esattamente "Continua a leggere sul link in bio.", riga vuota e gli hashtag: #AltoGarda #RivadelGarda #Arco #Dro #Trentino #LaBusa
- riassunto_verifica: 3-4 punti elenco sintetici (fatti, date, luoghi, numeri dell'articolo originale) per permettere all'editor di verificare in 5 secondi la correttezza del post.

ARTICOLO:
Titolo originale: {title}
URL: {url}
Testo:
{content[:6000]}

Rispondi SOLO con un oggetto JSON valido (nessun testo extra, nessun markdown) con questa struttura:
{{
  "rilevante": true/false,
  "motivo": "breve motivazione della scelta",
  "titolo": "...",
  "sottotitolo": "...",
  "categoria": "...",
  "caption": "...",
  "riassunto_verifica": ["punto 1", "punto 2", "punto 3"]
}}"""

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
    }
    resp = http_json(endpoint, data=payload)
    raw_text = resp["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text)
    return json.loads(raw_text)


def render_png(image_url: str, categoria: str, titolo: str, sottotitolo: str, out_png: Path) -> None:
    RENDERS_DIR.mkdir(parents=True, exist_ok=True)
    html_tpl = TEMPLATE_FILE.read_text(encoding="utf-8")
    rendered_html = (
        html_tpl.replace("{{IMAGE_URL}}", html.escape(image_url, quote=True))
        .replace("{{CATEGORIA}}", html.escape(categoria))
        .replace("{{TITOLO}}", html.escape(titolo))
        .replace("{{SOTTOTITOLO}}", html.escape(sottotitolo))
    )
    tmp_html = RENDERS_DIR / f"_tmp_{out_png.stem}.html"
    tmp_html.write_text(rendered_html, encoding="utf-8")

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1080, "height": 1350}, device_scale_factor=1)
            page.goto(tmp_html.as_uri(), wait_until="networkidle")
            page.screenshot(path=str(out_png), type="png")
            browser.close()
    finally:
        if tmp_html.exists():
            tmp_html.unlink()


def telegram_send_message(bot_token: str, chat_id: str, text: str, reply_markup: dict | None = None) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    http_json(url, data=payload)


def telegram_send_photo(bot_token: str, chat_id: str, photo_path: Path, caption: str = "") -> None:
    boundary = "----LaBusaBoundary7MA4YWxkTrZu0gW"
    photo_bytes = photo_path.read_bytes()
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'.encode(),
        f'--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'.encode(),
        f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{photo_path.name}"\r\nContent-Type: image/png\r\n\r\n'.encode()
        + photo_bytes
        + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendPhoto",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp.read()


def main() -> None:
    now_rome = datetime.now(ROME_TZ)
    force_run = os.getenv("FORCE_RUN", "false").lower() == "true"
    if not force_run and not (8 <= now_rome.hour <= 23):
        print(f"Outside 08:00-23:00 Rome window ({now_rome.strftime('%H:%M')}). Exiting.")
        return

    gemini_key = os.environ["GEMINI_API_KEY"]
    bot_token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    repo_slug = os.getenv("GITHUB_REPOSITORY", "")
    branch = os.getenv("GITHUB_REF_NAME", "main")

    state = load_state()
    since_dt = datetime.fromisoformat(state["since"])
    processed = set(state["processed_ids"])

    posts = http_json(WP_API)
    new_posts = [p for p in posts if p["id"] not in processed and datetime.fromisoformat(p["date"]) >= since_dt]
    new_posts.sort(key=lambda x: x["date"])
    print(f"Found {len(new_posts)} new posts since {state['since']}.")

    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    for p in new_posts:
        pid = p["id"]
        orig_title = clean_html(p["title"]["rendered"])
        link = p["link"]
        content = clean_html(p["content"]["rendered"])
        media = p.get("_embedded", {}).get("wp:featuredmedia", [])
        img_url = media[0].get("source_url", "") if media else ""

        try:
            res = evaluate_and_draft(gemini_key, orig_title, link, content)
            if not res.get("rilevante"):
                print(f"Skipped {pid} ({orig_title}): {res.get('motivo')}")
                state["processed_ids"].append(pid)
                save_state(state)
                continue

            if not img_url:
                raise RuntimeError(f"Nessuna immagine trovata per l'articolo {pid}")

            png_path = RENDERS_DIR / f"{pid}.png"
            render_png(img_url, res["categoria"], res["titolo"], res["sottotitolo"], png_path)

            public_png_url = f"https://raw.githubusercontent.com/{repo_slug}/{branch}/renders/{pid}.png" if repo_slug else str(png_path)
            pending_payload = {
                "id": pid,
                "title": res["titolo"],
                "subtitle": res["sottotitolo"],
                "category": res["categoria"],
                "caption": res["caption"],
                "image_url": public_png_url,
                "article_url": link,
            }
            (PENDING_DIR / f"{pid}.json").write_text(json.dumps(pending_payload, indent=2, ensure_ascii=False), encoding="utf-8")

            telegram_send_photo(bot_token, chat_id, png_path, caption=f"🖼️ Anteprima ({res['categoria']})")
            telegram_send_message(bot_token, chat_id, res["caption"])
            bullets = "\n".join(f"• {b}" for b in res.get("riassunto_verifica", []))
            verify_msg = f"📰 VERIFICA ARTICOLO ORIGINALE\n{orig_title}\n\n{bullets}\n\n🔗 {link}"
            buttons = {"inline_keyboard": [[{"text": "✅ Pubblica", "callback_data": f"pub:{pid}"}, {"text": "❌ Scarta", "callback_data": f"skip:{pid}"}]]}
            telegram_send_message(bot_token, chat_id, verify_msg, reply_markup=buttons)

            state["processed_ids"].append(pid)
            save_state(state)
            print(f"Sent post {pid} to Telegram.")
        except Exception as exc:
            err_msg = f"⚠️ Errore su La Busa Bot (articolo {pid} - {orig_title}):\n{exc}"
            print(err_msg, file=sys.stderr)
            try:
                telegram_send_message(bot_token, chat_id, err_msg)
            except Exception:
                pass


if __name__ == "__main__":
    main()
