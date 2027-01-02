import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import re
import select
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
HELPER_PATH = ROOT / "bin" / "spotlight-helper"
SPEC = importlib.util.spec_from_file_location("spotlight_helper", HELPER_PATH)
if SPEC is None:
    from importlib.machinery import SourceFileLoader

    SPEC = importlib.util.spec_from_loader(
        "spotlight_helper", SourceFileLoader("spotlight_helper", str(HELPER_PATH))
    )
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)


# The real one reads the OpenCode settings of whoever runs the tests.
OPENCODE_WEB_SEARCH = HELPER.opencode_web_search


class HelperTests(unittest.TestCase):
    def setUp(self):
        chosen = mock.patch.object(HELPER, "opencode_web_search", return_value={"provider": "exa"})
        chosen.start()
        self.addCleanup(chosen.stop)

    def test_answer_text_rejects_hidden_controls_but_keeps_code_whitespace(self):
        text = "Example\n```bash\necho ok\n\tprintf 'hello'\n```"
        payload = {"kind": "answer", "text": text, "commands": []}
        self.assertEqual(HELPER.ai_result(json.dumps(payload).encode(), "codex")["text"], text)
        for char in "\x00\x1b\x7f\u0085\u009b\u202e\u200b":
            with self.assertRaises(HELPER.Denied):
                HELPER.ai_result(json.dumps({**payload, "text": text.replace("ok", "o" + char + "k")}).encode(), "codex")

    def test_wifi_lists_unique_networks_and_rejects_newlines_in_ssids(self):
        raw = (b':436166653a4775657374:65:WPA2\n:486f6d65:95:WPA2\n'
               b'*:486f6d65:72:WPA2\n:536166650a203a4576696c:99:WPA2\n'
               b':badhex:40:WPA2\n')
        for char in "\x7f\u0085\u009b\u202e\u200b":
            raw += b":" + ("Safe" + char + "Evil").encode().hex().encode() + b":99:WPA2\n"
        safe_name = "Café 中😀\ue000"
        raw += b":" + safe_name.encode().hex().encode() + b":60:WPA2\n"
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, False, 0)) as run_bounded:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_wifi()
        self.assertIn("IN-USE,SSID-HEX,SIGNAL,SECURITY", run_bounded.call_args.args[0])
        self.assertEqual(json.loads(buf.getvalue())["networks"], [
            {"ssid": "Home", "connected": True, "signal": 72, "security": "WPA2"},
            {"ssid": "Cafe:Guest", "connected": False, "signal": 65, "security": "WPA2"},
            {"ssid": safe_name, "connected": False, "signal": 60, "security": "WPA2"},
        ])
        self.assertEqual(HELPER._nmcli_fields(r":Cafe\\Guest:50:--"),
                         ["", r"Cafe\Guest", "50", "--"])

    def test_wifi_keeps_complete_lines_and_bluetooth_rejects_truncated_json(self):
        with mock.patch.object(HELPER, "run_bounded",
                               return_value=(b":486f6d65:95:WPA2\n:Caf", True, -9)):
            reply = run(HELPER.cmd_wifi)
        self.assertEqual([n["ssid"] for n in reply["networks"]], ["Home"])
        self.assertTrue(reply["partial"])
        with mock.patch.object(HELPER, "run_bounded", return_value=(b'{"data":', True, -9)):
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_bluetooth()

    def test_bluetooth_lists_paired_devices_and_connection_state(self):
        def device(address, name, paired=True, connected=False):
            return {"org.bluez.Device1": {
                "Address": {"type": "s", "data": address},
                "Alias": {"type": "s", "data": name},
                "Paired": {"type": "b", "data": paired},
                "Connected": {"type": "b", "data": connected}}}

        objects = {
            "/org/bluez/hci0/dev_38_18_4C_24_30_3E": device(
                "38:18:4C:24:30:3E", "Headphones", connected=True),
            "/org/bluez/hci0/dev_00_11_22_33_44_55": device(
                "00:11:22:33:44:55", "Keyboard"),
            "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": device(
                "AA:BB:CC:DD:EE:FF", "Safe\nDevice 66:77:88:99:AA:BB Evil"),
            "/org/bluez/hci0/dev_66_77_88_99_AA_BB": device(
                "66:77:88:99:AA:BB", "Not paired", paired=False),
            "/org/bluez/hci0/dev_11_22_33_44_55_66": device(
                "11:22:33:44:55:66", "Zébra 中😀\ue000"),
        }
        for index, char in enumerate("\x7f\u0085\u009b\u202e\u200b"):
            address = "AA:BB:CC:DD:EE:%02X" % index
            objects["/org/bluez/hci0/dev_" + address.replace(":", "_")] = device(
                address, "Safe" + char + "Evil")
        raw = json.dumps({"type": "a{oa{sa{sv}}}", "data": [objects]}).encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, False, 0)) as run_bounded:
            reply = run(HELPER.cmd_bluetooth)
        self.assertEqual(run_bounded.call_args.args[0][:3],
                         ["busctl", "--json=short", "call"])
        self.assertEqual(reply["devices"], [
            {"address": "38:18:4C:24:30:3E", "name": "Headphones", "connected": True},
            {"address": "00:11:22:33:44:55", "name": "Keyboard", "connected": False},
            {"address": "11:22:33:44:55:66", "name": "Zébra 中😀\ue000", "connected": False},
        ])

    def test_terminal_log_wrapper_keeps_output_after_interrupt(self):
        literal = "device name; $(echo unchanged)"
        child = 'printf "%s\\n" "$1"; exec sleep 30'
        proc = subprocess.Popen(
            ["bash", str(ROOT / "bin" / "spotlight-hold.bash"),
             "bash", "-c", child, "child", literal],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, start_new_session=True,
            # A terminal starts the wrapper with SIGINT at its default; a
            # background test runner may have it ignored, which bash keeps.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        try:
            # The wrapper sets its trap before starting the child, so once the
            # child has printed, the interrupt can only reach the child.
            read_until(proc, literal.encode())
            os.killpg(proc.pid, signal.SIGINT)
            read_until(proc, b"Process exited (130). Press Enter to close.")
            # The prompt is followed by a blocking read on stdin.
            self.assertIsNone(proc.poll())
            proc.stdin.write(b"\n")
            _, errors = proc.communicate(timeout=3)
            self.assertEqual(proc.returncode, 130)
            self.assertEqual(errors, b"")
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)

    def test_terminal_wrapper_hold_if_holds_only_on_that_status(self):
        wrapper = str(ROOT / "bin" / "spotlight-hold.bash")

        def wrap(status, stdin=b""):
            return subprocess.run(
                ["bash", wrapper, "--hold-if", "255", "bash", "-c", "exit %d" % status],
                input=stdin, capture_output=True, timeout=5)

        # No input is available, so a wrongly held prompt would show in stdout.
        for status in (0, 3):
            done = wrap(status)
            self.assertEqual((done.returncode, done.stdout), (status, b""))
        held = wrap(255, b"\n")
        self.assertEqual(held.returncode, 255)
        self.assertIn(b"Process exited (255). Press Enter to close.", held.stdout)
        # A missing ssh (127) must not flash the terminal shut either.
        missing = subprocess.run(
            ["bash", wrapper, "--hold-if", "255", "spotlight-no-such-command"],
            input=b"\n", capture_output=True, timeout=5)
        self.assertEqual(missing.returncode, 127)
        self.assertIn(b"Process exited (127). Press Enter to close.", missing.stdout)

    def test_audio_lists_defaults_and_excludes_monitor_sources(self):
        info = {"default_sink_name": "speaker", "default_source_name": "mic"}
        sinks = [{"name": "speaker", "description": "USB Headphones", "mute": False,
                  "volume": {"left": {"value_percent": "40%"}},
                  "properties": {"object.id": "59"}}]
        sources = [
            {"name": "speaker.monitor", "description": "Monitor of USB Headphones"},
            {"name": "mic", "description": "USB Microphone", "mute": True,
             "volume": {"mono": {"value_percent": "75%"}},
             "properties": {"object.id": "5 --x"}},
        ]
        replies = [(json.dumps(item).encode(), False, 0) for item in (info, sinks, sources)]
        with mock.patch.object(HELPER, "run_bounded", side_effect=replies) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_audio()
        self.assertEqual(run.call_count, 3)
        devices = json.loads(buf.getvalue())["devices"]
        self.assertEqual([(d["kind"], d["name"], d["default"]) for d in devices],
                         [("output", "speaker", True), ("input", "mic", True)])
        self.assertEqual(devices[0]["volume"], "40%")
        self.assertTrue(devices[1]["muted"])
        self.assertEqual([d["id"] for d in devices], ["59", ""])
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"", False, 1)):
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_audio()

    def test_audio_caps_after_sorting_so_the_default_survives(self):
        info = {"default_sink_name": "default-sink", "default_source_name": ""}
        sinks = [{"name": "sink-%03d" % i, "description": "Sink %03d" % i}
                 for i in range(HELPER.AUDIO_COUNT)]
        sinks.append({"name": "default-sink", "description": "Zulu speakers"})
        replies = [(json.dumps(item).encode(), False, 0) for item in (info, sinks, [])]
        with mock.patch.object(HELPER, "run_bounded", side_effect=replies):
            reply = run(HELPER.cmd_audio)
        self.assertEqual(len(reply["devices"]), HELPER.AUDIO_COUNT)
        self.assertEqual(reply["devices"][0]["name"], "default-sink")
        self.assertTrue(reply["partial"])

    def test_mounts_keep_the_visible_mount_per_target_and_flag_the_cap(self):
        stacked = json.dumps({"filesystems": [
            {"target": "/mnt/x", "source": "/dev/sda1", "fstype": "ext4"},
            {"target": "/mnt/x", "source": "/dev/sdb1", "fstype": "xfs"},
        ]}).encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(stacked, False, 0)):
            reply = run(HELPER.cmd_mounts)
        self.assertEqual(reply["mounts"],
                         [{"target": "/mnt/x", "source": "/dev/sdb1", "fstype": "xfs"}])
        self.assertFalse(reply["partial"])
        many = json.dumps({"filesystems": [
            {"target": "/mnt/%d" % i, "source": "/dev/x", "fstype": "ext4"}
            for i in range(HELPER.MOUNTS_COUNT + 1)]}).encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(many, False, 0)):
            reply = run(HELPER.cmd_mounts)
        self.assertEqual(len(reply["mounts"]), HELPER.MOUNTS_COUNT)
        self.assertTrue(reply["partial"])

    def test_mounts_project_real_filesystems_and_handle_failure(self):
        raw = json.dumps({"filesystems": [
            {"target": "/mnt/games", "source": "/dev/sdb1", "fstype": "ext4", "use%": "7%"},
            {"target": "relative", "source": "/dev/sdc1", "fstype": "xfs"},
        ]}).encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, False, 0)) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_mounts()
        run.assert_called_once_with(
            ["findmnt", "--json", "--list", "--real", "--nocanonicalize",
             "--output", "TARGET,SOURCE,FSTYPE"],
            HELPER.MOUNTS_BYTES, HELPER.MOUNTS_DEADLINE, want_status=True)
        self.assertEqual(json.loads(buf.getvalue())["mounts"], [
            {"target": "/mnt/games", "source": "/dev/sdb1", "fstype": "ext4"}])
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"", False, 1)):
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_mounts()

    def test_services_project_user_and_system_units(self):
        user = b'app.service loaded active running User app service\n'
        system = ('\u00d7 failed.service loaded failed failed A failed service\n'
                  'sshd.service loaded active running OpenSSH server\n').encode()
        with mock.patch.object(HELPER, "run_bounded", side_effect=[
                (user, False, 0), (system, False, 0)]) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_services()
        self.assertEqual(run.call_count, 2)
        rows = json.loads(buf.getvalue())["services"]
        self.assertEqual([(r["scope"], r["name"], r["active"]) for r in rows], [
            ("system", "failed.service", "failed"),
            ("user", "app.service", "active"),
            ("system", "sshd.service", "active"),
        ])
        self.assertEqual(rows[0]["description"], "A failed service")
        self.assertFalse(json.loads(buf.getvalue())["partial"])
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"", False, 1)):
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_services()

    def test_services_sort_before_cap_and_show_partial_output(self):
        user = (b'app.service loaded active running App\n' * 220)
        system = b'failed.service loaded failed failed Broken\ncut-off.service loaded'
        with mock.patch.object(HELPER, "run_bounded", side_effect=[
                (user, False, 0), (system, True, -15)]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_services()
        reply = json.loads(buf.getvalue())
        self.assertEqual(len(reply["services"]), HELPER.SERVICES_COUNT)
        self.assertEqual(reply["services"][0]["name"], "failed.service")
        self.assertTrue(reply["partial"])
        # Complete output with more units than the cap is partial too.
        with mock.patch.object(HELPER, "run_bounded", side_effect=[
                (user, False, 0), (b"", False, 0)]):
            reply = run(HELPER.cmd_services)
        self.assertEqual(len(reply["services"]), HELPER.SERVICES_COUNT)
        self.assertTrue(reply["partial"])

    def test_docker_projects_containers_and_handles_daemon_failure(self):
        running = {"ID": "a" * 64, "Names": "api", "Image": "node:22",
                   "State": "running", "Status": "Up 2 hours", "Ports": "127.0.0.1:3000->3000/tcp"}
        stopped = {"ID": "b" * 64, "Names": "db", "Image": "postgres:17",
                   "State": "exited", "Status": "Exited (0) 1 hour ago", "Ports": ""}
        raw = (json.dumps(stopped) + "\n" + json.dumps(running) + "\n").encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, False, 0)) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_docker()
        run.assert_called_once_with(
            ["docker", "container", "ls", "--all", "--last", str(HELPER.DOCKER_COUNT + 1),
             "--no-trunc", "--size=false", "--format", "{{json .}}"],
            HELPER.DOCKER_BYTES, HELPER.DOCKER_DEADLINE, want_status=True)
        containers = json.loads(buf.getvalue())["containers"]
        self.assertEqual([c["name"] for c in containers], ["api", "db"])
        self.assertEqual(containers[0]["ports"], "127.0.0.1:3000->3000/tcp")
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"", False, 1)):
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_docker()

    def test_docker_keeps_complete_rows_at_byte_cap_and_reads_podman_fields(self):
        podman = {"Id": "c" * 64, "Names": ["worker"], "Image": "busybox",
                  "State": "running", "Status": "Up", "Ports": []}
        raw = (json.dumps(podman) + "\n{" + '"Id":"partial"').encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, True, -15)):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_docker()
        reply = json.loads(buf.getvalue())
        self.assertEqual(reply["containers"][0]["name"], "worker")
        self.assertTrue(reply["partial"])

    def test_docker_caps_after_sorting_and_flags_the_extra_container(self):
        stopped = [{"ID": "%064x" % i, "Names": "c%03d" % i, "Image": "img",
                    "State": "exited", "Status": "Exited", "Ports": ""}
                   for i in range(HELPER.DOCKER_COUNT)]
        running = {"ID": "f" * 64, "Names": "zz-running", "Image": "img",
                   "State": "running", "Status": "Up", "Ports": ""}
        raw = "".join(json.dumps(row) + "\n" for row in stopped + [running]).encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, False, 0)):
            reply = run(HELPER.cmd_docker)
        self.assertEqual(len(reply["containers"]), HELPER.DOCKER_COUNT)
        self.assertEqual(reply["containers"][0]["name"], "zz-running")
        self.assertTrue(reply["partial"])

    def test_ssh_hosts_from_config_and_includes(self):
        with tempfile.TemporaryDirectory() as home:
            ssh = Path(home) / ".ssh"
            (ssh / "config.d").mkdir(parents=True)
            (ssh / "extra").mkdir()
            (ssh / "config").write_text(
                'Include config.d/*.conf\nHost work prod *.internal !blocked\n'
                'Host=work\nMatch all\nInclude ignored.conf\nHost after-match\n'
                'Host *\nInclude extra/always.conf\n'
            )
            (ssh / "config.d" / "hosts.conf").write_text('Host "lab" staging # comment\n')
            (ssh / "extra" / "always.conf").write_text('Host universal\n')
            (ssh / "ignored.conf").write_text('Host ignored\n')
            (ssh / "known_hosts").write_text(
                'work,legacy ssh-ed25519 AAAA\n'
                '|1|hashed|host ssh-ed25519 AAAA\n'
                '@cert-authority *.example.com ssh-ed25519 AAAA\n'
            )
            with mock.patch.dict(os.environ, {"HOME": home}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    HELPER.cmd_ssh_hosts()
        self.assertEqual(json.loads(buf.getvalue())["hosts"], [
            {"name": host, "source": "config"}
            for host in ("lab", "staging", "work", "prod", "after-match", "universal")
        ] + [{"name": "legacy", "source": "known_hosts"}])
        self.assertFalse(json.loads(buf.getvalue())["partial"])

    def test_ssh_flags_a_refused_known_hosts_and_the_host_cap(self):
        with tempfile.TemporaryDirectory() as home:
            ssh = Path(home) / ".ssh"
            ssh.mkdir()
            (ssh / "config").write_text("Host saved\n")
            (ssh / "known_hosts").write_bytes(b"x" * (HELPER.SSH_KNOWN_BYTES + 1))
            with mock.patch.dict(os.environ, {"HOME": home}):
                reply = run(HELPER.cmd_ssh_hosts)
            self.assertEqual(reply["hosts"], [{"name": "saved", "source": "config"}])
            self.assertTrue(reply["partial"])
            (ssh / "known_hosts").write_text("".join(
                "h%03d ssh-ed25519 AAAA\n" % i for i in range(HELPER.SSH_HOSTS)))
            with mock.patch.dict(os.environ, {"HOME": home}):
                reply = run(HELPER.cmd_ssh_hosts)
        self.assertEqual(len(reply["hosts"]), HELPER.SSH_HOSTS)
        self.assertEqual(reply["hosts"][0]["name"], "saved")
        self.assertTrue(reply["partial"])

    def test_ssh_include_globs_scan_a_sorted_bounded_set(self):
        with tempfile.TemporaryDirectory() as home:
            ssh = Path(home) / ".ssh"
            (ssh / "config.d").mkdir(parents=True)
            (ssh / "config").write_text("Include config.d/*.conf\n")
            # Created in reverse so directory order is unlikely to be sorted.
            for i in reversed(range(40)):
                (ssh / "config.d" / ("h%02d.conf" % i)).write_text("Host h%02d\n" % i)
            with mock.patch.dict(os.environ, {"HOME": home}):
                reply = run(HELPER.cmd_ssh_hosts)
        # The main config counts toward SSH_FILES, leaving room for 31 includes.
        self.assertEqual([h["name"] for h in reply["hosts"]],
                         ["h%02d" % i for i in range(HELPER.SSH_FILES - 1)])
        self.assertTrue(reply["partial"])

    def test_ssh_known_hosts_without_config_or_agent(self):
        with tempfile.TemporaryDirectory() as home:
            ssh = Path(home) / ".ssh"
            ssh.mkdir()
            (ssh / "known_hosts").write_text('example.org ssh-ed25519 AAAA\n')
            with mock.patch.dict(os.environ, {"HOME": home}, clear=True):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    HELPER.cmd_ssh_hosts()
        self.assertEqual(json.loads(buf.getvalue()),
                         {"ok": True, "partial": False,
                          "hosts": [{"name": "example.org", "source": "known_hosts"}]})

    def test_ssh_without_an_ssh_directory_is_empty_not_partial(self):
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.dict(os.environ, {"HOME": home}):
                reply = run(HELPER.cmd_ssh_hosts)
        self.assertEqual(reply, {"ok": True, "partial": False, "hosts": []})

    def test_ports_parse_listeners_and_bound_output(self):
        lines = (b'tcp LISTEN 0 4096 127.0.0.1:5173 0.0.0.0:* users:(("node",pid=18472,fd=22))\n'
                 b'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=842,fd=3))\n'
                 b'tcp LISTEN 0 128 [::1]:631 [::]:* users:(("cupsd",pid=1104,fd=4))\n'
                 b'tcp LISTEN 0 128 127.0.0.53%lo:53 0.0.0.0:*\n'
                 b'udp UNCONN 0 0 [fe80::1c2]%wlan0:546 [::]:*\n'
                 b'tcp LISTEN 0 128 [fe80::5]%eno1:8080 [::]:*\n'
                 b'udp UNCONN 0 0 [::]:5353 [::]:*\n'
                 b'udp UNCONN 0 0 [::]:5353 [::]:*\n'
                 b'broken line\n')
        with mock.patch.object(HELPER, "run_bounded", return_value=(lines, False, 0)) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_ports()
        run.assert_called_once_with(["ss", "-H", "-lntup"], HELPER.PORTS_BYTES,
                                    HELPER.PORTS_DEADLINE, want_status=True)
        ports = json.loads(buf.getvalue())["ports"]
        self.assertEqual([p["port"] for p in ports], [22, 53, 546, 631, 5173, 5353, 8080])
        self.assertEqual(ports[0]["url"], "http://localhost:22")
        self.assertEqual(ports[1]["endpoint"], "127.0.0.53%lo:53")
        self.assertEqual(ports[1]["url"], "http://127.0.0.53:53")
        self.assertEqual((ports[2]["endpoint"], ports[2]["url"]), ("[fe80::1c2%wlan0]:546", ""))
        self.assertEqual(ports[3]["url"], "http://[::1]:631")
        self.assertEqual(ports[4]["process"], "node")
        self.assertEqual(ports[5]["endpoint"], "[::]:5353")
        self.assertEqual(ports[5]["url"], "")
        self.assertIsNone(ports[5]["pid"])
        self.assertEqual(ports[6]["url"], "http://[fe80::5%25eno1]:8080")

    def test_ports_limit_and_probe_failure(self):
        lines = b"".join(
            f'tcp LISTEN 0 128 127.0.0.1:{port} 0.0.0.0:*\n'.encode()
            for port in range(3000, 3300))
        lines += b'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\n'
        with mock.patch.object(HELPER, "run_bounded",
                               return_value=(lines, False, 0)):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_ports()
            result = json.loads(buf.getvalue())
            self.assertEqual(len(result["ports"]), HELPER.PORTS_COUNT)
            self.assertEqual(result["ports"][0]["port"], 22)
            self.assertTrue(result["partial"])
        with mock.patch.object(HELPER, "run_bounded",
                               return_value=(b'tcp LISTEN 0 128 127.0.0.1:53 0.0.0.0:*\npartial', True, -15)):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_ports()
            result = json.loads(buf.getvalue())
            self.assertEqual(result["ports"][0]["port"], 53)
            self.assertTrue(result["partial"])
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"", False, 1)):
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_ports()

    def test_ai_normalizes_null_artifacts_and_rejects_other_non_arrays(self):
        answer = {"kind": "answer", "text": "Hello", "commands": []}
        for provider in ("codex", "claude", "opencode"):
            for artifacts in (None, [], "", {}, False, 0):
                with self.subTest(provider=provider, artifacts=artifacts):
                    payload = {**answer, "artifacts": artifacts}
                    if provider == "claude":
                        payload = {"structured_output": payload}
                    raw = json.dumps(payload).encode()
                    if artifacts is None or isinstance(artifacts, list):
                        self.assertEqual(HELPER.ai_result(raw, provider), {**answer, "artifacts": []})
                    else:
                        with self.assertRaises(HELPER.Denied):
                            HELPER.ai_result(raw, provider)

    def test_codex_uses_a_private_directory_with_generated_files_and_cleans_it_up(self):
        directories = []
        cwd = os.getcwd()
        catalog = {"models": [{"slug": "test-model"}]}
        def fake_run(argv, *args, **kwargs):
            directory = Path(argv[argv.index("--cd") + 1])
            directories.append(directory)
            self.assertEqual(directory.parent, Path("/tmp"))
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(os.getcwd(), cwd)
            self.assertIn("project_doc_max_bytes=0", argv)
            schema_path = Path(argv[argv.index("--output-schema") + 1])
            self.assertEqual(schema_path, directory / "ai-result.schema.json")
            self.assertEqual(json.loads(schema_path.read_text())["type"], "object")
            expected = [schema_path]
            if model:
                catalog_path = directory / "models.json"
                expected.append(catalog_path)
                self.assertIn("model_catalog_json=" + json.dumps(str(catalog_path)), argv)
                self.assertEqual(json.loads(catalog_path.read_text()), catalog)
            else:
                self.assertFalse(any(arg.startswith("model_catalog_json=") for arg in argv))
            self.assertCountEqual(directory.iterdir(), expected)
            if fail:
                raise HELPER.Denied("provider failed")
            result = {"kind": "answer", "text": "Hello", "commands": [], "artifacts": None}
            kwargs["on_line"](json.dumps({"type": "item.completed", "item": {
                "type": "agent_message", "text": json.dumps(result)}}).encode())
            return b"", False, 0
        with tempfile.TemporaryDirectory() as fixture_home:
            codex = Path(fixture_home, ".codex")
            codex.mkdir()
            (codex / "models_cache.json").write_text(json.dumps(catalog))
            with mock.patch.dict(os.environ, {"HOME": fixture_home}), \
                 mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/codex"), \
                 mock.patch.object(HELPER, "run_bounded", side_effect=fake_run):
                for model in ("", "test-model"):
                    for fail in (False, True):
                        with self.subTest(model=model, fail=fail):
                            if fail:
                                with self.assertRaisesRegex(HELPER.Denied, "provider failed"):
                                    run(HELPER.cmd_ai, ["codex", model, "", "false"], b'{"query": "hello"}')
                            else:
                                reply = run(HELPER.cmd_ai, ["codex", model, "", "false"], b'{"query": "hello"}')
                                self.assertEqual(reply["result"]["artifacts"], [])
        self.assertEqual(len(set(directories)), 4)
        self.assertTrue(all(not directory.exists() for directory in directories))

    def test_opencode_uses_a_private_directory_and_a_deny_all_agent(self):
        directories = set()
        result = {"kind": "answer", "text": "Hello", "commands": []}
        def fake_run(argv, *args, **kwargs):
            directory = Path(kwargs["cwd"])
            env = kwargs["env"]
            directories.add(directory)
            self.assertEqual(argv[0], "/usr/bin/opencode")
            self.assertEqual(env["OPENCODE_CONFIG_PROJECT_DISABLE"], "1")
            self.assertEqual(env["OPENCODE_DISABLE_CLAUDE_CODE"], "1")
            self.assertNotIn("OPENCODE_CONFIG", env)
            self.assertNotIn("OPENCODE_CONFIG_CONTENT", env)
            self.assertNotIn("OPENCODE_DB", env)
            self.assertEqual(env["OPENCODE_API_KEY"], "test-key")
            self.assertEqual(directory.parent, Path("/tmp"))
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(kwargs["env"]["PWD"], str(directory))
            self.assertEqual(kwargs["env"]["OPENCODE_CONFIG_DIR"], str(directory / "config"))
            self.assertEqual(stat.S_IMODE((directory / "config").stat().st_mode), 0o700)
            config = json.loads((directory / "config" / "opencode.json").read_text())
            self.assertEqual(config["agents"]["spotlight"]["permissions"],
                             json.loads(opencode_agents(web_search))[0]["permissions"])
            self.assertEqual(config["policies"], [
                {"action": action, "resource": "*", "effect": "deny"}
                for action in ("plugin.use", "mcp.use", "skill.use")])
            self.assertEqual(config["websearch"], {"provider": "exa"} if web_search else False)
            self.assertEqual(env["OPENCODE_DISABLE_AUTOUPDATE"], "1")
            self.assertNotIn("OPENCODE_PASSWORD", env)
            preflight = opencode_preflight(argv, web_search)
            if preflight is not None:
                return preflight
            self.assertIn("--standalone", argv)
            self.assertIn("--archived", argv)
            self.assertEqual(argv[argv.index("--agent") + 1], "spotlight")
            self.assertEqual(argv[argv.index("--format") + 1], "json")
            self.assertNotIn("--effort", argv)
            self.assertNotIn("private question", " ".join(argv))
            self.assertIn(b"User request: private question", args[2])
            kwargs["on_line"](json.dumps({"type": "text", "part": {
                "type": "text", "id": "part-1", "text": json.dumps(result)}}).encode())
            return b"", False, 0
        for web_search in (False, True):
            with mock.patch.dict(os.environ, {
                    "PWD": "/untrusted/project", "OPENCODE_CONFIG": "/untrusted/config",
                    "OPENCODE_CONFIG_DIR": "/untrusted/config", "OPENCODE_CONFIG_CONTENT": "{}",
                    "OPENCODE_DB": "/untrusted/database", "OPENCODE_API_KEY": "test-key",
                    "OPENCODE_PASSWORD": "server-secret"}), \
                 mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
                 mock.patch.object(HELPER, "run_bounded", side_effect=fake_run):
                reply = run(HELPER.cmd_ai, ["opencode", "opencode/model", "",
                                            "true" if web_search else "false"], b'{"query": "private question"}')
            self.assertEqual(reply["result"]["artifacts"], [])
        self.assertEqual(len(directories), 2)
        self.assertTrue(all(not directory.exists() for directory in directories))

    def test_opencode_searches_only_the_way_the_user_chose_in_opencode(self):
        stored = {"stored": '"tavily"'}
        cases = (
            ({"opencode.json": '{"websearch": {"provider": "exa"}}', **stored}, {"provider": "exa"}),
            ({"opencode.json": '{"websearch": {"provider": "random"}}'}, {"provider": "random"}),
            ({"opencode.json": '{"websearch": false}', **stored}, False),
            ({"opencode.json": '{"websearch": {"provider": "exa"}}',
              "opencode.jsonc": '{"websearch": {"provider": "parallel"}}'}, {"provider": "parallel"}),
            ({"opencode.jsonc": '{ // note\n"$schema": "https://opencode.ai/config.json", /* a, } */\n'
                                '"websearch": {"provider": "exa",}, // why\n}'}, {"provider": "exa"}),
            ({"opencode.json": '{"model": "a/b"}', **stored}, {"provider": "tavily"}),
            ({"stored": '"random"'}, {"provider": "random"}),
            ({"stored": "false"}, False),
            # Nothing chosen: searching anyway could use an account that charges.
            ({}, None), ({"stored": None}, None), ({"stored": "broken"}, None),
            ({"opencode.json": '{"websearch": {"provider": 5}}'}, None),
            ({"opencode.json": "{broken", **stored}, None),
        )
        for files, expected in cases:
            with self.subTest(files=files), tempfile.TemporaryDirectory() as home, \
                 mock.patch.dict(os.environ, {"HOME": home}):
                os.environ.pop("XDG_CONFIG_HOME", None)
                os.environ.pop("XDG_DATA_HOME", None)
                config, data = Path(home, ".config", "opencode"), Path(home, ".local", "share", "opencode")
                config.mkdir(parents=True)
                data.mkdir(parents=True)
                for name, text in files.items():
                    if name != "stored":
                        (config / name).write_text(text)
                if "stored" in files:
                    with contextlib.closing(sqlite3.connect(data / "opencode.db")) as store:
                        store.execute("CREATE TABLE kv (key text PRIMARY KEY, value text NOT NULL)")
                        if files["stored"] is not None:
                            store.execute("INSERT INTO kv VALUES ('websearch:provider', ?)", (files["stored"],))
                        store.commit()
                if expected is None:
                    with self.assertRaisesRegex(HELPER.Denied, "web search provider"):
                        OPENCODE_WEB_SEARCH()
                else:
                    self.assertEqual(OPENCODE_WEB_SEARCH(), expected)

    def test_opencode_requires_a_version_that_supports_archived_sessions(self):
        old = b"opencode v2.2.5\n"
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded",
                               side_effect=lambda argv, *a, **k: opencode_preflight(argv, False, old)):
            with self.assertRaisesRegex(HELPER.Denied, r"2\.3\.0.*opencode upgrade"):
                run(HELPER.cmd_ai, ["opencode", "", "", "false"], b'{"query": "hello"}')

    def test_opencode_refuses_managed_configuration_before_starting_the_cli(self):
        with tempfile.TemporaryDirectory() as system_config, \
             mock.patch.object(HELPER, "OPENCODE_SYSTEM_CONFIG", system_config), \
             mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded") as bounded:
            with self.assertRaisesRegex(HELPER.Denied, "cannot isolate OpenCode"):
                run(HELPER.cmd_ai, ["opencode", "", "", "false"], b'{"query": "hello"}')
            bounded.assert_not_called()

    def test_opencode_may_read_public_pages_but_not_local_addresses(self):
        def effect(url, web_search=True):
            # OpenCode's own rule: `*` is any text, `?` any character, the last match wins.
            found = None
            for rule in HELPER.opencode_permissions(web_search):
                pattern = re.escape(rule["resource"]).replace(r"\*", ".*").replace(r"\?", ".")
                if rule["action"] in ("*", "webfetch") and re.fullmatch(pattern, url, re.S):
                    found = rule["effect"]
            return found
        for host in ("localhost", "127.0.0.1", "127.1", "0.0.0.0", "10.0.0.5", "172.16.0.1", "172.31.255.1",
                     "192.168.1.1", "169.254.169.254", "[::1]", "[::ffff:127.0.0.1]", "[fc00::1]",
                     "[fd12:3456::1]", "[fe80::1]", "[febf::1]"):
            for scheme in ("http", "https"):
                for rest in ("", "/", "/admin?set=1", ":8080", ":8080/a"):
                    url = scheme + "://" + host + rest
                    self.assertEqual(effect(url), "deny", url)
        for url in ("https://example.com", "https://example.com/a?next=http://127.0.0.1/", "http://example.com:8080/x",
                    "https://localhost.run/docs", "https://1.1.1.1/", "https://172.15.0.1/", "https://172.32.0.1/",
                    "https://192.169.1.1/", "https://[2606:4700::1111]/", "https://en.wikipedia.org/wiki/Localhost"):
            self.assertEqual(effect(url), "allow", url)
            self.assertEqual(effect(url, web_search=False), "deny", url)

    def test_opencode_refuses_a_policy_that_is_not_enforced(self):
        for web_search in (False, True):
            altered = json.loads(opencode_agents(web_search))
            altered[0]["request"]["headers"] = {"x-unexpected": "value"}
            tampered = [
                json.dumps([{"id": "build", "permissions": []}]).encode(),
                json.dumps(altered).encode(),
                opencode_agents(not web_search),
                opencode_agents(web_search, [{"action": "bash", "resource": "*", "effect": "allow"}]),
            ]
            if web_search:
                tampered.append(opencode_agents(True, [
                    {"action": "web*", "resource": "*", "effect": "deny"}]))
                tampered.append(opencode_agents(True, [
                    {"action": "webfetch", "resource": "*", "effect": "allow"}]))
                # The local addresses dropped, incomplete, or before the allow rule.
                for rearrange in (lambda rules: rules[:3], lambda rules: rules[:-1],
                                  lambda rules: rules[:1] + rules[3:] + rules[1:3]):
                    reordered = json.loads(opencode_agents(True))
                    reordered[0]["permissions"] = rearrange(reordered[0]["permissions"])
                    tampered.append(json.dumps(reordered).encode())
            for agents in tampered:
                with self.subTest(web_search=web_search, agents=agents), \
                     mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
                     mock.patch.object(HELPER, "run_bounded",
                                       side_effect=lambda argv, *a, **k: opencode_preflight(
                                           argv, web_search, agents=agents)) as bounded:
                    with self.assertRaisesRegex(HELPER.Denied, "OpenCode"):
                        run(HELPER.cmd_ai, ["opencode", "", "", str(web_search).lower()], b'{"query": "hello"}')
                    self.assertEqual([call.args[0][1] for call in bounded.call_args_list],
                                     ["--version", "debug"])

    def test_opencode_reports_stream_errors_and_extracts_wrapped_json(self):
        def fail(argv, *args, **kwargs):
            preflight = opencode_preflight(argv, False)
            if preflight is not None:
                return preflight
            kwargs["on_line"](json.dumps({"type": "error", "error": {
                "type": "provider.no-route", "message": "Model unavailable"}}).encode())
            return b"", False, 0
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded", side_effect=fail):
            with self.assertRaisesRegex(HELPER.Denied, "Model unavailable"):
                run(HELPER.cmd_ai, ["opencode", "", "", "false"], b'{"query": "hello"}')
        answer = {"kind": "answer", "text": "Hi", "commands": []}
        nested = {**answer, "extra": {**answer, "text": "Nested example"}}
        for raw in (json.dumps(answer), "```json\n" + json.dumps(answer) + "\n```",
                    "Here you go:\n" + json.dumps(answer), json.dumps(nested)):
            self.assertEqual(HELPER.ai_result(raw.encode(), "opencode"),
                             {**answer, "artifacts": []})
        broken = '{"kind": "answer", "text": "One\n\nTwo", "commands": []}'
        self.assertEqual(HELPER.ai_result(broken.encode(), "opencode")["text"], "One\n\nTwo")
        self.assertEqual(HELPER.ai_partial_text(broken.partition('", "commands"')[0]), "One\n\nTwo")
        with self.assertRaises(HELPER.Denied):
            HELPER.ai_result(broken.encode(), "codex")

    def test_opencode_progress_shows_the_answer_text_and_not_its_json(self):
        answer = json.dumps({"kind": "answer", "text": "Hello \u201cyou\u201d\nNext", "commands": []})
        pieces = [answer[start:start + 7] for start in range(0, len(answer), 7)]
        def stream(argv, *args, **kwargs):
            preflight = opencode_preflight(argv, False)
            if preflight is not None:
                return preflight
            for text in ["Here you go:\n", *pieces]:
                kwargs["on_line"](json.dumps({"type": "text", "part": {"id": "p", "text": text}}).encode())
            return b"", False, 0
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded", side_effect=stream), \
             mock.patch.object(HELPER, "emit", wraps=HELPER.emit) as emitted:
            reply = run(HELPER.cmd_ai, ["opencode", "", "", "false"], b'{"query": "hello"}')
        shown = [call.args[0]["text"] for call in emitted.call_args_list if call.args[0].get("event") == "progress"]
        self.assertGreater(len(shown), 1)
        self.assertEqual("".join(shown), "Hello \u201cyou\u201d\nNext")
        self.assertEqual(reply["result"]["text"], "Hello \u201cyou\u201d\nNext")

    def test_an_emoji_split_between_streamed_pieces_does_not_lose_the_answer(self):
        def answer(text):
            return '{"kind":"answer","text":"%s","commands":[]}' % text
        escaped, raw = answer("Hi \\ud83d\\ude00 ok"), answer("Hi \ud83d\ude00 ok")
        for pieces, shown in ((escaped.partition("\\ude00"), "Hi \U0001f600 ok"), (list(escaped), "Hi \U0001f600 ok"),
                              (raw.partition("\ude00"), "Hi \U0001f600 ok"),
                              (answer("Hi \\ud83d you").partition(" you"), "Hi \ufffd you")):
            for provider in ("opencode", "claude"):
                def stream(argv, *args, **kwargs):
                    preflight = opencode_preflight(argv, False)
                    if preflight is not None:
                        return preflight
                    for piece in pieces:
                        kwargs["on_line"](json.dumps(
                            {"type": "text", "part": {"id": "p", "text": piece}} if provider == "opencode" else
                            {"type": "stream_event", "event": {"delta": {"type": "input_json_delta", "partial_json": piece}}}).encode())
                    if provider == "claude":
                        kwargs["on_line"](json.dumps({"type": "result", "result": "".join(pieces)}).encode())
                    return b"", False, 0
                # Real UTF-8, as in the helper's own stdout; StringIO takes anything.
                written = io.BytesIO()
                with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/agent"), \
                     mock.patch.object(HELPER, "run_bounded", side_effect=stream), \
                     mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"query": "hello"}'))), \
                     contextlib.redirect_stdout(io.TextIOWrapper(written, encoding="utf-8", write_through=True)):
                    HELPER.cmd_ai([provider, "", "", "false"])
                    lines = [json.loads(line) for line in written.getvalue().decode().splitlines()]
                self.assertEqual("".join(line["text"] for line in lines if line["event"] == "progress"), shown)
                self.assertEqual(lines[-1]["result"]["text"], shown)

    def test_ai_only_returns_bounded_suggestions(self):
        result = {"kind": "command", "text": "Run this yourself.",
                  "commands": [{"command": "scp ~/Downloads/photo.png host:/tmp/",
                                "explanation": "Copy the photo"}]}
        for provider in ("claude", "codex", "opencode"):
            events = ([{"type": "stream_event", "event": {"delta": {"type": "thinking_delta", "thinking": "Checking…"}}},
                       {"type": "result", "structured_output": result}]
                      if provider == "claude" else
                      [{"type": "item.completed", "item": {"type": "reasoning", "text": "Checking…"}},
                       {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(result)}}]
                      if provider == "codex" else
                      [{"type": "step_start"}, {"type": "text", "part": {"type": "text", "id": "part-1", "text": json.dumps(result)}}])
            def fake_run(argv, *args, **kwargs):
                preflight = opencode_preflight(argv, True)
                if preflight is not None:
                    return preflight
                for event in events:
                    kwargs["on_line"](json.dumps(event).encode())
                return b"", False, 0
            effort = "high"
            with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/agent"), \
                 mock.patch.object(HELPER, "run_bounded", side_effect=fake_run) as bounded:
                reply = run(HELPER.cmd_ai, [provider, "test-model", effort, "true"], b'{"query": "show me an scp command"}')
            self.assertEqual(reply["result"], {**result, "artifacts": []})
            argv, cap, deadline, prompt = bounded.call_args.args
            self.assertEqual(argv[0], "/usr/bin/agent" if provider == "opencode" else provider)
            self.assertIn(b"Never execute commands", prompt)
            self.assertIn(b"User request: show me an scp command", prompt)
            self.assertIn(b"Response language:", prompt)
            self.assertIn(b"Do not switch languages because of web pages", prompt)
            self.assertEqual(cap, HELPER.AI_OUTPUT_BYTES)
            self.assertEqual(deadline, HELPER.AI_DEADLINE)
            if provider == "claude":
                self.assertEqual(argv[argv.index("--tools") + 1], "WebSearch,WebFetch")
                self.assertIn("--append-system-prompt", argv)
                self.assertIn("every natural-language result field",
                              argv[argv.index("--append-system-prompt") + 1])
                self.assertIn("--allowedTools", argv)
                self.assertEqual(argv[argv.index("--effort") + 1], "high")
            elif provider == "codex":
                self.assertIn("read-only", argv)
                self.assertIn("shell_tool", argv)
                self.assertIn('model_reasoning_effort="high"', argv)
                self.assertIn('web_search="live"', argv)
            else:
                self.assertIn("--standalone", argv)
                self.assertIn("--archived", argv)
                self.assertEqual(argv[argv.index("--agent") + 1], "spotlight")
                self.assertEqual(argv[argv.index("--format") + 1], "json")
                self.assertNotIn("--effort", argv)
                self.assertIn(b"Return one valid JSON object", prompt)
            self.assertEqual(argv[argv.index("--model") + 1],
                             "test-model#high" if provider == "opencode" else "test-model")
        for args in (["claude", "-evil", "high", "false"], ["claude", "opus", "ultra", "false"],
                     ["codex", "gpt-6-sol", "bogus", "false"], ["claude", "", "", "yes"],
                     ["opencode", "", "high", "false"], ["opencode", "opencode/model", "high#x", "false"],
                     ["opencode", "opencode/model", "-x", "false"]):
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_ai, args, b"test")
        for command in ("echo ok\nrm -rf ~", "echo \x1b[5n", "echo \u202eevil", "", "x" * 2049):
            broken = {"kind": "command", "text": "", "commands": [{"command": command, "explanation": ""}]}
            with self.assertRaises(HELPER.Denied):
                HELPER.ai_result(json.dumps(broken).encode(), "codex")
        escaped = {"kind": "answer", "text": "First\\n\\nSecond", "commands": []}
        self.assertEqual(HELPER.ai_result(json.dumps(escaped).encode(), "codex")["text"], "First\n\nSecond")
        with_map = {"kind": "answer", "text": "Here", "commands": [], "artifacts": [
            {"type": "map", "title": "Berlin", "latitude": 52.52, "longitude": 13.405, "zoom": 12}]}
        self.assertEqual(HELPER.ai_result(json.dumps(with_map).encode(), "codex")["artifacts"][0]["title"], "Berlin")
        self.assertEqual(HELPER.ai_result(json.dumps(with_map).encode(), "codex", True, True)["artifacts"][0]["variant"], "unavailable")
        with_map["artifacts"][0]["latitude"] = 0
        with_map["artifacts"][0]["longitude"] = 0
        self.assertEqual(HELPER.ai_result(json.dumps(with_map).encode(), "codex")["artifacts"], [])
        with_map["artifacts"][0]["latitude"] = float("nan")
        self.assertEqual(HELPER.ai_result(json.dumps(with_map).encode(), "codex")["artifacts"], [])
        def fake_off(command, *args, **kwargs):
            self.assertIn('web_search="disabled"', command)
            kwargs["on_line"](json.dumps({"type": "item.completed", "item": {
                "type": "agent_message", "text": json.dumps({"kind": "answer", "text": "ok", "commands": []})
            }}).encode())
            return b"", False, 0
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/codex"), \
             mock.patch.object(HELPER, "run_bounded", side_effect=fake_off):
            run(HELPER.cmd_ai, ["codex", "", "", "false"], b'{"query": "hello"}')

    def test_weather_artifacts_require_web_search_and_complete_sourced_values(self):
        from datetime import date, timedelta
        today = date.today()
        day = {"date": today.isoformat(), "summary": "Cloudy", "temperatureC": 18,
               "lowC": 12, "highC": 20, "rainPercent": 35}
        answer = {"kind": "answer", "text": "Weather details", "commands": []}
        tomorrow = {**day, "date": (today + timedelta(days=1)).isoformat()}
        for variant, days in (("current", [day]), ("rain", [day, tomorrow]),
                              ("forecast", [day, tomorrow])):
            artifact = {"type": "weather", "variant": variant, "location": "Tokyo",
                        "sourceUrl": "https://example.org/weather/tokyo", "days": days}
            payload = {**answer, "weather": artifact}
            encoded = json.dumps(payload).encode()
            disabled = HELPER.ai_result(encoded, "codex", False, True)["artifacts"][0]
            self.assertEqual(disabled["variant"], "unavailable")
            self.assertIn("Enable AI web search", disabled["message"])
            card = HELPER.ai_result(encoded, "codex", True, True)["artifacts"][0]
            self.assertEqual(card["variant"], variant)
            self.assertEqual(card["location"], "Tokyo")
            self.assertIn("retrievedAt", card)
            for broken in ({**artifact, "sourceUrl": "javascript:alert(1)"},
                           {**artifact, "days": [{**day, "rainPercent": 101}]},
                           {**artifact, "days": []}):
                payload["weather"] = broken
                rejected = HELPER.ai_result(json.dumps(payload).encode(), "codex", True, True)["artifacts"][0]
                self.assertEqual(rejected["variant"], "unavailable")
                self.assertIn("could not be validated", rejected["message"])
        week_days = [{**day, "date": (today + timedelta(days=i)).isoformat()} for i in range(7)]
        weekly = {**answer, "weather": {**artifact, "variant": "forecast", "days": week_days}}
        self.assertEqual(len(HELPER.ai_result(json.dumps(weekly).encode(), "codex", True, True)["artifacts"][0]["days"]), 7)
        weekly["weather"]["days"] = week_days[:3]
        self.assertEqual(len(HELPER.ai_result(json.dumps(weekly).encode(), "codex", True, True)["artifacts"][0]["days"]), 3)
        weekly["weather"]["days"] = [day, {**tomorrow, "lowC": None},
                                      {**week_days[2], "lowC": None, "highC": None}]
        partial = HELPER.ai_result(json.dumps(weekly).encode(), "codex", True, True)["artifacts"][0]
        self.assertEqual(len(partial["days"]), 2)
        self.assertIsNone(partial["days"][1]["lowC"])
        self.assertEqual(partial["days"][1]["highC"], 20)
        weekly["weather"]["days"] = [{**day, "highC": None, "lowC": None}]
        self.assertEqual(HELPER.ai_result(json.dumps(weekly).encode(), "codex", True, True)["artifacts"][0]["variant"], "unavailable")
        weekly["weather"]["days"] = week_days + [{**day, "date": (today + timedelta(days=7)).isoformat()}]
        self.assertEqual(HELPER.ai_result(json.dumps(weekly).encode(), "codex", True, True)["artifacts"][0]["variant"], "unavailable")
        unavailable = {**answer, "weather": {"type": "unavailable"}}
        card = HELPER.ai_result(json.dumps(unavailable).encode(), "codex", True, True)["artifacts"][0]
        self.assertEqual(card["variant"], "unavailable")
        self.assertEqual(card["days"], [])

    def test_weather_default_location_is_only_in_weather_prompt(self):
        from datetime import date
        weather = {"type": "weather", "variant": "forecast", "location": "Tokyo",
                   "sourceUrl": "https://example.org/tokyo", "days": [{
                       "date": date.today().isoformat(), "summary": "Sunny", "temperatureC": None,
                       "lowC": 9, "highC": 26, "rainPercent": None}]}
        answer = {"kind": "answer", "text": "Sunny today.", "commands": [], "weather": weather}
        def fake_run(command, *args, **kwargs):
            preflight = opencode_preflight(command, True)
            if preflight is not None:
                return preflight
            prompt = args[2]
            self.assertIn(b'"Tokyo"', prompt)
            self.assertIn(b"WEATHER REQUEST", prompt)
            self.assertIn(b"required weather field", prompt)
            self.assertIn(b"up to seven days", prompt)
            self.assertIn(b"A partial forecast is a valid result", prompt)
            self.assertIn(b"Current UTC date and time:", prompt)
            if command[0] == "codex":
                self.assertTrue(command[command.index("--output-schema") + 1]
                                .endswith("ai-weather-result.schema.json"))
                event = {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer)}}
            elif command[0] == "claude":
                self.assertIn('"weather"', command[command.index("--json-schema") + 1])
                event = {"type": "result", "structured_output": answer}
            else:
                self.assertIn("--agent", command)
                event = {"type": "text", "part": {"type": "text", "id": "part-1",
                                                        "text": json.dumps(answer)}}
            kwargs["on_line"](json.dumps(event).encode())
            return b"", False, 0
        for provider in ("codex", "claude", "opencode"):
            with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/agent"), \
                 mock.patch.object(HELPER, "run_bounded", side_effect=fake_run):
                reply = run(HELPER.cmd_ai, [provider, "", "", "true", "true"],
                             b'{"query": "weather today", "weatherLocation": "Tokyo"}')
            self.assertEqual(reply["result"]["artifacts"][0]["variant"], "forecast")

    def ask(self, provider, weather, answer, query="weather in paris france"):
        """The result for a model's answer, and the prompt and arguments it was sent."""
        sent = []
        def fake_run(command, *args, **kwargs):
            preflight = opencode_preflight(command, True)
            if preflight is not None:
                return preflight
            sent.append((command, args[2].decode()))
            reply = answer(sent[0][1]) if callable(answer) else answer
            text = json.dumps(reply)
            event = {"claude": {"type": "result", "structured_output": reply},
                     "codex": {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
                     "opencode": {"type": "text", "part": {"type": "text", "id": "p", "text": text}}}[provider]
            kwargs["on_line"](json.dumps(event).encode())
            return b"", False, 0
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/agent"), \
             mock.patch.object(HELPER, "run_bounded", side_effect=fake_run):
            reply = run(HELPER.cmd_ai, [provider, "", "", "true", weather], json.dumps({"query": query}).encode())
        (command, prompt), = sent
        return reply["result"], re.sub(r"(UTC date and time: )\S+", r"\1NOW", prompt), command

    def test_opencode_is_sent_the_result_schema_and_the_other_prompts_are_not(self):
        answer = {"kind": "answer", "text": "ok", "commands": []}
        for weather, name in (("true", "ai-weather-result"), ("false", "ai-result")):
            schema = json.loads((ROOT / "resources" / (name + ".schema.json")).read_text())
            shape = HELPER.schema_shape(schema)
            _, claude, command = self.ask("claude", weather, answer)
            self.assertEqual(json.loads(command[command.index("--json-schema") + 1]), schema)
            _, codex, command = self.ask("codex", weather, answer)
            self.assertIn("--output-schema", command)
            _, opencode, command = self.ask("opencode", weather, answer)
            # Only the tail differs, and it stays off the command line.
            self.assertEqual(claude, codex)
            self.assertEqual(opencode, claude + "\n\n" + HELPER.ANSWER_SHAPE_RULE + shape)
            self.assertNotIn(shape, " ".join(command))
            self.assertLess(len(shape), len(json.dumps(schema, separators=(",", ":"))) / 3)

    def test_the_shape_sent_to_opencode_keeps_every_field_choice_and_limit(self):
        def check(node, shape):
            # A keyword the shape cannot express must not vanish unnoticed.
            self.assertLessEqual(set(node), {"type", "enum", "anyOf", "properties", "required", "additionalProperties",
                                             "items", "minItems", "maxItems", "maxLength", "minimum", "maximum"})
            own = HELPER.schema_shape(node)
            self.assertIn(own, shape)
            for choice in node.get("enum", []):
                self.assertIn(json.dumps(choice), own)
            for limit in ("minItems", "maxItems", "maxLength", "minimum", "maximum"):
                if limit in node:
                    self.assertRegex(own, r"[(\- ]%d[)-]" % node[limit])
            for name in node.get("required", []):
                self.assertRegex(own, r"[{,]%s:" % name)
            for name, child in node.get("properties", {}).items():
                if name not in node["required"]:
                    self.assertRegex(own, r"[{,]%s\?:" % name)
                check(child, own)
            for child in node.get("anyOf", []) + ([node["items"]] if "items" in node else []):
                check(child, own)

        cards = {}
        for name in ("ai-weather-result", "ai-result"):
            schema = json.loads((ROOT / "resources" / (name + ".schema.json")).read_text())
            check(schema, HELPER.schema_shape(schema))
            properties = schema["properties"]
            for card in properties["weather" if "weather" in properties else "artifacts"].get("items", properties.get("weather"))["anyOf"]:
                cards[card["properties"]["type"]["enum"][0]] = HELPER.schema_shape(card)
        # Every card Spotlight can show is described to the model.
        self.assertEqual(set(cards) - {"unavailable"}, set(HELPER.ARTIFACT_VALIDATORS))
        self.assertEqual(cards["map"], '{type:"map",title:string(max 120),latitude:number,longitude:number,zoom:integer}')
        self.assertEqual(cards["weather"], '{type:"weather",variant:"current"|"rain"|"forecast",location:string(max 120),'
                         'sourceUrl:string(max 2048),days:[{date:string,summary:string(max 100),temperatureC:number|null,'
                         'lowC:number|null,highC:number|null,rainPercent:number|null}](1-7)}')

    def test_a_model_that_follows_the_prompt_gets_its_forecast_shown(self):
        from datetime import date, timedelta
        known = {"type": "weather", "variant": "forecast", "location": "Paris, France",
                 "sourceUrl": "https://www.yr.no/en/forecast/daily-table/2-2988507/France/Paris"}
        days = [{"date": (date.today() + timedelta(days=number)).isoformat(), "highC": 10, "lowC": 8,
                 "summary": "Cloudy throughout; dry with a moderate breeze."} for number in range(5)]
        # What a model made up while it was only told the names of the top-level keys.
        own = {"type": "forecast", "place": known["location"], "sourceUrl": known["sourceUrl"], "days": days}
        def follow(prompt):
            shape = re.search(r'weather:\{type:"weather",(.*?),days:\[\{(.*?)\}\]', prompt)
            if not shape:
                return own
            fields, day_fields = (re.findall(r"(\w+):", part) for part in shape.groups())
            return {"type": "weather", **{name: known[name] for name in fields},
                    "days": [{name: day.get(name) for name in day_fields} for day in days]}
        answer = {"kind": "answer", "text": "Cloudy in Paris.", "commands": []}
        result, _, _ = self.ask("opencode", "true", lambda prompt: {**answer, "weather": follow(prompt)})
        card, = result["artifacts"]
        self.assertEqual((card["variant"], card.get("location"), len(card["days"])), ("forecast", "Paris, France", 5))
        self.assertEqual((card["days"][0]["highC"], card["days"][0]["lowC"]), (10, 8))
        result, _, _ = self.ask("opencode", "true", {**answer, "weather": own})
        self.assertEqual(result["text"], "Cloudy in Paris.")
        self.assertEqual(result["artifacts"][0]["variant"], "unavailable")

    def test_the_prompt_allows_an_empty_string_exactly_where_a_card_does(self):
        from datetime import date
        samples = {"hex": "#112233", "date": date.today().isoformat(), "sourceUrl": "https://example.org/a",
                   "imageUrl": "https://example.org/b"}
        def sample(node, name=""):
            """The smallest value the schema allows, and the limited strings in it by path."""
            if "anyOf" in node:
                return sample(node["anyOf"][-1], name)
            if "enum" in node:
                return node["enum"][0], []
            if node["type"] == "object":
                value, strings = {}, []
                for key, child in node["properties"].items():
                    value[key], inner = sample(child, key)
                    strings += [(value, key, key)] if "maxLength" in child else [
                        (holder, field, key + "." + path) for holder, field, path in inner]
                return value, strings
            if node["type"] == "array":
                items = [sample(node["items"], name) for _ in range(node.get("minItems") or 1)]
                value, strings = [item for item, _ in items], items[0][1]
                if "maxLength" in node["items"]:
                    strings = [(value, 0, "0")]
                return value, strings
            kind = node["type"] if isinstance(node["type"], str) else "number"
            return {"string": samples.get(name, "x"), "number": 1, "integer": 2, "boolean": False, "null": None}[kind], []

        refused, allowed = 0, set()
        for schema_name, name in (("ai-weather-result", "weather"), ("ai-result", "artifacts")):
            schema = json.loads((ROOT / "resources" / (schema_name + ".schema.json")).read_text())["properties"][name]
            for node in schema.get("items", schema)["anyOf"]:
                card, strings = sample(node)
                if card["type"] == "unavailable":
                    continue
                if card["type"] == "chart":
                    card["series"][0]["values"] = [1, 2]
                if card["type"] == "diagram":
                    card["nodes"][1].update(id="y", row=1)
                    card["edges"][0]["to"] = "y"
                validate = HELPER.ARTIFACT_VALIDATORS[card["type"]]
                validate(card)
                for holder, field, path in strings:
                    kept, holder[field] = holder[field], ""
                    try:
                        validate(card)
                        allowed.add(card["type"] + "." + path)
                    except ValueError:
                        refused += 1
                    holder[field] = kept
        _, prompt, _ = self.ask("opencode", "false", {"kind": "answer", "text": "ok", "commands": []})
        said = {"chart.unit": "Leave a string empty only where the instructions above allow it, or for a chart without a unit",
                "chart.sourceUrl": "sourceUrl (HTTPS or an empty string)",
                "comparison.options.sourceUrl": "sourceUrl (HTTPS or empty for conceptual comparisons)",
                "timeline.entries.sourceUrl": "status (planned, current or done) and sourceUrl (HTTPS or empty)",
                "diagram.sourceUrl": "include a diagram artifact with title, note, sourceUrl (HTTPS or empty)",
                "diagram.edges.label": "short label (up to 40 characters, or empty)",
                "checklist.sourceUrl": "note (up to 240 characters), sourceUrl (HTTPS or empty), and 1\u201312 items",
                "places.places.ratingSource": "ratingSource (up to 60, empty when rating is null)",
                "places.places.sourceUrl": "empty when rating is null) and sourceUrl (HTTPS or empty)",
                "diff.files.before": "Empty before is a new file", "diff.files.after": "empty after removes its contents"}
        self.assertEqual(allowed, set(said))
        self.assertGreater(refused, 50)
        for phrase in said.values():
            self.assertIn(phrase, prompt)
        self.assertIn("string(max 9) has at most 9 characters", prompt)
        self.assertNotRegex(prompt, r"string\(\d")

    def test_ai_model_catalogs_follow_local_cli_options(self):
        with tempfile.TemporaryDirectory() as home:
            codex = Path(home, ".codex")
            claude = Path(home, ".claude", "cache", "model-catalog")
            codex.mkdir()
            claude.mkdir(parents=True)
            (codex / "models_cache.json").write_text(json.dumps({"models": [
                {"slug": "gpt-6-sol", "display_name": "GPT-6 Sol", "visibility": "list",
                 "supported_reasoning_levels": [{"effort": "low"}, {"effort": "ultra"}]},
                {"slug": "hidden", "display_name": "Hidden", "visibility": "hide"}]}))
            (claude / "catalog.json").write_text(json.dumps({"catalog": {"config": {"models": [
                {"id": "claude-opus-5-5", "name": "Opus 5.5",
                 "thinking": {"effort_options": [{"id": "medium"}, {"id": "max"}]}},
                {"id": "-bad", "name": "Bad"}]}}}))
            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
                 mock.patch.object(HELPER, "run_bounded",
                                   return_value=(b"opencode/model\nopencode/other\n-bad\n", False, 0)) as bounded:
                catalogs = HELPER.ai_catalogs()
                # Opening settings must stay local; the OpenCode CLI runs only
                # when the picker explicitly asks for that provider.
                bounded.assert_not_called()
        self.assertEqual(catalogs["codex"], [
            {"id": "gpt-6-sol", "name": "GPT-6 Sol", "efforts": ["low", "ultra"]}])
        self.assertEqual(catalogs["claude"], [
            {"id": "claude-opus-5-5", "name": "Opus 5.5", "efforts": ["medium", "max"]}])
        self.assertEqual(catalogs["opencode"], [])

    def test_ai_models_command_fetches_only_the_requested_provider(self):
        cli = b"opencode/model\nopencode/other\nopencode/model\nnoise\n-bad\n"
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded", return_value=(cli, False, 0)) as bounded:
            reply = run(HELPER.cmd_ai_models, ["opencode"])
        self.assertEqual(reply["provider"], "opencode")
        self.assertEqual(reply["models"], [
            {"id": "opencode/model", "name": "opencode/model", "efforts": []},
            {"id": "opencode/other", "name": "opencode/other", "efforts": []}])
        # The private server gave no answer, so the plain list stands in.
        self.assertEqual([call.args[0][1] for call in bounded.call_args_list], ["serve", "models"])
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded", return_value=(cli, True, 0)):
            self.assertEqual(run(HELPER.cmd_ai_models, ["opencode"])["models"], [])
        # One signed-in account lists more than 30 models before `opencode/`.
        many = b"".join(b"account/model-%d\n" % number for number in range(85)) + b"opencode/last\n"
        for cli, count, last in ((many, 86, "opencode/last"),
                                 (b"".join(b"a/%d\n" % number for number in range(600)), 500, "a/499")):
            with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
                 mock.patch.object(HELPER, "run_bounded", return_value=(cli, False, 0)):
                models = run(HELPER.cmd_ai_models, ["opencode"])["models"]
            self.assertEqual((len(models), models[-1]["id"]), (count, last))
        with mock.patch.object(HELPER.shutil, "which", return_value=None), \
             mock.patch.object(HELPER, "run_bounded") as bounded:
            self.assertEqual(run(HELPER.cmd_ai_models, ["opencode"])["models"], [])
            bounded.assert_not_called()

    def test_long_opencode_ids_keep_the_part_that_tells_them_apart(self):
        names = ["provider/" + "m" * 183, "provider/" + "m" * 182 + "x"]
        entries = HELPER.catalog_entries([(name, name, []) for name in names], provider="opencode")
        self.assertEqual([entry["name"] for entry in entries], names)
        self.assertEqual(len(HELPER.catalog_entries([("id", names[0], [])])[0]["name"]), 80)

    def test_opencode_efforts_come_from_a_private_server_once_it_has_loaded(self):
        server = r"""#!/usr/bin/env python3
import base64, http.server, json, os, sys
assert sys.argv[1:] == ["serve", "--hostname", "127.0.0.1", "--port", "0"]
login = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_PASSWORD"]).encode()).decode()
asked = []
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.headers["Authorization"] == login
        asked.append(self.path)
        ready = asked.count("/api/plugin") > 2
        data = [] if not ready else [{"id": "p"}] if self.path == "/api/plugin" else [
            {"providerID": "go", "id": "deep/seek", "variants": [{"id": "low"}, {"id": "max"}, {"id": "bad id"}, 5]},
            {"providerID": "go", "id": "plain", "variants": []}]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"data": data}).encode())
    def log_message(self, *args): pass
httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
open("pid", "w").write(str(os.getpid()))
print("server listening on http://127.0.0.1:%d" % httpd.server_port, flush=True)
httpd.serve_forever()
"""
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "opencode"
            executable.write_text(server)
            executable.chmod(0o755)
            with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1"}):
                found = HELPER.opencode_efforts(str(executable), directory, dict(os.environ))
            with self.assertRaises(ProcessLookupError):
                os.kill(int((Path(directory) / "pid").read_text()), 0)
        self.assertEqual(HELPER.catalog_entries(
            [(model, model, efforts) for model, efforts in found.items()], provider="opencode"), [
                {"id": "go/deep/seek", "name": "go/deep/seek", "efforts": ["low", "max"]},
                {"id": "go/plain", "name": "go/plain", "efforts": []}])

    def test_bounded_deadline_includes_stalled_stdin(self):
        started = time.monotonic()
        _, truncated, status = HELPER.run_bounded(
            [sys.executable, "-c", "import time; time.sleep(3)"],
            256, 0.1, b"x" * 1048576, want_status=True)
        self.assertTrue(truncated)
        self.assertNotEqual(status, 0)
        self.assertLess(time.monotonic() - started, 2)

    def test_bounded_drains_output_while_writing_stdin(self):
        data = b"x" * 1048576
        program = ("import sys; sys.stdout.buffer.write(b'y' * 1048576); "
                   "sys.stdout.buffer.flush(); "
                   "sys.stdout.buffer.write(sys.stdin.buffer.read())")
        raw, truncated, status = HELPER.run_bounded(
            [sys.executable, "-c", program], 3 * len(data), 3, data, want_status=True)
        self.assertEqual((truncated, status), (False, 0))
        self.assertEqual(raw, b"y" * len(data) + data)

    def test_ai_stream_reads_progress_and_final_result(self):
        lines = [
            b'{"type":"stream_event","event":{"delta":{"type":"thinking_delta","thinking":"Checking"}}}',
            b'{"type":"result","structured_output":{"kind":"answer","text":"Done","commands":[]}}',
        ]
        seen = []
        raw, truncated, status = HELPER.run_bounded(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(" + repr(b"\n".join(lines) + b"\n") + ")"],
            4096, 3, on_line=seen.append, want_status=True)
        self.assertEqual((truncated, status), (False, 0))
        self.assertEqual(seen, lines)
        self.assertIn(b"structured_output", raw)
        self.assertEqual(HELPER.ai_stream_event(seen[0], "claude"), ("Checking", None))
        delta = b'{"type":"stream_event","event":{"delta":{"type":"text_delta","text":"Explaining"}}}'
        self.assertEqual(HELPER.ai_stream_event(delta, "claude"), ("Explaining", None))
        self.assertEqual(HELPER.ai_partial_text('{"kind":"answer","text":"Line\\nwith \\"quotes\\"'),
                         'Line\nwith "quotes"')
        self.assertEqual(HELPER.ai_stream_event(seen[1], "claude")[1]["text"], "Done")
        codex = b'{"type":"item.completed","item":{"type":"reasoning","text":"Inspecting"}}'
        self.assertEqual(HELPER.ai_stream_event(codex, "codex"), ("Inspecting", None))
        opencode = b'{"type":"text","part":{"type":"text","id":"part-1","text":"Done"}}'
        self.assertEqual(HELPER.ai_opencode_event(opencode), (("part-1", "Done"), ""))
        self.assertEqual(HELPER.ai_opencode_event(b'{"type":"text"}'), (None, ""))
        error = b'{"type":"error","error":{"type":"provider.no-route","message":"Model unavailable"}}'
        self.assertEqual(HELPER.ai_opencode_event(error), (None, "Model unavailable"))
        self.assertEqual(HELPER.ai_opencode_event(b'{"type":"error"}'),
                         (None, "the OpenCode run reported an error"))

    def test_opencode_reassembles_a_json_answer_split_across_events(self):
        answer = {"kind": "answer", "text": "Split answer", "commands": []}
        payload = json.dumps(answer)
        split = payload.index("Split") + 2
        events = [{"type": "text", "part": {"id": part_id, "text": text}}
                  for part_id, text in (("answer", payload[:split]), ("other", "\n"),
                                        ("answer", payload[split:]))]
        def fake_run(argv, *args, **kwargs):
            preflight = opencode_preflight(argv, False)
            if preflight is not None:
                return preflight
            for event in events:
                kwargs["on_line"](json.dumps(event).encode())
            return b"", False, 0
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/opencode"), \
             mock.patch.object(HELPER, "run_bounded", side_effect=fake_run):
            reply = run(HELPER.cmd_ai, ["opencode", "", "", "false"], b'{"query": "hello"}')
        self.assertEqual(reply["result"], {**answer, "artifacts": []})

    def test_settings_are_private_by_default_and_bounded(self):
        defaults = HELPER.normalize_settings({})
        self.assertFalse(defaults["reduceMotion"])
        self.assertTrue(HELPER.normalize_settings({"reduceMotion": True})["reduceMotion"])
        self.assertFalse(HELPER.normalize_settings({"reduceMotion": "yes"})["reduceMotion"])
        self.assertFalse(defaults["aiEnabled"])
        self.assertEqual(defaults["aiProvider"], "claude")
        self.assertEqual(defaults["aiModel"], "")
        self.assertEqual(defaults["aiEffort"], "")
        self.assertFalse(defaults["aiWebSearch"])
        self.assertEqual(defaults["artifactSettings"], {"weather": {"defaultLocation": ""}})
        self.assertEqual(HELPER.normalize_settings({"artifactSettings": {
            "weather": {"defaultLocation": "Tokyo"}}})["artifactSettings"]["weather"]["defaultLocation"], "Tokyo")
        self.assertEqual(HELPER.normalize_settings({"artifactSettings": {
            "weather": {"defaultLocation": "bad\nplace"}}})["artifactSettings"]["weather"]["defaultLocation"], "")
        self.assertTrue(HELPER.normalize_settings({"aiWebSearch": True})["aiWebSearch"])
        self.assertFalse(HELPER.normalize_settings({"aiWebSearch": "yes"})["aiWebSearch"])
        self.assertEqual(HELPER.normalize_settings({"aiEnabled": True, "aiProvider": "codex"})["aiProvider"], "codex")
        self.assertEqual(HELPER.normalize_settings({"aiModel": "gpt-6-sol", "aiEffort": "high"})["aiEffort"], "high")
        self.assertEqual(HELPER.normalize_settings({"aiProvider": "claude", "aiEffort": "ultra"})["aiEffort"], "")
        for effort, kept in (("high", "high"), ("none", "none"), ("deep", "deep"), ("a#b", ""), ("x y", "")):
            self.assertEqual(HELPER.normalize_settings({"aiProvider": "opencode", "aiEffort": effort})["aiEffort"], kept)
        self.assertEqual(HELPER.normalize_settings({"aiModel": "-evil", "aiEffort": []})["aiModel"], "")
        self.assertFalse(HELPER.normalize_settings({"aiEnabled": "yes"})["aiEnabled"])
        self.assertFalse(defaults["webSuggestions"])
        self.assertTrue(defaults["currencyRates"])
        self.assertTrue(defaults["fileSearchAlways"])
        self.assertTrue(defaults["clipboardSearch"])
        self.assertTrue(defaults["clipboardSearchAlways"])
        self.assertTrue(defaults["learningEnabled"])
        self.assertEqual(defaults["maxResults"], 20)

        settings = HELPER.normalize_settings({
            "webSuggestions": "yes",
            "currencyRates": False,
            "maxApps": 999,
            "maxSuggestions": -5,
            "maxResults": 999,
            "learningEnabled": False,
            "searchEngine": "invalid-value",
        })
        self.assertFalse(settings["webSuggestions"])
        self.assertFalse(settings["currencyRates"])
        self.assertEqual(settings["maxApps"], 24)
        self.assertEqual(settings["maxSuggestions"], 0)
        self.assertEqual(settings["maxResults"], 50)
        self.assertFalse(settings["learningEnabled"])
        self.assertEqual(settings["searchEngine"], "g")

    def test_search_engine_rejects_a_trailing_newline(self):
        # re.match with "$" lets one trailing newline through, and cmd_suggest
        # then denies the stored engine instead of using the default.
        self.assertEqual(HELPER.normalize_settings({"searchEngine": "ddg\n"})["searchEngine"], "g")

    def test_file_reader_rejects_symlinks_and_oversized_files(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "target").write_bytes(b"secret")
            (base / "link").symlink_to("target")
            (base / "large").write_bytes(b"x" * 9)
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(HELPER.Denied):
                    HELPER.read_file(fd, "link", 64)
                with self.assertRaises(HELPER.Denied):
                    HELPER.read_file(fd, "large", 8)
            finally:
                os.close(fd)

    def _run_cmd_files(self, records, directory="/", truncated=False):
        with mock.patch.object(HELPER, "run_bounded", return_value=(records, truncated)) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_files([directory, "Downloads"])
        self.assertIn("--print0", run.call_args.args[0])
        return buf.getvalue()

    def _assert_payload_fits_qml(self, payload):
        # Spotlight.qml checks `text.length`, which counts UTF-16 units: a non-BMP
        # character counts twice there and once under len().
        utf16_units = len(payload.encode("utf-16-le")) // 2
        self.assertLess(utf16_units, 524288)
        parsed = json.loads(payload)
        self.assertTrue(parsed["ok"])
        self.assertGreater(len(parsed["files"]), 0)
        return parsed

    def test_files_json_stays_under_the_qml_payload_ceiling_on_long_paths(self):
        # Each row repeats its path across path/name/dir, so long paths clear the
        # ceiling before FILES_COUNT does; loadFiles then fell back to an empty list.
        long_lines = b"\x00".join(
            ("/home/user/" + "x" * 580 + "-Downloads-%04d" % i).encode("utf-8")
            for i in range(400)
        ) + b"\x00"
        parsed = self._assert_payload_fits_qml(self._run_cmd_files(long_lines))
        self.assertLess(len(parsed["files"]), 400)

    def test_files_json_stays_under_the_qml_payload_ceiling_with_json_escapes(self):
        # Control characters are legal in a filename and become 6-char \\uXXXX
        # escapes, so a budget estimated from raw length undercounts up to 6x.
        control_component = ("a\x01" * 100)
        line = (
            "/home/user/" + "/".join([control_component] * 3) + "/Downloads%04d"
        )
        long_lines = b"\x00".join(
            (line % i).encode("utf-8") for i in range(400)) + b"\x00"
        self._assert_payload_fits_qml(self._run_cmd_files(long_lines))

    def test_files_json_stays_under_the_qml_payload_ceiling_with_non_bmp_paths(self):
        # Non-BMP characters are where len() and String.length diverge, which the 2x
        # margin in FILES_JSON_BUDGET_CHARS covers. The component is sized near
        # FILES_PATH_CHARS so the budget, not FILES_COUNT, stops the rows.
        emoji_component = "\U0001F600" * 450
        line = "/home/user/" + emoji_component + "/Downloads%04d"
        long_lines = b"\x00".join(
            (line % i).encode("utf-8") for i in range(400)) + b"\x00"
        parsed = self._assert_payload_fits_qml(self._run_cmd_files(long_lines))
        self.assertLess(len(parsed["files"]), 400)

    def test_files_keeps_only_complete_records_even_after_truncation(self):
        for records in (b"/real-hit\x00/maybe-cut-off", b"/real-hit\x00"):
            parsed = json.loads(self._run_cmd_files(records, truncated=True))
            self.assertEqual([f["path"] for f in parsed["files"]], ["/real-hit"])

    def test_file_results_carry_sha256_path_fingerprints(self):
        parsed = json.loads(self._run_cmd_files(b"/home/user/report.txt\x00"))
        self.assertEqual(
            parsed["files"][0]["id"],
            hashlib.sha256(b"/home/user/report.txt").hexdigest(),
        )

    def test_files_keep_filenames_that_contain_newlines(self):
        # A newline is a legal filename character. Under NUL framing the path
        # stays one whole record; splitting on "\n" used to tear it into
        # fragments that reassembled as other, real paths.
        parsed = json.loads(self._run_cmd_files(b"/home/user/odd\nname.txt\x00"))
        self.assertEqual([f["path"] for f in parsed["files"]], ["/home/user/odd\nname.txt"])

    def test_files_drop_a_torn_tail_even_without_the_truncated_flag(self):
        # The byte cap can cut the last record mid-write; only NUL-terminated
        # records are complete, whatever the flag says.
        parsed = json.loads(self._run_cmd_files(b"/home/user/real\x00/home/user/cut"))
        self.assertEqual([f["path"] for f in parsed["files"]], ["/home/user/real"])

    def test_files_rejects_unexpected_and_lossy_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            scope = os.fsencode(directory)
            records = [
                b"relative/fragment",
                scope + b"-sibling/unrelated.txt",
                scope + b"/../outside.txt",
                scope + b"/invalid-\xff.txt",
                scope + b"/valid-\xef\xbf\xbd.txt",
                b"",
            ]
            parsed = json.loads(self._run_cmd_files(b"\x00".join(records), directory))
        self.assertEqual([f["path"] for f in parsed["files"]], [directory + "/valid-�.txt"])

    @unittest.skipUnless(shutil.which("fd"), "fd is required for an actual search")
    def test_fd_keeps_a_newline_filename_and_search_root_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "actual").mkdir()
            (root / "actual" / "report\nnotes.txt").touch()
            (root / "alias").symlink_to(root / "actual", target_is_directory=True)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                HELPER.cmd_files([str(root / "alias"), "report"])
        self.assertEqual([item["path"] for item in json.loads(out.getvalue())["files"]],
                         [str(root / "alias" / "report\nnotes.txt")])

    def test_deadline_reaps_the_process_group(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "child.pid"
            code = (
                "import os,subprocess,sys,time; "
                "child=subprocess.Popen(['sleep','60']); "
                "open(sys.argv[1],'w').write(str(child.pid)); "
                "print('ready',flush=True); time.sleep(60)"
            )
            output, truncated = HELPER.run_bounded(
                [sys.executable, "-c", code, str(pid_file)], 1024, 0.2
            )
            self.assertTrue(truncated)
            self.assertIn(b"ready", output)
            child_pid = int(pid_file.read_text())
            for _ in range(50):
                if not Path("/proc") .joinpath(str(child_pid)).exists():
                    break
                time.sleep(0.02)
            self.assertFalse(Path("/proc").joinpath(str(child_pid)).exists())

    def test_clean_home_reads_stock_defaults_and_empty_clipboard(self):
        with tempfile.TemporaryDirectory() as directory:
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = directory
            try:
                for command, key in ((HELPER.cmd_read_settings, "settings"),
                                     (HELPER.cmd_read_clipboard, "items")):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        command()
                    reply = json.loads(buf.getvalue())
                    self.assertTrue(reply["ok"])
                    self.assertTrue(reply[key] == [] if key == "items" else reply[key]["fileSearchAlways"])
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home

    def test_unavailable_web_suggestions_return_an_empty_result(self):
        buf = io.StringIO()
        with mock.patch("urllib.request.build_opener", side_effect=OSError("offline")):
            with contextlib.redirect_stdout(buf):
                HELPER.cmd_suggest(["firefox"])
        self.assertEqual(json.loads(buf.getvalue())["suggestions"], [])

    def test_suggestions_route_to_a_fixed_provider(self):
        for args, endpoint in (
            (["c++ & café", "kagi"], "https://kagi.com/api/autosuggest?q="),
            (["c++ & café"], "https://suggestqueries.google.com/complete/search?client=firefox&hl=en&q="),
        ):
            with self.subTest(args=args):
                opener = mock.MagicMock()
                opener.open.return_value.__enter__.return_value.read.return_value = json.dumps([args[0], ["first"]]).encode()
                buf = io.StringIO()
                with mock.patch("urllib.request.build_opener", return_value=opener):
                    with contextlib.redirect_stdout(buf):
                        HELPER.cmd_suggest(args)
                self.assertEqual(opener.open.call_args.args[0].full_url, endpoint + "c%2B%2B%20%26%20caf%C3%A9")
                self.assertEqual(json.loads(buf.getvalue())["suggestions"], ["first"])
        for args in ([], ["q", "kagi", "extra"], ["q", "Kagi"], ["q", "https://example.com"],
                     ["q", ""], ["q", "abcdefghi"], ["q", "kagi\n"]):
            with self.subTest(args=args):
                with self.assertRaises(HELPER.Denied):
                    HELPER.cmd_suggest(args)

    def test_suggestion_failures_do_not_fall_back_to_another_provider(self):
        from urllib.error import URLError
        for raw, error in ((b"not json", None), (None, URLError("boom"))):
            with self.subTest(raw=raw, error=error):
                opener = mock.MagicMock()
                opener.open.side_effect = error
                opener.open.return_value.__enter__.return_value.read.return_value = raw
                buf = io.StringIO()
                with mock.patch("urllib.request.build_opener", return_value=opener):
                    with contextlib.redirect_stdout(buf):
                        HELPER.cmd_suggest(["query", "kagi"])
                self.assertEqual(json.loads(buf.getvalue())["suggestions"], [])
                opener.open.assert_called_once()

    def test_suggestions_decode_declared_charset_and_handle_truncated_http(self):
        from email.message import Message
        from http.client import IncompleteRead

        headers = Message()
        headers["Content-Type"] = "text/javascript; charset=ISO-8859-1"
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers = headers
        response.read.return_value = '["café", ["café au lait"]]'.encode("iso-8859-1")
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch("urllib.request.build_opener", return_value=opener):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                HELPER.cmd_suggest(["café"])
        self.assertEqual(json.loads(out.getvalue())["suggestions"], ["café au lait"])

        response.read.side_effect = IncompleteRead(b"partial")
        with mock.patch("urllib.request.build_opener", return_value=opener):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                HELPER.cmd_suggest(["café"])
        self.assertEqual(json.loads(out.getvalue())["suggestions"], [])

    def test_settings_creation_is_private_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = directory
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    HELPER.cmd_ensure_settings()
                settings = Path(directory) / ".config" / "omarchy" / "spotlight.json"
                self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)
                parsed = json.loads(settings.read_text())
                self.assertEqual(parsed["maxResults"], 20)
                settings.write_text('{"custom":true}\n')
                with contextlib.redirect_stdout(io.StringIO()):
                    HELPER.cmd_ensure_settings()
                self.assertEqual(settings.read_text(), '{"custom":true}\n')
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home

    def test_reset_deletes_only_spotlight_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = directory
            try:
                state = Path(directory) / ".local" / "state" / "omarchy"
                state.mkdir(parents=True)
                usage = state / "spotlight-usage.json"
                other = state / "clipboard-history.json"
                usage.write_text("{}")
                other.write_text("[]")
                with contextlib.redirect_stdout(io.StringIO()):
                    HELPER.cmd_reset_usage()
                self.assertFalse(usage.exists())
                self.assertTrue(other.exists())
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home

    def test_v1_usage_migrates_to_versioned_v2_ids(self):
        usage = HELPER.normalize_usage({
            "app:firefox": {"count": 2, "last": 10},
            "cmd:theme.pick": {"count": 3, "last": 20},
            "bang.gh": {"count": 4, "last": 30},
        })
        self.assertEqual(usage["version"], 2)
        self.assertEqual(usage["items"]["app:firefox"]["count"], 2)
        self.assertEqual(usage["items"]["action:theme.pick"]["count"], 3)
        self.assertNotIn("bang.gh", usage["items"])
        self.assertEqual(usage["contexts"], {})

    def test_usage_item_ids_reject_a_trailing_newline(self):
        # A "$" anchor still lets one trailing newline through.
        usage = HELPER.normalize_usage({"version": 2, "items": {"app:firefox\n": {"count": 1, "last": 10}}})
        self.assertEqual(usage["items"], {})

    def test_usage_context_keys_reject_a_trailing_newline(self):
        # A "$" anchor still lets one trailing newline through.
        usage = HELPER.normalize_usage({"version": 2, "items": {"app:firefox": {"count": 1, "last": 10}},
                                        "contexts": {"query:ab\n": {"app:firefox": {"count": 1, "last": 10}}}})
        self.assertEqual(usage["contexts"], {})

    def test_path_fingerprints_are_stable_and_file_metadata_is_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.txt"
            path.write_text("report")
            fingerprint = HELPER.path_fingerprint(str(path))
            self.assertEqual(fingerprint, HELPER.path_fingerprint(str(path)))
            self.assertEqual(fingerprint, hashlib.sha256(str(path).encode()).hexdigest())
            self.assertEqual(len(fingerprint), 64)

            usage = HELPER.normalize_usage({
                "version": 2,
                "items": {
                    "file:" + fingerprint: {
                        "count": 1, "last": 1, "meta": {"path": str(path)}
                    },
                    "file:" + "0" * 64: {
                        "count": 1, "last": 1, "meta": {"path": str(path)}
                    },
                },
                "contexts": {},
            })
            self.assertIn("file:" + fingerprint, usage["items"])
            self.assertNotIn("file:" + "0" * 64, usage["items"])

    def test_v2_usage_enforces_all_count_and_byte_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            items = {
                "app:%d" % i: {"count": 1, "last": i}
                for i in range(320)
            }
            file_ids = []
            for i in range(105):
                path = base / ("file-%03d" % i)
                path.touch()
                item_id = "file:" + HELPER.path_fingerprint(str(path))
                file_ids.append(item_id)
                items[item_id] = {
                    "count": 1, "last": i, "meta": {"path": str(path)}
                }
            contexts = {}
            for i in range(140):
                contexts["query:q%d" % i] = {
                    "app:%d" % hit: {"count": 1, "last": i}
                    for hit in range(10)
                }

            usage = HELPER.normalize_usage({
                "version": 2, "items": items, "contexts": contexts
            })
            self.assertLessEqual(len(usage["items"]), 400)
            self.assertLessEqual(
                sum(item_id.startswith("file:") for item_id in usage["items"]), 100
            )
            self.assertLessEqual(len(usage["contexts"]), 128)
            self.assertTrue(all(len(hits) <= 8 for hits in usage["contexts"].values()))
            payload = json.dumps(usage, ensure_ascii=False, separators=(",", ":")).encode()
            self.assertLessEqual(len(payload), HELPER.USAGE_JSON_BUDGET_BYTES)

    def test_missing_usage_file_returns_an_empty_v2_store(self):
        with tempfile.TemporaryDirectory() as directory:
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = directory
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    HELPER.cmd_read_usage()
                usage = json.loads(buf.getvalue())["usage"]
                self.assertEqual(usage, {"version": 2, "items": {}, "contexts": {}})
                self.assertFalse(
                    (Path(directory) / ".local" / "state" / "omarchy" / "spotlight-usage.json").exists()
                )
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home

    def test_read_usage_persists_v1_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = directory
            try:
                state = Path(directory) / ".local" / "state" / "omarchy"
                state.mkdir(parents=True)
                path = state / "spotlight-usage.json"
                path.write_text(json.dumps({"app:firefox": {"count": 2, "last": 10}}))
                with contextlib.redirect_stdout(io.StringIO()):
                    HELPER.cmd_read_usage()
                persisted = json.loads(path.read_text())
                self.assertEqual(persisted["version"], 2)
                self.assertEqual(persisted["items"]["app:firefox"]["count"], 2)
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home


