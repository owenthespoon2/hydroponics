"""Pi wake bot (PI-WAKE-2): a tiny second Telegram bot that wakes the desktop PC and queues notes.

Standard library only. Long polling over HTTPS. Everything private comes from environment variables
(see pi-wake-bot.env.example); nothing secret lives in this file. Logs record events, never message text.

Commands (owner, private chat only): /wake (Yes/Cancel card), /note <text>, /status.
A small HTTP endpoint lets the Hub pull queued notes: GET /notes?since=N and POST /notes/ack.
"""
import hmac
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WAKE_COOLDOWN_S = 5 * 60
WAKE_PER_DAY = 5
WAIT_FOR_HUB_S = 180
POLL_EVERY_S = 5
NOTE_MAX_CHARS = 2000
QUEUE_MAX = 200
CB_YES, CB_NO = "w:yes", "w:no"
BOT_COMMANDS = [
    ("wake", "Wake the PC from sleep or off"),
    ("note", "Save a note for the Hub"),
    ("status", "Show PC / Hub / note status"),
]


# ---------- magic packet ----------

def magic_packet(mac):
    """6 bytes of FF then the MAC 16 times."""
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError("MAC must be 6 bytes")
    return b"\xff" * 6 + raw * 16


def send_magic_packet(mac, broadcast="255.255.255.255", port=9):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(magic_packet(mac), (broadcast, port))
    finally:
        s.close()


# ---------- owner check ----------

def is_owner(update, owner_id):
    """True only for a private chat whose chat id AND sender id both equal the owner id."""
    msg = update.get("message")
    sender = (msg or {}).get("from") or {}
    chat = (msg or {}).get("chat") or {}
    cb = update.get("callback_query")
    if cb:
        sender = cb.get("from") or {}
        chat = (cb.get("message") or {}).get("chat") or {}
    return (chat.get("type") == "private" and str(chat.get("id")) == str(owner_id)
            and str(sender.get("id")) == str(owner_id))


# ---------- rate limit ----------

class RateLimiter:
    """At most 1 wake per cooldown and N per rolling day; kept in a small JSON file so a restart does not reset it."""

    def __init__(self, path=None, cooldown=WAKE_COOLDOWN_S, per_day=WAKE_PER_DAY):
        self.path, self.cooldown, self.per_day = path, cooldown, per_day
        self.times = []
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.times = [float(t) for t in json.load(f)]
            except (OSError, ValueError):
                self.times = []

    def check(self, now):
        """Returns None when a wake is allowed, else a short reason."""
        recent = [t for t in self.times if now - t < 86400]
        if recent and now - max(recent) < self.cooldown:
            return "A wake was already sent a moment ago; waiting for the PC."
        if len(recent) >= self.per_day:
            return "Daily wake limit reached (%d)." % self.per_day
        return None

    def record(self, now):
        self.times = [t for t in self.times if now - t < 86400] + [now]
        if self.path:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.times, f)


# ---------- notes queue ----------

class NoteQueue:
    """Append-only JSONL file. Ids are increasing integers that are never reused (counter file)."""

    def __init__(self, directory):
        os.makedirs(directory, exist_ok=True)
        self.path = os.path.join(directory, "notes.jsonl")
        self.seq_path = os.path.join(directory, "notes.seq")
        self.lock = threading.Lock()

    def _read(self):
        out = []
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        return out

    def _next_id(self, notes):
        last = 0
        if os.path.exists(self.seq_path):
            try:
                with open(self.seq_path, encoding="utf-8") as f:
                    last = int(f.read().strip() or 0)
            except (OSError, ValueError):
                last = 0
        last = max([last] + [n["id"] for n in notes])
        with open(self.seq_path, "w", encoding="utf-8") as f:
            f.write(str(last + 1))
        return last + 1

    def append(self, text, now=None):
        text = text.strip()[:NOTE_MAX_CHARS]
        if not text:
            return None
        with self.lock:
            notes = self._read()
            if len(notes) >= QUEUE_MAX:
                return None
            note = {"id": self._next_id(notes), "ts": int(now if now is not None else time.time()), "text": text}
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(note, ensure_ascii=False) + "\n")
            return note["id"]

    def pull(self, since=0):
        with self.lock:
            return [n for n in self._read() if n["id"] > since]

    def ack(self, ids):
        ids = {int(i) for i in ids}
        with self.lock:
            keep = [n for n in self._read() if n["id"] not in ids]
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                for n in keep:
                    f.write(json.dumps(n, ensure_ascii=False) + "\n")
            os.replace(tmp, self.path)
            return len(keep)

    def count(self):
        with self.lock:
            return len(self._read())


