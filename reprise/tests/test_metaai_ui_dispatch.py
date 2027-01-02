import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import metaai_ui_dispatch as uid
import metaai_bridge_watch as bridge


class FakeMetaAI:
    """Socket de contrôle de copie de laboratoire : enregistre attach/insert/send."""

    def __init__(self, path):
        self.path = path
        self.attached = []
        self.inserted = []
        self.events = []
        self.sent = 0
        self.clear_after_sends = 1
        self.reject_attach = False
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        srv.listen(4)
        self.srv = srv
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        buf = b""
        while b"\n" not in buf:
            c = conn.recv(4096)
            if not c:
                conn.close()
                return
            buf += c
        try:
            payload = json.loads(buf.decode().strip())
        except Exception:
            payload = {}
        cmd = payload.get("cmd")
        if cmd == "attach":
            if self.reject_attach:
                reply = {"ok": False, "note": "attach refusé simulé"}
            else:
                paths = payload.get("paths") or []
                self.attached.append(paths)
                self.events.append("attach")
                reply = {"ok": True, "attached": len(paths), "method": "drag_composer"}
        elif cmd == "insert":
            self.inserted.append(payload.get("text"))
            self.events.append("insert")
            reply = {"ok": True}
        elif cmd == "send":
            self.sent += 1
            self.events.append("send")
            reply = {"ok": True, "note": "insertNewline"}
        elif cmd == "len":
            cleared = self.sent >= self.clear_after_sends
            reply = {"ok": True, "len": 0 if cleared else 12}
        elif cmd == "ping":
            reply = {"ok": True, "pid": 1}
        else:
            reply = {"ok": False}
        conn.sendall((json.dumps(reply) + "\n").encode())
        conn.close()


class UiDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "inbox").mkdir()
        self.sock_path = self.root / "bridge.sock"
        self.fake = FakeMetaAI(self.sock_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_prompt_mentions_inbox_outbox_and_id(self):
        p = uid.build_prompt("tache-1")
        self.assertIn("inbox/tache-1.json", p)
        self.assertIn("outbox/tache-1.txt", p)
        self.assertIn("task_id: tache-1", p)

    def test_dispatch_injects_marks_and_is_idempotent(self):
        (self.root / "inbox" / "tache-1.json").write_text(
            json.dumps({"task_id": "tache-1", "question": "2+2"}), encoding="utf-8")
        self.assertEqual(uid.dispatch_pending(self.root, self.sock_path), 1)
        self.assertEqual(len(self.fake.inserted), 1)
        self.assertIn("tache-1", self.fake.inserted[0])
        self.assertEqual(self.fake.sent, 1)
        self.assertTrue((self.root / ".ui-state" / "tache-1.json").exists())
        self.assertEqual(uid.dispatch_pending(self.root, self.sock_path), 0)
        self.assertEqual(self.fake.sent, 1)

    def test_apple_double_ignored(self):
        (self.root / "inbox" / "._tache-x.json").write_text("{}", encoding="utf-8")
        self.assertEqual(uid.dispatch_pending(self.root, self.sock_path), 0)

    def test_ping_reflects_socket(self):
        self.assertTrue(uid.ping(self.sock_path))
        self.assertFalse(uid.ping(self.root / "absente.sock"))

    def test_ensure_app_returns_true_when_socket_answers(self):
        self.assertTrue(uid.ensure_app(self.sock_path, self.root / "nimporte" / "binaire"))

    def test_mute_socket_with_pending_task_relaunches_once_per_window(self):
        # #489 : ReMetaAI arrêté = socket muette ; la boucle relance la copie,
        # sans marquer la tâche, au plus une fois par fenêtre.
        from unittest import mock
        (self.root / "inbox" / "tache-2.json").write_text(
            json.dumps({"task_id": "tache-2"}), encoding="utf-8")
        mute = self.root / "muette.sock"
        uid._last_relaunch = 0.0
        with mock.patch.object(uid, "ensure_app") as ensure, \
             mock.patch.object(uid.threading, "Thread",
                               side_effect=lambda target, args, daemon: mock.Mock(start=lambda: target(*args))):
            self.assertEqual(uid.dispatch_pending(self.root, mute, app_binary="/x/ReMetaAI"), 0)
            self.assertEqual(uid.dispatch_pending(self.root, mute, app_binary="/x/ReMetaAI"), 0)
        ensure.assert_called_once_with(mute, Path("/x/ReMetaAI"))
        self.assertFalse((self.root / ".ui-state" / "tache-2.json").exists())

    def test_relaunch_window_and_missing_binary(self):
        uid._last_relaunch = 0.0
        from unittest import mock
        with mock.patch.object(uid.threading, "Thread") as thread:
            self.assertFalse(uid.relaunch_if_mute(self.sock_path, None, now=1000.0))
            self.assertTrue(uid.relaunch_if_mute(self.sock_path, "/x/app", now=1000.0))
            self.assertFalse(uid.relaunch_if_mute(self.sock_path, "/x/app", now=1030.0))
            self.assertTrue(uid.relaunch_if_mute(self.sock_path, "/x/app", now=1061.0))
        self.assertEqual(thread.call_count, 2)

    def test_watch_loop_once_drives_ui(self):
        (self.root / "inbox" / "tache-9.json").write_text(
            json.dumps({"task_id": "tache-9"}), encoding="utf-8")
        bridge.watch_loop(self.root, once=True, ui={"socket_path": str(self.sock_path)})
        self.assertTrue((self.root / ".ui-state" / "tache-9.json").exists())
        self.assertEqual(self.fake.sent, 1)

    def test_watch_loop_without_ui_keeps_historic_behavior(self):
        (self.root / "inbox" / "tache-0.json").write_text(
            json.dumps({"task_id": "tache-0"}), encoding="utf-8")
        bridge.watch_loop(self.root, once=True)
        self.assertFalse((self.root / ".ui-state" / "tache-0.json").exists())

    def test_dispatch_attaches_images_before_insert_and_send(self):
        img_dir = self.root / "inbox" / "tache-img" / "images"
        img_dir.mkdir(parents=True)
        img = img_dir / "01-ui.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.root / "inbox" / "tache-img.json").write_text(
            json.dumps({"task_id": "tache-img", "images": [{"name": "images/01-ui.png"}]}),
            encoding="utf-8",
        )
        self.assertEqual(uid.dispatch_pending(self.root, self.sock_path), 1)
        self.assertEqual(self.fake.events, ["attach", "insert", "send"])
        self.assertEqual(self.fake.attached, [[str(img.resolve())]])
        self.assertIn("1 image(s)", self.fake.inserted[0])
        marker = json.loads((self.root / ".ui-state" / "tache-img.json").read_text())
        self.assertEqual(marker["attached"], 1)

    def test_dispatch_refuses_bad_image_path_and_does_not_starve_text_task(self):
        (self.root / "inbox" / "tache-a.json").write_text(
            json.dumps({"task_id": "tache-a", "images": [{"name": "images/../../secret.png"}]}),
            encoding="utf-8",
        )
        (self.root / "inbox" / "tache-b.json").write_text(
            json.dumps({"task_id": "tache-b", "question": "ok"}),
            encoding="utf-8",
        )
        self.assertEqual(uid.dispatch_pending(self.root, self.sock_path), 1)
        self.assertFalse((self.root / ".ui-state" / "tache-a.json").exists())
        self.assertTrue((self.root / ".ui-state" / "tache-b.json").exists())
        self.assertEqual(self.fake.attached, [])

    def test_attach_failure_leaves_no_marker(self):
        img_dir = self.root / "inbox" / "tache-fail" / "images"
        img_dir.mkdir(parents=True)
        (img_dir / "01-ui.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.root / "inbox" / "tache-fail.json").write_text(
            json.dumps({"task_id": "tache-fail", "images": [{"name": "images/01-ui.png"}]}),
            encoding="utf-8",
        )
        self.fake.reject_attach = True
        self.assertEqual(uid.dispatch_pending(self.root, self.sock_path), 0)
        self.assertFalse((self.root / ".ui-state" / "tache-fail.json").exists())
        self.assertEqual(self.fake.sent, 0)

    def test_attach_retries_send_once_when_composer_not_cleared(self):
        img_dir = self.root / "inbox" / "tache-retry" / "images"
        img_dir.mkdir(parents=True)
        (img_dir / "01-ui.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        self.fake.clear_after_sends = 2
        res = uid.inject_task(
            self.sock_path, "tache-retry",
            payload={"task_id": "tache-retry", "images": [{"name": "images/01-ui.png"}]},
            bridge_root=self.root, attach_settle_s=0.0,
        )
        self.assertEqual(self.fake.sent, 2)
        self.assertTrue(res["composer_cleared"])
        self.assertEqual(res["attached"], 1)


if __name__ == "__main__":
    unittest.main()
