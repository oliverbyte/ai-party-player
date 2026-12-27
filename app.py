"""Web server of the party jukebox: guest page, host page, big screen with the player."""

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import string
import sys
from urllib.parse import urlsplit

import segno
from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web

import genres
import journal
import lang
import push
import tunnel
from brain import Brain
from lang import T, tell, word
from music import MARKET, ROOT, SONG_URI, Music, UserError
from party import HOME, Party
from rules import COUNTRIES, DECADES, DEFAULT, GENRE_NAMES, LANGUAGES, NOT_DANCED, OCCASIONS, PHASES, RULES_FILE, Rules

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8420"))
WEB = ROOT / "web"
TUNNEL = os.getenv("TUNNEL", "").casefold() in ("1", "on", "true", "yes")
SIGNED_UP = web.RequestKey("signed up", str)  # a guest who has just joined, for the diary

MUSIC = web.AppKey("music", Music)
PARTY = web.AppKey("party", Party)
routes = web.RouteTableDef()

ADMIN_FILE = ROOT / ".admin-key"
ADMIN_COOKIE = "party_admin"
GUEST_COOKIE = "party_guest"
EVENT_FILE = ROOT / ".event-key"  # the secret part of the address, a new one for each party
EVENT_COOKIE = "party_event"


def admin_key() -> str:
    if not ADMIN_FILE.exists():
        ADMIN_FILE.touch(mode=0o600)
        ADMIN_FILE.write_text(secrets.token_urlsafe(16))
    return ADMIN_FILE.read_text().strip()


def event_key(new: bool = False) -> str:
    if new or not EVENT_FILE.exists():
        EVENT_FILE.touch(mode=0o600)
        EVENT_FILE.write_text("".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(22)))
    return EVENT_FILE.read_text().strip()


def same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())


def is_invited(request: web.Request) -> bool:
    """Whether the visitor came with the address of this party, or is known already."""
    return is_admin(request) or same(request.cookies.get(EVENT_COOKIE, ""), event_key()) or guest_id(request) in request.app[PARTY].guests


def is_tunnel(request: web.Request) -> bool:
    """Whether the request came in through Cloudflare, which also connects from this computer."""
    return any(h in request.headers for h in ("Cf-Connecting-Ip", "Cf-Ray", "X-Forwarded-For"))


def is_local(request: web.Request) -> bool:
    if is_tunnel(request):
        return False
    # Checking the host name as well keeps websites from reaching us through DNS tricks.
    return request.remote == "127.0.0.1" and request.host.split(":")[0] in ("127.0.0.1", "localhost")


def is_admin(request: web.Request) -> bool:
    """This computer is always admin, other devices in the same network need the key from the admin link."""
    if is_tunnel(request):
        return False
    return is_local(request) or secrets.compare_digest(
        request.cookies.get(ADMIN_COOKIE, "").encode(), admin_key().encode()
    )


def guest_url() -> str:
    """The address of this party for the QR codes. With a tunnel always the public one, "" while it is not known yet."""
    base = (tunnel.setup()[1] or tunnel.address(PORT)) if TUNNEL else f"http://{lan_address()}:{PORT}"
    return base and f"{base}/party/{event_key()}"


def lan_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing, only picks the network interface
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


@web.middleware
async def language(request: web.Request, handler):
    """Everything is answered in the language of the browser."""
    lang.current.set(lang.choose(request.headers.get("Accept-Language", "")))
    try:
        response = await handler(request)
    except web.HTTPException as e:
        e.headers["Vary"] = "Accept-Language"
        raise
    if not response.prepared:
        response.headers["Vary"] = "Accept-Language"
    return response