def handle_notes_request(method, path, headers, body, queue, secret):
    """Pure request handler: returns (status, json-able). Needs header X-Pi-Notes-Secret."""
    given = headers.get("X-Pi-Notes-Secret", "")
    if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
        return 401, {"error": "unauthorized"}
    parsed = urllib.parse.urlparse(path)
    if method == "GET" and parsed.path == "/notes":
        try:
            since = int(urllib.parse.parse_qs(parsed.query).get("since", ["0"])[0])
        except ValueError:
            return 400, {"error": "bad since"}
        return 200, {"notes": queue.pull(since)}
    if method == "POST" and parsed.path == "/notes/ack":
        try:
            ids = json.loads(body or b"{}").get("ids", [])
            if not isinstance(ids, list):
                raise ValueError
            left = queue.ack(ids)
        except (ValueError, TypeError):
            return 400, {"error": "bad body"}
        return 200, {"left": left}
    return 404, {"error": "not found"}


def make_http_server(bind, port, queue, secret):
    class Handler(BaseHTTPRequestHandler):
        def _go(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(n, 65536)) if n else b""
            status, payload = handle_notes_request(method, self.path, self.headers, body, queue, secret)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def log_message(self, *a):  # no request logging (paths carry nothing secret, but keep it quiet)
            pass

    return ThreadingHTTPServer((bind, port), Handler)


# ---------- checks ----------

