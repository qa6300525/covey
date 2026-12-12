"""网页按需打开产物 (data contract v88 ``artifact_fetch``, app/web/web_artifacts.py, app/artifact_policy.py find_artifact and
open_artifact): the page names a file of a turn's 产物 by its ``key`` and gets text, a picture, a file to download or why not on the
ack; the file is always one of the job's own publishable artifacts, read bounded and judged again, a device's through the device
program; the turn's list says each file's key and, before it is up, its size, never where it is; a project's library leaves out
credentials and local paths."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path, PurePosixPath
from unittest import mock

from support.records import write_job, write_topic

from covey.app import artifact_policy
from covey.app.nodes import device_files
from covey.app.web import web_artifacts, web_collect as app_collect, web_turns
from covey.app.web.web_images import BadImage
from covey.app.web.web_sync import WebError, WebSync
from covey.core import web_sync
from covey.core.checkpoint import UPLOADS, artifact_key
from covey.core.state import epoch_seconds, write_json

from test_web_sync import CHAT, TOPIC, WebCase

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x01" * 40


class FetchCase(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.work = self.state / "work"
        self.work.mkdir()
        self.pictures = []
        self.sync.ops.image_put = lambda data, mime, full=True: self.pictures.append((data, mime)) or {"id": "a" * 32, "w": 4, "h": 3, "mime": mime}

    def write(self, rel, data=b"") -> str:
        path = self.work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def turn(self, *listed, **fields):
        """T7 answered, its checkpoint listing ``listed`` (paths): its job record."""
        self.topic()
        checkpoint = self.state / "checkpoint.json"
        write_json(checkpoint, {"phase": "做完", "artifacts": list(listed)})
        return write_job(self.state, f"k-{TOPIC[:4]}", checkpoint_path=str(checkpoint), workdir=str(self.work), **fields)

    def fetch(self, op_id="op-af", job_id="7", **payload):
        self.web.op("artifact_fetch", len(self.web.outbox) + 1, op_id, TOPIC, job_id=job_id, **payload)
        self.sync.inbox_once()
        ack = self.web.acks[-1]
        self.assertEqual(ack["op_id"], op_id)
        return ack

    def opened(self, raw, op_id="op-af", **payload):
        ack = self.fetch(op_id, key=artifact_key(raw), **payload)
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(ack["data"]["key"], artifact_key(raw))
        self.assertNotIn(str(self.work), json.dumps(ack, ensure_ascii=False))
        return ack["data"]


class ListTest(FetchCase):
    def test_each_artifact_says_its_key_and_a_local_file_not_up_its_size_but_never_where_it_is(self):
        report = self.write("out/report.md", b"# hi\n")
        gone = str(self.work / "out" / "gone.csv")
        record = self.turn(report, gone)
        write_json(self.state / UPLOADS / f"{record['key']}.json",
                   {"status": "done", "files": {}, "errors": {artifact_key(gone): f"上传失败：{gone} 不存在"}})
        items = web_turns.artifacts_of(self.state, record)
        self.assertEqual(items, [{"name": "report.md", "key": artifact_key(report), "size": 5},
                                 {"name": "gone.csv", "key": artifact_key(gone), "error": "上传失败：gone.csv 不存在"}])
        self.assertNotIn(str(self.work), json.dumps(items, ensure_ascii=False))

    def test_a_devices_file_has_no_size_here(self):
        record = self.turn("/remote/w/out/r.md", device="dev1", remote_workdir="/remote/w")
        later = epoch_seconds(record["updated_at"]) + web_turns.UPLOAD_WAIT + 1
        self.assertEqual(web_turns.artifacts_of(self.state, record, later), [{"name": "r.md", "key": artifact_key("/remote/w/out/r.md")}])


class TextTest(FetchCase):
    def test_a_small_text_comes_whole_on_the_ack_and_nothing_else_moves(self):
        words = "# 结论\n都过了\n"
        report = self.write("out/report.md", words.encode())
        self.turn(report)
        self.sync.push_once()
        upserts = len(self.web.upserts)
        data = self.opened(report)
        size = len(words.encode())
        self.assertEqual(data, {"key": artifact_key(report), "name": "report.md", "ext": ".md", "size": size, "kind": "text",
                                "text": words, "encoding": "utf-8", "truncated": False, "slice": "full", "shown_bytes": size})
        self.assertEqual(len(self.web.upserts), upserts, "a read pushes nothing")
        self.assertNotIn("data", self.sync.ledger.ops["op-af"], "what was read is not kept")

    def test_a_large_log_shows_its_end_and_another_text_its_start_cut_on_a_characters_edge(self):
        lines = "".join(f"第 {n} 行 汉字日志\n" for n in range(40000)).encode()
        self.assertGreater(len(lines), web_artifacts.TEXT_BYTES)
        log, txt = self.write("run.log", lines), self.write("notes.txt", lines)
        self.turn(log, txt)
        tail = self.opened(log)
        self.assertEqual((tail["kind"], tail["truncated"], tail["slice"], tail["size"]), ("text", True, "tail", len(lines)))
        self.assertLessEqual(tail["shown_bytes"], web_artifacts.TEXT_BYTES)
        self.assertTrue(tail["text"].endswith("第 39999 行 汉字日志\n"))
        self.assertNotIn("\ufffd", tail["text"])
        self.assertEqual(len(tail["text"].encode()), tail["shown_bytes"])
        head = self.opened(log, "op-head", mode="head")
        self.assertEqual(head["slice"], "head")
        self.assertTrue(head["text"].startswith("第 0 行"))
        other = self.opened(txt, "op-txt")
        self.assertEqual((other["slice"], other["truncated"]), ("head", True))
        self.assertNotIn("\ufffd", other["text"])
        self.assertIn("末尾", self.web.acks[-3]["message"])

    def test_text_whose_json_would_not_fit_one_ack_is_shown_in_a_smaller_part(self):
        dense = self.write("ctl.txt", b"\x01" * web_artifacts.TEXT_BYTES)
        self.turn(dense)
        data = self.opened(dense)
        self.assertEqual((data["kind"], data["truncated"], data["slice"]), ("text", True, "head"))
        self.assertLessEqual(len(json.dumps(data, ensure_ascii=False).encode()), web_turns.ACK_DATA_SAFE_BYTES)

    def test_an_svg_is_its_source_never_a_picture(self):
        svg = self.write("chart.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>')
        self.turn(svg)
        data = self.opened(svg)
        self.assertEqual((data["kind"], data["ext"]), ("text", ".svg"))
        self.assertIn("onload", data["text"])
        self.assertEqual(self.pictures, [])

    def test_an_empty_file_is_empty_text(self):
        empty = self.write("empty.md")
        self.turn(empty)
        self.assertEqual(self.opened(empty, mode="download")["text"], "")

    def test_a_file_that_says_it_is_empty_is_never_read(self):
        """/proc's files say size 0 and are "regular": reading one anyway showed the Bridge's own environment."""
        empty = self.write("empty.md")
        self.turn(empty)
        with mock.patch.object(web_artifacts, "read", wraps=web_artifacts.read) as reads:
            data = self.opened(empty)
        self.assertEqual((data["kind"], data["text"], data["slice"], data["shown_bytes"]), ("text", "", "full", 0))
        reads.assert_not_called()

    def test_text_is_bounded_by_its_utf8_bytes_as_the_page_gets_them(self):
        """Bytes that are not UTF-8 after the sniffed start become three-byte U+FFFD: the web server counts those."""
        mixed = self.write("mixed.txt", b"a" * web_artifacts.SNIFF_BYTES + b"\xff" * (300 * 1024))
        self.turn(mixed)
        data = self.opened(mixed)
        self.assertLessEqual(len(data["text"].encode("utf-8")), web_artifacts.TEXT_BYTES)
        self.assertEqual((data["kind"], data["truncated"], data["slice"]), ("text", True, "head"))
        self.assertLess(data["shown_bytes"], data["size"])
        self.assertTrue(data["text"].startswith("a" * web_artifacts.SNIFF_BYTES))


class BinaryTest(FetchCase):
    def test_a_picture_goes_through_the_image_channel(self):
        png = self.write("shot.png", PNG)
        self.turn(png)
        data = self.opened(png)
        self.assertEqual({k: data[k] for k in ("kind", "image_id", "w", "h", "mime")},
                         {"kind": "image", "image_id": "a" * 32, "w": 4, "h": 3, "mime": "image/png"})
        self.assertEqual(self.pictures, [(PNG, "image/png")])

    def test_a_picture_the_page_will_not_take_goes_as_a_file_and_a_busy_channel_fails_to_try_again(self):
        png = self.write("shot.png", PNG)
        self.turn(png)
        self.sync.ops.image_put = mock.Mock(side_effect=BadImage("size"))
        self.assertEqual(self.opened(png)["kind"], "file")
        self.sync.ops.image_put = mock.Mock(side_effect=TimeoutError())
        ack = self.fetch("op-busy", key=artifact_key(png))
        self.assertEqual(ack["state"], "failed")
        self.assertIn("稍后再点一次", ack["message"])

    def test_a_binary_file_and_any_download_go_up_as_files(self):
        blob = b"\x00\x01binary" * 100
        binary = self.write("model.bin", blob)
        report = self.write("report.md", b"# hi\n")
        self.turn(binary, report)
        data = self.opened(binary)
        self.assertEqual((data["kind"], data["mime"], data["size"]), ("file", "application/octet-stream", len(blob)))
        self.assertEqual(b"".join(self.web.uploads[data["file_id"]][1]), blob)
        down = self.opened(report, "op-down", mode="download")
        self.assertEqual(down["kind"], "file")
        self.assertIn(down["mime"], ("text/markdown", "text/plain"))  # By the machine's mime table.
        self.assertEqual(b"".join(self.web.uploads[down["file_id"]][1]), b"# hi\n")
        self.assertIn("下载", self.web.acks[-1]["message"])

    def test_a_file_too_large_to_send_falls_back_and_is_not_read_whole(self):
        big = self.write("dump.bin", b"\x00")
        os.truncate(big, web_artifacts.MAX_BYTES + 1)
        self.turn(big)
        with mock.patch.object(web_artifacts, "read", wraps=web_artifacts.read) as reads:
            data = self.opened(big)
        self.assertEqual((data["kind"], data["reason"], data["size"]), ("fallback", "too_large", web_artifacts.MAX_BYTES + 1))
        self.assertEqual([call.args[1] for call in reads.call_args_list], [web_artifacts.SNIFF_BYTES])
        self.assertEqual(self.web.uploads, {})


class FallbackTest(FetchCase):
    def test_a_directory_a_missing_file_a_pipe_and_an_unknown_key_each_say_why(self):
        folder = str(self.work / "out")
        (self.work / "out").mkdir()
        gone = str(self.work / "gone.md")
        pipe = str(self.work / "pipe")
        os.mkfifo(pipe)
        self.turn(folder, gone, pipe)
        self.assertEqual(self.opened(folder, "op-dir")["reason"], "is_dir")
        self.assertEqual(self.opened(gone, "op-gone")["reason"], "not_found")
        self.assertEqual(self.opened(pipe, "op-pipe")["reason"], "unreadable")
        ack = self.fetch("op-other", key="0" * 24)
        self.assertEqual((ack["state"], ack["data"]["kind"], ack["data"]["reason"]), ("done", "fallback", "not_found"))

    def test_credentials_are_never_found_nor_opened(self):
        secrets = [self.write(name, b"secret") for name in ("deploy/server.key", "ca.PEM", "id_ed25519", ".netrc", "web-openapi.key")]
        report = self.write("report.md", b"ok")
        record = self.turn(*secrets, report)
        self.assertEqual(artifact_policy.drive_paths(record), [report])
        self.assertEqual([item["name"] for item in web_turns.artifacts_of(self.state, record)], ["report.md"])
        for n, raw in enumerate(secrets):
            ack = self.fetch(f"op-secret-{n}", key=artifact_key(raw))
            self.assertEqual(ack["data"]["reason"], "not_found")
            self.assertEqual(ack["data"]["name"], "")  # Not even its name: the key alone was asked for.
            with self.assertRaises(artifact_policy.Unavailable) as caught:
                artifact_policy.open_artifact(record, raw, self.state)
            self.assertEqual(caught.exception.reason, "denied")
        self.assertIn("*.key", artifact_policy.device_policy().names)  # A device's own stat refuses them too.

    def test_credential_stores_are_judged_whatever_their_case(self):
        """The tools' own login stores and key files, by any case (a case-insensitive volume opens ``.SSH`` as ``.ssh``); the
        answer card, the cloud-space upload and the page share this one rule."""
        secrets = [self.write(rel, b"FAKE-CREDENTIAL") for rel in (
            ".aws/credentials", ".kube/config", ".docker/config.json", ".config/gh/hosts.yml", ".gnupg/pubring.kbx", ".npmrc",
            ".git-credentials", ".pgpass", ".vault-token", "kubeconfig", "certs/client.p12", "keystore.JKS", "prod.tfstate",
            ".bash_history", ".env-prod", ".ENV", ".Env.local", "AUTH.JSON", "Credentials.json", ".SSH/config", ".Git/config",
            ".Local-State/notes.md", "ID_RSA")]
        kept = [self.write(rel, b"ok") for rel in ("hosts.yml", "config.json", "notes_history.md", "envelope.md", "deploy/README.md")]
        record = self.turn(*secrets, *kept)
        self.assertEqual(artifact_policy.drive_paths(record), kept)
        policy = artifact_policy.device_policy()
        for raw in secrets:
            with self.subTest(raw=raw):
                with self.assertRaises(artifact_policy.Unavailable) as caught:
                    artifact_policy.open_artifact(record, raw, self.state)
                self.assertEqual(caught.exception.reason, "denied")
                self.assertTrue(policy.denied(PurePosixPath(raw)))
        self.assertTrue({".aws", ".kube", ".npmrc", ".git-credentials"} <= set(policy.names))

    def test_kernel_and_device_files_are_never_artifacts(self):
        record = self.turn("/proc/self/environ", "/sys/kernel/hostname", "/dev/zero", self.write("ok.md", b"ok"))
        self.assertEqual([item["name"] for item in web_turns.artifacts_of(self.state, record)], ["ok.md"])
        for n, raw in enumerate(("/proc/self/environ", "/sys/kernel/hostname", "/dev/zero")):
            self.assertTrue(artifact_policy.config_path(record, raw))
            self.assertEqual(self.fetch(f"op-pseudo-{n}", key=artifact_key(raw))["data"]["reason"], "not_found")
        self.assertTrue(artifact_policy.device_policy().denied(PurePosixPath("/proc/1/environ")))

    def test_a_file_outside_the_topics_directories_is_not_opened(self):
        """As a device's artifact must stay in its working directory: an absolute path, ``../`` and a link out are all refused."""
        with tempfile.TemporaryDirectory() as elsewhere:
            outside = Path(elsewhere) / "report.md"
            outside.write_text("FAKE-OUTSIDE")
            link = self.work / "via-link.md"
            link.symlink_to(outside)
            climb = os.path.relpath(outside, self.work)
            record = self.turn(str(outside), climb, str(link))
            for n, raw in enumerate((str(outside), climb, str(link))):
                with self.subTest(raw=raw):
                    data = self.opened(raw, f"op-out-{n}")
                    self.assertEqual((data["kind"], data["reason"]), ("fallback", "denied"))
                    self.assertNotIn("FAKE-OUTSIDE", json.dumps(data, ensure_ascii=False))
            self.assertIsNone(artifact_policy.local_root(record, str(outside), outside.resolve(), self.state))

    def test_a_directory_swapped_for_a_link_after_the_path_was_judged_is_refused(self):
        """O_NOFOLLOW alone only guards the last part: the file is opened from its root one directory at a time instead."""
        (self.work / "real").mkdir()
        report = self.write("out/report.md", b"judged")
        record = self.turn(report)
        judged = Path(report).resolve()
        (self.work / "real" / "report.md").write_text("FAKE-SWAPPED-IN")
        (self.work / "out" / "report.md").unlink()
        (self.work / "out").rmdir()
        (self.work / "out").symlink_to(self.work / "real")
        with mock.patch.object(artifact_policy, "_local_path", return_value=judged):
            with self.assertRaises(artifact_policy.Unavailable) as caught:
                artifact_policy.open_artifact(record, report, self.state)
        self.assertEqual(caught.exception.reason, "denied")

    def test_a_link_swapped_in_after_the_path_was_resolved_is_refused(self):
        report = self.write("report.md", b"ok")
        record = self.turn(report)
        link = self.work / "swapped.md"
        link.symlink_to(report)
        with mock.patch.object(artifact_policy, "_local_path", return_value=link):
            with self.assertRaises(artifact_policy.Unavailable) as caught:
                artifact_policy.open_artifact(record, report, self.state)
        self.assertEqual(caught.exception.reason, "denied")

    def test_a_turn_from_before_keys_is_found_by_its_only_file_of_that_name(self):
        only = self.write("a/summary.md", b"only")
        twins = [self.write("a/report.md", b"1"), self.write("b/report.md", b"2")]
        self.turn(only, *twins)
        ack = self.fetch("op-name", name="summary.md")
        self.assertEqual((ack["data"]["text"], ack["data"]["key"]), ("only", artifact_key(only)))
        ack = self.fetch("op-twins", name="report.md")
        self.assertEqual((ack["state"], ack["data"]["reason"]), ("done", "not_found"))


