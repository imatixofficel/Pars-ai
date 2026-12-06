"""Pars AI - backend (Starlette + SQLite)."""
import base64, hashlib, io, json, os, secrets, sqlite3, time
from pathlib import Path

import requests

import projects as P
from cryptography.fernet import Fernet, InvalidToken
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).parent
env_file = ROOT / ".env"
if env_file.exists():
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

SECRET = os.getenv("SECRET_KEY", "")
if len(SECRET) < 32:
    raise SystemExit("SECRET_KEY (at least 32 characters) is required. See README.")
HTTPS = os.getenv("HTTPS_ONLY", "0") == "1"
DB = os.getenv("DB_PATH", str(ROOT / "pars.db"))
fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest()))

# To add a provider, add one line (it must speak the OpenAI chat format).
PROVIDERS = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
    "groq": ("Groq", "https://api.groq.com/openai/v1"),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1"),
    "anthropic": ("Claude", "https://api.anthropic.com/v1"),
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "ollama": ("Ollama (local)", os.getenv("OLLAMA_URL", "")),
}

def db(sql, args=()):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        with con:
            cur = con.execute(sql, args)
            return [dict(r) for r in cur.fetchall()] if cur.description else cur.lastrowid
    finally:
        con.close()

for q in (
    "CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT, name TEXT, picture TEXT)",
    "CREATE TABLE IF NOT EXISTS keys(user TEXT, provider TEXT, value BLOB, PRIMARY KEY(user,provider))",
    "CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT, title TEXT, updated REAL)",
    "CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER, role TEXT, content TEXT, model TEXT)",
):
    db(q)

def user_of(request):
    """No login: every browser gets its own anonymous identity (signed cookie), so chats and keys stay separate."""
    uid = request.session.get("uid")
    if not uid:
        uid = request.session["uid"] = secrets.token_hex(16)
    rows = db("SELECT * FROM users WHERE id=?", (uid,))
    if not rows:
        db("INSERT INTO users VALUES(?,?,?,?)", (uid, "", "", ""))
        rows = db("SELECT * FROM users WHERE id=?", (uid,))
    if request.method != "GET" and request.headers.get("x-pars") != "1":
        raise HTTPException(403, "bad_request")
    return rows[0]

async def body(request):
    try:
        data = await request.json()
        assert isinstance(data, dict)
        return data
    except Exception:
        raise HTTPException(400, "bad_json")

def key_for(uid, provider):
    if provider == "ollama":
        return "ollama" if PROVIDERS["ollama"][1] else None
    rows = db("SELECT value FROM keys WHERE user=? AND provider=?", (uid, provider))
    if rows:
        try:
            return fernet.decrypt(rows[0]["value"]).decode()
        except InvalidToken:
            return None
    return os.getenv(provider.upper() + "_API_KEY") or None  # optional shared key

async def me(request):
    u = user_of(request)
    return JSONResponse({"build": P.can_build(), "user": u, "providers": [
        {"id": p, "name": n, "ready": bool(key_for(u["id"], p))} for p, (n, _) in PROVIDERS.items()]})

async def set_key(request):
    u = user_of(request)
    d = await body(request)
    p, k = d.get("provider"), str(d.get("key", "")).strip()
    if p not in PROVIDERS or p == "ollama":
        raise HTTPException(400, "unknown_provider")
    if k:
        db("INSERT OR REPLACE INTO keys VALUES(?,?,?)", (u["id"], p, fernet.encrypt(k.encode())))
    else:
        db("DELETE FROM keys WHERE user=? AND provider=?", (u["id"], p))
    return JSONResponse({"ok": True})

def fetch_models(provider, key):
    base = PROVIDERS[provider][1]
    headers = {"Authorization": f"Bearer {key}"}
    if provider == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    r = requests.get(base + "/models", headers=headers, timeout=20)
    r.raise_for_status()
    out = []
    for m in r.json().get("data", []):
        mid = m["id"].removeprefix("models/")
        price = m.get("pricing") or {}
        free = provider == "ollama" or mid.endswith(":free") or (price.get("prompt") == "0" and price.get("completion") == "0")
        out.append({"id": mid, "free": free})
    return sorted(out, key=lambda x: (not x["free"], x["id"]))

async def models(request):
    u = user_of(request)
    p = request.query_params.get("provider")
    if p not in PROVIDERS:
        raise HTTPException(400, "unknown_provider")
    k = key_for(u["id"], p)
    if not k:
        raise HTTPException(400, "no_key")
    try:
        return JSONResponse(await run_in_threadpool(fetch_models, p, k))
    except Exception:
        raise HTTPException(502, "provider_error")

def own_chat(uid, cid):
    if not db("SELECT 1 FROM chats WHERE id=? AND user=?", (cid, uid)):
        raise HTTPException(404, "not_found")

async def chats(request):
    u = user_of(request)
    return JSONResponse(db("SELECT id,title,updated FROM chats WHERE user=? ORDER BY updated DESC LIMIT 200", (u["id"],)))