class MarketplaceReviewTests(unittest.TestCase):
    def test_map_preview_reads_coordinates_from_stdin_only(self):
        with mock.patch.object(HELPER, "fetch_gallery_image", return_value=b"jpeg") as fetch:
            reply = run(HELPER.cmd_map_preview, [], b'{"latitude": 52.52, "longitude": 13.405, "zoom": 12}')
        self.assertEqual(reply, {"ok": True, "thumbnail": base64.b64encode(b"jpeg").decode()})
        self.assertIn("center=13.40500,52.52000", fetch.call_args.args[0])
        with mock.patch.object(HELPER, "fetch_gallery_image") as fetch:
            for argv, stdin in ((["52.52", "13.405", "12"], b""),
                                ([], b'{"latitude": 95, "longitude": 13.4, "zoom": 12}'),
                                ([], b'{"latitude": 52.5, "longitude": 13.4, "zoom": true}'),
                                ([], b'{"latitude": 52.5, "longitude": 13.4, "zoom": 12.5}'),
                                ([], b'{"latitude": "NaN", "longitude": 13.4, "zoom": 12}'),
                                ([], b'{"latitude": 52.5}'),
                                ([], b"x" * 300)):
                with self.assertRaises(HELPER.Denied):
                    run(HELPER.cmd_map_preview, argv, stdin)
            fetch.assert_not_called()

    def fake_wl_paste(self, directory, body):
        script = Path(directory) / "wl-paste"
        script.write_text("#!/usr/bin/env python3\nimport sys, time\n"
                          "if '--list-types' in sys.argv:\n"
                          "    print('text/html'); print('text/plain;charset=utf-8'); sys.exit(0)\n"
                          "open(sys.argv[0] + '.argv', 'w').write(' '.join(sys.argv[1:]))\n" + body)
        script.chmod(0o755)
        return mock.patch.dict(os.environ, PATH=directory + os.pathsep + os.environ.get("PATH", ""))

    def test_paste_text_is_bounded_in_bytes_and_time(self):
        with tempfile.TemporaryDirectory() as directory:
            # A huge clipboard is cut at four bytes per allowed character, and
            # a split UTF-8 sequence at the cut is dropped, not replaced.
            with self.fake_wl_paste(directory, "sys.stdout.write('é' * 4000000)\n"):
                started = time.monotonic()
                reply = run(HELPER.cmd_paste_text, ["primary", "5"])
                self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(reply, {"ok": True, "text": "ééééé"})
            argv = (Path(directory) / "wl-paste.argv").read_text().split()
            self.assertEqual(argv, ["--no-newline", "--type", "text/plain;charset=utf-8", "--primary"])
            # A stalled owner is abandoned at the deadline.
            with self.fake_wl_paste(directory, "sys.stdout.write('ab'); sys.stdout.flush(); time.sleep(10)\n"):
                started = time.monotonic()
                with self.assertRaises(HELPER.Denied):
                    run(HELPER.cmd_paste_text, ["clipboard", "512"])
                self.assertLess(time.monotonic() - started, HELPER.PASTE_DEADLINE + 1)
            with self.fake_wl_paste(directory, "sys.stdout.write('USD')\n"):
                self.assertEqual(run(HELPER.cmd_paste_text, ["clipboard", "3"]), {"ok": True, "text": "USD"})
        for argv in ([], ["clipboard"], ["secondary", "3"], ["clipboard", "0"], ["clipboard", "-1"],
                     ["clipboard", "4097"], ["clipboard", "3", "x"]):
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_paste_text, argv)

    def test_paste_text_never_pastes_non_plain_types(self):
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"text/html\nimage/png\n", False, 0)) as bounded:
            self.assertEqual(run(HELPER.cmd_paste_text, ["clipboard", "512"]), {"ok": True, "text": ""})
        self.assertEqual(bounded.call_count, 1)

    def test_copy_text_sends_the_text_over_stdin_only(self):
        with mock.patch.object(HELPER.subprocess, "run") as copy:
            self.assertEqual(run(HELPER.cmd_copy_text, [], "pässword".encode()), {"ok": True, "copied": 9})
        self.assertEqual(copy.call_args.args[0], ["wl-copy"])
        self.assertEqual(copy.call_args.kwargs["input"], "pässword".encode())
        with mock.patch.object(HELPER.subprocess, "run") as copy:
            for argv, stdin in ((["text"], b"x"), ([], b"x" * (HELPER.COPY_TEXT_BYTES + 1))):
                with self.assertRaises(HELPER.Denied):
                    run(HELPER.cmd_copy_text, argv, stdin)
            copy.assert_not_called()

    def test_stdin_operands_reach_the_handler_unchanged(self):
        seen = []
        def main(argv, stdin):
            out = io.StringIO()
            with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin))), contextlib.redirect_stdout(out):
                HELPER.main(argv)
            return json.loads(out.getvalue().splitlines()[-1])
        with mock.patch.dict(HELPER.COMMANDS, {"probe": (lambda argv: seen.append(argv) or HELPER.emit({}), True)}):
            self.assertTrue(main(["--stdin-args", "probe"], b'["/home/me/pass word.txt", "x"]')["ok"])
            for argv, stdin in ((["--stdin-args", "probe"], b""), (["--stdin-args", "probe"], b"{}"),
                                (["--stdin-args", "probe"], b'["a", 1]'),
                                (["--stdin-args", "probe"], b"[" + b'"x",' * 5000 + b'"x"]'),
                                (["--stdin-args", "probe", "extra"], b'["a"]'),
                                (["--stdin-args", "missing"], b'["a"]')):
                self.assertFalse(main(argv, stdin)["ok"])
        self.assertEqual(seen, [["/home/me/pass word.txt", "x"]])

    def test_ai_takes_the_weather_location_from_stdin_only(self):
        with self.assertRaises(HELPER.Denied):
            run(HELPER.cmd_ai, ["codex", "", "", "true", "Tokyo", "true"], b'{"query": "weather"}')
        for stdin in (b"weather today", b'{"query": ""}', b'{"query": "x", "weatherLocation": 5}',
                      b'{"query": "x", "weatherLocation": "a\\nb"}', b'{"query": "x", "weatherLocation": " Tokyo"}'):
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_ai, ["codex", "", "", "true", "true"], stdin)

    def test_ai_answers_never_fetch_gallery_images(self):
        image = {"title": "Alpine", "description": "Calm", "credit": "Example",
                 "imageUrl": "https://example.org/a.jpg", "sourceUrl": "https://example.org/license"}
        answer = {"kind": "answer", "text": "Pictures.", "commands": [],
                  "artifacts": [{"type": "gallery", "title": "Mountains", "note": "Example images.", "images": [image]}]}
        def fake_run(command, size, deadline, prompt, **kwargs):
            kwargs["on_line"](json.dumps({"type": "result", "structured_output": answer}).encode())
            return b"", False, 0
        with mock.patch.object(HELPER.shutil, "which", return_value="/usr/bin/agent"), \
             mock.patch.object(HELPER, "run_bounded", side_effect=fake_run), \
             mock.patch.object(HELPER, "local_gallery") as fetch:
            reply = run(HELPER.cmd_ai, ["claude", "", "", "true"], b'{"query": "mountain wallpapers"}')
        fetch.assert_not_called()
        card = reply["result"]["artifacts"][0]
        self.assertEqual(card["images"][0]["imageUrl"], "https://example.org/a.jpg")
        self.assertEqual((card["images"][0]["id"], card["images"][0]["previewUrl"]), ("", ""))

    def test_gallery_preview_fetches_only_the_urls_on_stdin(self):
        def fake_gallery(card, deadline=None):
            for image in card["images"]:
                image.update({"id": "b" * 64, "previewUrl": "file:///cache/b.jpg", "error": ""})
            return card
        with mock.patch.object(HELPER, "local_gallery", side_effect=fake_gallery) as fetch:
            reply = run(HELPER.cmd_gallery_preview, [], b'{"imageUrls": ["https://example.org/a.jpg"]}')
        self.assertEqual(reply["images"], [{"id": "b" * 64, "previewUrl": "file:///cache/b.jpg", "error": ""}])
        self.assertEqual(fetch.call_count, 1)
        with mock.patch.object(HELPER, "local_gallery") as fetch:
            for argv, stdin in ((["https://example.org/a.jpg"], b'{"imageUrls": ["https://example.org/a.jpg"]}'),
                                ([], b'{"imageUrls": []}'), ([], b'{"imageUrls": [5]}'), ([], b"x"),
                                ([], json.dumps({"imageUrls": ["https://example.org/a.jpg"] * 9}).encode()),
                                ([], b'{"imageUrls": ["http://example.org/a.jpg"]}')):
                with self.assertRaises(HELPER.Denied):
                    run(HELPER.cmd_gallery_preview, argv, stdin)
            fetch.assert_not_called()

    def test_chord_and_event_stamps_reject_a_trailing_newline(self):
        with mock.patch.object(HELPER, "_hypr_dir") as writes:
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_write_binding(["SUPER + K\n"])
        writes.assert_not_called()
        with mock.patch.object(HELPER, "read_stdin") as body:
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_write_ics(["20261209T100000Z\n"])
        body.assert_not_called()

    def test_prefill_text_is_handed_over_in_a_private_file(self):
        with tempfile.TemporaryDirectory() as runtime, mock.patch.dict(os.environ, XDG_RUNTIME_DIR=runtime):
            os.chmod(runtime, 0o700)
            reply = run(HELPER.cmd_write_prefill, [], b"export TOKEN=secret")
            path = Path(reply["path"])
            self.assertEqual(path.parent, Path(runtime, "omarchy-spotlight"))
            self.assertNotIn("secret", path.name)
            self.assertEqual(path.read_bytes(), b"export TOKEN=secret")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            script = ROOT / "bin" / "spotlight-prefill.bash"
            shown = subprocess.run(["bash", "-c", 'source "$0" "$1" 2>/dev/null; printf %s "$SPOTLIGHT_PREFILL"',
                                    str(script), str(path)], env=dict(os.environ, HOME=runtime),
                                   capture_output=True, timeout=5)
            self.assertTrue(shown.stdout.endswith(b"export TOKEN=secret"))
            self.assertFalse(path.exists())
            outside = Path(runtime, "elsewhere")
            outside.write_text("not ours")
            shown = subprocess.run(["bash", "-c", 'source "$0" "$1" 2>/dev/null; printf %s "$SPOTLIGHT_PREFILL"',
                                    str(script), str(outside)], env=dict(os.environ, HOME=runtime),
                                   capture_output=True, timeout=5)
            self.assertNotIn(b"not ours", shown.stdout)
            self.assertTrue(outside.exists())
        with self.assertRaises(HELPER.Denied):
            run(HELPER.cmd_write_prefill, ["export TOKEN=secret"], b"")