class RefusalTest(FetchCase):
    def test_only_the_owner_a_known_turn_and_a_well_formed_key_are_served(self):
        report = self.write("report.md", b"ok")
        self.turn(report)
        for op_id, job_id, payload, words in (("op-bad-key", "7", {"key": "../../etc/passwd"}, "产物编号不对"),
                                              ("op-no-key", "7", {}, "缺少产物编号"),
                                              ("op-mode", "7", {"key": artifact_key(report), "mode": "exec"}, "打开方式"),
                                              ("op-job", "9999", {"key": artifact_key(report)}, "找不到这一轮")):
            ack = self.fetch(op_id, job_id, **payload)
            self.assertEqual(ack["state"], "failed", op_id)
            self.assertIn(words, ack["message"])
            self.assertNotIn("data", ack)
        self.runtime.access.is_owner = lambda open_id: False
        self.assertIn("使用者", self.fetch("op-other", key=artifact_key(report))["message"])

    def test_a_proxy_topic_is_not_served(self):
        report = self.write("report.md", b"ok")
        self.turn(report)
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, proxy={"contact": "ou_x"})
        ack = self.fetch(key=artifact_key(report))
        self.assertEqual(ack["state"], "failed")
        self.assertIn("代答", ack["message"])


class DeviceTest(FetchCase):
    def test_a_devices_file_comes_through_the_device_program_never_its_path_here(self):
        raw = "/remote/w/out/r.md"
        self.turn(raw, device="dev1", remote_workdir="/remote/w")
        copy = self.write("copy/r.md", b"from the device")
        with mock.patch.object(device_files, "fetch_artifact", return_value=copy) as fetched:
            data = self.opened(raw)
        self.assertEqual(data["text"], "from the device")
        self.assertEqual(fetched.call_args.args[2:4], (raw, artifact_policy.MAX_ARTIFACT_BYTES))
        self.assertIsInstance(fetched.call_args.args[4], device_files.Policy)
        for n, (words, reason) in enumerate((("产物文件不存在", "not_found"), ("该文件在设备 dev1 的工作区之外，不能作为产物发送", "denied"),
                                             ("设备上的目录暂不支持作为产物，请打包成一个文件", "is_dir"),
                                             ("仅支持非空且不超过 20 MB 的文件", "too_large"), ("设备 dev1 没有回应", "unreadable"))):
            with mock.patch.object(device_files, "fetch_artifact", side_effect=ValueError(words)):
                data = self.opened(raw, f"op-dev-{n}")
            self.assertEqual((data["reason"], data["message"]), (reason, words))