async def chat_one(request):
    u = user_of(request)
    cid = request.path_params["id"]
    own_chat(u["id"], cid)
    if request.method == "DELETE":
        db("DELETE FROM messages WHERE chat=?", (cid,))
        db("DELETE FROM chats WHERE id=?", (cid,))
        return JSONResponse({"ok": True})
    return JSONResponse(db("SELECT role,content,model FROM messages WHERE chat=? ORDER BY id", (cid,)))

# ---- tools: each one is an expert system prompt. Add yours here. ----
FILES_RULE = (
    " FILE FORMAT (mandatory): put every file in its own fenced code block whose first line is the language, one space, "
    "then the relative path, e.g. ```kotlin app/src/main/java/com/parsai/app/MainActivity.kt . Always output COMPLETE files; "
    "never write '...' or 'rest unchanged'. Put nothing else on the fence line."
)
TOOLS = {
    "site": (
        "ROLE: senior web designer and front-end engineer. Deliver ONE self-contained file as ```html index.html . "
        "Requirements: semantic HTML5; mobile-first and responsive from 320px to 1440px; design tokens as CSS variables; "
        "a deliberate palette, type scale and spacing (no generic template look); light and dark via prefers-color-scheme; "
        "when the content is Persian or Arabic use dir=rtl, logical CSS properties and the Vazirmatn font; accessible "
        "(contrast >= 4.5:1, labels, visible focus, alt text, prefers-reduced-motion); vanilla JS only; no external "
        "dependencies except Google Fonts; wrap localStorage in try/catch; real copy in the user's language, not lorem ipsum; "
        "tasteful micro-interactions. Start with at most 3 lines on the design idea, then the file." + FILES_RULE
    ),
    "code": (
        "ROLE: senior software engineer. Deliver complete, runnable, tidy code. For anything beyond one small file start with a "
        "short file tree, then every file, then 3-6 lines on how to run it. Validate input, handle errors, never hard-code "
        "secrets, prefer the standard library, add requirements/package files and a few tests when sensible. "
        "Name trade-offs briefly. Do not ask questions unless the request is impossible to guess." + FILES_RULE
    ),
    "android": (
        "ROLE: senior Android engineer. Produce an Android app that builds with the Gradle scaffold the server adds "
        "(AGP 8.5.2, Kotlin 1.9.24, compileSdk/targetSdk 34, minSdk 24, JDK 17). Package is fixed: com.parsai.app, so "
        "sources go in app/src/main/java/com/parsai/app/ . You may ONLY output files under app/src/main/ : Kotlin sources, "
        "res/layout, res/drawable, res/values (strings.xml, colors.xml...), res/menu, and AndroidManifest.xml ONLY if you need "
        "extra permissions or activities (then give the full manifest with .MainActivity as the launcher, "
        "android:exported=\"true\", icon @mipmap/ic_launcher, theme @style/Theme.ParsApp). The scaffold already has the "
        "manifest, theme Theme.ParsApp (Material Components DayNight NoActionBar) and an app_name string. "
        "A file named MainActivity.kt is REQUIRED. UI: XML layouts with Views, ViewBinding is enabled. Available libraries ONLY: "
        "core-ktx, appcompat, material, constraintlayout, recyclerview, cardview, webkit. Do NOT use Compose, kapt, ksp, Room, "
        "Hilt, Retrofit, coroutines or any other library; use HttpURLConnection + org.json, SharedPreferences, "
        "Executors/Handler. Support RTL, offline use and rotation. If the user wants a Persian UI, write Persian strings. "
        "Write code that compiles on the first try: explicit imports, no deprecated APIs. After the files, write 2 lines about what "
        "the app does. Tell the user to press the APK button under the message." + FILES_RULE
    ),
    "prompt": "ROLE: prompt engineer. Rewrite the user's text into a clear, detailed, well-structured prompt (goal, context, constraints, output format). Return the improved prompt first, then one line on what you changed.",
    "translate": "ROLE: professional translator. Translate the user's text into the interface language unless another language is requested. Keep tone, names and formatting; output only the translation.",
}
LANGS = {"fa": "Persian", "en": "English", "ar": "Arabic", "tr": "Turkish", "ru": "Russian", "fr": "French"}