def ping(host, runner=subprocess.run):
    flag = "-n" if sys.platform == "win32" else "-c"
    try:
        return runner(["ping", flag, "1", "-W" if flag == "-c" else "-w", "2" if flag == "-c" else "2000", host],
                      capture_output=True, timeout=6).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def hub_up(url, opener=urllib.request.urlopen):
    try:
        with opener(url, timeout=4) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def pc_awake(ip):
    """True while the host's NIC is powered and its OS is awake, independent of
    Windows Firewall (which blocks ICMP echo but never ARP). Sends a probe UDP
    datagram to force a neighbour refresh, then reads /proc/net/arp for a
    completed (0x2) entry. A sleeping (S3) or off host answers no ARP, so this
    turns False; detection can lag ~40 s after sleep while the kernel still
    trusts the stale entry."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.sendto(b"", (ip, 9))
        finally:
            s.close()
    except OSError:
        pass
    time.sleep(0.3)
    try:
        with open("/proc/net/arp") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[0] == ip and int(parts[2], 16) & 0x2:
                    return True
    except OSError:
        pass
    return False


def pi_uptime(path="/proc/uptime"):
    try:
        with open(path) as f:
            s = int(float(f.read().split()[0]))
        return "%dd %dh %dm" % (s // 86400, s % 86400 // 3600, s % 3600 // 60)
    except (OSError, ValueError, IndexError):
        return "unknown"


# ---------- telegram ----------

class TelegramApi:
    def __init__(self, token):
        self.base = "https://api.telegram.org/bot%s/" % token

    def call(self, method, params, timeout=40):
        req = urllib.request.Request(self.base + method, json.dumps(params).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())

    def get_updates(self, offset, timeout=30):
        return self.call("getUpdates", {"offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]}, 40)["result"]

    def send(self, chat_id, text, buttons=None):
        p = {"chat_id": chat_id, "text": text}
        if buttons:
            p["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        return self.call("sendMessage", p)["result"]["message_id"]

    def edit(self, chat_id, message_id, text):
        self.call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})

    def answer(self, callback_id):
        self.call("answerCallbackQuery", {"callback_query_id": callback_id})

    def set_commands(self, commands):
        """Publish the "/" menu (a list of (command, description) pairs)."""
        self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})


class WakeBot:
    def __init__(self, api, owner_id, queue, limiter, send_packet, ping_fn, hub_fn,
                 awake_fn=None, now=time.time, sleep=time.sleep, uptime=pi_uptime, wait_s=WAIT_FOR_HUB_S):
        self.api, self.owner_id, self.queue, self.limiter = api, owner_id, queue, limiter
        self.send_packet, self.ping, self.hub_up = send_packet, ping_fn, hub_fn
        self.awake = awake_fn or (lambda: False)
        self.now, self.sleep, self.uptime, self.wait_s = now, sleep, uptime, wait_s

    def handle_update(self, update):
        """Returns the name of what was done (for tests and logs); never message text."""
        if not is_owner(update, self.owner_id):
            return "ignored"
        if "callback_query" in update:
            return self._callback(update["callback_query"])
        text = (update["message"].get("text") or "").strip()
        chat = update["message"]["chat"]["id"]
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd == "/wake":
            reason = self.limiter.check(self.now())
            if reason:
                self.api.send(chat, reason)
                return "wake-limited"
            self.api.send(chat, "Wake the PC?", [("Yes", CB_YES), ("Cancel", CB_NO)])
            return "wake-card"
        if cmd == "/note":
            nid = self.queue.append(rest, self.now())
            self.api.send(chat, "Saved; it goes to the Hub when the PC is on." if nid else
                          "Not saved (empty, or the queue is full).")
            return "note" if nid else "note-refused"
        if cmd == "/status":
            pc = self.ping_pc()
            hub = self.hub_up()
            self.api.send(chat, "PC: %s\nHub: %s\nNotes waiting: %d\nPi uptime: %s" % (
                "up" if pc else "off", "up" if hub else "down", self.queue.count(), self.uptime()))
            return "status"
        if cmd in ("/start", "/help"):
            self.api.send(chat, "/wake - wake the PC\n/note <text> - save a note for the Hub\n/status")
            return "help"
        return "ignored"

    def ping_pc(self):
        return self.ping()

    def register_commands(self):
        """Publish our "/" menu. Called only while this bot owns the token (PC down)."""
        self.api.set_commands(BOT_COMMANDS)

    def _callback(self, cb):
        chat = cb["message"]["chat"]["id"]
        mid = cb["message"]["message_id"]
        self.api.answer(cb["id"])
        if cb.get("data") == CB_NO:
            self.api.edit(chat, mid, "Cancelled.")
            return "cancel"
        if cb.get("data") != CB_YES:
            return "ignored"
        reason = self.limiter.check(self.now())
        if reason:
            self.api.edit(chat, mid, reason)
            return "wake-limited"
        if self.ping_pc():
            self.api.edit(chat, mid, "PC is already on.")
            return "already-on"
        self.limiter.record(self.now())
        self.send_packet()
        self.api.edit(chat, mid, "Wake packet sent. Waiting for the Hub (up to 3 minutes)...")
        waited = 0
        while waited <= self.wait_s:
            if self.hub_up():
                self.api.edit(chat, mid, "PC on, Hub up.")
                return "woke"
            self.sleep(POLL_EVERY_S)
            waited += POLL_EVERY_S
        self.api.edit(chat, mid, "No answer - check WoL settings.")
        return "no-answer"

    def _fast_forward(self):
        """Offset of the OLDEST unconfirmed update (or 0). getUpdates(0) returns
        the earliest update the website bot had not yet confirmed and leaves it
        unread, so a /wake sent while the PC was falling asleep is NOT dropped;
        empty queue -> 0. Never -1: that would silently consume a pending /wake."""
        try:
            oldest = self.api.get_updates(0, timeout=2)
        except Exception:
            return 0
        return oldest[0]["update_id"] if oldest else 0

    def run(self):
        # FAILOVER: this bot and the website bot (on the PC) share ONE Telegram
        # token. Two long-pollers on one token race over the offset, so we only
        # poll while the PC is down; while it is up we stand down and never touch
        # getUpdates. The website bot owns the offset whenever the PC can host it.
        offset = None
        while True:
            if self.hub_up() or self.awake() or self.ping_pc():
                offset = None  # reset: next take-over fast-forwards past old updates
                self.sleep(15)
                continue
            if offset is None:
                offset = self._fast_forward()
                try:
                    self.register_commands()
                    print("commands: registered", flush=True)
                except Exception as e:
                    print("commands error:", type(e).__name__, flush=True)
            try:
                for u in self.api.get_updates(offset, timeout=10):
                    offset = u["update_id"] + 1
                    try:
                        # Wake waits block this loop on purpose: one wake at a time.
                        print("update:", self.handle_update(u), flush=True)
                    except Exception as e:  # keep running; log the type only
                        print("error:", type(e).__name__, flush=True)
            except Exception as e:
                print("poll error:", type(e).__name__, flush=True)
                time.sleep(5)


def main():
    env = os.environ
    data_dir = env.get("WAKE_BOT_DATA", os.path.expanduser("~/.pi-wake-bot"))
    os.makedirs(data_dir, exist_ok=True)
    queue = NoteQueue(data_dir)
    mac, bcast = env["PC_MAC"], env.get("PC_BCAST", "255.255.255.255")
    host, hub_url = env["PC_HOST"], env["HUB_VERSION_URL"]
    secret = env.get("NOTES_SECRET", "")
    if secret:
        srv = make_http_server(env.get("NOTES_BIND", "127.0.0.1"), int(env.get("NOTES_PORT", "8765")), queue, secret)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    bot = WakeBot(TelegramApi(env["WAKE_BOT_TOKEN"]), env["WAKE_OWNER_CHAT_ID"], queue,
                  RateLimiter(os.path.join(data_dir, "wakes.json")),
                  lambda: send_magic_packet(mac, bcast), lambda: ping(host), lambda: hub_up(hub_url),
                  lambda: pc_awake(host))
    bot.run()


if __name__ == "__main__":
    main()