@contextlib.contextmanager
def fake_home():
    old = os.environ.get("HOME")
    home = tempfile.mkdtemp()
    os.environ["HOME"] = home
    try:
        yield Path(home)
    finally:
        os.environ["HOME"] = old
        shutil.rmtree(home, ignore_errors=True)


def run(handler, argv=None, stdin=b""):
    buf = io.StringIO()
    with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin))):
        with contextlib.redirect_stdout(buf):
            handler(argv) if argv is not None else handler()
    return json.loads(buf.getvalue().splitlines()[-1])


def opencode_agents(web_search, extra_rules=()):
    """A `debug agents` reply that carries Spotlight's expected policy."""
    rules = [*HELPER.opencode_permissions(web_search), *extra_rules]
    return json.dumps([{
        "id": "spotlight", "mode": "primary", "steps": 8, "permissions": rules,
        "system": "Return only the requested JSON result. Do not use tools unless allowed.",
        "request": {"settings": {}, "headers": {}, "body": {}},
    }]).encode()


def opencode_preflight(argv, web_search, version=b"opencode v2.3.2\n", agents=None):
    """Handle the two preflight calls, or return None for the real run."""
    if argv[1:] == ["--version"]:
        return version, False, 0
    if argv[1:4] == ["debug", "agents", "--standalone"]:
        return (agents if agents is not None else opencode_agents(web_search)), False, 0
    return None