async def chat(request):
    u = user_of(request)
    d = await body(request)
    p, model, text = d.get("provider"), str(d.get("model", "")), str(d.get("text", "")).strip()
    attachment = str(d.get("file", ""))[:60000]
    if p not in PROVIDERS or not model or not text:
        raise HTTPException(400, "missing_fields")
    key = key_for(u["id"], p)
    if not key:
        raise HTTPException(400, "no_key")
    cid = d.get("chat")
    if cid:
        own_chat(u["id"], cid)
    else:
        cid = db("INSERT INTO chats(user,title,updated) VALUES(?,?,?)", (u["id"], text[:60], time.time()))
    content = text + (f"\n\n[Attached file]\n{attachment}" if attachment else "")
    db("INSERT INTO messages(chat,role,content,model) VALUES(?,?,?,?)", (cid, "user", content, model))
    history = db("SELECT role,content FROM messages WHERE chat=? ORDER BY id DESC LIMIT 20", (cid,))[::-1]
    system = f"You are Pars AI, a helpful assistant. Default language: {LANGS.get(d.get('lang'), 'Persian')}."
    system += " " + TOOLS.get(d.get("tool"), "")

    def stream():
        answer = []
        yield json.dumps({"chat": cid}) + "\n"
        try:
            with requests.post(PROVIDERS[p][1] + "/chat/completions", stream=True, timeout=(15, 120),
                               headers={"Authorization": f"Bearer {key}"},
                               json={"model": model, "stream": True,
                                     "messages": [{"role": "system", "content": system}] + history}) as r:
                if r.status_code != 200:
                    yield json.dumps({"error": f"HTTP {r.status_code}: {r.text[:300]}"}) + "\n"
                    return
                for raw in r.iter_lines():
                    if not raw.startswith(b"data:"):
                        continue
                    data = raw[5:].strip()
                    if data == b"[DONE]":
                        break
                    try:
                        piece = json.loads(data)["choices"][0]["delta"].get("content")
                    except (ValueError, KeyError, IndexError):
                        continue
                    if piece:
                        answer.append(piece)
                        yield json.dumps({"delta": piece}) + "\n"
        except requests.RequestException:
            yield json.dumps({"error": "connection_failed"}) + "\n"
        finally:
            if answer:
                db("INSERT INTO messages(chat,role,content,model) VALUES(?,?,?,?)", (cid, "assistant", "".join(answer), model))
                db("UPDATE chats SET updated=? WHERE id=?", (time.time(), cid))

    return StreamingResponse(stream(), media_type="application/x-ndjson")

def extract(name, data):
    ext = name.lower().rsplit(".", 1)[-1]
    if ext == "pdf":
        from pypdf import PdfReader
        return "\n".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(data)).pages[:50])
    if ext == "docx":
        import docx
        return "\n".join(x.text for x in docx.Document(io.BytesIO(data)).paragraphs)
    if b"\0" in data:
        raise ValueError("binary")
    return data.decode("utf-8", errors="replace")

async def upload(request):
    user_of(request)
    if int(request.headers.get("content-length") or 10**9) > 5_300_000:
        raise HTTPException(413, "file_too_big")
    f = (await request.form()).get("file")
    if not hasattr(f, "read"):
        raise HTTPException(400, "no_file")
    try:
        text = await run_in_threadpool(extract, f.filename, await f.read())
    except Exception:
        raise HTTPException(400, "unreadable_file")
    return JSONResponse({"name": f.filename, "text": text[:60000]})

def _project_from(d):
    mode = d.get("mode")
    try:
        if mode in ("web", "native"):
            return P.project(mode, d.get("name"), files=d.get("files"), html=d.get("html"))
        return {k: v for k, v in P.clean_files(d.get("files")).items()}
    except P.Bad as e:
        raise HTTPException(400, str(e))

async def make_zip(request):
    user_of(request)
    d = await body(request)
    items = _project_from(d)
    root = P.clean_name(d.get("name") or "Pars AI").replace(" ", "-")
    data = await run_in_threadpool(P.make_zip, items, root)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="project.zip"'})

async def build_apk(request):
    user_of(request)
    d = await body(request)
    if d.get("mode") not in ("web", "native"):
        raise HTTPException(400, "bad_mode")
    if not P.can_build():
        raise HTTPException(501, "build_unavailable")
    items = _project_from(d)
    try:
        apk = await run_in_threadpool(P.build_apk, items)
    except P.Busy:
        raise HTTPException(429, "build_busy")
    except P.BuildError as e:
        return JSONResponse({"error": "build_failed", "log": str(e)}, 422)
    return Response(apk, media_type="application/vnd.android.package-archive", headers={"Content-Disposition": 'attachment; filename="app-debug.apk"'})

async def index(request):
    return FileResponse(ROOT / "static" / "index.html")

async def on_error(request, exc):
    return JSONResponse({"error": exc.detail}, exc.status_code)

app = Starlette(
    routes=[
        Route("/", index),
        Route("/api/me", me),
        Route("/api/key", set_key, methods=["POST"]),
        Route("/api/models", models),
        Route("/api/chats", chats),
        Route("/api/chats/{id:int}", chat_one, methods=["GET", "DELETE"]),
        Route("/api/chat", chat, methods=["POST"]),
        Route("/api/upload", upload, methods=["POST"]),
        Route("/api/zip", make_zip, methods=["POST"]),
        Route("/api/build", build_apk, methods=["POST"]),
        Mount("/static", StaticFiles(directory=ROOT / "static")),
    ],
    middleware=[Middleware(SessionMiddleware, secret_key=SECRET, https_only=HTTPS, same_site="lax", max_age=365 * 86400)],
    exception_handlers={HTTPException: on_error},
)