class LaneTest(FetchCase):
    def test_it_runs_in_its_own_read_lane_and_on_a_group_the_bot_left(self):
        self.assertEqual(WebSync.lane_of({"kind": "artifact_fetch", "topic_key": TOPIC}), "artifact-read")
        self.assertIn("artifact_fetch", web_sync.LEFT_GROUP_OPS)
        self.assertIn("artifact_fetch", web_sync.KINDS)

    def test_a_lost_ack_is_told_to_open_it_again_not_read_twice(self):
        report = self.write("report.md", b"ok")
        self.turn(report)
        real = self.sync.client.request

        def lose_ack(method, path, body=None, **kw):
            if path == "/sync/ack":
                raise WebError("HTTP 500", status=500)
            return real(method, path, body, **kw)

        with mock.patch.object(self.sync.client, "request", side_effect=lose_ack):
            self.web.op("artifact_fetch", 1, "op-lost", TOPIC, job_id="7", key=artifact_key(report))
            self.sync.inbox_once()
        self.assertEqual(self.web.acks, [])
        with mock.patch.object(web_artifacts, "fetch") as again:
            self.sync.inbox_once()
        again.assert_not_called()
        self.assertEqual((self.web.acks[-1]["op_id"], self.web.acks[-1]["state"]), ("op-lost", "failed"))
        self.assertIn("再点一次", self.web.acks[-1]["message"])


class LibraryTest(FetchCase):
    def test_a_library_row_has_its_id_and_no_local_path(self):
        rows = [{"id": "a1b2c3", "name": "bill.csv", "kind": "path", "ref": str(self.work / "out" / "bill.csv"), "at": 1, "size": 9,
                 "topic_id": ""},
                {"id": "d4e5f6", "name": "文档", "kind": "link", "ref": "https://example.com/doc/x", "at": 2, "size": 0, "topic_id": ""},
                {"id": "a7b8c9", "name": "交付", "kind": "delivery", "ref": f"提交 a6bc148；验收 {self.work}/out/check.log 全过",
                 "at": 3, "size": 0, "topic_id": ""}]
        shown = [app_collect.Collector.library_row(self.state, row) for row in rows]
        self.assertEqual([(row["id"], row.get("link")) for row in shown],
                         [("a1b2c3", None), ("d4e5f6", "https://example.com/doc/x"), ("a7b8c9", "提交 a6bc148；验收 check.log 全过")])
        self.assertNotIn(str(self.work), json.dumps(shown, ensure_ascii=False))