@web.middleware
async def guard(request: web.Request, handler):
    # Requiring JSON forces a CORS preflight, so other websites cannot post here.
    if request.method == "POST" and request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType
    # The pages themselves are only served by their routes below, which check the address.
    asset = request.path.startswith("/web/") and request.path.endswith((".js", ".css", ".png")) or request.path == "/sw.js"
    host = request.path == "/admin" and not is_tunnel(request)
    if not (asset or host or request.path.startswith("/party/") or request.path.startswith("/api/") and is_invited(request)):
        raise web.HTTPNotFound(text=word("There is nothing here. Please scan the QR code of the party."))
    try:
        if request.path.startswith("/api/host/") and not is_admin(request):
            raise UserError("Only the DJ may do that")
        response = await handler(request)
        await note(request, response)
        if not response.prepared:  # else Cloudflare and browsers keep old pages
            response.headers["X-Robots-Tag"] = "noindex"
            response.headers.setdefault("Cache-Control", "no-store" if request.path.startswith("/api/") else "private, no-cache")
        return response
    except UserError as e:
        await note(request, error=e)
        return web.json_response({"error": str(e)}, status=400)
    except (TimeoutError, ClientError):
        return web.json_response({"error": word("Apple Music cannot be reached")}, status=502)


ACTIONS = {"/api/search": "q", "/api/proposals": ""}  # reading, but worth a line in the diary


async def note(request: web.Request, answer: web.StreamResponse | None = None, error: UserError | None = None):
    """What a guest or the DJ did, and how it went, for the diary. Nobody has to wait or fail because of it."""
    try:
        await _note(request, answer, error)
    except Exception:
        logging.exception("Diary")


async def _note(request: web.Request, answer: web.StreamResponse | None, error: UserError | None):
    path = request.path
    if request.method != "POST" and path not in ACTIONS:
        return
    party, what = request.app[PARTY], {}
    with contextlib.suppress(ValueError, web.HTTPException):
        what = dict(request.query) if request.method != "POST" else await body(request)
    if path == "/api/push":
        what = {"on": what.get("off") is not True}  # the address on the phone is a secret of the guest
    elif path == "/api/host/rules":
        what = {}  # save_rules() notes what changed
    known = request.app[MUSIC].known
    if isinstance(uri := what.pop("uri", None), str):
        what["song"] = journal.song(known.get(uri, {"uri": uri[:60]}))
    if isinstance(uris := what.pop("uris", None), list):
        what["songs"] = [known[u]["name"] if u in known else u for u in uris[:50] if isinstance(u, str)]
    if request.method != "POST" and answer is not None and isinstance(getattr(answer, "text", None), str):
        what["found"] = [f"{t['artists']} - {t['name']}" for t in json.loads(answer.text) if isinstance(t, dict) and "name" in t]
    guest = party.known_as(request.get(SIGNED_UP, "")) or guest_id(request)
    who = "dj" if path.startswith("/api/host/") else party.tag(guest) if guest in party.guests else "new guest"
    journal.write("dj" if who == "dj" else "guest", who=who, did=path.removeprefix("/api/").removeprefix("host/"), what=what, refused=error and error.text)


async def body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest
    return data


async def song_uri(request: web.Request) -> str:
    uri = (await body(request)).get("uri")
    if not (isinstance(uri, str) and SONG_URI.fullmatch(uri)):
        raise web.HTTPBadRequest
    return uri


def ok(**data) -> web.Response:
    return web.json_response({"ok": True} | data)


# --- pages


def html(name: str) -> web.Response:
    return web.Response(text=lang.page((WEB / name).read_text()), content_type="text/html")


def page(request: web.Request, name: str) -> web.Response:
    """A page of the party. Whoever has its address may use the rest of the app from then on."""
    key = request.match_info["event"]
    if not same(key, event_key()):
        raise web.HTTPNotFound(text=word("This party does not exist or is over. Please scan the current QR code."))
    response = html(name)
    response.set_cookie(EVENT_COOKIE, key, max_age=2 * 86400, httponly=True, samesite="Lax", secure=is_tunnel(request))
    return response


@routes.get("/party/{event}")
@routes.get("/party/{event}/")
async def guest_page(request: web.Request):
    response = page(request, "guest.html")
    response.text = response.text.replace('href="manifest.json"', f'href="/party/{event_key()}/manifest.json"')
    return response