def read_until(proc, marker, timeout=5):
    data = b""
    fd = proc.stdout.fileno()
    end = time.monotonic() + timeout
    while marker not in data:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise AssertionError("timed out waiting for %r; got %r" % (marker, data))
        if select.select([fd], [], [], remaining)[0]:
            chunk = os.read(fd, 4096)
            if not chunk:
                raise AssertionError("output ended before %r; got %r" % (marker, data))
            data += chunk
    return data


PRINT_FIXTURE = (
    "SUPER + SPACE                       \u2192 Omarchy menu\n"
    "SUPER SHIFT CTRL + SPACE            \u2192 Theme menu\n"
    "CTRL + SPACE                        \u2192 Spotlight\n"
    "PRINT                               \u2192 Screenshot\n"
).encode("utf-8")
# What the compositor answers. It names three of PRINT_FIXTURE's four chords;
# PRINT is left to --print alone, standing in for the keycode-named binds
# Hyprland reports with an empty `key`.
BINDS_FIXTURE = json.dumps([
    {"modmask": 64, "key": "SPACE", "submap": "", "description": "Omarchy menu"},
    {"modmask": 69, "key": "SPACE", "submap": "", "description": "Theme menu"},
    {"modmask": 4, "key": "SPACE", "submap": "", "description": "Spotlight"},
    {"modmask": 64, "key": "", "submap": "", "description": "Switch to workspace 1"},
]).encode("utf-8")
TOGGLE = "omarchy-shell shell toggle io.github.maajix.spotlight '{}'"
LUA_FIXTURE = "\n".join([
    "-- my bindings",
    'o.bind("SUPER + B", "Browser", "omarchy-launch-browser")',
    "",
    "-- Spotlight",
    'o.bind("CTRL + SPACE", "Spotlight", "%s")' % TOGGLE,
    '-- o.bind("ALT + SPACE", "Spotlight", "%s")' % TOGGLE,
    'o.bind("SUPER + R", "Spotlight reminder", "omarchy-shell shell toggle io.github.maajix.spotlight \'{\\"query\\":\\"remind me \\"}\'")',
    "",
])
MANAGED = "\n".join([
    HELPER.MARK_START,
    'hl.unbind("SUPER + SPACE")',
    'o.bind("SUPER + SPACE", "Spotlight", "%s")' % TOGGLE,
    HELPER.MARK_END,
    "",
])
EXPECTED_AFTER_WRITE = LUA_FIXTURE.replace(
    'o.bind("CTRL + SPACE"', HELPER.DISABLED_PREFIX + 'o.bind("CTRL + SPACE"') + "\n" + MANAGED


