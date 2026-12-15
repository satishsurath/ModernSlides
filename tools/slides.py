#!/usr/bin/env python3
"""Local publisher for slides.sati.sh.

Editing stays on this laptop. `serve` runs the ModernSlides editor at
http://127.0.0.1:8765; the editor's Publish button writes the deck into
site/view/<Name>/<Name>.json, rebuilds the public gallery, commits, and pushes
to GitHub. Cloudflare Pages deploys the `site/` folder from `main`.

Commands:
  serve      run the local editor/publisher (default)
  build      regenerate the public gallery and editor copy in site/
  list       list published decks
  unpublish  remove a deck from the public site
  verify     compare the live site with the local manifest

Only the Python standard library is used.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
VIEW = SITE / "view"  # decks live in site/view/<Name>/<Name>.json
EDITOR_SRC = ROOT / "index.html"
STYLE_SRC = ROOT / "style-gallery.html"
MANIFEST = SITE / "decks.json"

PUBLIC_ORIGIN = "https://slides.sati.sh"
SITE_TITLE = "Slides · Satish Surath"
DEPLOY_BRANCH = "main"
DEFAULT_PORT = 8765
# Cloudflare Pages rejects single files over 25 MiB.
MAX_BYTES = 24 * 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
RESERVED = {"api", "view", "decks", "index", "style-gallery", "assets", "static", "_headers", "_redirects"}

PUBLISH_LOCK = threading.Lock()


# --------------------------------------------------------------------------- decks

class PublishError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def validate_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise PublishError(422, "Deck names may use letters, numbers, '-' and '_' only (max 64).")
    if name.lower() in RESERVED:
        raise PublishError(422, f'"{name}" is reserved and cannot be used as a deck name.')
    return name


def validate_deck(body: bytes) -> dict:
    if len(body) > MAX_BYTES:
        raise PublishError(413, f"Deck is {len(body) / 1048576:.1f} MiB; the public site accepts at most "
                                f"{MAX_BYTES // 1048576} MiB per deck. Use linked images instead of pasted ones.")
    try:
        deck = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PublishError(422, f"Deck is not valid JSON: {exc}") from exc
    if not isinstance(deck, dict):
        raise PublishError(422, "Deck root must be an object.")
    if deck.get("format") != "modernslides":
        raise PublishError(422, "Not a ModernSlides deck.")
    if deck.get("version") != 2:
        raise PublishError(422, "Only ModernSlides Format 2 may be published.")
    if not isinstance(deck.get("slides"), list) or not deck["slides"]:
        raise PublishError(422, "Deck contains no slides.")
    return deck


def deck_path(name: str) -> Path:
    return VIEW / name / f"{name}.json"


def discover_decks() -> list[str]:
    if not VIEW.is_dir():
        return []
    names = []
    for child in VIEW.iterdir():
        if child.is_dir() and not child.is_symlink() and NAME_RE.match(child.name) \
                and child.name.lower() not in RESERVED and (child / f"{child.name}.json").is_file():
            names.append(child.name)
    return sorted(names, key=str.lower)


def load_manifest() -> dict[str, dict]:
    try:
        data = json.loads(MANIFEST.read_text("utf-8"))
        return {d["name"]: d for d in data.get("decks", []) if isinstance(d, dict) and "name" in d}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_manifest() -> list[dict]:
    previous = load_manifest()
    entries = []
    for name in discover_decks():
        raw = deck_path(name).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        try:
            deck = json.loads(raw)
        except ValueError:
            continue
        meta = deck.get("meta") or {}
        slides = deck.get("slides") or []
        old = previous.get(name, {})
        entries.append({
            "name": name,
            "title": str(meta.get("title") or name),
            "author": str(meta.get("author") or ""),
            "date": str(meta.get("date") or ""),
            "theme": str(meta.get("theme") or ""),
            "slides": sum(1 for s in slides if isinstance(s, dict) and not s.get("hidden")),
            "bytes": len(raw),
            "sha256": digest,
            "updated": old.get("updated") if old.get("sha256") == digest and old.get("updated") else now_iso(),
        })
    entries.sort(key=lambda e: e["updated"], reverse=True)
    return entries


# --------------------------------------------------------------------------- rendering

def inject_head(source: str, snippet: str) -> str:
    marker = "</head>"
    idx = source.lower().find(marker)
    if idx < 0:
        raise RuntimeError("index.html has no </head>")
    return source[:idx] + snippet + source[idx:]


PUBLIC_EDITOR_SNIPPET = (
    "<!-- slides.sati.sh: publishing happens from the local publisher only -->\n"
    "<style>#publish-deck{display:none!important}</style>\n"
)

LOCAL_EDITOR_SNIPPET = """<!-- slides.sati.sh local publisher -->
<script>
window.MODERNSLIDES_LOCAL_PUBLISHER = true;  // session cookie arrives with this page; no login popup
(() => {
  const params = new URLSearchParams(location.search);
  if (params.get('edit') !== '1') return;
  let tries = 0;
  const timer = setInterval(() => {
    tries += 1;
    const slot = document.getElementById('presentation-slot');
    if ((slot && slot.childElementCount) || tries > 60) {
      clearInterval(timer);
      if (!document.body.classList.contains('edit-mode'))
        document.dispatchEvent(new KeyboardEvent('keydown', {key: 'e', bubbles: true}));
    }
  }, 150);
})();
</script>
"""


def render_editor(local: bool) -> str:
    source = EDITOR_SRC.read_text("utf-8")
    return inject_head(source, LOCAL_EDITOR_SNIPPET if local else PUBLIC_EDITOR_SNIPPET)


GALLERY_CSS = """
:root{--bg:#f7f6f2;--fg:#1c1c1a;--muted:#6b6a64;--card:#fff;--line:#e4e2da;--accent:#2f5d50}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--fg:#ecebe6;--muted:#9a9890;--card:#1d1d1b;--line:#2c2b28;--accent:#8cc7b3}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 "Inter",system-ui,-apple-system,sans-serif}
header{max-width:1080px;margin:0 auto;padding:56px 24px 24px}h1{font-size:32px;margin:0 0 4px;letter-spacing:-.02em}
.sub{color:var(--muted);margin:0}.bar{display:flex;gap:12px;align-items:center;margin-top:24px;flex-wrap:wrap}
input[type=search]{flex:1;min-width:220px;padding:10px 14px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--fg);font:inherit}
main{max-width:1080px;margin:0 auto;padding:8px 24px 64px;display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;display:flex;flex-direction:column;gap:10px}
.card h2{font-size:19px;margin:0;line-height:1.3}.card h2 a{color:inherit;text-decoration:none}.card h2 a:hover{color:var(--accent)}
.meta{color:var(--muted);font-size:14px}.actions{margin-top:auto;display:flex;gap:8px;flex-wrap:wrap}
.btn{display:inline-block;padding:7px 12px;border-radius:8px;border:1px solid var(--line);color:var(--fg);text-decoration:none;font-size:14px;background:transparent;cursor:pointer;font-family:inherit}
.btn:hover{border-color:var(--accent);color:var(--accent)}.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--bg)}
.btn.primary:hover{opacity:.9;color:var(--bg)}.empty{color:var(--muted);grid-column:1/-1;padding:40px 0}
.local{background:#fff4d6;color:#5a4300;border-radius:10px;padding:10px 14px;margin-top:16px;font-size:14px}
@media (prefers-color-scheme:dark){.local{background:#3a3014;color:#f3dc9a}}
code{font-family:ui-monospace,Menlo,monospace;font-size:13px}
"""

GALLERY_JS = """
const q = document.getElementById('q');
q && q.addEventListener('input', () => {
  const term = q.value.trim().toLowerCase();
  document.querySelectorAll('.card').forEach(c => { c.hidden = term && !c.dataset.search.includes(term); });
});
document.querySelectorAll('[data-copy]').forEach(b => b.addEventListener('click', async () => {
  try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = 'Copied'; setTimeout(() => b.textContent = 'Copy link', 1200); } catch {}
}));
"""


def fmt_date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%b %-d, %Y")
    except ValueError:
        return iso


def render_gallery(entries: list[dict], local: bool) -> str:
    esc = html.escape
    cards = []
    for e in entries:
        name = e["name"]
        present = f"/view/?deck={name}"
        bits = [b for b in (e.get("author"), e.get("date")) if b]
        meta_line = " · ".join(esc(b) for b in bits)
        detail = f'{e["slides"]} slide{"s" if e["slides"] != 1 else ""} · updated {esc(fmt_date(e["updated"]))}'
        actions = [f'<a class="btn primary" href="{present}">Present</a>']
        if local:
            actions.append(f'<a class="btn" href="/view/?deck={name}&amp;edit=1">Edit</a>')
            actions.append(f'<a class="btn" href="{PUBLIC_ORIGIN}/{name}" target="_blank" rel="noopener">Live ↗</a>')
        else:
            actions.append(f'<button class="btn" type="button" data-copy="{PUBLIC_ORIGIN}/{name}">Copy link</button>')
        search = esc(f'{e["title"]} {name} {e.get("author", "")} {e.get("date", "")}'.lower())
        cards.append(
            f'<article class="card" data-search="{search}">'
            f'<h2><a href="{present}">{esc(e["title"])}</a></h2>'
            + (f'<div class="meta">{meta_line}</div>' if meta_line else "")
            + f'<div class="meta">{detail} · <code>/{esc(name)}</code></div>'
            f'<div class="actions">{"".join(actions)}</div></article>'
        )
    if not cards:
        cards.append('<p class="empty">No published decks yet.</p>')
    local_note = ""
    tools = ""
    if local:
        local_note = ('<div class="local">Local publisher — Edit opens a deck in the editor; the cloud '
                      f'Publish button pushes it to <a href="{PUBLIC_ORIGIN}">{PUBLIC_ORIGIN[8:]}</a>.</div>')
        tools = '<a class="btn primary" href="/view/?edit=1">Open editor</a>'
    title = SITE_TITLE + (" (local)" if local else "")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="Published slide decks by Satish Surath.">
<style>{GALLERY_CSS}</style></head>
<body><header><h1>Slides</h1><p class="sub">{len(entries)} published deck{"s" if len(entries) != 1 else ""}</p>
{local_note}<div class="bar"><input id="q" type="search" placeholder="Search decks" aria-label="Search decks">{tools}</div></header>
<main>{"".join(cards)}</main><script>{GALLERY_JS}</script></body></html>
"""


NOT_FOUND_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Not found · Slides</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:560px;margin:15vh auto;padding:0 24px;color:#1c1c1a;background:#f7f6f2}
@media (prefers-color-scheme:dark){body{color:#ecebe6;background:#141413}}a{color:inherit}</style></head>
<body><h1>Not found</h1><p>That deck or page does not exist. <a href="/">See all published slides</a>.</p></body></html>
"""

HEADERS_FILE = """/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
"""


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_site() -> list[dict]:
    """Regenerate every generated file in site/. Decks themselves are never touched."""
    entries = build_manifest()
    write_atomic(MANIFEST, (json.dumps({"site": PUBLIC_ORIGIN, "decks": entries}, indent=2) + "\n").encode())
    write_atomic(SITE / "index.html", render_gallery(entries, local=False).encode())
    write_atomic(VIEW / "index.html", render_editor(local=False).encode())
    write_atomic(VIEW / "style-gallery.html", STYLE_SRC.read_bytes())
    redirects = "".join(f"/{e['name']} /view/?deck={e['name']} 302\n/{e['name']}/ /view/?deck={e['name']} 302\n"
                        for e in sorted(entries, key=lambda e: e["name"].lower()))
    write_atomic(SITE / "_redirects", redirects.encode())
    write_atomic(SITE / "_headers", HEADERS_FILE.encode())
    write_atomic(SITE / "404.html", NOT_FOUND_PAGE.encode())
    return entries


GENERATED = ["site/index.html", "site/decks.json", "site/_redirects", "site/_headers", "site/404.html",
             "site/view/index.html", "site/view/style-gallery.html"]


# --------------------------------------------------------------------------- git

def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=check)


def current_branch() -> str:
    return git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def commit_and_push(paths: list[str], message: str, push: bool) -> dict:
    git("add", "-A", "--", *paths)
    staged = git("diff", "--cached", "--quiet", "--", *paths, check=False).returncode != 0
    result = {"committed": False, "pushed": False, "commit": git("rev-parse", "--short", "HEAD").stdout.strip()}
    if staged:
        proc = git("commit", "-m", message, "--", *paths, check=False)
        if proc.returncode != 0:
            raise PublishError(500, "git commit failed: " + (proc.stderr or proc.stdout).strip()[-400:])
        result["committed"] = True
        result["commit"] = git("rev-parse", "--short", "HEAD").stdout.strip()
    if push:
        branch = current_branch()
        if branch != DEPLOY_BRANCH:
            raise PublishError(409, f"Saved and committed on branch '{branch}', but only '{DEPLOY_BRANCH}' deploys. "
                                    f"Switch to {DEPLOY_BRANCH} and run: python3 tools/slides.py push")
        proc = git("push", "origin", DEPLOY_BRANCH, check=False)
        if proc.returncode != 0:
            raise PublishError(502, "Saved and committed locally, but git push failed: "
                                    + (proc.stderr or proc.stdout).strip()[-400:]
                                    + " — retry with: python3 tools/slides.py push")
        result["pushed"] = True
    return result


def publish(name: str, body: bytes, push: bool) -> dict:
    name = validate_name(name)
    validate_deck(body)
    with PUBLISH_LOCK:
        target = deck_path(name)
        if target.parent.exists() and (target.parent.is_symlink() or not target.parent.is_dir()):
            raise PublishError(409, "Deck destination is not a plain folder.")
        write_atomic(target, body)
        build_site()
        git_result = commit_and_push([f"site/view/{name}", *GENERATED], f"publish: {name}", push)
    return {
        "ok": True,
        "name": name,
        "path": f"{name}/{name}.json",
        "deck_url": f"{PUBLIC_ORIGIN}/view/{name}/{name}.json",
        "view_url": f"{PUBLIC_ORIGIN}/{name}",
        "sha256": hashlib.sha256(body).hexdigest(),
        **git_result,
    }


# --------------------------------------------------------------------------- local server

LOGIN_PAGE = """<!doctype html><meta charset="utf-8"><title>Publishing authorized</title>
<body style="font:15px system-ui;padding:24px">Local publisher authorized. You can close this window.
<script>
if (window.opener) window.opener.postMessage({type:'modernslides-publish-auth'}, location.origin);
setTimeout(() => window.close(), 150);
</script></body>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "slides-local/1"
    token = secrets.token_urlsafe(32)
    push = True
    port = DEFAULT_PORT

    def log_message(self, fmt, *args):  # quieter log
        sys.stderr.write("  %s\n" % (fmt % args))

    # --- helpers
    def _allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data).encode(), "application/json; charset=utf-8")

    def _session_cookie(self) -> str:
        return f"slides_local={self.token}; Path=/view/api/; HttpOnly; SameSite=Strict"

    def _host_ok(self) -> bool:
        # Defeats DNS-rebinding: only literal loopback host names are served.
        return self.headers.get("Host", "") in self._allowed_hosts()

    # --- routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._send(421, b"Misdirected request", "text/plain")
        path = unquote(urlsplit(self.path).path)
        if path in ("/", "/index.html"):
            return self._send(200, render_gallery(build_manifest(), local=True).encode(), "text/html; charset=utf-8")
        if path == "/view":
            return self._send(308, b"", "text/plain", {"Location": "/view/" + ("?" + urlsplit(self.path).query if urlsplit(self.path).query else "")})
        if path in ("/view/", "/view/index.html"):
            return self._send(200, render_editor(local=True).encode(), "text/html; charset=utf-8",
                              {"Set-Cookie": self._session_cookie()})
        if path == "/view/style-gallery.html":
            return self._send(200, STYLE_SRC.read_bytes(), "text/html; charset=utf-8")
        if path == "/view/api/login.php":
            return self._send(200, LOGIN_PAGE.encode(), "text/html; charset=utf-8",
                              {"Set-Cookie": self._session_cookie()})
        if path == "/decks.json":
            return self._json(200, {"site": PUBLIC_ORIGIN, "decks": build_manifest()})
        m = re.fullmatch(r"/view/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)\.json", path)
        if m and m.group(1) == m.group(2) and m.group(1) in discover_decks():
            return self._send(200, deck_path(m.group(1)).read_bytes(), "application/json; charset=utf-8")
        return self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        path = urlsplit(self.path).path
        if path != "/view/api/publish.php":
            return self._json(404, {"ok": False, "error": "Not found"})
        host = self.headers.get("Host", "")
        if host not in self._allowed_hosts():
            return self._json(421, {"ok": False, "error": "Wrong host."})
        if self.headers.get("Origin") != f"http://{host}":
            return self._json(403, {"ok": False, "error": "Cross-origin publish refused."})
        if self.headers.get("X-ModernSlides-Publish") != "1":
            return self._json(400, {"ok": False, "error": "Missing publish header."})
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        if "slides_local" not in cookie or not secrets.compare_digest(cookie["slides_local"].value, self.token):
            return self._json(401, {"ok": False, "error": "Not authorized."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0:
            return self._json(411, {"ok": False, "error": "Content-Length required."})
        if length > MAX_BYTES:
            return self._json(413, {"ok": False, "error": f"Deck exceeds {MAX_BYTES // 1048576} MiB."})
        body = self.rfile.read(length)
        try:
            result = publish(self.headers.get("X-ModernSlides-Name", ""), body, push=self.push)
        except PublishError as exc:
            sys.stderr.write(f"  publish failed: {exc}\n")
            return self._json(exc.status, {"ok": False, "error": str(exc)})
        except Exception as exc:  # pragma: no cover - surface unexpected failures to the editor
            sys.stderr.write(f"  publish crashed: {exc!r}\n")
            return self._json(500, {"ok": False, "error": f"Publisher error: {exc}"})
        state = "pushed — live in about a minute" if result["pushed"] else "saved locally (not pushed)"
        print(f"  published {result['name']} ({result['commit']}): {state} → {result['view_url']}", flush=True)
        return self._json(200, result)


def cmd_serve(args) -> int:
    Handler.port = args.port
    Handler.push = not args.no_push
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    branch = current_branch()
    print(f"ModernSlides local publisher: {url}")
    print(f"  decks: {VIEW}   branch: {branch}   push: {'on' if Handler.push else 'OFF'}")
    if Handler.push and branch != DEPLOY_BRANCH:
        print(f"  warning: publishing commits to '{branch}', but only '{DEPLOY_BRANCH}' deploys.")
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


def cmd_build(args) -> int:
    entries = build_site()
    print(f"built site/ with {len(entries)} deck(s)")
    return 0


def cmd_list(args) -> int:
    for e in build_manifest():
        print(f"{e['name']:<32} {e['slides']:>3} slides  {e['bytes'] / 1024:>8.0f} KiB  {e['title']}")
    return 0


def cmd_unpublish(args) -> int:
    name = validate_name(args.name)
    if name not in discover_decks():
        print(f"no published deck named {name}", file=sys.stderr)
        return 1
    with PUBLISH_LOCK:
        for f in (VIEW / name).iterdir():
            f.unlink()
        (VIEW / name).rmdir()
        build_site()
        res = commit_and_push([f"site/view/{name}", *GENERATED], f"unpublish: {name}", push=not args.no_push)
    print(f"unpublished {name} ({res['commit']}, pushed={res['pushed']})")
    return 0


def cmd_push(args) -> int:
    build_site()
    res = commit_and_push(["site"], "rebuild site", push=True)
    print(f"pushed {res['commit']}")
    return 0


def cmd_verify(args) -> int:
    local = {e["name"]: e for e in build_manifest()}
    names = [args.name] if args.name else list(local)
    failures = 0
    for name in names:
        url = f"{PUBLIC_ORIGIN}/view/{name}/{name}.json"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "slides-verify/1 (+https://slides.sati.sh)"}), timeout=20) as r:
                live = hashlib.sha256(r.read()).hexdigest()
        except urllib.error.URLError as exc:
            print(f"FAIL {name}: {exc}")
            failures += 1
            continue
        ok = name in local and live == local[name]["sha256"]
        failures += 0 if ok else 1
        print(f"{'ok  ' if ok else 'DIFF'} {name}")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the local editor/publisher")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--no-open", action="store_true", help="do not open a browser")
    s.add_argument("--no-push", action="store_true", help="commit but do not push (testing)")
    sub.add_parser("build", help="regenerate generated files in site/")
    sub.add_parser("list", help="list published decks")
    u = sub.add_parser("unpublish", help="remove a deck from the public site")
    u.add_argument("name")
    u.add_argument("--no-push", action="store_true")
    sub.add_parser("push", help="rebuild, commit, and push site/")
    v = sub.add_parser("verify", help="compare live decks with local copies")
    v.add_argument("name", nargs="?")
    args = parser.parse_args(argv)
    if args.cmd is None:
        args = parser.parse_args(["serve", *(argv or [])])
    handlers = {"serve": cmd_serve, "build": cmd_build, "list": cmd_list,
                "unpublish": cmd_unpublish, "push": cmd_push, "verify": cmd_verify}
    try:
        return handlers[args.cmd](args)
    except PublishError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