@routes.get("/party/{event}/manifest.json")
async def manifest(request: web.Request):
    """Makes the page an app on the home screen. iPhones only allow notifications there."""
    if not same(request.match_info["event"], event_key()):
        raise web.HTTPNotFound
    name = request.app[PARTY].settings["title"] or word("Make a wish")
    icons = [{"src": f"/web/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)]
    path = f"/party/{event_key()}"
    return web.json_response({"name": name, "short_name": name[:20], "id": path, "start_url": path, "scope": "/party/", "display": "standalone",
                              "background_color": "#131114", "theme_color": "#131114", "icons": icons}, content_type="application/manifest+json")  # fmt: skip


@routes.get("/sw.js")
async def service_worker(_):
    """At the top, because it only works for pages below its own address."""
    return web.FileResponse(WEB / "sw.js")


@routes.get("/party/{event}/screen")
async def screen_page(request: web.Request):
    """Only for this network, like the host page."""
    if is_tunnel(request):
        raise web.HTTPNotFound(text=word("The big screen is only available in the Wi-Fi of the party."))
    response = page(request, "screen.html")
    if request.remote == lan_address():
        # This computer under its network address, where browsers refuse to play protected music.
        raise web.HTTPFound(f"http://127.0.0.1:{PORT}{request.path}")
    return response


@routes.get("/admin")
async def host_page(request: web.Request):
    """Only for this network, guard() hides it from the tunnel."""
    if key := request.query.get("key"):
        if not secrets.compare_digest(key.encode(), admin_key().encode()):
            raise web.HTTPForbidden(text=word("This admin link is not valid."))
        response = web.HTTPFound("/admin")
        response.set_cookie(ADMIN_COOKIE, key, max_age=30 * 86400, httponly=True, samesite="Lax")
        raise response
    if not is_admin(request):
        raise web.HTTPForbidden(text=word("Only for the DJ. Please open the link from the DJ desk on the computer."))
    return html("host.html")


# --- everyone


def guest_id(request: web.Request) -> str:
    return request.app[PARTY].known_as(request.cookies.get(GUEST_COOKIE, ""))


@routes.get("/api/state")
async def state(request: web.Request):
    party, guest = request.app[PARTY], guest_id(request)
    # The host page and the big screen ask as well, maybe in the browser of someone who is also a guest.
    if guest in party.guests and urlsplit(request.headers.get("Referer", "")).path.rstrip("/") in ("", f"/party/{event_key()}"):
        party.see(guest, looking="hidden" not in request.query)
    return web.json_response(party.state(guest, facts="facts" in request.query))


@routes.get("/api/locale")
async def locale(_):
    """What the scripts of the pages need to speak the language of the browser."""
    response = web.json_response(lang.MESSAGES[lang.current.get()])
    response.enable_compression()
    return response


@routes.get("/api/genres")
async def genre_names(_):
    return web.json_response(genres.sorted_names())


@routes.get("/api/dances")
async def dances(_):
    """The genres a new guest can tick."""
    return web.json_response({g: name for g, name in genres.sorted_names().items() if g not in NOT_DANCED})


@routes.get("/api/invite")
async def invite(_):
    url = guest_url()
    ready = bool(tunnel.address(PORT)) if TUNNEL else True
    return web.json_response({"url": url, "svg": code(url) if url else "", "public": TUNNEL, "ready": ready, "path": f"/party/{event_key()}"})


def code(url: str) -> str:
    return segno.make(url, error="m").svg_inline(omitsize=True, light="#fff")


@routes.get("/api/search")
async def search(request: web.Request):
    if guest_id(request) not in request.app[PARTY].guests and not is_admin(request):
        raise UserError("Please enter your name first")
    query = request.query.get("q", "").strip()[:200]
    songs = await request.app[MUSIC].search(query) if query else []
    return web.json_response(request.app[PARTY].arrange(songs))


@routes.post("/api/join")
async def join(request: web.Request):
    guest = request.cookies.get(GUEST_COOKIE, "")[:40] or secrets.token_urlsafe(12)  # of this device
    data = await body(request)
    request.app[PARTY].join(guest, str(data.get("name") or ""), data.get("year"), data.get("genres"))
    request[SIGNED_UP] = guest
    response = ok()
    response.set_cookie(GUEST_COOKIE, guest, max_age=2 * 86400, httponly=True, samesite="Lax", secure=is_tunnel(request))
    return response


@routes.post("/api/wish")
async def wish(request: web.Request):
    track = await request.app[MUSIC].track(await song_uri(request))
    return ok(**await request.app[PARTY].wish(track, guest_id(request) or "?"))


@routes.get("/api/kinds")
async def kinds(_):
    """What a guest can ask for without naming a song."""
    return web.json_response(tell({
        "genre": {g: name for g, name in genres.sorted_names().items() if g not in NOT_DANCED},
        "decade": {d: T(name) for d, name in DECADES.items() if d},
        "language": {k: T(name) for k, (name, _) in LANGUAGES.items() if k},
    }))


@routes.get("/api/proposals")
async def proposals(request: web.Request):
    """Songs to choose from for a guest who has none in mind."""
    guest = guest_id(request)
    if guest not in request.app[PARTY].guests:
        raise UserError("Please enter your name first")
    return web.json_response(await request.app[PARTY].propose(guest, *(request.query.get(k, "") for k in ("genre", "decade", "language"))))


@routes.post("/api/vote")
async def vote(request: web.Request):
    way = (await body(request)).get("vote")
    if way not in (None, -1, 0, 1):
        raise web.HTTPBadRequest
    request.app[PARTY].vote(await song_uri(request), guest_id(request), way)
    return ok()


@routes.get("/api/push")
async def push_key(_):
    return web.json_response({"key": push.public_key()})


@routes.post("/api/push")
async def allow_push(request: web.Request):
    """The guest wants notifications on this device, or with "off" no more."""
    data = await body(request)
    to = push.checked(data)
    if not to:
        raise web.HTTPBadRequest
    to |= {"lang": lang.current.get(), "page": f"/party/{event_key()}"}
    request.app[PARTY].allow_push(guest_id(request), to, data.get("off") is not True)
    return ok()


@routes.post("/api/withdraw")
async def withdraw(request: web.Request):
    request.app[PARTY].remove(await song_uri(request), guest_id(request) or "?")
    return ok()


# --- the host


@routes.post("/api/host/wish")
async def host_wish(request: web.Request):
    track = await request.app[MUSIC].track(await song_uri(request))
    return ok(**await request.app[PARTY].wish(track))


@routes.post("/api/host/play")
async def host_play(request: web.Request):
    await request.app[PARTY].play_now(await request.app[MUSIC].track(await song_uri(request)))
    return ok()


@routes.post("/api/host/remove")
async def host_remove(request: web.Request):
    request.app[PARTY].remove(await song_uri(request))
    return ok()


@routes.get("/api/host/genres")
async def host_genres(request: web.Request):
    return web.json_response(request.app[PARTY].genres())


@routes.post("/api/host/genres")
async def host_save_genre(request: web.Request):
    return ok(name=await request.app[PARTY].save_genre(await body(request)))


@routes.post("/api/host/genres/delete")
async def host_delete_genre(request: web.Request):
    request.app[PARTY].delete_genre(str((await body(request)).get("key")))
    return ok()


@routes.post("/api/host/genres/block")
async def host_block_genre(request: web.Request):
    data = await body(request)
    request.app[PARTY].block_genre(str(data.get("key")), data.get("blocked") is True)
    return ok()


@routes.get("/api/host/crowd")
async def host_crowd(request: web.Request):
    return web.json_response(request.app[PARTY].crowd())


@routes.get("/api/host/diary")
async def host_diary(request: web.Request):
    """What happened on an evening, the latest first. Like the whole host page only for this network."""
    party, days = request.app[PARTY], journal.days()
    day = request.query.get("day") or (days[0] if days else "")
    try:
        limit = min(max(int(request.query.get("limit", journal.SHOWN)), 1), 5000)
    except ValueError:
        raise web.HTTPBadRequest from None
    names = {party.tag(k): g["name"] for k, g in party.guests.items()}
    entries, more = journal.read(day, request.query.get("kind", ""), limit, names)
    return web.json_response({"days": days, "day": day, "entries": tell(entries), "more": more})


@routes.post("/api/host/guest/remove")
async def host_remove_guest(request: web.Request):
    request.app[PARTY].remove_guest(str((await body(request)).get("id") or ""))
    return ok()


@routes.post("/api/host/order")
async def host_order(request: web.Request):
    request.app[PARTY].reorder((await body(request)).get("uris"))
    return ok()


@routes.post("/api/host/pause")
async def host_pause(request: web.Request):
    await request.app[PARTY].pause((await body(request)).get("paused") is True)
    return ok()


@routes.post("/api/host/event")
async def new_event(request: web.Request):
    """The next party: a new address, and nobody from the last one gets in."""
    request.app[PARTY].new_event()
    event_key(new=True)
    return ok()


@routes.post("/api/host/jump")
async def host_jump(request: web.Request):
    await request.app[PARTY].jump(await song_uri(request))
    return ok()


@routes.post("/api/host/skip-block")
async def host_skip_block(request: web.Request):
    return ok(genre=request.app[PARTY].skip_block(await song_uri(request)))


@routes.post("/api/host/extend")
async def host_extend(request: web.Request):
    request.app[PARTY].extend()
    return ok()


@routes.post("/api/host/skip")
async def host_skip(request: web.Request):
    await request.app[PARTY].skip()
    return ok()


@routes.post("/api/host/genre")
async def host_genre(request: web.Request):
    genre = (await body(request)).get("genre")
    if genre not in ("", *GENRE_NAMES) or genre == "other":
        raise web.HTTPBadRequest
    request.app[PARTY].change_genre(genre)
    return ok()


@routes.post("/api/host/save")
async def host_save(request: web.Request):
    return ok(songs=await request.app[PARTY].save_playlist())


def describe(party: Party) -> dict:
    return tell(party.settings | {
        "error": party.message(),
        "genre": party.forced or party.chosen or "",
        "fitting": [g for g in genres.sorted_names() if g != "other" and party.rules.suits_phase(g)],
        "unusual": [g for g in genres.sorted_names() if g != "other" and not party.rules.suits_phase(g)],
        "phases": {k: T(name) for k, (name, _, _) in PHASES.items()},
        "decades": {k: T(name) for k, name in DECADES.items()},
        "languages": {k: T(name) for k, (name, _) in LANGUAGES.items()},
        "occasions": {o: T(o) for o in OCCASIONS},
        "home": T(COUNTRIES[HOME][0]),
        "countries": dict(sorted(((k, word(name)) for k, (name, _) in COUNTRIES.items()), key=lambda c: genres.alphabetical(c[1]))),
        "genres": genres.sorted_names(),
    })


@routes.get("/api/host/settings")
async def get_settings(request: web.Request):
    return web.json_response(describe(request.app[PARTY]))


@routes.post("/api/host/settings")
async def save_settings(request: web.Request):
    party, data = request.app[PARTY], await body(request)
    await party.configure(data)
    return web.json_response(describe(party))


@routes.get("/api/host/rules")
async def get_rules(request: web.Request):
    return web.json_response(request.app[PARTY].rules.describe())


@routes.post("/api/host/rules")
async def save_rules(request: web.Request):
    """The whole list, in the order that shall count. "reset" brings back the defaults."""
    party, data = request.app[PARTY], await body(request)
    items = DEFAULT if data.get("reset") is True else data.get("items")
    before = {r["id"]: r for r in party.rules.items}
    party.rules.replace(items, data.get("version"))
    after = {r["id"]: r for r in party.rules.items}
    journal.write(
        "rules", changed=[r for k, r in after.items() if before.get(k) != r], removed=[r for k, r in before.items() if k not in after],
        order=[r["kind"] for r in party.rules.items if r["on"]],
    )  # fmt: skip
    party.forget_ideas()
    return web.json_response(party.rules.describe())


@routes.post("/api/host/rules/understand")
async def understand(request: web.Request):
    text = str((await body(request)).get("text") or "").strip()[:500]
    if not text:
        raise UserError("Please write first what should apply")
    return web.json_response({"items": await request.app[PARTY].brain.understand(text)})


@routes.get("/api/host/code")
async def host_code(_):
    """Every address as text and QR code, once for the network and once for the tunnel, which only leads to the page for guests."""
    path, network = f"/party/{event_key()}", f"http://{lan_address()}:{PORT}"

    def pages(base: str, local: bool) -> list[dict]:
        urls = [("guests", base and base + path), ("screen", f"{base}{path}/screen" if local else "")]
        urls.append(("host", f"{base}/admin?key={admin_key()}" if local else ""))
        return [{"page": n, "url": u, "svg": code(u) if u else ""} for n, u in urls]

    return web.json_response({
        "path": path,
        "local": pages(network, True),
        "public": pages(tunnel.setup()[1] or tunnel.address(PORT), False) if TUNNEL else None,
        "ready": bool(TUNNEL and tunnel.address(PORT)),
    })  # fmt: skip



# --- the player, only on this computer: browsers play protected music on secure origins only


@routes.get("/api/host/player")
async def player_setup(request: web.Request):
    if not is_local(request):
        raise UserError("Music only plays on the computer that runs the app")
    music = request.app[MUSIC]
    return web.json_response({"token": music.token() if music.full else None, "storefront": MARKET})


@routes.get("/api/host/player/ws")
async def player_socket(request: web.Request):
    if not is_local(request) or urlsplit(request.headers.get("Origin", "")).netloc != request.host:
        raise web.HTTPForbidden
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    party = request.app[PARTY]
    await party.connect(ws)
    journal.write("big screen connected")
    try:
        async for frame in ws:
            if frame.type == WSMsgType.TEXT:
                with contextlib.suppress(ValueError):
                    msg = frame.json()
                    if isinstance(msg, dict):
                        await party.report(msg)
    finally:
        party.disconnect(ws)
        journal.write("big screen gone")
    return ws


async def lifespan(app: web.Application):
    async with ClientSession(timeout=ClientTimeout(total=10)) as http:
        app[MUSIC] = music = Music(http)
        if music.full:
            try:
                music.token()
            except UserError as e:
                sys.exit(str(e))
        else:
            print("No Apple key: only 30 second previews, see README.md")
        try:
            genres.load()
            genres.apply(HOME)  # the rules may name them
            rules = Rules(file=RULES_FILE)
        except UserError as e:
            sys.exit(str(e))
        app[PARTY] = party = Party(music, Brain(http, rules), rules)
        journal.write("app started", settings=party.settings, guests=len(party.guests), rules=[r for r in rules.items if r["on"]])
        task = asyncio.create_task(party.run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        party.save()
        journal.write("app stopped")


async def close_player(app: web.Application):
    if (ws := app[PARTY].player) is not None:
        await ws.close()


def build() -> web.Application:
    app = web.Application(middlewares=[language, guard])
    app.add_routes(routes)
    app.router.add_static("/web", WEB)
    app.cleanup_ctx.append(lifespan)
    app.on_shutdown.append(close_player)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    journal.start()
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    print(f"Host:   http://127.0.0.1:{PORT}/admin")
    print(f"Screen: http://127.0.0.1:{PORT}/party/{event_key()}/screen")
    print(f"Guests: {guest_url() or 'see the QR code on the big screen'}")
    if TUNNEL:
        tunnel.start(PORT)
    web.run_app(build(), host=HOST, port=PORT, print=None)


if __name__ == "__main__":
    main()