class SettingsWriteTests(unittest.TestCase):
    def test_card_opacity_defaults_clamps_and_rejects_invalid_values(self):
        self.assertEqual(HELPER.normalize_settings({})["cardOpacity"], 0.60)
        for value, expected in ((-1, 0), (0, 0), (0.125, 0.125), (0.825, 0.825), (1, 1.0), (10**400, 1.0)):
            with self.subTest(value=value):
                self.assertEqual(HELPER.normalize_settings({"cardOpacity": value})["cardOpacity"], expected)
        for value in (None, True, False, "0.8", [], {}, float("inf"), float("nan")):
            with self.subTest(value=value):
                self.assertEqual(HELPER.normalize_settings({"cardOpacity": value})["cardOpacity"], 0.60)

    def test_card_opacity_persists_and_survives_unrelated_updates(self):
        with fake_home() as home:
            run(HELPER.cmd_write_settings, stdin=b'{"cardOpacity":0.12}')
            run(HELPER.cmd_write_settings, stdin=b'{"previewPane":false}')
            self.assertEqual(run(HELPER.cmd_read_settings)["settings"]["cardOpacity"], 0.12)
            run(HELPER.cmd_write_settings, stdin=b'{"cardOpacity":0}')
            self.assertEqual(run(HELPER.cmd_read_settings)["settings"]["cardOpacity"], 0)
            run(HELPER.cmd_write_settings, stdin=b'{"cardOpacity":1.2}')
            path = home / ".config" / "omarchy" / "spotlight.json"
            self.assertEqual(json.loads(path.read_text()), {"cardOpacity": 1.0, "previewPane": False})

    def test_positions_default_clamp_and_reject_invalid_types(self):
        for key in ("verticalPosition", "horizontalPosition"):
            self.assertEqual(HELPER.normalize_settings({})[key], 50)
            for value, expected in ((-10, 0), (0, 0), (25, 25), (50, 50), (100, 100), (110, 100)):
                with self.subTest(key=key, value=value):
                    self.assertEqual(HELPER.normalize_settings({key: value})[key], expected)
            for value in (None, True, False, "25", 25.5, [], {}, float("inf"), float("nan")):
                with self.subTest(key=key, value=value):
                    self.assertEqual(HELPER.normalize_settings({key: value})[key], 50)

    def test_positions_persist_and_survive_unrelated_updates(self):
        with fake_home() as home:
            reply = run(HELPER.cmd_write_settings, stdin=b'{"verticalPosition":25,"horizontalPosition":75}')
            self.assertEqual(reply["settings"]["verticalPosition"], 25)
            self.assertEqual(reply["settings"]["horizontalPosition"], 75)
            path = home / ".config" / "omarchy" / "spotlight.json"
            self.assertEqual(json.loads(path.read_text()), {"verticalPosition": 25, "horizontalPosition": 75})
            run(HELPER.cmd_write_settings, stdin=b'{"webSuggestions":true}')
            reply = run(HELPER.cmd_read_settings)
            self.assertEqual(reply["settings"]["verticalPosition"], 25)
            self.assertEqual(reply["settings"]["horizontalPosition"], 75)
            reply = run(HELPER.cmd_write_settings, stdin=b'{"horizontalPosition":-10}')
            self.assertEqual(reply["settings"]["verticalPosition"], 25)
            self.assertEqual(reply["settings"]["horizontalPosition"], 0)
            reply = run(HELPER.cmd_write_settings, stdin=b'{"verticalPosition":999,"horizontalPosition":999}')
            self.assertEqual(reply["settings"]["verticalPosition"], 100)
            self.assertEqual(reply["settings"]["horizontalPosition"], 100)
            self.assertEqual(json.loads(path.read_text())["verticalPosition"], 100)
            self.assertEqual(json.loads(path.read_text())["horizontalPosition"], 100)

    def test_weather_location_survives_unrelated_settings_updates(self):
        with fake_home():
            patch = {"artifactSettings": {"weather": {"defaultLocation": "Tokyo"}}}
            reply = run(HELPER.cmd_write_settings, stdin=json.dumps(patch).encode())
            self.assertEqual(reply["settings"]["artifactSettings"]["weather"]["defaultLocation"], "Tokyo")
            run(HELPER.cmd_write_settings, stdin=b'{"aiWebSearch":true}')
            reply = run(HELPER.cmd_read_settings)
            self.assertEqual(reply["settings"]["artifactSettings"]["weather"]["defaultLocation"], "Tokyo")

    def test_default_currency_is_optional_and_normalizes_code_spelling(self):
        self.assertEqual(HELPER.normalize_settings({})["defaultCurrency"], "")
        self.assertEqual(HELPER.normalize_settings({"defaultCurrency": " eur "})["defaultCurrency"], "EUR")
        for value in [None, True, 123, [], "€", "eu", "euros", "EUR/JPY"]:
            self.assertEqual(HELPER.normalize_settings({"defaultCurrency": value})["defaultCurrency"], "")

    def test_default_currency_survives_other_settings_updates_and_can_be_cleared(self):
        with fake_home():
            reply = run(HELPER.cmd_write_settings, stdin=b'{"defaultCurrency":"eur","currencyRates":false}')
            self.assertEqual(reply["settings"]["defaultCurrency"], "EUR")
            self.assertFalse(reply["settings"]["currencyRates"])
            run(HELPER.cmd_write_settings, stdin=b'{"webSuggestions":true}')
            reply = run(HELPER.cmd_read_settings)
            self.assertEqual(reply["settings"]["defaultCurrency"], "EUR")
            self.assertFalse(reply["settings"]["currencyRates"])
            reply = run(HELPER.cmd_write_settings, stdin=b'{"defaultCurrency":""}')
            self.assertEqual(reply["settings"]["defaultCurrency"], "")

    def test_setup_completed_defaults_false_and_clamps(self):
        self.assertFalse(HELPER.normalize_settings({})["setupCompleted"])
        self.assertFalse(HELPER.normalize_settings({"setupCompleted": "yes"})["setupCompleted"])
        self.assertTrue(HELPER.normalize_settings({"setupCompleted": True})["setupCompleted"])

    def test_write_settings_merges_and_keeps_unknown_keys(self):
        with fake_home() as home:
            cfg = home / ".config" / "omarchy"
            cfg.mkdir(parents=True)
            (cfg / "spotlight.json").write_text(
                '{"maxResults": 12, "customThing": [1, 2], "bogus": true}\n')
            reply = run(HELPER.cmd_write_settings,
                        stdin=b'{"setupCompleted": true, "maxResults": 999, "evil": 1}')
            self.assertTrue(reply["ok"])
            self.assertTrue(reply["settings"]["setupCompleted"])
            self.assertEqual(reply["settings"]["maxResults"], 50)
            on_disk = json.loads((cfg / "spotlight.json").read_text())
            self.assertEqual(on_disk["customThing"], [1, 2])
            self.assertNotIn("evil", on_disk)
            self.assertTrue(on_disk["setupCompleted"])
            self.assertEqual(stat.S_IMODE((cfg / "spotlight.json").stat().st_mode), 0o600)

    def test_write_settings_clamps_every_numeric_limit(self):
        with fake_home():
            reply = run(HELPER.cmd_write_settings,
                        stdin=b'{"maxResults": 1, "maxApps": 99, "maxSuggestions": -4}')
            self.assertEqual(reply["settings"]["maxResults"], 8)
            self.assertEqual(reply["settings"]["maxApps"], 24)
            self.assertEqual(reply["settings"]["maxSuggestions"], 0)

    def test_write_settings_creates_file(self):
        with fake_home() as home:
            reply = run(HELPER.cmd_write_settings, stdin=b'{"webSuggestions": true}')
            self.assertTrue(reply["settings"]["webSuggestions"])
            self.assertTrue((home / ".config" / "omarchy" / "spotlight.json").exists())

    def test_write_settings_only_persists_patched_keys(self):
        with fake_home() as home:
            run(HELPER.cmd_write_settings, stdin=b'{"setupCompleted": true}')
            path = home / ".config" / "omarchy" / "spotlight.json"
            self.assertEqual(json.loads(path.read_text()), {"setupCompleted": True})

    def test_write_settings_stays_readable_with_large_utf8_values(self):
        with fake_home() as home:
            cfg = home / ".config" / "omarchy"
            cfg.mkdir(parents=True)
            path = cfg / "spotlight.json"
            custom = "\u4e16" * 13000
            path.write_text(json.dumps({"custom": custom}, ensure_ascii=False))
            run(HELPER.cmd_write_settings, stdin=b'{"setupCompleted": true}')
            self.assertLessEqual(path.stat().st_size, HELPER.SETTINGS_BYTES)
            self.assertEqual(json.loads(path.read_text())["custom"], custom)
            self.assertTrue(run(HELPER.cmd_read_settings)["ok"])

    def test_write_settings_refuses_an_oversized_serialization(self):
        with fake_home() as home:
            cfg = home / ".config" / "omarchy"
            cfg.mkdir(parents=True)
            path = cfg / "spotlight.json"
            original = json.dumps({"custom": [0] * 15000}, separators=(",", ":"))
            path.write_text(original)
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_write_settings, stdin=b'{"setupCompleted": true}')
            self.assertEqual(path.read_text(), original)

    def test_write_settings_refuses_bad_input_and_corrupt_file(self):
        with fake_home() as home:
            cfg = home / ".config" / "omarchy"
            cfg.mkdir(parents=True)
            for raw in (b"[1]", b"nope", b""):
                with self.assertRaises(HELPER.Denied):
                    run(HELPER.cmd_write_settings, stdin=raw)
            (cfg / "spotlight.json").write_bytes(b"{broken")
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_write_settings, stdin=b'{"setupCompleted": true}')
            self.assertEqual((cfg / "spotlight.json").read_bytes(), b"{broken")

    def test_write_settings_reports_symlink_without_touching_target(self):
        with fake_home() as home:
            cfg = home / ".config" / "omarchy"
            cfg.mkdir(parents=True)
            target = cfg / "target.json"
            target.write_text('{"maxResults": 12}')
            (cfg / "spotlight.json").symlink_to(target)
            reply = run(HELPER.main, ["write-settings"], b'{"maxResults": 30}')
            self.assertEqual(reply, {"ok": False, "error": "spotlight.json is a symlink"})
            self.assertEqual(target.read_text(), '{"maxResults": 12}')

    def test_read_settings_treats_a_corrupt_file_as_set_up(self):
        with fake_home() as home:
            cfg = home / ".config" / "omarchy"
            cfg.mkdir(parents=True)
            (cfg / "spotlight.json").write_bytes(b"{broken")
            self.assertTrue(run(HELPER.cmd_read_settings)["settings"]["setupCompleted"])
            (cfg / "spotlight.json").unlink()
            self.assertFalse(run(HELPER.cmd_read_settings)["settings"]["setupCompleted"])

    def test_file_writers_finish_payloads_that_os_write_accepts_in_pieces(self):
        real_write = os.write
        payload = b"0123456789abcdef"
        with fake_home() as home, \
                mock.patch.object(HELPER.os, "write", side_effect=lambda fd, data: real_write(fd, bytes(data[:3]))):
            dirfd = HELPER.home_fd()
            try:
                HELPER.write_atomic(dirfd, "atomic", payload)
                self.assertTrue(HELPER.write_new(dirfd, "new", payload))
            finally:
                os.close(dirfd)
            reply = run(HELPER.cmd_write_ics, ["20261209T100000Z"], payload)
            self.assertEqual((home / "atomic").read_bytes(), payload)
            self.assertEqual((home / "new").read_bytes(), payload)
            self.assertEqual(Path(reply["path"]).read_bytes(), payload)


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.print_output = PRINT_FIXTURE
        self.print_truncated = False
        self.print_status = 0
        self.binds_output = BINDS_FIXTURE
        self.print_calls = []
        self.socket_calls = []
        real = HELPER.run_bounded
        real_request = HELPER._hypr_request

        def fake_request(payload):
            self.socket_calls.append(payload)
            return self.binds_output

        HELPER._hypr_request = fake_request
        self.addCleanup(setattr, HELPER, "_hypr_request", real_request)

        def fake_run(argv, cap, deadline, *rest, **kw):
            self.print_calls.append(argv)
            if argv[0] == "omarchy-menu-keybindings":
                if self.print_output is None:
                    raise HELPER.Denied("cannot run")
                if kw.get("want_status"):
                    return self.print_output, self.print_truncated, self.print_status
                return self.print_output, self.print_truncated
            return real(argv, cap, deadline, *rest, **kw)

        HELPER.run_bounded = fake_run
        self.addCleanup(setattr, HELPER, "run_bounded", real)

    @staticmethod
    def _hypr(home, text=LUA_FIXTURE):
        hypr = home / ".config" / "hypr"
        hypr.mkdir(parents=True, exist_ok=True)
        if text is not None:
            path = hypr / "bindings.lua"
            path.write_text(text)
            path.chmod(0o644)
        return hypr / "bindings.lua"

    def test_canon_chord(self):
        cases = {
            "SUPER SHIFT CTRL + SPACE": "SUPER + CTRL + SHIFT + SPACE",
            "ctrl+space": "CTRL + SPACE",
            "SHIFT + SUPER + K": "SUPER + SHIFT + K",
            "win + control + space": "SUPER + CTRL + SPACE",
            "mod4 mod1 + k": "SUPER + ALT + K",
            "PRINT": "PRINT",
            "SUPER + A + B": None,
            "SUPER": None,
            "": None,
        }
        for text, want in cases.items():
            self.assertEqual(HELPER._canon_chord(text), want, text)

    def test_read_binding_reports_current_and_bound(self):
        with fake_home() as home:
            self._hypr(home)
            reply = run(HELPER.cmd_read_binding)
            self.assertEqual(reply["current"], "CTRL + SPACE")
            self.assertIsNone(reply["previous"])
            self.assertFalse(reply["managed"])
            self.assertEqual(reply["bound"], {
                "SUPER + SPACE": "Omarchy menu",
                "SUPER + CTRL + SHIFT + SPACE": "Theme menu",
                "CTRL + SPACE": "Spotlight",
                "PRINT": "Screenshot",
            })

    def test_bound_chords_is_unknown_when_the_compositor_does_not_answer(self):
        # --print exits 0 with only its static entries when the dynamic query
        # fails, so the tour's chord read as free and was taken from whatever held
        # it. Asking the compositor makes that state unknown.
        self.binds_output = None
        self.print_output = PRINT_FIXTURE
        self.assertEqual(HELPER._bound_chords(), (None, []))

    def test_bound_chords_marks_the_modifiers_it_cannot_speak_for(self):
        # BINDS_FIXTURE holds one key-less record under SUPER, standing in
        # for the `SUPER + code:10` binds Hyprland 0.56 will not name. Its
        # chord is missing from the table and occupied all the same, so
        # SUPER stops being evidence of anything.
        bound, unknown = HELPER._bound_chords()
        self.assertEqual(unknown, ["SUPER"])
        self.assertEqual(bound, {
            "SUPER + SPACE": "Omarchy menu",
            "SUPER + CTRL + SHIFT + SPACE": "Theme menu",
            "CTRL + SPACE": "Spotlight",
            "PRINT": "Screenshot",
        })
        self.assertEqual(self.socket_calls, [b"j/binds"])
        self.assertFalse(HELPER._chord_is_known("SUPER + K", bound, unknown))
        self.assertFalse(HELPER._chord_is_known("SUPER + SPACE", bound, unknown))
        self.assertTrue(HELPER._chord_is_known("ALT + SPACE", bound, unknown))
        self.assertTrue(HELPER._chord_is_known("SUPER + ALT + K", bound, unknown))
        self.assertFalse(HELPER._chord_is_known("ALT + SPACE", None, []))

    def test_print_never_clears_a_modifier_the_socket_could_not_name(self):
        # --print naming one chord under SUPER is no evidence it named every
        # SUPER bind the socket could not, so the modifier stays unreliable
        # however rich --print looks.
        self.print_output = (
            "SUPER + 1 \u2192 Switch to workspace 1\n"
            "SUPER + 2 \u2192 Switch to workspace 2\n").encode("utf-8")
        bound, unknown = HELPER._bound_chords()
        self.assertIn("SUPER + 1", bound)
        self.assertEqual(unknown, ["SUPER"])
        # The one case that matters downstream: --print running and failing
        # cannot make a modifier look reliable either.
        for self.print_output in (None, b""):
            self.assertEqual(HELPER._bound_chords()[1], ["SUPER"])

    def test_bound_chords_keeps_modifiers_the_socket_named_in_full(self):
        self.binds_output = json.dumps([
            {"modmask": 64, "key": "B", "submap": "", "description": "Browser"},
        ]).encode("utf-8")
        self.print_output = None
        self.assertEqual(HELPER._bound_chords(), ({"SUPER + B": "Browser"}, []))

    def test_print_that_ran_and_failed_is_not_an_empty_table(self):
        # run_bounded reports stdout, not exit status, so a --print that
        # runs and dies writes nothing - the same bytes as one that ran and
        # found nothing. want_status is what tells them apart.
        self.print_status = 1
        self.print_output = b""
        self.assertIsNone(HELPER._print_chords())
        self.print_status = 0
        self.assertEqual(HELPER._print_chords(), {})

    def test_print_fills_empty_descriptions_without_replacing_compositor_labels(self):
        self.print_output = "ALT + SPACE \u2192 Menu label\n".encode("utf-8")
        for description, expected in (("", "Menu label"), (None, "Menu label"),
                                      ("Compositor label", "Compositor label")):
            self.binds_output = json.dumps([
                {"modmask": 8, "key": "SPACE", "submap": "", "description": description},
            ]).encode("utf-8")
            self.assertEqual(HELPER._bound_chords(), ({"ALT + SPACE": expected}, []))
        self.print_output = None
        self.binds_output = b'[{"modmask": 8, "key": "SPACE", "description": ""}]'
        self.assertEqual(HELPER._bound_chords(), ({"ALT + SPACE": ""}, []))

    def test_bound_chords_rejects_a_bind_table_it_cannot_trust(self):
        for raw in (b"", b"not json", b"[]", b"{}", b'["bind"]', b"[[]]",
                    b'[{"modmask": 4, "key": "SPACE"}, 7]', b"\xff\xfe"):
            self.binds_output = raw
            self.print_output = PRINT_FIXTURE
            self.assertEqual(HELPER._bound_chords(), (None, []), raw)

    def test_bound_chords_reads_modmask_and_skips_submaps(self):
        self.print_output = b""
        self.binds_output = json.dumps([
            {"modmask": 1 | 4 | 8 | 64, "key": "K", "submap": "", "description": "All mods"},
            {"modmask": 8, "key": "SPACE", "submap": "resize", "description": "In a submap",
             "submap_universal": "false"},
            {"modmask": 0, "key": "mouse:272", "submap": "", "description": "Mouse"},
            {"modmask": 4, "key": "SPACE", "submap": "", "description": None},
            # An unmapped bit (CapsLock) still names the chord: reporting a
            # free chord as taken costs a manual choice, dropping the record
            # would let an automatic write land on a live binding.
            {"modmask": 2 | 8, "key": "TAB", "submap": "", "description": "Caps"},
            {"modmask": 8, "key": "", "submap": "", "description": "no key"},
        ]).encode("utf-8")
        self.assertEqual(HELPER._bound_chords(), ({
            "SUPER + CTRL + ALT + SHIFT + K": "All mods",
            "MOUSE:272": "Mouse",
            "CTRL + SPACE": "",
            "ALT + TAB": "Caps",
        }, ["ALT"]))
        # A record whose modifiers are unreadable scopes to nothing, so it
        # takes the whole table down rather than one modifier set.
        for bad in ({"modmask": True}, {"modmask": "8"}, {"modmask": 8.0}, {}):
            self.binds_output = json.dumps([
                {"modmask": 4, "key": "SPACE", "submap": "", "description": "ok"},
                dict({"key": "", "submap": "", "description": "bad"}, **bad),
            ]).encode("utf-8")
            self.assertEqual(HELPER._bound_chords(), (None, []), bad)

    def test_a_universal_submap_bind_still_holds_the_chord(self):
        # The universal flag makes a submap bind fire everywhere, so it occupies
        # the chord in the default map. Hyprland writes the flag as the string
        # "true", so truthiness would read "false" as yes.
        self.print_output = b""
        for flag, occupied in (("true", True), (True, True), ("TRUE", True),
                               ("false", False), (False, False), ("", False),
                               (None, False), ("yes", False)):
            record = {"modmask": 8, "key": "SPACE", "submap": "resize",
                      "description": "Universal"}
            if flag is not None:
                record["submap_universal"] = flag
            self.binds_output = json.dumps([
                {"modmask": 64, "key": "B", "submap": "", "description": "Browser"},
                record,
            ]).encode("utf-8")
            bound, unknown = HELPER._bound_chords()
            self.assertEqual("ALT + SPACE" in bound, occupied, flag)
            self.assertEqual(unknown, [], flag)

    def test_a_universal_submap_bind_it_cannot_name_marks_its_modifiers(self):
        self.print_output = b""
        self.binds_output = json.dumps([
            {"modmask": 64, "key": "B", "submap": "", "description": "Browser"},
            {"modmask": 8, "key": "", "submap": "resize", "submap_universal": "true",
             "description": "Universal, unnameable"},
        ]).encode("utf-8")
        bound, unknown = HELPER._bound_chords()
        self.assertEqual(unknown, ["ALT"])
        self.assertFalse(HELPER._chord_is_known("ALT + SPACE", bound, unknown))

    def test_hypr_socket_path_refuses_a_signature_it_cannot_trust(self):
        env = {"XDG_RUNTIME_DIR": "/run/user/1000",
               "HYPRLAND_INSTANCE_SIGNATURE": "sig"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(HELPER._hypr_socket_path(),
                             "/run/user/1000/hypr/sig/.socket.sock")
        for bad in ({"HYPRLAND_INSTANCE_SIGNATURE": ""},
                    {"HYPRLAND_INSTANCE_SIGNATURE": ".."},
                    {"HYPRLAND_INSTANCE_SIGNATURE": "../../etc"},
                    {"HYPRLAND_INSTANCE_SIGNATURE": "a/b"},
                    {"XDG_RUNTIME_DIR": ""},
                    {"XDG_RUNTIME_DIR": "run/user/1000"}):
            with mock.patch.dict(os.environ, dict(env, **bad)):
                self.assertIsNone(HELPER._hypr_socket_path(), bad)

    def test_read_binding_tolerates_missing_dir_and_tool(self):
        self.print_output = None
        self.binds_output = None
        with fake_home():
            reply = run(HELPER.cmd_read_binding)
            self.assertEqual(reply, {"current": None, "previous": None,
                                     "managed": False, "bound": None,
                                     "unknownMods": [], "ok": True})

    def test_write_binding_validates_chord(self):
        with fake_home() as home:
            self._hypr(home)
            for argv in (["SPACE"], ["ALT+SPACE"], ["alt + space"], ["SHIFT + SUPER + A"],
                         ["SUPER + F13"], ["SUPER + SPACE; rm -rf"], [""],
                         ["ALT + SPACE", "x"], []):
                with self.assertRaises(HELPER.Denied, msg=repr(argv)):
                    run(HELPER.cmd_write_binding, argv)
            for chord in ("ALT + SPACE", "SUPER + SHIFT + K", "CTRL + ALT + F6",
                          "SUPER + 1", "SHIFT + PRINT"):
                self.assertEqual(run(HELPER.cmd_write_binding, [chord])["chord"], chord)

    def test_write_binding_exact_bytes_and_idempotent(self):
        with fake_home() as home:
            path = self._hypr(home)
            reply = run(HELPER.cmd_write_binding, ["SUPER + SPACE"])
            self.assertTrue(reply["unbound"])
            self.assertEqual(reply["path"], str(path))
            self.assertEqual(path.read_text(), EXPECTED_AFTER_WRITE)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            # Second run, even after hyprctl reload made the chord look free.
            self.print_output = PRINT_FIXTURE.replace(b"SUPER + SPACE   ", b"ALT + SPACE     ")
            run(HELPER.cmd_write_binding, ["SUPER + SPACE"])
            self.assertEqual(path.read_text(), EXPECTED_AFTER_WRITE)
            reply = run(HELPER.cmd_read_binding)
            self.assertEqual((reply["current"], reply["previous"], reply["managed"]),
                             ("SUPER + SPACE", "CTRL + SPACE", True))

    def test_write_binding_disables_a_whole_multiline_call_and_reverts_exactly(self):
        original = "\n".join([
            "-- no trailing newline",
            'o.bind("CTRL + SPACE", "Spotlight", "%s",' % TOGGLE,
            "  {})",
        ])
        with fake_home() as home:
            path = self._hypr(home, original)
            run(HELPER.cmd_write_binding, ["ALT + SPACE"])
            written = path.read_text()
            self.assertIn(HELPER.DISABLED_PREFIX + 'o.bind("CTRL + SPACE"', written)
            self.assertIn(HELPER.DISABLED_PREFIX + "  {})", written)
            self.assertEqual(run(HELPER.cmd_revert_binding)["restored"], "CTRL + SPACE")
            self.assertEqual(path.read_text(), original)

    def test_single_quoted_toggle_is_recognized(self):
        original = (
            "hl.unbind('CTRL + SPACE')\n"
            "o.bind('CTRL + SPACE', 'Spotlight', "
            "'omarchy-shell shell toggle io.github.maajix.spotlight')"
        )
        with fake_home() as home:
            path = self._hypr(home, original)
            run(HELPER.cmd_write_binding, ["ALT + SPACE"])
            self.assertIn(HELPER.DISABLED_PREFIX + "hl.unbind('CTRL + SPACE')",
                          path.read_text())
            self.assertEqual(run(HELPER.cmd_read_binding)["previous"], "CTRL + SPACE")
            run(HELPER.cmd_revert_binding)
            self.assertEqual(path.read_text(), original)

    def test_managed_markers_tolerate_whitespace_and_crlf(self):
        variants = {
            "spaces": lambda text: text.replace(HELPER.MARK_START, "  " + HELPER.MARK_START + " ")
                                         .replace(HELPER.MARK_END, "\t" + HELPER.MARK_END + "  "),
            "crlf": lambda text: text.replace("\n", "\r\n"),
        }
        for name, transform in variants.items():
            with self.subTest(name=name), fake_home() as home:
                path = self._hypr(home)
                run(HELPER.cmd_write_binding, ["SUPER + SPACE"])
                path.write_bytes(transform(path.read_text()).encode())
                run(HELPER.cmd_write_binding, ["ALT + SPACE"])
                written = path.read_text()
                self.assertNotIn('hl.unbind("SUPER + SPACE")', written)
                self.assertNotIn('o.bind("SUPER + SPACE", "Spotlight"', written)

    def test_write_binding_handles_an_empty_managed_block(self):
        with fake_home() as home:
            path = self._hypr(home, HELPER.MARK_START + "\n" + HELPER.MARK_END)
            run(HELPER.cmd_write_binding, ["ALT + SPACE"])
            self.assertIn('o.bind("ALT + SPACE", "Spotlight"', path.read_text())

    def test_unbind_only_when_someone_else_holds_the_chord(self):
        with fake_home() as home:
            self._hypr(home)
            self.assertFalse(run(HELPER.cmd_write_binding, ["CTRL + SPACE"])["unbound"])
        with fake_home() as home:
            self._hypr(home)
            self.assertFalse(run(HELPER.cmd_write_binding, ["ALT + SPACE"])["unbound"])
        with fake_home() as home:
            # After our own write + reload the chord shows up as Spotlight; still ours.
            self._hypr(home)
            run(HELPER.cmd_write_binding, ["ALT + SPACE"])
            self.print_output = PRINT_FIXTURE.replace(b"\nCTRL + SPACE", b"\nALT + SPACE ")
            self.assertFalse(run(HELPER.cmd_write_binding, ["ALT + SPACE"])["unbound"])

    def test_write_binding_unbinds_when_the_keybinding_list_is_unavailable(self):
        # Unavailable now means the compositor did not answer; --print going
        # missing only narrows a table the socket already returned.
        self.binds_output = None
        self.print_output = None
        with fake_home() as home:
            path = self._hypr(home)
            self.assertTrue(run(HELPER.cmd_write_binding, ["ALT + SPACE"])["unbound"])
            self.assertIn('hl.unbind("ALT + SPACE")', path.read_text())

    def test_write_binding_refuses_missing_dir_and_unclosed_block(self):
        with fake_home():
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_write_binding, ["ALT + SPACE"])
        with fake_home() as home:
            path = self._hypr(home, LUA_FIXTURE + HELPER.MARK_START + "\n")
            before = path.read_bytes()
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_write_binding, ["ALT + SPACE"])
            self.assertEqual(path.read_bytes(), before)

    def test_write_binding_creates_missing_file(self):
        with fake_home() as home:
            path = self._hypr(home, None)
            run(HELPER.cmd_write_binding, ["SUPER + SPACE"])
            self.assertEqual(path.read_text(), MANAGED)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)

    def test_revert_round_trips(self):
        with fake_home() as home:
            path = self._hypr(home)
            run(HELPER.cmd_write_binding, ["SUPER + SPACE"])
            reply = run(HELPER.cmd_revert_binding)
            self.assertEqual(reply["restored"], "CTRL + SPACE")
            self.assertEqual(path.read_text(), LUA_FIXTURE)
            reply = run(HELPER.cmd_read_binding)
            self.assertEqual((reply["current"], reply["previous"], reply["managed"]),
                             ("CTRL + SPACE", None, False))

    def test_revert_without_block_is_a_noop(self):
        with fake_home() as home:
            path = self._hypr(home)
            os.utime(path, (1000000, 1000000))
            self.assertIsNone(run(HELPER.cmd_revert_binding)["restored"])
            self.assertEqual(path.stat().st_mtime, 1000000)
        with fake_home() as home:
            self._hypr(home, None)
            self.assertIsNone(run(HELPER.cmd_revert_binding)["restored"])
        with fake_home():
            with self.assertRaises(HELPER.Denied):
                run(HELPER.cmd_revert_binding)


class PluginCommandsTests(unittest.TestCase):
    def test_list_projects_enabled_loader_kinds_and_bounds_untrusted_names(self):
        plugins = [
            {"id": "test.panel", "name": "Line1\nLine2\x7f\u202e" + "x" * 5000,
             "kinds": ["panel"], "enabled": True, "icon": "/etc/shadow"},
            {"id": "test.panel", "name": "Duplicate", "kinds": ["panel"], "enabled": True},
            {"id": "test.menu", "name": None, "kinds": ["menu", "bar-widget"], "enabled": True},
            {"id": "test.overlay", "name": "\n\t", "kinds": ["overlay"], "enabled": True},
            {"id": "test.bar", "kinds": ["bar-widget"], "enabled": True},
            {"id": "test.service", "kinds": ["service"], "enabled": True},
            {"id": "test.disabled", "kinds": ["panel"], "enabled": False},
            {"id": "test.truthy", "kinds": ["panel"], "enabled": "true"},
            {"id": "test.badkinds", "kinds": "panel", "enabled": True},
            {"id": "test.inject\n", "kinds": ["panel"], "enabled": True},
            {"id": "../path", "kinds": ["panel"], "enabled": True},
            None,
        ]
        raw = json.dumps(plugins).encode()
        config = b'{"plugins":[{"id":"test.menu"}]}'
        with mock.patch.object(HELPER, "run_bounded",
                               side_effect=[(raw, False, 0), (config, False, 0)]) as call:
            reply = run(HELPER.cmd_read_plugins)
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         [["omarchy-shell", "shell", "listPlugins"],
                          ["omarchy-shell", "shell", "listShellConfig"]])
        self.assertTrue(all(c.args[1:] == (HELPER.PLUGINS_BYTES, HELPER.PLUGINS_DEADLINE)
                            and c.kwargs == {"want_status": True}
                            for c in call.call_args_list))
        self.assertEqual([p["id"] for p in reply["plugins"]],
                         ["test.panel", "test.menu", "test.overlay"])
        self.assertTrue(reply["plugins"][0]["name"].startswith("Line1 Line2 "))
        self.assertLessEqual(len(reply["plugins"][0]["name"]), HELPER.PLUGIN_NAME_CHARS)
        self.assertEqual(reply["plugins"][1]["name"], "test.menu")
        self.assertEqual(reply["plugins"][2]["name"], "test.overlay")
        self.assertTrue(all(set(p) == {"id", "name"} for p in reply["plugins"]))

    def test_hybrid_panel_enablement_is_independent_of_bar_placement(self):
        plugins = [
            {"id": "test." + kind, "name": kind, "kinds": ["bar-widget", kind],
             "enabled": False} for kind in ("panel", "overlay", "menu")
        ] + [
            {"id": "test.mounted", "kinds": ["bar-widget", "panel"], "enabled": True},
            {"id": "omarchy.hybrid", "kinds": ["bar-widget", "menu"],
             "enabled": False, "firstParty": True},
            {"id": "test.off", "kinds": ["bar-widget", "panel"], "enabled": False},
            {"id": "test.disabled", "kinds": ["bar-widget", "panel"], "enabled": True},
            {"id": "omarchy.disabled", "kinds": ["bar-widget", "panel"],
             "enabled": False, "firstParty": True},
            {"id": "test.baroption", "kinds": ["bar", "bar-widget", "panel"],
             "enabled": False, "firstParty": True},
        ]
        config = {"plugins": [{"id": "test." + kind} for kind in ("panel", "overlay", "menu")]
                  + [{"id": "test.disabled"}],
                  "disabledPlugins": ["test.disabled", "omarchy.disabled"]}
        replies = [(json.dumps(value).encode(), False, 0) for value in (plugins, config)]
        with mock.patch.object(HELPER, "run_bounded", side_effect=replies) as call:
            reply = run(HELPER.cmd_read_plugins)
        self.assertEqual([p["id"] for p in reply["plugins"]],
                         ["test.panel", "test.overlay", "test.menu", "test.mounted", "omarchy.hybrid"])
        self.assertEqual(call.call_count, 2, "Read configuration once for all hybrids")
        for bad_config in [(b"not JSON", False, 0), (b"[]", False, 0),
                           (b"{}", True, 0), (b"{}", False, 1)]:
            with self.subTest(config=bad_config), mock.patch.object(
                    HELPER, "run_bounded", side_effect=[replies[0], bad_config]):
                self.assertFalse(run(HELPER.main, ["read-plugins"])["ok"])

    def test_list_count_cap_and_bad_replies(self):
        raw = json.dumps([{"id": "test.p%d" % i, "name": "😀" * 200,
                           "kinds": ["panel"], "enabled": True}
                          for i in range(HELPER.PLUGINS_COUNT + 1)]).encode()
        with mock.patch.object(HELPER, "run_bounded", return_value=(raw, False, 0)):
            reply = run(HELPER.cmd_read_plugins)
        self.assertEqual(len(reply["plugins"]), HELPER.PLUGINS_COUNT)
        self.assertLess(len(json.dumps(reply, ensure_ascii=False).encode("utf-16-le")) // 2,
                        524288)
        for result in [(b"not JSON", False, 0), (b"{}", False, 0),
                       (b"[]", True, 0), (b"[]", False, 1)]:
            with self.subTest(result=result), \
                    mock.patch.object(HELPER, "run_bounded", return_value=result):
                self.assertFalse(run(HELPER.main, ["read-plugins"])["ok"])

    def test_summon_requires_valid_id_and_exact_acknowledgement(self):
        with mock.patch.object(HELPER, "run_bounded", return_value=(b"ok\n", False, 0)) as call:
            self.assertEqual(run(HELPER.cmd_summon_plugin, ["test.panel"]),
                             {"opened": True, "ok": True})
        self.assertEqual(call.call_args.args[0],
                         ["omarchy-shell", "shell", "summon", "test.panel", "{}"])
        for args in [[], [""], ["--flag"], ["test.panel\n"], ["x" * 129],
                     ["$(touch /tmp/injected)"], ["test.panel", "extra"]]:
            with self.subTest(args=args), mock.patch.object(HELPER, "run_bounded") as call:
                self.assertFalse(run(HELPER.main, ["summon-plugin"] + args)["ok"])
                call.assert_not_called()
        for result in [(b"unknown\n", False, 0), (b"", False, 0),
                       (b"ok extra", False, 0), (b"ok", True, 0), (b"ok", False, 1)]:
            with self.subTest(result=result), \
                    mock.patch.object(HELPER, "run_bounded", return_value=result):
                self.assertFalse(run(HELPER.main, ["summon-plugin", "test.panel"])["ok"])

    def test_helper_cli_uses_real_subprocess_argv_and_rejects_oversized_output(self):
        with tempfile.TemporaryDirectory() as directory:
            shell = Path(directory) / "omarchy-shell"
            shell.write_text("#!/usr/bin/env python3\nimport json,sys\n"
                             "if sys.argv[1:] == ['shell','listPlugins']:\n"
                             " print(json.dumps([{'id':'test.panel','name':'Panel',"
                             "'kinds':['panel'],'enabled':True}]))\n"
                             "elif sys.argv[1:] == ['shell','summon','test.panel','{}']:\n"
                             " print('ok')\nelse:\n print('unknown')\n")
            shell.chmod(0o700)
            env = dict(os.environ, PATH=directory + os.pathsep + os.environ["PATH"])
            def cli(*args):
                result = subprocess.run([sys.executable, str(HELPER_PATH), *args],
                                        env=env, capture_output=True, timeout=8, check=True)
                self.assertEqual(result.stderr, b"")
                return json.loads(result.stdout)
            self.assertEqual(cli("read-plugins")["plugins"],
                             [{"id": "test.panel", "name": "Panel"}])
            self.assertTrue(cli("summon-plugin", "test.panel")["opened"])
            self.assertFalse(cli("summon-plugin", "missing.plugin")["ok"])
            shell.write_text("#!/usr/bin/env python3\nprint('x' * %d)\n" %
                             (HELPER.PLUGINS_BYTES + 1))
            self.assertFalse(cli("read-plugins")["ok"])


