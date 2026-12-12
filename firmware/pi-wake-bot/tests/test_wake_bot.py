import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import wake_bot as wb  # noqa: E402

OWNER = "1001"
MAC = "AA:BB:CC:DD:EE:FF"


class FakeApi:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []
        self.commands = None

    def set_commands(self, commands):
        self.commands = commands

    def send(self, chat, text, buttons=None):
        self.sent.append((chat, text, buttons))
        return 7

    def edit(self, chat, mid, text):
        self.edits.append(text)

    def answer(self, cid):
        self.answers.append(cid)


def msg(text, chat_id=OWNER, from_id=OWNER, kind="private"):
    return {"update_id": 1, "message": {"text": text, "chat": {"id": int(chat_id), "type": kind}, "from": {"id": int(from_id)}}}


def cb(data, chat_id=OWNER, from_id=OWNER):
    return {"update_id": 2, "callback_query": {"id": "c1", "data": data, "from": {"id": int(from_id)},
            "message": {"message_id": 7, "chat": {"id": int(chat_id), "type": "private"}}}}


def make(tmp_path, ping_on=False, hub_after=0):
    api, packets = FakeApi(), []
    state = {"polls": 0}

    def hub():
        state["polls"] += 1
        return hub_after is not None and state["polls"] > hub_after

    clock = {"t": 1_000_000.0}
    bot = wb.WakeBot(api, OWNER, wb.NoteQueue(str(tmp_path)), wb.RateLimiter(str(tmp_path / "w.json")),
                     lambda: packets.append(1), lambda: ping_on, hub,
                     now=lambda: clock["t"], sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
                     uptime=lambda: "1d 2h 3m", wait_s=20)
    return bot, api, packets, clock


def test_magic_packet_bytes():
    p = wb.magic_packet(MAC)
    assert len(p) == 102
    assert p[:6] == b"\xff" * 6
    assert p[6:12] == bytes.fromhex("AABBCCDDEEFF")
    assert p[6:] == bytes.fromhex("AABBCCDDEEFF") * 16
    assert wb.magic_packet("aa-bb-cc-dd-ee-ff") == p


def test_owner_check():
    assert wb.is_owner(msg("/wake"), OWNER)
    assert not wb.is_owner(msg("/wake", chat_id="2002", from_id="2002"), OWNER)
    assert not wb.is_owner(msg("/wake", from_id="2002"), OWNER)
    assert not wb.is_owner(msg("/wake", kind="group"), OWNER)
    assert wb.is_owner(cb("w:yes"), OWNER)
    assert not wb.is_owner(cb("w:yes", from_id="2002"), OWNER)


def test_rate_limiter(tmp_path):
    r = wb.RateLimiter(str(tmp_path / "r.json"))
    assert r.check(1000) is None
    r.record(1000)
    assert "already sent" in r.check(1100)
    assert r.check(1000 + 301) is None
    t = 1000
    for _ in range(4):
        t += 301
        r.record(t)
    assert "Daily" in r.check(t + 301)
    assert wb.RateLimiter(str(tmp_path / "r.json")).times == r.times  # survives a restart
    assert r.check(1000 + 86401 + 4 * 301) is None


def test_queue_append_pull_ack(tmp_path):
    q = wb.NoteQueue(str(tmp_path))
    a, b = q.append("buy Acme Mart milk", 5), q.append("  call Alex  ", 6)
    assert (a, b) == (1, 2)
    assert q.append("   ") is None
    assert [n["text"] for n in q.pull(0)] == ["buy Acme Mart milk", "call Alex"]
    assert [n["id"] for n in q.pull(1)] == [2]
    assert q.ack([1]) == 1
    assert q.ack([2]) == 0
    assert q.append("again") == 3  # ids are never reused
    assert q.count() == 1


def test_queue_cap(tmp_path):
    q = wb.NoteQueue(str(tmp_path))
    for i in range(wb.QUEUE_MAX):
        assert q.append("n%d" % i)
    assert q.append("one too many") is None


