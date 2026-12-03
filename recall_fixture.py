import json
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event

from dispatch.http_service import create_teacher_server
from lab import ClassroomLab, load_example
from lesson.drafts import SeatDirectory
from playout.http_device import create_device_server


class ReplyRelay(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with closing(HTTPConnection("127.0.0.1", self.server.device_port, timeout=3)) as upstream:
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
            payload = response.read()
            status = response.status
            content_type = response.getheader("Content-Type", "application/json")
        if self.server.drop_replies.is_set():
            self.close_connection = True
            return
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class RecallLab(ClassroomLab):
    def __init__(self, seats):
        super().__init__(seats)
        self.teacher_servers = ExitStack()
        self.drop_replies = Event()

    def restart(self):
        self.servers.close()
        with ExitStack() as opened:
            device = create_device_server(self.directory / "voice.sqlite", self.seats)
            self.device_url = self._run(device, opened)
            relay = ThreadingHTTPServer(("127.0.0.1", 0), ReplyRelay)
            relay.device_port = device.server_port
            relay.drop_replies = self.drop_replies
            self.relay_url = self._run(relay, opened)
            opened.callback(self.stop_teacher)
            self.start_teacher()
            self.servers = opened.pop_all()

    def stop_teacher(self):
        self.teacher_servers.close()

    def start_teacher(self):
        self.stop_teacher()
        teacher = create_teacher_server(
            self.directory / "teacher.sqlite", SeatDirectory(self.seats), self.relay_url,
        )
        self.teacher_url = self._run(teacher, self.teacher_servers)

    @contextmanager
    def lose_device_replies(self):
        self.drop_replies.set()
        try:
            yield
        finally:
            self.drop_replies.clear()


def prepare(lab, example):
    for card in (*example["materials"], example["later_material"]):
        lab.register(card)
    lab.freeze({"edition_id": "R1", "seats": {"A": ["M1", "M2", "M3"], "B": ["C1", "C2"]}})
    anchor = lab.send("H", "M1")
    assert anchor["status"] == "played"
    lab.control("A", hold_play=True)
    for request_id, phrase_id in (("B", "M2"), ("C", "M3")):
        assert lab.send(request_id, phrase_id)["status"] == "pending"
    return {"recall_id": "RPT", "edition_id": "R1", "seat": "A",
            "anchor_request_id": "H", "separator_request_ids": ["B", "C"]}


def listened(lab):
    return [event["request_id"] for event in lab.events("A")]


def ordinary_repeat(example):
    with RecallLab(example["seats"]) as lab:
        prepare(lab, example)
        assert [lab.cancel(order)["status"] for order in ("B", "C")] == ["cancelled", "cancelled"]
        assert lab.send("RPT", "M1")["status"] == "pending"
        lab.control("A", hold_play=False)
        lab.step("A")
        actual = listened(lab)
        assert actual == ["H", "RPT"], actual
        return actual


def wait_for_report(example):
    with RecallLab(example["seats"]) as lab:
        prepare(lab, example)
        with lab.lose_device_replies():
            cancellation = lab.cancel("B")
        assert cancellation["status"] == "pending", cancellation
        lab.teacher("/collect", {})
        assert lab.lookup("B")["status"] == "cancelled"
        lab.stop_teacher()
        lab.control("A", hold_play=False, hold_reply=True)
        lab.step("A")
        actual = listened(lab)
        assert actual == ["H", "C"], actual
        lab.restart()
        assert listened(lab) == actual
        assert lab.lookup("C")["status"] == "pending"
        assert lab.seal()["status"] == "pending"
        lab.device("/release-report", {"request_id": "C"})
        lab.teacher("/collect", {})
        sealed = lab.seal()
        assert sealed["status"] == "sealed", sealed
        assert [p["request_id"] for p in sealed["seats"]["A"]["played"]] == actual
        lab.restart()
        assert lab.read() == sealed
        return {"before_report": actual, "sealed": sealed["seats"]["A"]["covered"]}


def main():
    example = load_example()
    print(json.dumps({"ordinary_repeat": ordinary_repeat(example),
                      "wait_for_report": wait_for_report(example)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