class MenuCommandsTests(unittest.TestCase):
    MENU_FIXTURE = {
        "root": {"label": "Go"},
        "learn": {"label": "Learn", "parent": "root"},
        "learn.safe": {
            "label": "Safe command",
            "parent": "learn",
            "aliases": ["safe", "fixture"],
            "action": "omarchy-safe --flag",
        },
        "learn.keybindings": {"label": "Keybindings", "action": "omarchy-menu-keybindings"},
        "trigger.toggle.screensaver": {"label": "Screensaver", "action": "omarchy-toggle-screensaver"},
        "setup.keybindings": {"label": "Keybindings", "action": "omarchy-edit-keybindings"},
        "install.example": {"label": "Install", "action": "omarchy-install-example"},
        "remove.example": {"label": "Remove", "action": "omarchy-remove-example"},
        "system.example": {"label": "System", "action": "omarchy-system-example"},
        "external": {"label": "External", "action": "systemctl reboot"},
    }

    def test_appearance_picker_routes_match_the_packaged_menu(self):
        for picker in ("theme", "background", "font"):
            legacy = "style." + picker
            current = "appearance." + picker
            for routes, expected in (([legacy], legacy), ([current], current),
                                     ([legacy, current], current)):
                menu = json.dumps({route: {"label": picker} for route in routes}).encode()
                with self.subTest(picker=picker, routes=routes), \
                        mock.patch.object(HELPER, "_menu_read_default", return_value=menu), \
                        mock.patch.object(HELPER, "run_bounded", return_value=(b"ok\n", False, 0)) as call:
                    reply = run(HELPER.main, ["open-appearance-menu", picker])
                    self.assertEqual(reply, {"ok": True, "opened": True})
                    self.assertEqual(call.call_args.args[0], ["omarchy", "menu", "summon", expected])

    def test_appearance_picker_refuses_invalid_requests_and_missing_routes(self):
        for args, menu, error in (
            (["setup"], b"{}", "invalid appearance picker"),
            (["font", "theme"], b"{}", "invalid appearance picker"),
            (["font"], b'{"appearance.theme":{"label":"Theme"}}', "appearance picker route unavailable"),
            (["font"], b"invalid JSON", "appearance picker route unavailable"),
        ):
            with self.subTest(args=args, menu=menu), \
                    mock.patch.object(HELPER, "_menu_read_default", return_value=menu), \
                    mock.patch.object(HELPER, "run_bounded") as call:
                reply = run(HELPER.main, ["open-appearance-menu", *args])
                self.assertEqual(reply, {"ok": False, "error": error})
                call.assert_not_called()

    def _menu(self, user=None, default=None, user_raw=None):
        default_raw = json.dumps({"items": self.MENU_FIXTURE if default is None else default}).encode()
        user_raw = json.dumps(user or {}).encode() if user_raw is None else user_raw
        with mock.patch.object(HELPER, "_menu_read_default", lambda: default_raw), \
                mock.patch.object(HELPER, "_menu_read_user", lambda: user_raw), \
                mock.patch.object(HELPER, "_MENU_PROBED", {}):
            return {row["id"]: row for row in run(HELPER.main, ["read-menu"])["items"]}

    def test_action_resolves_to_argv_for_plain_commands(self):
        self.assertEqual(
            HELPER._menu_resolve_argv("omarchy-launch-webapp 'https://example.com/'"),
            ["omarchy-launch-webapp", "https://example.com/"],
        )

    def test_action_expands_home_and_tilde_without_a_shell(self):
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = "/home/test-user"
        try:
            self.assertEqual(
                HELPER._menu_resolve_argv('omarchy-launch-config-editor "$HOME/.config/hypr/hyprland.lua"'),
                ["omarchy-launch-config-editor", "/home/test-user/.config/hypr/hyprland.lua"],
            )
            self.assertEqual(
                HELPER._menu_resolve_argv("omarchy-launch-config-editor ~/.XCompose"),
                ["omarchy-launch-config-editor", "/home/test-user/.XCompose"],
            )
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

    def test_action_needing_a_real_shell_is_rejected_not_reinterpreted(self):
        # Real entries from the shipped menu tree - each needs actual shell
        # semantics (||, &&, command substitution, if/then) that shlex does
        # not provide, so none of them may become an argv vector.
        for action in (
            "pkill hyprpicker || hyprpicker -a",
            'theme=$(omarchy-theme-switcher); [[ -n $theme ]] && omarchy-theme-set "$theme"',
            "omarchy-launch-config-editor ~/.config/hypr/hyprsunset.conf && omarchy-restart-hyprsunset",
            "if omarchy-cmd-present nvidia-smi; then ollama_pkg=ollama-cuda; fi",
        ):
            self.assertIsNone(HELPER._menu_resolve_argv(action), action)

    def test_action_with_an_unresolved_variable_is_rejected(self):
        # $HOME/~ are the only substitutions this ever performs; anything
        # else left in a token after that is a sign of an expansion this
        # does not understand, not something to pass through literally.
        self.assertIsNone(HELPER._menu_resolve_argv("omarchy-dns $CUSTOM_DNS"))

    def test_action_does_not_expand_a_variable_that_merely_starts_with_home(self):
        # $HOMEDIR is a different variable; a substring replace turned it into a
        # fabricated path.
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = "/home/test-user"
        try:
            self.assertIsNone(HELPER._menu_resolve_argv("omarchy-launch-config-editor $HOMEDIR/a"))
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

    def test_action_with_a_single_quoted_home_stays_literal_not_expanded(self):
        # Single quotes are literal in Bash: the argv holds the string "$HOME/a".
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = "/home/test-user"
        try:
            self.assertEqual(
                HELPER._menu_resolve_argv("omarchy-launch-config-editor '$HOME/a'"),
                ["omarchy-launch-config-editor", "$HOME/a"],
            )
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

    def test_action_with_a_quote_concatenation_trick_stays_literal(self):
        # Bash joins adjacent quoted and unquoted spans, so `'$'HOME/a` is the
        # literal "$HOME/a": only the `$` is quoted, and `HOME/a` has no `$` to
        # expand. No quote spans all of "$HOME", so checking for a quoted $HOME
        # substring misses this.
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = "/home/test-user"
        try:
            for action in (
                "omarchy-launch-config-editor '$'HOME/a",
                'omarchy-launch-config-editor "$"HOME/a',
            ):
                self.assertEqual(
                    HELPER._menu_resolve_argv(action),
                    ["omarchy-launch-config-editor", "$HOME/a"],
                    action,
                )
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

    def test_action_keeps_shell_metacharacters_literal_inside_quotes(self):
        # ?, &, *, {}, [] are literal inside quotes. A quoted URL query for
        # omarchy-launch-webapp is a common shape in the shipped tree.
        self.assertEqual(
            HELPER._menu_resolve_argv("omarchy-launch-webapp 'https://x.com/?a=1&b=2'"),
            ["omarchy-launch-webapp", "https://x.com/?a=1&b=2"],
        )
        self.assertEqual(
            HELPER._menu_resolve_argv("omarchy-foo 'file * name'"),
            ["omarchy-foo", "file * name"],
        )

    def test_action_tilde_expansion_respects_real_token_boundaries(self):
        # A ~ between two separately quoted tokens is unquoted; a regex looking for
        # a ~ anywhere between quotes treated it as quoted.
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = "/home/test-user"
        try:
            self.assertEqual(
                HELPER._menu_resolve_argv("omarchy-foo 'a' ~/x 'b'"),
                ["omarchy-foo", "a", "/home/test-user/x", "b"],
            )
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

    def test_action_rejects_redirection_background_and_glob_operators(self):
        # shlex tokenises these into valid-looking argv (">" and "&" as literal
        # tokens), so the reject set is what has to catch them.
        for action in (
            "omarchy-dns DHCP > /tmp/dns.log",
            "omarchy-dns DHCP 2> /tmp/dns.log",
            "omarchy-dns DHCP < /tmp/in",
            "omarchy-dns DHCP &",
            "omarchy-launch-webapp *.desktop",
            "omarchy-launch-webapp {a,b}",
            "omarchy-probe (a)",
            "omarchy-probe a)",
        ):
            self.assertIsNone(HELPER._menu_resolve_argv(action), action)

    def test_action_rejects_nonleading_unquoted_tilde(self):
        # Bash expands ~ after the `=`/`:` in assignment-shaped words, a grammar
        # the lexer does not implement. A quoted tilde stays literal.
        for action in (
            "omarchy-probe x=~/foo",
            "omarchy-probe x=a:~/foo",
            "omarchy-probe foo~bar",
        ):
            self.assertIsNone(HELPER._menu_resolve_argv(action), action)
        self.assertEqual(
            HELPER._menu_resolve_argv("omarchy-probe 'x=~/foo'"),
            ["omarchy-probe", "x=~/foo"],
        )

    def test_action_rejects_an_unquoted_newline_as_a_command_separator(self):
        # \n separates commands in Bash, not words: two lines are two commands,
        # never one command with an extra argument.
        self.assertIsNone(HELPER._menu_resolve_argv("omarchy-a\nomarchy-b"))

    def test_action_rejects_named_and_special_tilde_forms(self):
        # `~user`, `~+` ($PWD) and `~-` ($OLDPWD) name other paths; only `~` and
        # `~/...` are expanded.
        for action in ("omarchy-probe ~foo", "omarchy-probe ~foo/bar", "omarchy-probe ~+", "omarchy-probe ~-"):
            self.assertIsNone(HELPER._menu_resolve_argv(action), action)
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = "/home/test-user"
        try:
            self.assertEqual(HELPER._menu_resolve_argv("omarchy-probe ~"), ["omarchy-probe", "/home/test-user"])
            self.assertEqual(HELPER._menu_resolve_argv("omarchy-probe ~/x"), ["omarchy-probe", "/home/test-user/x"])
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

    def test_action_keeps_an_explicit_empty_quoted_argument(self):
        # '' and "" are real empty arguments; dropping one shifts every later
        # argument.
        self.assertEqual(HELPER._menu_resolve_argv("omarchy-probe '' tail"), ["omarchy-probe", "", "tail"])
        self.assertEqual(HELPER._menu_resolve_argv('omarchy-probe ""'), ["omarchy-probe", ""])

    def test_action_rejects_ansi_c_and_locale_quoting(self):
        # ANSI-C and locale quoting: $'abc' is the argument "abc", not "$"
        # followed by a quoted "abc".
        self.assertIsNone(HELPER._menu_resolve_argv("omarchy-probe $'abc'"))
        self.assertIsNone(HELPER._menu_resolve_argv('omarchy-probe $"abc"'))

    def test_action_keeps_carriage_return_vtab_formfeed_literal_in_a_word(self):
        # Bash's IFS is space, tab and newline: \r, \v and \f stay inside the word
        # although isspace() is true for them.
        self.assertEqual(HELPER._menu_resolve_argv("omarchy-probe a\rb"), ["omarchy-probe", "a\rb"])
        self.assertEqual(HELPER._menu_resolve_argv("omarchy-probe a\vb"), ["omarchy-probe", "a\vb"])
        self.assertEqual(HELPER._menu_resolve_argv("omarchy-probe a\fb"), ["omarchy-probe", "a\fb"])

    def test_systemctl_action_is_rejected_regardless_of_shape(self):
        # A bare systemctl call costs the marketplace listing its automatic
        # Verified status (see Commands.js), even as a clean two-token argv.
        self.assertIsNone(HELPER._menu_resolve_argv("systemctl suspend"))
        self.assertIsNone(HELPER._menu_resolve_argv("systemctl hibernate"))

    def test_action_is_capped_on_token_count_and_token_length(self):
        many_tokens = "omarchy-launch-webapp " + " ".join("a" for _ in range(HELPER.MENU_ARGV_TOKENS + 1))
        self.assertIsNone(HELPER._menu_resolve_argv(many_tokens))
        long_token = "omarchy-launch-webapp " + ("x" * (HELPER.MENU_ARGV_CHARS + 1))
        self.assertIsNone(HELPER._menu_resolve_argv(long_token))

    def test_when_with_no_condition_allows(self):
        self.assertTrue(HELPER._menu_when_allows(""))
        self.assertTrue(HELPER._menu_when_allows(None))

    def test_when_pkg_present_reads_the_cached_package_list(self):
        original = HELPER._INSTALLED_PACKAGES
        HELPER._INSTALLED_PACKAGES = frozenset({"git", "python"})
        try:
            self.assertTrue(HELPER._menu_when_allows("omarchy-pkg-present git"))
            self.assertFalse(HELPER._menu_when_allows("omarchy-pkg-present nonexistent-pkg"))
            self.assertFalse(HELPER._menu_when_allows("! omarchy-pkg-present git"))
            self.assertTrue(HELPER._menu_when_allows("! omarchy-pkg-present nonexistent-pkg"))
        finally:
            HELPER._INSTALLED_PACKAGES = original

    def test_when_pkg_present_shows_rather_than_hides_on_a_truncated_listing(self):
        # None means truncated, unlike the "unread" sentinel. A truncated listing
        # must not read as absent for a plain check nor as present for a negated
        # one; both show the row.
        original = HELPER._INSTALLED_PACKAGES
        HELPER._INSTALLED_PACKAGES = None
        try:
            self.assertTrue(HELPER._menu_when_allows("omarchy-pkg-present git"))
            self.assertTrue(HELPER._menu_when_allows("! omarchy-pkg-present git"))
        finally:
            HELPER._INSTALLED_PACKAGES = original

    def test_when_cmd_present_checks_path(self):
        self.assertTrue(HELPER._menu_when_allows("omarchy-cmd-present sh"))
        self.assertFalse(HELPER._menu_when_allows("omarchy-cmd-present definitely-not-a-real-command-xyz"))
        self.assertTrue(HELPER._menu_when_allows("! omarchy-cmd-present definitely-not-a-real-command-xyz"))

    def test_when_path_exists_checks_dir_and_file(self):
        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "marker"
            file_path.write_text("x")
            self.assertTrue(HELPER._menu_when_allows("[[ -d %s ]]" % directory))
            self.assertFalse(HELPER._menu_when_allows("[[ ! -d %s ]]" % directory))
            self.assertTrue(HELPER._menu_when_allows("[[ -f %s ]]" % file_path))
            self.assertFalse(HELPER._menu_when_allows("[[ -f %s/missing ]]" % directory))

    def test_when_path_respects_quote_type_for_home_and_tilde_expansion(self):
        # $HOME expands unquoted or in double quotes, ~ only unquoted. Directories
        # literally named "$HOME" or "~" do not exist, so a wrong expansion to the
        # real home would flip both results.
        self.assertFalse(HELPER._menu_when_allows("[[ -d '$HOME' ]]"))
        self.assertTrue(HELPER._menu_when_allows("[[ ! -d '$HOME' ]]"))
        self.assertFalse(HELPER._menu_when_allows('[[ -d "~" ]]'))
        self.assertTrue(HELPER._menu_when_allows('[[ ! -d "~" ]]'))
        # Unquoted and double-quoted $HOME still expand correctly.
        home = os.environ.get("HOME", "")
        if home:
            self.assertTrue(HELPER._menu_when_allows("[[ -d %s ]]" % home))
            self.assertTrue(HELPER._menu_when_allows('[[ -d "$HOME" ]]'))

    def test_when_path_exists_handles_quoted_paths_with_spaces(self):
        # Quotes delimit the path; capturing them made `[[ -d "/" ]]` false.
        self.assertTrue(HELPER._menu_when_allows('[[ -d "/" ]]'))
        self.assertTrue(HELPER._menu_when_allows("[[ -d '/' ]]"))
        with tempfile.TemporaryDirectory() as directory:
            spaced = Path(directory) / "Xbox Cloud Gaming"
            spaced.mkdir()
            self.assertTrue(HELPER._menu_when_allows('[[ -d "%s" ]]' % spaced))
            self.assertFalse(HELPER._menu_when_allows('[[ -d "%s missing" ]]' % spaced))

    def test_when_unrecognised_condition_shows_rather_than_hides(self):
        # A false negative (a row silently disappears) is worse in a launcher
        # than a false positive, so anything this cannot answer stays visible,
        # and nothing outside the list of probes is ever started.
        with mock.patch.object(HELPER, "run_bounded") as call:
            for condition in (
                "(( $(omarchy-kernel list | wc -l) > 1 ))",
                "find -H /tmp -name .git | grep -q .",
                "grep -qE 'x' $HOME/*.desktop",
                "touch /tmp/evil",
                "omarchy-bar position top",
                "omarchy-default-browser firefox",
                "[[ $(rm -rf /tmp/x) == y ]]",
                "[[ $(omarchy-bar position; id) == top ]]",
                "omarchy-hw-x86 --set",
                "omarchy-hw-mt7925-bluetooth-shutdown",
                "omarchy-hw-recover-internal-monitor",
                "omarchy-hw-wait-camera-access",
                "omarchy-hw-from-a-later-omarchy",
                "grep -q -f /etc/passwd",
                "[[ a == b && c == d || e == f ]]",
                "[[ -d / && -d /nope || -d / ]]",
                "x" * 3000,
            ):
                self.assertIsNone(HELPER._menu_holds(condition), condition)
                self.assertTrue(HELPER._menu_when_allows(condition), condition)
            call.assert_not_called()

    def test_conditions_follow_bash_order_and_ask_each_probe_once(self):
        answers = {"omarchy-hw-x86": (b"", False, 0), "omarchy-region-cn": (b"", False, 1),
                   "omarchy-bar position": (b"top\n", False, 0), "omarchy-region": (b"", True, None),
                   "omarchy-toggle-nightlight --status": (b'{"enabled":true}\n', False, 0),
                   "grep -q needle /etc/hay": (b"", False, 0)}
        asked = []

        def probe(argv, *_, **__):
            asked.append(" ".join(argv))
            return answers[asked[-1]]
        with mock.patch.object(HELPER, "run_bounded", side_effect=probe), \
                mock.patch.object(HELPER, "_MENU_PROBED", {}), \
                mock.patch.object(HELPER, "_INSTALLED_PACKAGES", frozenset({"a", "b"})):
            for condition, expected in (
                ("omarchy-hw-x86 && ! omarchy-region-cn", True),
                ("omarchy-region-cn && omarchy-snapshot list", False),
                ("omarchy-hw-x86 || omarchy-snapshot list", True),
                ("omarchy-region-cn || omarchy-hw-x86 && omarchy-region-cn", False),
                ("omarchy-pkg-present a b && { ! omarchy-hw-x86 || omarchy-pkg-present c; }", False),
                ("omarchy-pkg-present a >/dev/null 2>/dev/null", True),
                ("omarchy-pkg-present", False),
                ('[[ $(omarchy-bar position) != "left" && $(omarchy-bar position) != "right" ]]', True),
                ('[[ "$(omarchy-bar position)" == "left" ]] || omarchy-region-cn', False),
                ("[[ -n $(omarchy-bar position) ]]", True),
                ("[[ -z $(omarchy-bar position) ]]", False),
                ("[[ $(omarchy-toggle-nightlight --status) == *'\"enabled\":true'* ]]", True),
                ("grep -q 'needle' /etc/hay", True),
                # An answer cut short is unknown, which a decisive side still settles.
                ("omarchy-region", None),
                ("omarchy-region && omarchy-region-cn", False),
                ("omarchy-region && omarchy-hw-x86", None),
                ("omarchy-region || omarchy-hw-x86", True),
            ):
                self.assertIs(HELPER._menu_holds(condition), expected, condition)
        self.assertEqual(sorted(asked), sorted(answers))

    def test_probes_stop_at_their_shared_deadline(self):
        with mock.patch.object(HELPER, "MENU_CONDITIONS_DEADLINE", -1), \
                mock.patch.object(HELPER, "_MENU_PROBED", {}), \
                mock.patch.object(HELPER, "run_bounded") as call:
            self.assertIsNone(HELPER._menu_holds("omarchy-hw-x86"))
            call.assert_not_called()

    def test_merge_overrides_fields_not_whole_entries(self):
        default_items = {"personal": {"label": "Personal", "icon": "A", "action": "omarchy-x"}}
        user_items = {"personal": {"label": "Mine"}}
        merged, order = HELPER._menu_merge(default_items, user_items)
        self.assertEqual(order, ["personal"])
        self.assertEqual(merged["personal"]["label"], "Mine")
        self.assertEqual(merged["personal"]["icon"], "A")
        self.assertEqual(merged["personal"]["action"], "omarchy-x")

    def test_merge_does_not_leave_a_stale_action_when_an_extension_turns_it_into_a_link(self):
        # Merging raw dicts, instead of normalizing each source first as
        # MenuModel.js does, kept the default action alive under the extension's
        # link label, where the real menu runs nothing.
        default_items = HELPER._menu_parse_items(
            json.dumps({"custom": {"label": "Original", "action": "omarchy-x"}}).encode()
        )
        user_items = HELPER._menu_parse_items(
            json.dumps({"custom": {"label": "Submenu", "target": "style"}}).encode()
        )
        merged, order = HELPER._menu_merge(default_items, user_items)
        self.assertEqual(merged["custom"]["kind"], "link")
        self.assertEqual(merged["custom"]["action"], "")
        self.assertEqual(merged["custom"]["target"], "style")

    def test_submenus_that_link_back_to_each_other_finish(self):
        loop = {"x": {"label": "X"}, "y": {"label": "Y"}}
        for index in range(4):
            loop["x.%d" % index] = {"label": "To Y", "target": "y"}
            loop["y.%d" % index] = {"label": "To X", "target": "x"}
        started = time.monotonic()
        # Nothing in the loop ever runs anything, so none of it shows.
        self.assertEqual(self._menu(default=loop), {})
        loop["y.run"] = {"label": "Run", "action": "omarchy-x"}
        self.assertEqual(set(self._menu(default=loop)), set(loop))
        loop["y.run"]["when"] = "[[ -d /nope ]]"
        self.assertEqual(self._menu(default=loop), {})
        self.assertLess(time.monotonic() - started, 1)

    def test_breadcrumb_walks_labelled_ancestors_and_tolerates_cycles(self):
        merged = {
            "a": {"label": "Top", "parent": "root"},
            "a.b": {"label": "Mid", "parent": "a"},
            "a.b.c": {"label": "Leaf", "parent": "a.b"},
        }
        self.assertEqual(HELPER._menu_breadcrumb("a.b.c", merged), "Top › Mid")

        cyclic = {
            "x": {"label": "X", "parent": "y"},
            "y": {"label": "Y", "parent": "x"},
        }
        # Must terminate rather than loop forever; the exact crumb does not
        # matter as much as returning at all.
        HELPER._menu_breadcrumb("x", cyclic)

    def test_breadcrumb_clamps_each_ancestor_label(self):
        merged = {
            "a": {"label": "x" * (HELPER.MENU_BREADCRUMB_LABEL_CHARS + 50), "parent": "root"},
            "a.b": {"label": "Leaf", "parent": "a"},
        }
        crumb = HELPER._menu_breadcrumb("a.b", merged)
        self.assertLessEqual(len(crumb), HELPER.MENU_BREADCRUMB_LABEL_CHARS + 3)

    def test_every_leaf_is_listed_and_only_omarchy_commands_run_directly(self):
        rows = self._menu(default={
            **self.MENU_FIXTURE,
            "install.package": {"label": "Package", "action": "xdg-terminal-exec --app-id=x omarchy-pkg-install"},
            "pick": {"label": "Pick", "action": "pkill a || b -a"},
            "fonts": {"label": "Fonts", "provider": "fonts"},
            "apps": {"label": "Apps", "provider": "apps", "action": "omarchy-shell omarchy.dock apps"},
        })
        self.assertEqual(rows["learn.safe"]["argv"], ["omarchy-safe", "--flag"])
        self.assertEqual(rows["install.example"]["argv"], ["omarchy-install-example"])
        for item_id in ("external", "install.package", "pick", "fonts"):
            self.assertEqual(rows[item_id]["route"], item_id)
        # The row has no argv, so this is what tells whether it needs confirming.
        self.assertEqual(rows["pick"]["action"], "pkill a || b -a")
        self.assertIs(rows["apps"]["apps"], True)
        self.assertNotIn("root", rows)
        for row in rows.values():
            self.assertEqual(sum(key in row for key in ("argv", "route", "menu", "apps")), 1, row)
            self.assertTrue("argv" not in row or row["argv"][0].startswith("omarchy-"), row)

    def test_menu_rows_carry_state_titles_and_extensions(self):
        with mock.patch.object(HELPER, "_INSTALLED_PACKAGES", frozenset({"here"})):
            rows = self._menu(default={
                "install": {"label": "Install"},
                "install.browser": {"label": "Browser", "title": "Install a browser"},
                "install.browser.here": {"label": "Here", "disabled": "omarchy-pkg-present here", "action": "omarchy-x"},
                "install.browser.gone": {"label": "Gone", "disabled": "omarchy-pkg-present gone", "action": "omarchy-x"},
                "install.browser.odd": {"label": "Odd", "disabled": "mystery", "checked": "mystery", "action": "omarchy-x"},
                "remove": {"label": "Remove"},
                "remove.gone": {"label": "Gone", "when": "omarchy-pkg-present gone", "action": "omarchy-x"},
            }, user={
                "install.browser.gone": {"label": "Mine", "action": "omarchy-y", "iconFont": "omarchy",
                                         "checked": "omarchy-pkg-present here"},
                "personal": {"label": "Personal"},
                "personal.notes": {"label": "Notes", "action": "uwsm-app -- nautilus ~/Documents"},
                "personal.installs": {"label": "Installs", "target": "install.browser"},
            })
        self.assertEqual(rows["install.browser"]["heading"], "Install a browser")
        self.assertIs(rows["install.browser.here"]["disabled"], True)
        self.assertNotIn("disabled", rows["install.browser.odd"])
        self.assertNotIn("checked", rows["install.browser.odd"])
        mine = rows["install.browser.gone"]
        self.assertEqual((mine["title"], mine["argv"], mine["iconFont"], mine["checked"]),
                         ("Mine", ["omarchy-y"], "omarchy", True))
        # A submenu with nothing left in it goes with its last row.
        self.assertNotIn("remove.gone", rows)
        self.assertNotIn("remove", rows)
        self.assertEqual(rows["personal.notes"]["route"], "personal.notes")
        self.assertEqual(rows["personal.installs"]["menu"], "install.browser")

    def test_a_route_the_omarchy_menu_cannot_resolve_falls_back_to_its_submenu(self):
        merged = {"a": {"parent": "root"}, "a.B_c": {"parent": "a"}, "Up": {"parent": "root"},
                  "menu": {"parent": "root"}}
        self.assertEqual(HELPER._menu_route("a", merged), "a")
        self.assertEqual(HELPER._menu_route("a.B_c", merged), "a")
        self.assertEqual(HELPER._menu_route("Up", merged), "root")
        self.assertEqual(HELPER._menu_route("menu", merged), "root")

    def test_open_menu_route_summons_known_entries_only(self):
        default_raw = json.dumps(self.MENU_FIXTURE).encode()
        for args, answer, summoned, error in (
            (["external"], b"ok\n", True, None),
            (["root"], b"ok\n", True, None),
            (["external"], b"unknown\n", True, "the Omarchy menu could not be opened"),
            (["nowhere"], b"ok\n", False, "no such Omarchy menu entry"),
            (["--help"], b"ok\n", False, "no such Omarchy menu entry"),
            (["external", "learn"], b"ok\n", False, "no such Omarchy menu entry"),
            ([], b"ok\n", False, "no such Omarchy menu entry"),
        ):
            with self.subTest(args=args, answer=answer), \
                    mock.patch.object(HELPER, "_menu_read_default", return_value=default_raw), \
                    mock.patch.object(HELPER, "_menu_read_user", return_value=None), \
                    mock.patch.object(HELPER, "run_bounded", return_value=(answer, False, 0)) as call:
                reply = run(HELPER.main, ["open-menu-route", *args])
                self.assertEqual(reply, {"ok": False, "error": error} if error else {"ok": True, "opened": True})
                if summoned:
                    self.assertEqual(call.call_args.args[0], ["omarchy", "menu", "summon", args[0]])
                else:
                    call.assert_not_called()

    def test_entries_that_collide_with_commands_js_stay_out_of_ordinary_search(self):
        rows = self._menu()
        self.assertEqual({row["title"] for row in rows.values() if row.get("unlisted")},
                         {"Keybindings", "Screensaver"})

    def test_menu_stops_before_exceeding_the_json_budget(self):
        # Row count and label clamps do not bound the serialized payload. The
        # budget is shrunk so the assertion does not depend on today's field
        # limits.
        tree = {"c%d" % i: {"label": "Leaf number %d" % i, "action": "omarchy-x"} for i in range(60)}
        with mock.patch.object(HELPER, "MENU_JSON_BUDGET_CHARS", 1000):
            rows = list(self._menu(default=tree).values())
        self.assertTrue(0 < len(rows) < 60)
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))), 1200)
        # One entry over the whole budget must not empty the menu.
        with mock.patch.object(HELPER, "MENU_JSON_BUDGET_CHARS", 1):
            self.assertEqual(len(self._menu(default=tree)), 1)

    def test_menu_survives_a_malformed_user_extension(self):
        self.assertIn("learn.safe", self._menu(user_raw=b"{ not json at all"))

    @unittest.skipUnless(
        Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"), *HELPER.MENU_PARTS, HELPER.MENU_NAME).is_file(),
        "installed Omarchy menu is unavailable",
    )
    def test_installed_menu_is_complete_and_keeps_its_invariants(self):
        # Optional integration coverage for Omarchy hosts. Read the fixture
        # directly here so filesystem sandbox UID remapping does not turn a
        # parser/projection test into an ownership-policy test; read_file's
        # ownership checks have their own focused coverage above.
        menu_path = Path(
            os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"),
            *HELPER.MENU_PARTS,
            HELPER.MENU_NAME,
        )
        default = HELPER._menu_parse_items(menu_path.read_bytes())
        # Every condition unknown: the whole tree shows, whatever this machine has.
        with mock.patch.object(HELPER, "_menu_holds", return_value=None):
            rows = self._menu(default=default)
        self.assertEqual(set(rows), set(default))
        for item_id, row in rows.items():
            self.assertTrue("argv" not in row or row["argv"][0].startswith("omarchy-"), row)
            if "route" in row:
                self.assertEqual(row["route"], item_id)