def test_http_handler(tmp_path):
    q = wb.NoteQueue(str(tmp_path))
    q.append("hello")
    h = {"X-Pi-Notes-Secret": "s3cret"}
    assert wb.handle_notes_request("GET", "/notes?since=0", {}, b"", q, "s3cret")[0] == 401
    assert wb.handle_notes_request("GET", "/notes", {"X-Pi-Notes-Secret": "x"}, b"", q, "s3cret")[0] == 401
    assert wb.handle_notes_request("GET", "/notes", h, b"", q, "")[0] == 401
    s, body = wb.handle_notes_request("GET", "/notes?since=0", h, b"", q, "s3cret")
    assert s == 200 and body["notes"][0]["text"] == "hello"
    assert wb.handle_notes_request("GET", "/notes?since=zz", h, b"", q, "s3cret")[0] == 400
    s, body = wb.handle_notes_request("POST", "/notes/ack", h, json.dumps({"ids": [1]}).encode(), q, "s3cret")
    assert (s, body) == (200, {"left": 0})
    assert wb.handle_notes_request("POST", "/notes/ack", h, b"nope", q, "s3cret")[0] == 400
    assert wb.handle_notes_request("GET", "/other", h, b"", q, "s3cret")[0] == 404


def test_stranger_ignored(tmp_path):
    bot, api, packets, _ = make(tmp_path)
    assert bot.handle_update(msg("/wake", chat_id="2002", from_id="2002")) == "ignored"
    assert bot.handle_update(cb("w:yes", from_id="2002")) == "ignored"
    assert api.sent == [] and packets == []


def test_wake_card_and_yes(tmp_path):
    bot, api, packets, _ = make(tmp_path, hub_after=2)
    assert bot.handle_update(msg("/wake")) == "wake-card"
    assert api.sent[0][1] == "Wake the PC?" and [b[1] for b in api.sent[0][2]] == ["w:yes", "w:no"]
    assert bot.handle_update(cb("w:yes")) == "woke"
    assert len(packets) == 1 and api.edits[-1] == "PC on, Hub up."
    assert bot.handle_update(msg("/wake")) == "wake-limited"  # 5-minute window


def test_cancel_sends_nothing(tmp_path):
    bot, api, packets, _ = make(tmp_path)
    assert bot.handle_update(cb("w:no")) == "cancel"
    assert packets == [] and api.edits == ["Cancelled."]


def test_already_on_sends_nothing(tmp_path):
    bot, api, packets, _ = make(tmp_path, ping_on=True)
    assert bot.handle_update(cb("w:yes")) == "already-on"
    assert packets == [] and api.edits == ["PC is already on."]


def test_no_answer(tmp_path):
    bot, api, packets, _ = make(tmp_path, hub_after=None)
    assert bot.handle_update(cb("w:yes")) == "no-answer"
    assert len(packets) == 1 and "check WoL" in api.edits[-1]


def test_fast_forward(tmp_path):
    class FfApi:
        def __init__(self, results):
            self.results, self.calls = list(results), []

        def get_updates(self, offset, timeout=30):
            self.calls.append(offset)
            return self.results.pop(0) if self.results else []

    bot, _, _, _ = make(tmp_path)
    bot.api = FfApi([[{"update_id": 42}, {"update_id": 43}]])
    assert bot._fast_forward() == 42  # oldest unconfirmed, not skipped
    assert bot.api.calls == [0]

    bot2, _, _, _ = make(tmp_path)
    bot2.api = FfApi([[]])
    assert bot2._fast_forward() == 0

    class Boom:
        def get_updates(self, offset, timeout=30):
            raise RuntimeError("boom")

    bot3, _, _, _ = make(tmp_path)
    bot3.api = Boom()
    assert bot3._fast_forward() == 0


def test_note_and_status(tmp_path):
    bot, api, _, _ = make(tmp_path, hub_after=None)
    assert bot.handle_update(msg("/note ask Alex")) == "note"
    assert api.sent[-1][1] == "Saved; it goes to the Hub when the PC is on."
    assert bot.handle_update(msg("/note")) == "note-refused"
    bot.handle_update(msg("/status"))
    assert api.sent[-1][1] == "PC: off\nHub: down\nNotes waiting: 1\nPi uptime: 1d 2h 3m"


def test_register_commands(tmp_path):
    bot, api, _, _ = make(tmp_path)
    bot.register_commands()
    assert api.commands == wb.BOT_COMMANDS
    assert [c[0] for c in api.commands] == ["wake", "note", "status"]
    assert all(c[1] for c in api.commands)  # every command has a description