@unittest.skipUnless(shutil.which("bash"), "bash not available")
class TokenizeVsBashTests(unittest.TestCase):
    """A differential check against real Bash, not exhaustive.

    Each action runs under `bash -c` with PATH limited to shims that only
    record their argv. If Bash runs a shim exactly once, _menu_resolve_argv
    must return that argv; zero runs (a syntax error) or several (a newline
    splitting the action) require None, because only one simple command is
    ever accepted.
    """

    SHIM_NAMES = ("omarchy-probe", "omarchy-a", "omarchy-b")

    @classmethod
    def setUpClass(cls):
        cls.bash_path = shutil.which("bash")
        cls.shimdir = tempfile.mkdtemp(prefix="menu-tokenize-shim-")
        shim_src = (
            "#!" + sys.executable + "\n"
            "import json, os, sys\n"
            "with open(os.environ['MENU_TOKENIZE_LOG'], 'a') as f:\n"
            "    f.write(json.dumps([os.path.basename(sys.argv[0])] + sys.argv[1:]) + '\\n')\n"
        )
        for name in cls.SHIM_NAMES:
            path = Path(cls.shimdir) / name
            path.write_text(shim_src)
            path.chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.shimdir, ignore_errors=True)

    def _bash_invocations(self, action):
        with tempfile.NamedTemporaryFile(prefix="menu-tokenize-log-", suffix=".jsonl", delete=False) as f:
            logfile = f.name
        try:
            # A scratch cwd: rejected cases such as "a > b" really create "b" when
            # Bash runs them.
            with tempfile.TemporaryDirectory(prefix="menu-tokenize-cwd-") as cwd:
                env = {
                    "PATH": self.shimdir,
                    "HOME": os.environ.get("HOME", "/root"),
                    "MENU_TOKENIZE_LOG": logfile,
                }
                subprocess.run(
                    [self.bash_path, "-c", action],
                    env=env, cwd=cwd, timeout=5,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            lines = Path(logfile).read_text().splitlines()
            return [json.loads(line) for line in lines]
        finally:
            os.unlink(logfile)

    def _assert_agrees_with_bash(self, action):
        # Only accepting an action and resolving it differently from Bash is a
        # bug. None is never checked against Bash: rejecting is deliberately
        # conservative for constructs Bash would run (~user, for instance).
        invocations = self._bash_invocations(action)
        got = HELPER._menu_resolve_argv(action)
        if got is None:
            return
        self.assertEqual(len(invocations), 1, (action, got, invocations))
        self.assertEqual(got, invocations[0], action)

    def test_agrees_with_bash_across_the_corpus(self):
        cases = [
            "omarchy-probe a b c",
            "omarchy-probe 'a b' c",
            'omarchy-probe "a b" c',
            "omarchy-probe a'b'c",
            "omarchy-probe ~/x",
            "omarchy-probe ~",
            "omarchy-probe ~/",
            "omarchy-probe ~foo",
            "omarchy-probe ~foo/bar",
            "omarchy-probe ~+",
            "omarchy-probe ~-",
            "omarchy-probe '' tail",
            'omarchy-probe ""',
            "omarchy-probe '$'HOME/a",
            'omarchy-probe "$"HOME/a',
            'omarchy-probe "$HOME"x',
            "omarchy-probe 'https://x.com/?a=1&b=2'",
            "omarchy-probe 'file * name'",
            "omarchy-probe a\tb",
            "omarchy-probe a\rb",
            "omarchy-probe a\vb",
            "omarchy-probe a\fb",
            "omarchy-probe $'abc'",
            'omarchy-probe $"abc"',
            "omarchy-probe a$'b'",
            "omarchy-probe $CUSTOM_DNS",
            "omarchy-probe $HOMEDIR/a",
            "omarchy-probe a > b",
            "omarchy-probe a < b",
            # Not "a & b": bash -c does not wait for background jobs, so the shim's
            # write races bash's exit. The unit tests above pin that rejection.
            "omarchy-probe a && b",
            "omarchy-probe a || b",
            "omarchy-probe a; b",
            "omarchy-probe *.desktop",
            "omarchy-probe {a,b}",
            "omarchy-probe (a)",
            "omarchy-probe a)",
            "omarchy-probe x=~/foo",
            "omarchy-probe x=a:~/foo",
            "omarchy-a\nomarchy-b",
            "if omarchy-probe x; then omarchy-a; fi",
            "omarchy-probe $(omarchy-a)",
            "omarchy-probe `omarchy-a`",
        ]
        for action in cases:
            self._assert_agrees_with_bash(action)


class ToggleStatesTests(unittest.TestCase):
    def _states(self):
        """Flag files only: the command probes get their own tests."""
        with mock.patch.dict(HELPER.TOGGLE_PROBES, {}, clear=True):
            reply = run(HELPER.cmd_toggle_states)
        self.assertTrue(reply["ok"])
        return reply["states"]

    def test_flag_files_report_their_documented_sense(self):
        with fake_home() as home:
            for name, (rel, present_is_on) in HELPER.TOGGLE_FLAGS.items():
                flag = home / rel
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.write_text("")
                self.assertEqual(self._states()[name], present_is_on, name)
                flag.unlink()
                self.assertEqual(self._states()[name], not present_is_on, name)

    def test_a_probe_that_cannot_run_is_omitted_rather_than_reported_off(self):
        with fake_home():
            with mock.patch.dict(HELPER.TOGGLE_PROBES, {
                "missing": HELPER._cmd_probe(["spotlight-no-such-binary"], lambda t: True),
                "unreadable": HELPER._cmd_probe(["printf", "something else entirely"],
                                                lambda t: HELPER._tri(t, "yes", "no")),
            }, clear=True):
                reply = run(HELPER.cmd_toggle_states)
        self.assertTrue(reply["ok"])
        self.assertNotIn("missing", reply["states"])
        self.assertNotIn("unreadable", reply["states"])

    def test_probe_output_maps_to_three_answers_never_to_a_guess(self):
        self.assertTrue(HELPER._probe_bluetooth("bluetooth unblocked\nwlan blocked\n"))
        self.assertFalse(HELPER._probe_bluetooth("bluetooth blocked\nwlan unblocked\n"))
        self.assertIsNone(HELPER._probe_bluetooth("wlan unblocked\n"))

        self.assertTrue(HELPER._probe_mic("Volume: 0.40"))
        self.assertFalse(HELPER._probe_mic("Volume: 0.40 [MUTED]"))
        self.assertIsNone(HELPER._probe_mic(""))

        # Opaque forced on is transparency off, and getprop answers a miss in
        # prose rather than JSON.
        self.assertFalse(HELPER._probe_opaque('{"opaque": true}'))
        self.assertTrue(HELPER._probe_opaque('{"opaque": false}'))
        self.assertIsNone(HELPER._probe_opaque("window not found"))

        self.assertTrue(HELPER._probe_nightlight('{"enabled":true,"temperature":4000}'))
        self.assertFalse(HELPER._probe_nightlight('{"enabled":false}'))
        self.assertIsNone(HELPER._probe_nightlight("not json"))
        self.assertIsNone(HELPER._probe_nightlight('{"enabled":"yes"}'))

        self.assertTrue(HELPER._tri("Mute: no", "mute: no", "mute: yes"))
        self.assertFalse(HELPER._tri("Mute: yes", "mute: no", "mute: yes"))
        self.assertIsNone(HELPER._tri("", "mute: no", "mute: yes"))
        # "enabled" is a substring of "disabled": the off answer has to win.
        self.assertFalse(HELPER._tri("disabled", "enabled", "disabled"))
        self.assertTrue(HELPER._tri("enabled\n", "enabled", "disabled"))

    def test_the_hyprland_probes_read_the_focused_window_and_workspace(self):
        self.assertTrue(HELPER._probe_fullscreen('{"fullscreenClient":2}'))
        self.assertFalse(HELPER._probe_fullscreen('{"fullscreenClient":0}'))
        # A window that reports no such field, and a hyprctl that printed
        # nothing usable, are both unknown rather than "not fullscreen".
        self.assertIsNone(HELPER._probe_fullscreen('{"address":"0x1"}'))
        self.assertIsNone(HELPER._probe_fullscreen("Invalid"))
        # With no focused window there is no target to toggle.
        self.assertIsNone(HELPER._probe_fullscreen("{}"))

        self.assertTrue(HELPER._probe_scrolling('{"tiledLayout":"scrolling"}'))
        self.assertFalse(HELPER._probe_scrolling('{"tiledLayout":"dwindle"}'))
        # A third layout is neither end of this switch.
        self.assertIsNone(HELPER._probe_scrolling('{"tiledLayout":"master"}'))
        self.assertIsNone(HELPER._probe_scrolling("[]"))

    def test_battery_percentage_reads_the_bar_entry_rather_than_a_flag(self):
        def config(home):
            path = home / ".config" / "omarchy"
            path.mkdir(parents=True, exist_ok=True)
            return path

        def write(home, *entries):
            (config(home) / "shell.json").write_text(json.dumps(
                {"bar": {"layout": {"left": [{"id": "omarchy.menu"}], "right": list(entries)}}}))

        with fake_home() as home:
            config(home)
            self.assertIsNone(HELPER._probe_battery_percent())
            write(home, {"id": "omarchy.power", "showPercentage": True})
            self.assertTrue(HELPER._probe_battery_percent())
            write(home, {"id": "omarchy.power", "showPercentage": False})
            self.assertFalse(HELPER._probe_battery_percent())
            # The bar's own default is off, so an entry that never toggled it
            # reads off rather than unknown.
            write(home, {"id": "omarchy.power"})
            self.assertFalse(HELPER._probe_battery_percent())
            # No power module in the bar: nothing for the percentage to sit on.
            write(home, {"id": "omarchy.audio", "showPercentage": True})
            self.assertIsNone(HELPER._probe_battery_percent())

    def test_a_menu_row_borrows_the_verb_its_own_command_names(self):
        # "Bluetooth" under Update > Hardware restarts the service; the
        # curated "Toggle Bluetooth" row flips the radio. Same noun, opposite
        # expectations, so the title has to carry the verb.
        self.assertEqual(
            HELPER._menu_title("Bluetooth", ["omarchy-launch-floating-terminal-with-presentation",
                                             "omarchy-restart-bluetooth"]),
            "Restart Bluetooth")
        self.assertEqual(HELPER._menu_title("Restart Audio", ["omarchy-restart-audio"]),
                         "Restart Audio")
        self.assertEqual(HELPER._menu_title("Nightlight", ["omarchy-toggle-nightlight"]),
                         "Nightlight")
        self.assertEqual(HELPER._menu_title("Anything", []), "Anything")
        terminal = "omarchy-launch-floating-terminal-with-presentation"
        self.assertEqual(HELPER._menu_title("Tmux", [terminal, "omarchy-refresh-tmux"]), "Reset Tmux config")
        self.assertEqual(HELPER._menu_title("Edge", [terminal, "omarchy-channel-set edge"]),
                         "Switch to Edge channel")

    def test_the_handler_survives_a_home_it_cannot_use(self):
        with mock.patch.dict(os.environ, {"HOME": "not-absolute"}):
            reply = self._states()
        self.assertEqual(reply, {})


class TldrTests(unittest.TestCase):
    PAGE = (
        "# scp\n\n> Secure copy.\n> Copy files between hosts.\n"
        "> More information: <https://man.archlinux.org/man/scp.1>.\n\n"
        "- Copy a local file to a remote host:\n\n"
        "`scp {{path/to/local_file}} {{remote_host}}:{{path/to/remote_file}}`\n\n"
        "- [r]ecursively copy a directory to `remote_host`:\n\n"
        "`scp {{[-r|--recursive]}} {{path/to/dir}} {{remote_host}}:{{path/to/dir}}`\n"
    )

    def _tldr(self, output, argv):
        calls = []
        real = HELPER.run_bounded
        HELPER.run_bounded = lambda a, cap, deadline: calls.append(a) or (output, False)
        self.addCleanup(setattr, HELPER, "run_bounded", real)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            HELPER.cmd_tldr(argv)
        return json.loads(buf.getvalue()), calls

    def test_page_is_parsed_into_ordered_examples(self):
        reply, _ = self._tldr(self.PAGE.encode(), ["scp"])
        self.assertEqual(reply["title"], "scp")
        self.assertEqual(reply["description"], "Secure copy. Copy files between hosts.")
        self.assertEqual(reply["url"], "https://man.archlinux.org/man/scp.1")
        self.assertEqual(reply["examples"], [
            {"description": "Copy a local file to a remote host",
             "command": "scp path/to/local_file remote_host:path/to/remote_file"},
            {"description": "Recursively copy a directory to remote_host",
             "command": "scp --recursive path/to/dir remote_host:path/to/dir"},
        ])

    def test_multi_word_page_joins_and_unknown_page_is_not_found(self):
        reply, calls = self._tldr(b"`git-commit` documentation is not available.\n", ["Git Commit"])
        self.assertEqual(calls, [["tldr", "-m", "--", "git-commit"]])
        self.assertEqual((reply["page"], reply["found"]), ("git-commit", False))

    def test_bad_page_names_are_denied(self):
        for name in ["../x", "-v", "", "a b/c"]:
            with self.assertRaises(HELPER.Denied):
                HELPER.cmd_tldr([name])


class CurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name)
        self.cache = self.home / ".cache" / "omarchy" / HELPER.CURRENCY_CACHE_NAME
        self.now = time.time()
        self.record = {"base": "USD", "quote": "EUR", "rate": 0.9234,
                       "date": HELPER.datetime.fromtimestamp(self.now, HELPER.timezone.utc).date().isoformat(),
                       "fetchedAt": self.now}
        patch = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(HELPER.time, "time", return_value=self.now)
        patch.start()
        self.addCleanup(patch.stop)

    def run_rate(self, args=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = HELPER.main(["currency-rate"] + (args or ["USD", "EUR"]))
        self.assertEqual(status, 0)
        return json.loads(out.getvalue())

    def test_cold_fetch_then_warm_cache_and_private_permissions(self):
        with mock.patch.object(HELPER, "currency_fetch", return_value=self.record) as fetch:
            first = self.run_rate()
            second = self.run_rate()
        fetch.assert_called_once_with("USD", "EUR")
        self.assertEqual(first, second)
        self.assertTrue(first["ok"])
        self.assertFalse(first["stale"])
        self.assertEqual(first["rate"], 0.9234)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.cache.parent.stat().st_mode), 0o700)

    def test_cached_only_never_fetches_and_keeps_identity_conversions(self):
        with mock.patch.object(HELPER, "currency_fetch") as fetch:
            self.assertFalse(self.run_rate(["--cached-only", "USD", "EUR"])["ok"])
            identity = self.run_rate(["--cached-only", "EUR", "EUR"])
            self.assertEqual(identity["rate"], 1)
            HELPER.currency_store(self.record)
            cached = self.run_rate(["--cached-only", "USD", "EUR"])
            self.assertEqual(cached["rate"], self.record["rate"])
            fetch.assert_not_called()

    def test_cached_only_returns_expired_rate_without_network(self):
        expired = dict(self.record, fetchedAt=self.now - HELPER.CURRENCY_TTL)
        HELPER.currency_store(expired)
        with mock.patch.object(HELPER, "currency_fetch") as fetch:
            cached = self.run_rate(["--cached-only", "USD", "EUR"])
            fetch.assert_not_called()
        self.assertTrue(cached["stale"])
        self.assertEqual(cached["rate"], expired["rate"])

    def test_rate_date_uses_utc_even_when_local_date_is_yesterday(self):
        now = HELPER.datetime(2026, 9, 22, 0, 30, tzinfo=HELPER.timezone.utc).timestamp()
        record = dict(self.record, date="2026-09-22", fetchedAt=now)
        try:
            with mock.patch.dict(os.environ, {"TZ": "Etc/GMT+7"}):
                time.tzset()
                self.assertEqual(HELPER.currency_record(record, now), record)
        finally:
            time.tzset()

    def test_invalid_cached_timestamps_are_not_trusted(self):
        for stamp in [True, -1, 0, "1", self.now + 1, float("nan"), float("inf")]:
            self.assertIsNone(HELPER.currency_record(dict(self.record, fetchedAt=stamp), self.now))

    def test_expired_rate_refreshes_and_failure_keeps_original_date_and_timestamp(self):
        expired = dict(self.record, fetchedAt=self.now - HELPER.CURRENCY_TTL)
        HELPER.currency_store(expired)
        original = self.cache.read_bytes()
        with mock.patch.object(HELPER, "currency_fetch", side_effect=TimeoutError):
            response = self.run_rate()
        self.assertTrue(response["ok"])
        self.assertTrue(response["stale"])
        self.assertEqual(response["date"], expired["date"])
        self.assertEqual(response["fetchedAt"], expired["fetchedAt"])
        self.assertEqual(self.cache.read_bytes(), original)
        with mock.patch.object(HELPER, "currency_fetch", return_value=self.record) as fetch:
            self.assertFalse(self.run_rate()["stale"])
        fetch.assert_called_once()
        self.assertEqual(HELPER.currency_cached("USD", "EUR", self.now), self.record)

    def test_cold_offline_failure_is_one_normalized_error(self):
        with mock.patch.object(HELPER, "currency_fetch", side_effect=OSError("offline")):
            self.assertEqual(self.run_rate(), {"ok": False, "error": "currency rate unavailable"})

    def test_same_currency_never_fetches(self):
        with mock.patch.object(HELPER, "currency_fetch") as fetch:
            response = self.run_rate(["USD", "USD"])
        fetch.assert_not_called()
        self.assertEqual(response["rate"], 1)
        self.assertFalse(self.cache.exists())

    def test_invalid_arguments_never_reach_network(self):
        with mock.patch.object(HELPER, "currency_fetch") as fetch:
            for args in [["usd", "EUR"], ["USD/../../", "EUR"], ["USD"],
                         ["USD", "EUR", "100"], ["USD", "EUR\n"], ["€", "USD"]]:
                self.assertFalse(self.run_rate(args)["ok"])
        fetch.assert_not_called()

    def test_bad_cache_is_ignored_and_write_failure_preserves_fetched_answer(self):
        self.cache.parent.mkdir(parents=True)
        for data in [b"{", b"[]", b'{"version":2,"rates":[]}', b"x" * (HELPER.CURRENCY_CACHE_BYTES + 1)]:
            self.cache.write_bytes(data)
            with mock.patch.object(HELPER, "currency_fetch", return_value=self.record):
                response = self.run_rate()
            self.assertTrue(response["ok"])
            self.assertEqual(response["rate"], self.record["rate"])
        self.cache.unlink()
        with mock.patch.object(HELPER, "currency_fetch", return_value=self.record), \
                mock.patch.object(HELPER, "write_atomic", side_effect=OSError("disk full")):
            self.assertTrue(self.run_rate()["ok"])

    def test_unsafe_cache_file_and_directory_are_never_written(self):
        self.cache.parent.mkdir(parents=True)
        victim = self.home / "victim"
        victim.write_text("untouched")
        self.cache.symlink_to(victim)
        with mock.patch.object(HELPER, "currency_fetch", return_value=self.record):
            self.assertTrue(self.run_rate()["ok"])
        self.assertTrue(self.cache.is_symlink())
        self.assertEqual(victim.read_text(), "untouched")
        self.cache.unlink()
        self.cache.parent.chmod(0o777)
        with mock.patch.object(HELPER, "currency_fetch", return_value=self.record):
            self.assertTrue(self.run_rate()["ok"])
        self.assertFalse(self.cache.exists())

    def test_cache_merges_pairs_and_evicts_oldest_fetches(self):
        for i in range(HELPER.CURRENCY_CACHE_KEEP + 2):
            code = "A" + chr(65 + i // 26) + chr(65 + i % 26)
            HELPER.currency_store(dict(self.record, quote=code, fetchedAt=self.now - 200 + i))
        cached = json.loads(self.cache.read_text())
        self.assertEqual(len(cached["rates"]), HELPER.CURRENCY_CACHE_KEEP)
        self.assertLess(self.cache.stat().st_size, HELPER.CURRENCY_CACHE_BYTES)
        self.assertIsNone(HELPER.currency_cached("USD", "AAA", self.now))
        self.assertIsNotNone(HELPER.currency_cached("USD", "AEZ", self.now))

    def test_busy_cache_lock_does_not_block_success(self):
        self.cache.parent.mkdir(parents=True)
        fd = os.open(self.cache.parent, os.O_RDONLY | os.O_DIRECTORY)
        lock = HELPER.lock_at(fd, "spotlight-currency.lock")
        try:
            with mock.patch.object(HELPER, "currency_fetch", return_value=self.record):
                self.assertTrue(self.run_rate()["ok"])
            self.assertFalse(self.cache.exists())
        finally:
            os.close(lock)
            os.close(fd)

    def test_network_contract_is_fixed_bounded_and_rejects_redirects(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(self.record).encode()
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch("urllib.request.build_opener", return_value=opener) as build:
            record = HELPER.currency_fetch("USD", "EUR")
        self.assertEqual(record, self.record)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.frankfurter.dev/v2/rate/usd/eur")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], HELPER.CURRENCY_DEADLINE)
        response.read.assert_called_once_with(HELPER.CURRENCY_BYTES + 1)
        handler = build.call_args.args[0]()
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "http://localhost/"))

    def test_bad_network_responses_cannot_replace_an_expired_rate(self):
        expired = dict(self.record, fetchedAt=self.now - HELPER.CURRENCY_TTL)
        HELPER.currency_store(expired)
        original = self.cache.read_bytes()
        invalid = [dict(self.record, rate=v) for v in [0, -1, "1", True, float("nan"), float("inf")]]
        invalid += [dict(self.record, base="GBP"), dict(self.record, quote="JPY"),
                    dict(self.record, date="2026-02-30"), dict(self.record, date="9999-12-31"), [], {}]
        bodies = [json.dumps(value).encode() for value in invalid]
        bodies += [b"not json", b"\xff", b" " * (HELPER.CURRENCY_BYTES + 1)]
        for body in bodies:
            with self.subTest(body=body[:100]):
                response = mock.MagicMock()
                response.__enter__.return_value = response
                response.read.return_value = body
                opener = mock.Mock()
                opener.open.return_value = response
                with mock.patch("urllib.request.build_opener", return_value=opener):
                    result = self.run_rate()
                self.assertTrue(result["stale"])
                self.assertEqual(result["rate"], expired["rate"])
                self.assertEqual(self.cache.read_bytes(), original)

    def test_http_errors_preserve_cached_fallback(self):
        from urllib.error import HTTPError
        from http.client import IncompleteRead
        HELPER.currency_store(dict(self.record, fetchedAt=self.now - HELPER.CURRENCY_TTL))
        for error in [HTTPError("", 404, "missing pair", {}, None),
                      HTTPError("", 429, "rate limited", {}, None), IncompleteRead(b"")]:
            with mock.patch("urllib.request.build_opener", side_effect=error):
                self.assertTrue(self.run_rate()["stale"])
            if isinstance(error, HTTPError):
                error.close()

    def test_total_deadline_interrupts_a_stalled_reader_and_restores_alarm(self):
        import signal
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = lambda *_: time.sleep(2)
        opener = mock.Mock()
        opener.open.return_value = response
        previous = signal.getsignal(signal.SIGALRM)
        start = time.monotonic()
        with mock.patch.object(HELPER, "CURRENCY_DEADLINE", 0.03), \
                mock.patch("urllib.request.build_opener", return_value=opener):
            self.assertFalse(self.run_rate()["ok"])
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name)
        patch = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(HELPER.main(list(argv)), 0)
        return json.loads(out.getvalue().splitlines()[-1])

    def test_text_files_show_a_bounded_excerpt(self):
        path = self.home / "notes.txt"
        path.write_text("".join("line %d\twith tab\n" % i for i in range(100)))
        reply = self.call("preview-file", str(path))
        self.assertEqual(reply["kind"], "text")
        self.assertEqual(reply["text"].split("\n")[0], "line 0    with tab")
        self.assertEqual(len(reply["text"].split("\n")), HELPER.PREVIEW_TEXT_LINES)
        self.assertEqual(reply["lines"], 100)
        self.assertTrue(reply["truncated"])
        big = self.home / "big.log"
        big.write_bytes(b"x" * 100 + b"\n" + "é".encode() * HELPER.PREVIEW_TEXT_BYTES)
        reply = self.call("preview-file", str(big))
        self.assertEqual(reply["text"], "x" * 100)
        self.assertTrue(reply["truncated"])

    def test_browse_directory_keeps_exact_paths_and_lists_beyond_preview(self):
        folder = self.home / "browse"
        folder.mkdir()
        for i in range(30):
            (folder / ("item-%02d" % i)).write_text("")
        long_name = "x" * 220
        (folder / long_name).mkdir()
        reply = self.call("browse-directory", str(folder))
        self.assertEqual(len(reply["entries"]), 31)
        self.assertEqual(reply["entries"][0]["path"], str(folder / long_name))
        self.assertTrue(reply["entries"][0]["isDir"])
        self.assertEqual(len(self.call("preview-file", str(folder))["entries"]), 24)
        (self.home / ".ssh").mkdir(exist_ok=True)
        self.assertEqual(self.call("browse-directory", str(self.home / ".ssh"))["kind"], "hidden")

    def test_browse_directory_bounds_serialized_payload(self):
        qml = (Path(__file__).resolve().parents[1] / "Spotlight.qml").read_text()
        import re
        limit = int(re.search(r"maxHelperPayloadChars:\s*(\d+)", qml)[1])
        for char in ("x", "\U0001f600", "\x01"):
            with self.subTest(char=char):
                folder = self.home / (char * 50) / (char * 50) / (char * 50)
                folder.mkdir(parents=True)
                for i in range(HELPER.PREVIEW_DIR_COUNT):
                    (folder / (char * 50 + str(i))).touch()
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    HELPER.cmd_preview_file([str(folder)], browse=True)
                self.assertLess(len(out.getvalue().encode("utf-16-le")) // 2, limit)
                reply = json.loads(out.getvalue())
                self.assertTrue(reply["more"])
                self.assertGreater(len(reply["entries"]), 0)
                self.assertLess(len(reply["entries"]), HELPER.PREVIEW_DIR_COUNT)
                self.assertEqual(reply["count"], HELPER.PREVIEW_DIR_COUNT)
                self.assertTrue(all(Path(entry["path"]).is_file() for entry in reply["entries"]))

    def test_folders_binaries_images_and_special_files(self):
        folder = self.home / "folder"
        (folder / "sub").mkdir(parents=True)
        (folder / "b.txt").write_text("b")
        (folder / "A.txt").write_text("a")
        reply = self.call("preview-file", str(folder))
        self.assertEqual([e["name"] for e in reply["entries"]], ["sub", "A.txt", "b.txt"])
        self.assertEqual(reply["count"], 3)
        self.assertFalse(reply["more"])
        (self.home / "blob.bin").write_bytes(b"\x7fELF\x00\x01")
        self.assertEqual(self.call("preview-file", str(self.home / "blob.bin"))["kind"], "binary")
        (self.home / "pic.png").write_bytes(b"\x89PNG")
        self.assertEqual(self.call("preview-file", str(self.home / "pic.png"))["kind"], "binary")
        fifo = self.home / "pipe"
        os.mkfifo(fifo)
        self.assertEqual(self.call("preview-file", str(fifo))["kind"], "other")

    def test_private_files_never_show_contents(self):
        (self.home / ".ssh").mkdir()
        for name in (".ssh/config", "id_ed25519", "server.pem", ".env", "aws-credentials"):
            path = self.home / name
            path.write_text("SECRET")
            reply = self.call("preview-file", str(path))
            self.assertEqual(reply["kind"], "hidden", name)
            self.assertNotIn("SECRET", json.dumps(reply))
        (self.home / "id_ed25519.pub").write_text("ssh-ed25519 AAAA")
        self.assertEqual(self.call("preview-file", str(self.home / "id_ed25519.pub"))["kind"], "text")

    def test_privacy_comes_before_images_folders_and_symlinks(self):
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh" / "config").write_text("SECRET")
        (self.home / ".ssh" / "recovery.png").write_bytes(b"\x89PNG")
        (self.home / "secret-photo.png").write_bytes(b"\x89PNG")
        for name in (".ssh/recovery.png", "secret-photo.png", ".ssh"):
            reply = self.call("preview-file", str(self.home / name))
            self.assertEqual(reply["kind"], "hidden", name)
            self.assertNotIn("entries", reply)
        # A link elsewhere is judged by its target, and a link into a private
        # place is judged the same way whatever it is called.
        (self.home / "notes.txt").symlink_to(self.home / ".ssh" / "config")
        (self.home / "keys").symlink_to(self.home / ".ssh")
        for name in ("notes.txt", "keys"):
            reply = self.call("preview-file", str(self.home / name))
            self.assertEqual(reply["kind"], "hidden", name)
            self.assertNotIn("SECRET", json.dumps(reply))

    def test_credential_files_and_directories_only_show_metadata(self):
        project = self.home / "project"
        kube = project / ".kube"
        docker = project / ".docker"
        kube.mkdir(parents=True)
        docker.mkdir()
        kube_config = kube / "config"
        docker_config = docker / "config.json"
        npm_config = project / ".npmrc"
        for path in (kube_config, docker_config, npm_config):
            path.write_text("example credential settings")
        # Cover both a public name for a protected target and a protected
        # name for a file stored elsewhere.
        kube_alias = project / "cluster"
        kube_alias.symlink_to(kube)
        npm_alias = project / "npm-settings.txt"
        npm_alias.symlink_to(npm_config)
        shared = project / "shared.txt"
        shared.write_text("shared settings")
        (docker / "settings.txt").symlink_to(shared)

        with mock.patch.object(HELPER, "_preview_regular_file") as read, \
                mock.patch.object(HELPER, "_preview_directory") as list_dir:
            for path in (kube_config, docker_config, npm_config, kube_alias / "config",
                         npm_alias, docker / "settings.txt"):
                with self.subTest(path=path):
                    for args in (("preview-file", str(path)), ("reveal-file", str(path), "a" * 64)):
                        reply = self.call(*args)
                        self.assertEqual(reply["kind"], "hidden")
                        self.assertTrue({"text", "thumbnail", "revealIdentity"}.isdisjoint(reply))
            for path in (kube, docker, kube_alias):
                with self.subTest(path=path):
                    for command in ("preview-file", "browse-directory"):
                        reply = self.call(command, str(path))
                        self.assertEqual(reply["kind"], "hidden")
                        self.assertNotIn("entries", reply)
            read.assert_not_called()
            list_dir.assert_not_called()

    def test_file_preview_opens_the_selected_path_once(self):
        target = self.home / "notes.txt"
        target.write_text("notes")
        alias = self.home / "alias.txt"
        alias.symlink_to(target)
        with mock.patch.object(HELPER.os, "open", wraps=os.open) as opened:
            self.assertEqual(self.call("preview-file", str(alias))["text"], "notes")
        pin, readable = (call.args for call in opened.call_args_list)
        self.assertEqual(pin[0], str(alias))
        self.assertTrue(pin[1] & os.O_PATH)
        self.assertRegex(readable[0], r"\A/proc/self/fd/[0-9]+\Z")
        self.assertFalse(readable[1] & os.O_PATH)

    def test_preview_discards_output_if_the_opened_path_changes_during_the_read(self):
        file = self.home / "notes.txt"
        file.write_text("notes")
        folder = self.home / "documents"
        folder.mkdir()
        for command, path in (("preview-file", file), ("browse-directory", folder)):
            with self.subTest(path=path):
                changed_path = self.home / ".docker" / path.name
                with mock.patch.object(HELPER, "_preview_opened_path",
                                       side_effect=[str(path), str(path), str(changed_path)]):
                    self.assertEqual(self.call(command, str(path)), {"ok": False, "error": "file changed"})

    def test_image_preview_passes_only_the_opened_bytes_to_the_decoder(self):
        image = self.home / "sample.png"
        payload = b"\x89PNG\r\n\x1a\nexample"
        image.write_bytes(payload)
        alias = self.home / "album-entry"
        alias.symlink_to(image)
        jpeg = b"\xff\xd8\xfftest"

        def normalize(original, output, run, *, geometry, output_bytes):
            self.assertNotEqual(original, str(image))
            self.assertEqual(Path(original).read_bytes(), payload)
            self.assertEqual(geometry, "512x512")
            self.assertEqual(output_bytes, HELPER.PREVIEW_THUMBNAIL_BYTES)
            return jpeg

        with mock.patch.object(HELPER, "normalize_image", side_effect=normalize):
            reply = self.call("preview-file", str(alias))
        self.assertEqual(reply["kind"], "image")
        self.assertEqual(base64.b64decode(reply["thumbnail"]), jpeg)
        self.assertNotIn(str(image), json.dumps(reply))

    @unittest.skipUnless(shutil.which("magick"), "ImageMagick is not installed")
    def test_image_preview_normalizes_a_real_png(self):
        image = self.home / "image.png"
        subprocess.run(["magick", "-size", "900x600", "xc:blue", str(image)], check=True)
        result = subprocess.run([sys.executable, str(HELPER_PATH), "preview-file", str(image)],
                                env=os.environ.copy(), check=True, capture_output=True, timeout=10)
        reply = json.loads(result.stdout)
        self.assertEqual(reply["kind"], "image")
        jpeg = base64.b64decode(reply["thumbnail"], validate=True)
        self.assertLessEqual(len(jpeg), HELPER.PREVIEW_THUMBNAIL_BYTES)
        dimensions = subprocess.run(["magick", "identify", "-format", "%m %w %h", "JPEG:-"],
                                    input=jpeg, check=True, capture_output=True).stdout
        self.assertEqual(dimensions, b"JPEG 512 341")

        target = self.home / "extensionless"
        image.rename(target)
        image.symlink_to(target)
        linked = self.call("preview-file", str(image))
        self.assertEqual(linked["kind"], "image")
        self.assertEqual(linked["description"], "image/png")

    @unittest.skipUnless(shutil.which("magick"), "ImageMagick is not installed")
    def test_detailed_image_previews_fit_the_thumbnail_budget(self):
        pixels = b"P6\n512 512\n255\n" + random.Random(0).randbytes(512 * 512 * 3)
        for extension in ("png", "jpg"):
            with self.subTest(extension=extension):
                image = self.home / ("detail." + extension)
                subprocess.run(["magick", "PPM:-", "-quality", "95", str(image)], input=pixels, check=True)
                reply = self.call("preview-file", str(image))
                self.assertEqual(reply["kind"], "image")
                jpeg = base64.b64decode(reply["thumbnail"], validate=True)
                self.assertLessEqual(len(jpeg), HELPER.PREVIEW_THUMBNAIL_BYTES)

    def test_image_preview_fails_closed_when_decoder_unavailable(self):
        image = self.home / "sample.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\nexample")
        with mock.patch.object(HELPER, "normalize_image", side_effect=HELPER.Denied("decoder missing")):
            reply = self.call("preview-file", str(image))
        self.assertEqual(reply["kind"], "binary")
        self.assertNotIn("thumbnail", reply)
        self.assertNotIn("text", reply)

    def test_bad_paths_are_refused(self):
        for path in ("relative", "", "/" + "a" * HELPER.FILES_PATH_CHARS):
            self.assertFalse(self.call("preview-file", path)["ok"], path)
        self.assertEqual(self.call("preview-file", str(self.home / "gone"))["error"], "file is gone")

    def test_clipboard_tokens_follow_exact_entries_and_expire_when_history_is_cleared(self):
        state = self.home / ".local" / "state" / "omarchy"
        state.mkdir(parents=True)
        history = state / "clipboard-history.json"
        entries = [{"type": "text", "text": "first\nsecond"}, {"type": "text", "text": "x" * 9000}]
        history.write_text(json.dumps(entries))
        listing = self.call("read-clipboard")
        self.assertTrue(listing["ok"])
        first, second = [item["token"] for item in listing["items"]]
        self.assertTrue(HELPER.CLIP_TOKEN_RE.fullmatch(first))
        self.assertEqual(set(state.iterdir()), {history})

        # A reordered list and an entry with the same flattened title are distinct cases.
        history.write_text(json.dumps([{"type": "text", "text": "first second"}, *reversed(entries)]))
        with mock.patch.object(HELPER, "read_stdin", return_value=listing["key"].encode()):
            reply = self.call("clipboard-preview", first)
            self.assertEqual((reply["text"], reply["lines"], reply["truncated"]), ("first\nsecond", 2, False))
            long = self.call("clipboard-preview", second)
            self.assertEqual(len(long["text"]), HELPER.PREVIEW_LINE_CHARS)
            self.assertTrue(long["truncated"])
            self.assertEqual(long["chars"], 9000)
            self.assertFalse(self.call("clipboard-preview", "0")["ok"])
            self.assertFalse(self.call("clipboard-preview", "f" * 64)["ok"])
            self.assertFalse(self.call("clipboard-preview", first, "extra")["ok"])
            with mock.patch.object(HELPER.subprocess, "run") as copy:
                self.assertEqual(self.call("clipboard-copy", first)["copied"], 12)
            self.assertEqual(copy.call_args.args[0], ["wl-copy"])
            self.assertEqual(copy.call_args.kwargs["input"], b"first\nsecond")
            history.write_text("[]")
            self.assertFalse(self.call("clipboard-preview", first)["ok"])
            self.assertFalse(self.call("clipboard-copy", first)["ok"])
        history.write_text(json.dumps(entries))
        fresh = self.call("read-clipboard")
        self.assertNotEqual(fresh["items"][0]["token"], first)
        with mock.patch.object(HELPER, "read_stdin", return_value=fresh["key"].encode()):
            self.assertFalse(self.call("clipboard-preview", first)["ok"])

    def test_clipboard_copy_preserves_utf8_at_the_size_cap(self):
        state = self.home / ".local" / "state" / "omarchy"
        state.mkdir(parents=True)
        (state / "clipboard-history.json").write_text(json.dumps(
            [{"type": "text", "text": "a" * (HELPER.CLIP_TEXT_BYTES - 1) + "é"}]))
        listing = self.call("read-clipboard")
        with mock.patch.object(HELPER, "read_stdin", return_value=listing["key"].encode()), \
                mock.patch.object(HELPER.subprocess, "run") as copy:
            reply = self.call("clipboard-copy", listing["items"][0]["token"])
        self.assertEqual(reply["copied"], HELPER.CLIP_TEXT_BYTES - 1)
        self.assertEqual(copy.call_args.kwargs["input"], b"a" * (HELPER.CLIP_TEXT_BYTES - 1))

    def test_hidden_files_need_an_explicit_reveal(self):
        notes = self.home / ".draft.txt"
        notes.write_text("Draft notes")
        alias = self.home / "draft-alias.txt"
        alias.symlink_to(notes)
        for path in (notes, alias):
            with self.subTest(path=path):
                locked = self.call("preview-file", str(path))
                self.assertEqual(locked["kind"], "hidden")
                self.assertRegex(locked["revealIdentity"], r"\A[0-9a-f]{64}\Z")
                self.assertNotIn("text", locked)
                self.assertFalse(self.call("reveal-file", str(path))["ok"])
                self.assertFalse(self.call("reveal-file", str(path), "invalid")["ok"])
                revealed = self.call("reveal-file", str(path), locked["revealIdentity"])
                self.assertEqual(revealed["kind"], "text")
                self.assertEqual(revealed["text"], "Draft notes")
        # A denylisted secret stays hidden even with the explicit reveal.
        ssh = self.home / ".ssh"
        ssh.mkdir(mode=0o700)
        (ssh / "id_ed25519").write_text("secret")
        secret = self.call("reveal-file", str(ssh / "id_ed25519"), locked["revealIdentity"])
        self.assertEqual(secret["kind"], "hidden")
        self.assertNotIn("revealIdentity", secret)
        self.assertNotIn("text", secret)
        # Non-hidden files never needed the reveal in the first place.
        (self.home / "notes.txt").write_text("plain")
        self.assertEqual(self.call("preview-file", str(self.home / "notes.txt"))["kind"], "text")

    def test_credential_looking_names_need_an_explicit_reveal(self):
        documents = self.home / "Documents"
        documents.mkdir()
        for name in ("passwords.txt", "api-token.txt", "work.ovpn", "prod.tfvars", "kubeconfig",
                     "zsh_history", "wallet.dat", "release.jks", "site.htpasswd"):
            with self.subTest(name=name):
                path = documents / name
                path.write_text("secret")
                locked = self.call("preview-file", str(path))
                self.assertEqual(locked["kind"], "hidden")
                self.assertNotIn("text", locked)
                revealed = self.call("reveal-file", str(path), locked["revealIdentity"])
                self.assertEqual(revealed.get("text"), "secret")
        (documents / "notes.txt").write_text("plain")
        self.assertEqual(self.call("preview-file", str(documents / "notes.txt"))["kind"], "text")

    def test_hidden_folders_need_an_explicit_reveal_before_listing(self):
        profile = self.home / ".mozilla" / "firefox"
        profile.mkdir(parents=True)
        (profile / "logins.json").write_text("{}")
        locked = self.call("preview-file", str(profile))
        self.assertEqual(locked["kind"], "hidden")
        self.assertNotIn("entries", locked)
        revealed = self.call("reveal-file", str(profile), locked["revealIdentity"])
        self.assertEqual([entry["name"] for entry in revealed["entries"]], ["logins.json"])
        # Browsing is the user's explicit step into the folder.
        self.assertEqual(self.call("browse-directory", str(profile))["kind"], "dir")
        (self.home / "Pictures").mkdir()
        self.assertEqual(self.call("preview-file", str(self.home / "Pictures"))["kind"], "dir")

    def test_browsing_skips_the_reveal_only_for_folders(self):
        documents, hidden = self.home / "Documents", self.home / ".hid"
        documents.mkdir()
        hidden.mkdir()
        for path in (documents / "api-token.txt", hidden / "a.txt"):
            with self.subTest(path=path.name):
                path.write_text("secret")
                reply = self.call("browse-directory", str(path))
                self.assertEqual(reply["kind"], "hidden")
                self.assertNotIn("text", reply)

    def test_hidden_reveal_rejects_an_identity_from_a_different_path_or_version(self):
        path = self.home / ".notes"
        path.write_text("draft")
        identity = self.call("preview-file", str(path))["revealIdentity"]
        other = self.home / ".other"
        other.write_text("notes")
        with mock.patch.object(HELPER, "_preview_regular_file") as read:
            self.assertEqual(self.call("reveal-file", str(other), identity)["error"], "file changed")
            with mock.patch.object(HELPER.os, "fstat", return_value=other.stat()):
                self.assertEqual(self.call("reveal-file", str(path), identity)["error"], "file changed")
            path.write_text("updated draft")
            self.assertEqual(self.call("reveal-file", str(path), identity)["error"], "file changed")
            read.assert_not_called()
        current = self.call("preview-file", str(path))["revealIdentity"]
        self.assertEqual(self.call("reveal-file", str(path), current)["text"], "updated draft")

    def test_hidden_reveal_discards_a_preview_when_final_identity_differs(self):
        path = self.home / ".notes"
        path.write_text("draft")
        identity = self.call("preview-file", str(path))["revealIdentity"]
        with mock.patch.object(HELPER, "_preview_file_identity", side_effect=[identity, identity, "0" * 64]):
            self.assertEqual(self.call("reveal-file", str(path), identity),
                             {"ok": False, "error": "file changed"})

    def test_ssh_preview_reads_the_first_matching_values(self):
        (self.home / ".ssh").mkdir(mode=0o700)
        (self.home / ".ssh" / "config").write_text(
            "Host prod\n  HostName 10.0.0.5\n  User deploy\n"
            "Host *\n  User fallback\n  Port 2222\n  IdentityFile ~/.ssh/id_ed25519\n")
        reply = self.call("preview-view", "ssh", "prod")
        self.assertEqual((reply["hostname"], reply["user"], reply["port"]), ("10.0.0.5", "deploy", "2222"))
        other = self.call("preview-view", "ssh", "lab")
        self.assertEqual((other["hostname"], other["user"]), ("lab", "fallback"))
        self.assertFalse(self.call("preview-view", "ssh", "-oProxyCommand=x")["ok"])

    def test_view_previews_validate_their_identity(self):
        self.assertEqual(self.call("preview-view", "nope")["error"], "unknown preview")
        self.assertEqual(self.call("preview-view", "service", "user")["error"], "bad preview arguments")
        self.assertEqual(self.call("preview-view", "service", "root", "a.service")["error"], "bad service")
        self.assertEqual(self.call("preview-view", "service", "user", "-x")["error"], "bad service")
        self.assertEqual(self.call("preview-view", "docker", "not-an-id")["error"], "bad container id")
        self.assertEqual(self.call("preview-view", "process", "0")["error"], "bad pid")
        self.assertEqual(self.call("preview-view", "mount", "relative")["error"], "bad mount")
        reply = self.call("preview-view", "process", str(os.getpid()))
        self.assertIn("python", reply["command"])

    def test_process_start_comes_from_its_stat_record(self):
        boot = 1_700_000_000
        ticks = os.sysconf("SC_CLK_TCK")
        # A command name holding ") " must not shift the fields after it.
        record = b"42 (odd) name) S" + b" 0" * 18 + b" " + str(3600 * ticks).encode() + b" 0 0\n"
        real_open = open
        def fake_open(path, mode="r", *args, **kwargs):
            if path == "/proc/stat":
                return io.BytesIO(b"cpu 1 2 3\nbtime %d\n" % boot)
            return real_open(path, mode, *args, **kwargs)
        with mock.patch("builtins.open", fake_open):
            started = HELPER._process_started(record)
        self.assertEqual(started, HELPER._preview_time(boot + 3600))
        self.assertEqual(HELPER._process_started(b"garbage"), "")

    def test_container_logs_include_stderr(self):
        calls = []
        def fake(argv, cap, deadline, want_status=False, merge_stderr=False, **kwargs):
            calls.append((argv[1], merge_stderr))
            if argv[1] == "inspect":
                return (b'[{"State": {"Status": "running"}}]', False, 0)
            return (b"error from the app\n" if merge_stderr else b"", False)
        with mock.patch.object(HELPER, "run_bounded", side_effect=fake):
            reply = self.call("preview-view", "docker", "a" * 12)
        self.assertEqual(reply["logs"], "error from the app")
        self.assertIn(("logs", True), calls)

    def test_run_bounded_can_merge_stderr(self):
        argv = [sys.executable, "-c", "import sys; sys.stderr.write('err'); sys.stdout.write('out')"]
        merged, _ = HELPER.run_bounded(argv, 64, 5, merge_stderr=True)
        self.assertEqual(sorted(merged.decode()), sorted("errout"))
        self.assertEqual(HELPER.run_bounded(argv, 64, 5)[0], b"out")
        show = b"ActiveState=active\nSubState=running\nMainPID=0\nMemoryCurrent=[not set]\n"
        fake = lambda argv, cap, deadline, want_status=False: \
            (show, False, 0) if want_status else (b"", False)
        with mock.patch.object(HELPER, "run_bounded", side_effect=fake):
            reply = self.call("preview-view", "service", "user", "a.service")
        self.assertEqual((reply["state"], reply["pid"], reply["memory"]), ("active (running)", "", ""))


class CurrencyRatesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.now = time.time()
        self.day = HELPER.datetime.fromtimestamp(self.now, HELPER.timezone.utc).date().isoformat()
        for patch in (mock.patch.dict(os.environ, {"HOME": self.directory.name}),
                      mock.patch.object(HELPER.time, "time", return_value=self.now)):
            patch.start()
            self.addCleanup(patch.stop)

    def record(self, quote, rate, fetched=None):
        return {"base": "EUR", "quote": quote, "rate": rate, "date": self.day,
                "fetchedAt": self.now if fetched is None else fetched}

    def rates(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            HELPER.main(["currency-rates"] + list(argv))
        return json.loads(out.getvalue())

    def test_fetches_only_what_the_cache_lacks_and_stores_it(self):
        HELPER.currency_store(self.record("USD", 1.12))
        fetched = {"GBP": self.record("GBP", 0.85)}
        with mock.patch.object(HELPER, "currency_fetch_many", return_value=fetched) as fetch:
            reply = self.rates("EUR", "USD,GBP,EUR,GBP")
        fetch.assert_called_once_with("EUR", ["GBP"])
        self.assertEqual([(r["quote"], r["rate"]) for r in reply["rates"]], [("USD", 1.12), ("GBP", 0.85)])
        self.assertEqual(HELPER.currency_cached("EUR", "GBP", self.now)["rate"], 0.85)

    def test_cached_only_and_network_failure_fall_back_to_stale_rates(self):
        HELPER.currency_store(self.record("USD", 1.1, self.now - HELPER.CURRENCY_TTL - 1))
        with mock.patch.object(HELPER, "currency_fetch_many") as fetch:
            reply = self.rates("--cached-only", "EUR", "USD,JPY")
            fetch.assert_not_called()
        self.assertEqual([(r["quote"], r["stale"]) for r in reply["rates"]], [("USD", True)])
        with mock.patch.object(HELPER, "currency_fetch_many", side_effect=OSError):
            reply = self.rates("EUR", "USD,JPY")
        self.assertEqual([(r["quote"], r["stale"]) for r in reply["rates"]], [("USD", True)])

    def test_rejects_bad_codes_and_long_lists(self):
        self.assertFalse(self.rates("eur", "USD")["ok"])
        self.assertFalse(self.rates("EUR", "USD,usd")["ok"])
        self.assertFalse(self.rates("EUR", "EUR")["ok"])
        self.assertFalse(self.rates("EUR", "USD,GBP,JPY,CHF,NOK,SEK,DKK,PLN,CZK")["ok"])

    def test_batch_fetch_keeps_only_requested_valid_records(self):
        payload = [self.record("USD", 1.1), self.record("GBP", -1), self.record("JPY", 170),
                   {"base": "USD", "quote": "CHF", "rate": 0.9, "date": self.day}]
        with mock.patch.object(HELPER, "fetch_json", return_value=payload) as fetch:
            records = HELPER.currency_fetch_many("EUR", ["USD", "GBP", "CHF"])
        self.assertEqual(fetch.call_args[0][0], "https://api.frankfurter.dev/v2/rates?base=EUR&quotes=USD,GBP,CHF")
        self.assertEqual(list(records), ["USD"])

    def test_batch_deadline_interrupts_a_stalled_fetch_and_restores_alarm(self):
        previous = signal.getsignal(signal.SIGALRM)
        start = time.monotonic()
        with mock.patch.object(HELPER, "CURRENCY_DEADLINE", 0.03), \
                mock.patch.object(HELPER, "fetch_json", side_effect=lambda *_: time.sleep(2)):
            with self.assertRaisesRegex(TimeoutError, "currency lookup deadline exceeded"):
                HELPER.currency_fetch_many("EUR", ["USD"])
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))


class SpotifyJamTests(unittest.TestCase):
    def test_redirects_validate_scheme_and_host_before_requesting_next_hop(self):
        for destination, allowed in [
            ("https://open.spotify.com/socialsession/AbCdEfGh12345678", True),
            ("http://open.spotify.com/socialsession/AbCdEfGh12345678", False),
            ("https://example.com/socialsession/AbCdEfGh12345678", False),
        ]:
            with self.subTest(destination=destination):
                requested = []

                def build_opener(handler):
                    def open_request(request, timeout):
                        requested.append(request.full_url)
                        if len(requested) == 1:
                            handler().redirect_request(
                                request, None, 302, "Found", {}, destination)
                        return contextlib.nullcontext()
                    return mock.Mock(open=open_request)

                with mock.patch("urllib.request.build_opener", side_effect=build_opener):
                    reply = self.run_jam("https://spotify.link/abc")
                self.assertEqual(reply["ok"], allowed)
                self.assertEqual(requested, ["https://spotify.link/abc"]
                                 + ([destination] if allowed else []))

    def run_jam(self, url):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                HELPER.cmd_spotify_jam([url])
            return json.loads(out.getvalue())
        except HELPER.Denied as exc:
            return {"ok": False, "error": str(exc)}

    def test_expanded_socialsession_url_resolves_without_network(self):
        url = "https://open.spotify.com/socialsession/2rvkvtduicnM0lRrDmb3DQ?si=abc"
        with mock.patch.object(HELPER, "jam_follow") as follow:
            reply = self.run_jam(url)
        follow.assert_not_called()
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["uri"], "spotify:socialsession:2rvkvtduicnM0lRrDmb3DQ")

    def test_short_link_uses_redirect_chain(self):
        with mock.patch.object(HELPER, "jam_follow",
                               return_value="https://open.spotify.com/socialsession/AbCdEfGh12345678") as follow:
            reply = self.run_jam("https://spotify.link/AbCdEf12345")
        follow.assert_called_once()
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["uri"], "spotify:socialsession:AbCdEfGh12345678")

    def test_short_link_deadline_interrupts_a_stalled_redirect_and_restores_alarm(self):
        previous = signal.getsignal(signal.SIGALRM)
        start = time.monotonic()
        with mock.patch.object(HELPER, "JAM_DEADLINE", 0.03), \
                mock.patch.object(HELPER, "jam_follow", side_effect=lambda *_: time.sleep(2)):
            with self.assertRaisesRegex(TimeoutError, "jam lookup deadline exceeded"):
                HELPER.cmd_spotify_jam(["https://spotify.link/AbCdEf12345"])
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_rejects_foreign_hosts_and_schemes(self):
        self.assertFalse(self.run_jam("https://evil.com/socialsession/AbCdEfGh12345678")["ok"])
        self.assertFalse(self.run_jam("http://spotify.link/AbCdEf12345")["ok"])
        self.assertFalse(self.run_jam("not a url")["ok"])

    def test_rejects_final_url_without_session_id(self):
        with mock.patch.object(HELPER, "jam_follow",
                               return_value="https://open.spotify.com/playlist/xyz"):
            reply = self.run_jam("https://spotify.link/AbCdEf12345")
        self.assertFalse(reply["ok"])

    def test_rejects_oversized_or_short_ids(self):
        with mock.patch.object(HELPER, "jam_follow",
                               return_value="https://open.spotify.com/socialsession/ab"):
            self.assertFalse(self.run_jam("https://spotify.link/AbCdEf12345")["ok"])
        with mock.patch.object(HELPER, "jam_follow",
                               return_value="https://open.spotify.com/socialsession/" + "a" * 100):
            self.assertFalse(self.run_jam("https://spotify.link/AbCdEf12345")["ok"])


if __name__ == "__main__":
    unittest.main()
