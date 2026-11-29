import importlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
sys.path.insert(0, APP_DIR)

TMP = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = os.path.join(TMP.name, "data")
os.environ["DATA_RW_DIR"] = os.environ["DATA_DIR"]
os.environ["CONFIG_DIR"] = os.path.join(TMP.name, "config")
for folder in ("Documents", "Documents/2024", "Photos", "has \"quote\""):
    os.makedirs(os.path.join(os.environ["DATA_DIR"], folder))
# Unraid-style exclusive share: a relative shortcut from the user share to a pool
os.makedirs(os.path.join(TMP.name, "cache", "appdata", "plex"))
os.symlink("../cache/appdata/", os.path.join(os.environ["DATA_DIR"], "appdata"))
os.symlink("../nopool/gone/", os.path.join(os.environ["DATA_DIR"], "gone"))

server = importlib.import_module("server")
count = importlib.import_module("count")
speedtest = importlib.import_module("speedtest")
plain = importlib.import_module("plain")


def run_here(command, options=()):
    """Stands in for ssh: runs the remote command on this machine."""
    return ["sh", "-c", command]


class ProgressTest(unittest.TestCase):
    def test_progress_line_with_counts(self):
        m = server.PROGRESS_RE.match("    1,234,567  45%   12.34MB/s    0:01:23 (xfr#12, to-chk=345/1000)")
        self.assertEqual(m.group(2), "45")
        self.assertEqual(m.group(3), "12.34MB/s")
        self.assertEqual((m.group(5), m.group(6), m.group(7)), ("to", "345", "1000"))

    def test_progress_line_without_counts(self):
        m = server.PROGRESS_RE.match("         32,768   3%    0.00kB/s    0:00:00")
        self.assertEqual(m.group(2), "3")
        self.assertIsNone(m.group(5))

    def test_lines_from_a_real_server(self):
        # rsync 3.4 on Alpine: thousands separators everywhere and a B after byte counts
        m = server.PROGRESS_RE.match("   1,811,614,517B   0%   28.3MB/s    0:01:04 (xfr#752, to-chk=1627903/1631351)")
        self.assertEqual((server.plain_int(m.group(1)), m.group(3), m.group(5), m.group(6)),
                         (1811614517, "28.3MB/s", "to", "1627903"))
        m = server.PROGRESS_RE.match("   1,823,262,024B   0%   12.4MB/s   22:04:30")
        self.assertEqual((m.group(4), m.group(5)), ("22:04:30", None))
        self.assertEqual(server.plain_int(server.SCAN_RE.match(" 64,400 files...").group(1)), 64400)
        self.assertEqual(server.plain_int(server.CONSIDER_RE.match("83,052 files to consider").group(1)), 83052)

    def test_time_left_comes_from_lines_in_the_middle_of_a_file(self):
        jobs = server.Jobs()
        jobs.info = {"folder": "Documents", "state": "running", "kind": "full", "phase": ""}
        jobs.progress = server.new_progress()
        jobs._on_progress("1,631,351 files to consider")
        jobs._on_progress("   1,823,262,024B   0%   12.4MB/s   22:04:30")
        jobs._on_progress("   1,886,052,663B   0%   27.6MB/s    0:01:08 (xfr#781, to-chk=1627852/1631351)")
        info = jobs.snapshot()
        self.assertEqual((info["items"], info["bytes"], info["eta"]), (1631351, 1886052663, "22:04:30"))

    def test_other_output_is_not_progress(self):
        self.assertIsNone(server.PROGRESS_RE.match("rsync: connection unexpectedly closed"))


class SettingsTest(unittest.TestCase):
    def test_folders_are_normalised_and_nested_ones_dropped(self):
        s, errors = server.validate({"folders": ["Documents", "Documents/2024", "/Photos/", "../etc"]})
        self.assertEqual(s["folders"], ["Documents", "Photos"])
        self.assertEqual(len(errors), 1)  # ../etc becomes "etc", which does not exist

    def test_bad_values_are_reported(self):
        _, errors = server.validate({"host": "bad host!", "port": 70000, "nightly": "25:00", "target": "backup"})
        self.assertEqual(len(errors), 4)

    def test_empty_nightly_turns_it_off(self):
        s, errors = server.validate({"nightly": ""})
        self.assertEqual((s["nightly"], errors), ("", []))


class LsyncdConfigTest(unittest.TestCase):
    def test_config_has_one_sync_per_folder_and_escapes_strings(self):
        s, _ = server.validate({
            "host": "10.0.0.2", "folders": ["Documents", 'has "quote"'],
            "excludes": ["*.tmp", 'odd"name'], "bwlimit": 500,
        })
        conf = server.build_lsyncd_conf(s, s["folders"])
        self.assertEqual(conf.count("sync {"), 2)
        self.assertIn('targetdir = "/backup/has \\"quote\\"/"', conf)
        self.assertIn('"odd\\"name"', conf)
        self.assertIn('_extra = { "--out-format=@lsw@0 %i %l %b %n", "--timeout=600", "--whole-file", "--bwlimit=500" }', conf)
        self.assertIn("maxProcesses = 1,", conf)  # default.rsyncssh refuses anything else
        self.assertIn('"--out-format=@lsw@1 %i %l %b %n"', conf)
        self.assertIn("delete = true", conf)
        self.assertIn("init = false", conf)
        self.assertIn(f'ssh = {{ binary = "{server.SSH_WRAPPER}" }}', conf)
        self.assertEqual(conf.count("{"), conf.count("}"))


class ExcludeTest(unittest.TestCase):
    def test_full_paths_apply_to_their_folder_only(self):
        # The excludes exactly as a user typed them: paths as they look on the backup server
        s, _ = server.validate({
            "host": "10.0.0.2", "folders": ["Documents", "Photos"], "target": "/backup",
            "excludes": [
                "/backup/Documents/2) Projects/*/.editorconfig",
                "/backup/Documents/2) Projects/*/nginx/*",
                "/mnt/user/Photos/cache/",
                "Photos/2024/raw/",
                "*.tmp",
                "/Downloads/",
            ],
        })
        self.assertEqual(server.folder_excludes(s, "Documents"),
                         ["/2) Projects/*/.editorconfig", "/2) Projects/*/nginx/*", "*.tmp", "/Downloads/"])
        self.assertEqual(server.folder_excludes(s, "Photos"), ["/cache/", "/2024/raw/", "*.tmp", "/Downloads/"])
        conf = server.build_lsyncd_conf(s, ["Documents", "Photos"])
        documents, photos = conf.split("sync {")[1:]
        self.assertIn("nginx", documents)
        self.assertNotIn("nginx", photos)
        cmd = server.rsync_base(s, "Photos")
        self.assertIn("/2024/raw/", cmd)
        self.assertNotIn("/2) Projects/*/nginx/*", cmd)

    def test_the_deepest_selected_folder_wins(self):
        s, _ = server.validate({"folders": ["Documents", "Documents/2024"],
                                "excludes": ["Documents/2024/drafts/"]}, check_folders=False)
        # validate keeps only the outer folder when both are selected; test the matching itself
        s["folders"] = ["Documents", "Documents/2024"]
        self.assertEqual(server.locate_pattern(s, "Documents/2024/drafts/"), ("Documents/2024", "drafts/"))
        self.assertIsNone(server.locate_pattern(s, "Documents/"))  # the folder itself: a pattern as written

    def test_rsync_skips_what_the_full_path_names(self):
        with tempfile.TemporaryDirectory() as root:
            for d in ("src/2) Projects/web/nginx/site-confs", "src/2) Projects/web/html", "dst"):
                os.makedirs(os.path.join(root, d))
            for f in ("2) Projects/web/nginx/site-confs/default.conf.sample", "2) Projects/web/html/index.html"):
                with open(os.path.join(root, "src", f), "w") as fh:
                    fh.write("x")
            s, _ = server.validate({"folders": ["Documents"], "target": "/backup",
                                    "excludes": ["/backup/Documents/2) Projects/*/nginx/*"]}, check_folders=False)
            s["folders"] = ["Documents"]
            cmd = [c for c in server.rsync_base(s, "Documents") if not c.startswith("--timeout")]
            subprocess.run(cmd + [os.path.join(root, "src") + "/", os.path.join(root, "dst") + "/"], check=True)
            copied = sorted(os.path.relpath(os.path.join(d, f), os.path.join(root, "dst"))
                            for d, _, files in os.walk(os.path.join(root, "dst")) for f in files)
        self.assertEqual(copied, ["2) Projects/web/html/index.html"])


class CleanUpTest(unittest.TestCase):
    """Clean up and Compare, run with real rsync against a local folder instead of the backup server."""

    def setUp(self):
        os.makedirs(server.CONFIG_DIR, exist_ok=True)
        self.root = tempfile.mkdtemp(dir=TMP.name)
        self.main = os.path.join(self.root, "main")
        self.backup = os.path.join(self.root, "backup")
        for d in ("main/Site/html", "main/Site/nginx", "backup/Site/html", "backup/Site/nginx", "backup/Site/old"):
            os.makedirs(os.path.join(self.root, d))
        files = {
            "main/Site/html/index.html": "x", "main/Site/new.txt": "new on main",
            "backup/Site/html/index.html": "x", "backup/Site/old/gone.txt": "deleted on main",
            "backup/Site/stray.txt": "only on backup", "backup/Site/nginx/default.conf.sample": "excluded",
        }
        for name, text in files.items():
            with open(os.path.join(self.root, name), "w") as f:
                f.write(text)
        self.s, _ = server.validate({"host": "10.0.0.2", "folders": ["Site"], "target": self.backup,
                                     "excludes": ["Site/nginx/"]}, check_folders=False)
        self.s["folders"] = ["Site"]
        self.jobs = server.Jobs()
        self.jobs.info = {"folder": "", "state": "running", "kind": "clean", "phase": ""}
        real_run = self.jobs._run_rsync

        def run_locally(cmd, on_line, guard=False):
            cmd = [c.replace(f"{server.SSH_ALIAS}:", "") for c in cmd if not c.startswith("--timeout")]
            return real_run(cmd, on_line, guard)

        self.jobs._run_rsync = run_locally
        self.old = server.source_dir, server.ensure_remote_dirs
        server.source_dir = lambda folder: os.path.join(self.main, folder)
        server.ensure_remote_dirs = lambda s, folders: True

    def tearDown(self):
        server.source_dir, server.ensure_remote_dirs = self.old

    def listing(self):
        top = os.path.join(self.backup, "Site")
        return sorted(os.path.relpath(os.path.join(d, f), top) for d, _, files in os.walk(top) for f in files)

    def test_compare_counts_what_is_only_on_the_backup_but_not_excluded_paths(self):
        ok, _ = self.jobs._compare(self.s, ["Site"])
        self.assertTrue(ok)
        compared = server.load_state()["last_compare"]
        self.assertEqual(compared["extra"], {"Site": 3})  # old/, old/gone.txt and stray.txt; nginx/ is excluded
        self.assertFalse(any("nginx" in entry["line"] for entry in compared["lines"]))

    def test_clean_up_removes_extra_files_keeps_excluded_ones_and_copies_nothing(self):
        ok, message = self.jobs._clean(self.s, ["Site"])
        self.assertTrue(ok, message)
        self.assertEqual(message, "Removed 3 item(s) from the backup that are not on the main server.")
        self.assertEqual(self.listing(), ["html/index.html", "nginx/default.conf.sample"])

    def test_an_empty_folder_on_the_main_server_removes_nothing(self):
        for name in ("html/index.html", "new.txt"):
            os.remove(os.path.join(self.main, "Site", name))
        for name in ("html", "nginx"):
            os.rmdir(os.path.join(self.main, "Site", name))
        ok, message = self.jobs._clean(self.s, ["Site"])
        self.assertFalse(ok)
        self.assertIn("empty on the main server", message)
        self.assertIn("stray.txt", self.listing())

    def test_two_way_folders_are_never_cleaned_up(self):
        s, _ = server.validate({"host": "10.0.0.2", "folders": ["Photos"], "twoway": ["Photos"]})
        old = server.load_settings
        server.load_settings = lambda: s
        try:
            ok, why = server.Jobs().start("clean", ["Photos"])
        finally:
            server.load_settings = old
        self.assertFalse(ok)
        self.assertIn("two-way", why)

    def test_free_space_is_that_of_the_largest_storage(self):
        tb = 10 ** 12
        # As on Unraid: a share on the array alone, one on the array and a pool, a pool on its own
        array = {"total": 6 * tb, "free": 1.19 * tb, "where": "user", "id": "1:1"}
        user_shares = {"total": 6.5 * tb, "free": 1.56 * tb, "where": "user", "id": "1:2"}
        pool = {"total": 0.5 * tb, "free": 0.37 * tb, "where": "cache-nvme", "id": "2:1"}
        folders = [{"disk": array}, {"disk": pool}, {"disk": user_shares}, {"missing": True}, None]
        self.assertEqual(count.largest_storage(folders), [user_shares])
        self.assertEqual(count.largest_storage([{"missing": True}]), [])
        real = count.largest_storage([{"disk": count.disk_usage(TMP.name)}])
        self.assertTrue({"total", "free", "where", "id"} <= set(real[0]))


class SyncStatsTest(unittest.TestCase):
    def test_rsync_summary_is_read_in_any_locale_and_kept_out_of_the_log(self):
        for sep in (",", "."):
            jobs = server.Jobs()
            jobs.info = {"folder": "Photos"}
            jobs.progress = server.new_progress()
            before = list(server.LOG)
            for line in (f"Number of files: 1{sep}107 (reg: 1{sep}103, dir: 3, link: 1)",
                         f"Number of created files: 1{sep}106 (reg: 1{sep}103, dir: 2, link: 1)",
                         "Number of deleted files: 3 (reg: 2, dir: 1)",
                         f"Number of regular files transferred: 1{sep}103",
                         f"Total file size: 4{sep}007 bytes",
                         f"Total transferred file size: 4{sep}003 bytes",
                         "File list generation time: 0,001 seconds",
                         f"sent 61{sep}667 bytes  received 21{sep}035 bytes  165{sep}404,00 bytes/sec",
                         f"total size is 4{sep}007  speedup is 0,05"):
                jobs._on_progress(line)
            self.assertEqual(list(server.LOG), before)
            # Without the folder itself, which rsync counts as one of its folders
            self.assertEqual(jobs.progress["stats"], {"dirs": 2, "files": 1104, "bytes": 4007, "deleted": 3, "copied": 1103})


class CheckFromSyncTest(unittest.TestCase):
    """A full sync with real rsync, then the check after it, against a local folder instead of the backup."""

    def setUp(self):
        CleanUpTest.setUp(self)
        os.symlink("html/index.html", os.path.join(self.main, "Site", "link"))
        self.old_remote = server.ssh, server.REMOTE_COUNT
        server.ssh = lambda command, timeout=60: subprocess.run(["sh", "-c", command], capture_output=True, text=True)
        server.REMOTE_COUNT = os.path.join(APP_DIR, "count.py")

    def tearDown(self):
        CleanUpTest.tearDown(self)
        server.ssh, server.REMOTE_COUNT = self.old_remote

    def test_the_sync_count_is_what_counting_both_servers_finds(self):
        ok, message = self.jobs._full(self.s, ["Site"])
        self.assertTrue(ok, message)
        synced = self.jobs.synced["Site"]
        self.assertEqual(synced["deleted"], 3)  # old/, old/gone.txt and stray.txt; nginx/ is excluded
        ok, message = self.jobs._check(self.s, [], self.jobs.synced)
        self.assertTrue(ok, message)
        self.assertEqual(message, "Identical: no differences found. Counts taken from the sync.")
        state = server.load_state()
        derived = state["counts"]["folders"]["Site"]
        self.assertTrue(derived["from_sync"])
        self.assertEqual(state["last_compare"]["synced"], {"Site": {"copied": synced["copied"], "deleted": 3}})
        self.assertEqual(len(state["counts"]["disks_backup"]), 1)
        # Counting both servers for real finds the same
        ok, _ = self.jobs._count(self.s, ["Site"])
        self.assertTrue(ok)
        counted = server.load_state()["counts"]["folders"]["Site"]
        for side in ("main", "backup"):
            self.assertEqual({k: derived[side][k] for k in ("dirs", "files", "bytes")},
                             {k: counted[side][k] for k in ("dirs", "files", "bytes")}, side)
        self.assertEqual(counted["main"]["files"], 3)  # index.html, new.txt and the link

    def test_a_backup_that_cannot_give_its_free_space_is_counted(self):
        self.jobs._full(self.s, ["Site"])
        old = server.remote_disks
        server.remote_disks = lambda s, folders: (None, "python3: not found")
        try:
            ok, message = self.jobs._check(self.s, [], self.jobs.synced)
        finally:
            server.remote_disks = old
        self.assertTrue(ok, message)
        counted = server.load_state()["counts"]["folders"]["Site"]
        self.assertNotIn("from_sync", counted)
        self.assertEqual(counted["backup"]["files"], 3)

    def test_without_mirrored_deletions_the_backup_is_compared_and_counted(self):
        self.s["delete"] = False
        ok, message = self.jobs._full(self.s, ["Site"])
        self.assertTrue(ok, message)
        self.assertEqual(self.jobs.synced, {})  # rsync did not look at what is only on the backup


class StallTest(unittest.TestCase):
    def test_a_stalled_folder_is_tried_again(self):
        jobs = server.Jobs()
        jobs.info = {"folder": "", "state": "running", "kind": "full", "phase": ""}
        codes = [30, 0]
        calls = []

        def fake_rsync(cmd, on_line, guard=False):
            calls.append((cmd, guard))
            return codes.pop(0)

        jobs._run_rsync = fake_rsync
        old = server.RETRY_DELAY, server.ensure_remote_dirs
        server.RETRY_DELAY, server.ensure_remote_dirs = 0, lambda s, folders: True
        try:
            s, _ = server.validate({"host": "10.0.0.2", "folders": ["Documents"]})
            ok, message = jobs._full(s, ["Documents"])
        finally:
            server.RETRY_DELAY, server.ensure_remote_dirs = old
        self.assertTrue(ok, message)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(guard for _, guard in calls))
        self.assertIn("--timeout=600", calls[0][0])
        self.assertNotIn("--no-inc-recursive", calls[0][0])  # never the whole list up front
        self.assertTrue(any("Trying again, attempt 2 of 3" in e["text"] for e in server.LOG))

    def test_a_stuck_transfer_is_ended(self):
        silent = os.path.join(TMP.name, "silent-rsh")
        with open(silent, "w") as f:
            f.write("#!/bin/sh\nsleep 60\n")  # a connection command that never answers
        os.chmod(silent, 0o755)
        jobs = server.Jobs()
        old = server.RSYNC_TIMEOUT, server.GUARD_GRACE
        server.RSYNC_TIMEOUT, server.GUARD_GRACE = 1, 1
        try:
            start = time.monotonic()
            code = jobs._run_rsync(["rsync", "-a", "-e", silent, server.DATA_DIR + "/Photos/", "host:/x/"],
                                   lambda line: None, guard=True)
        finally:
            server.RSYNC_TIMEOUT, server.GUARD_GRACE = old
        self.assertEqual(code, 30)
        self.assertLess(time.monotonic() - start, 15)
        left = subprocess.run(["pgrep", "-f", silent], capture_output=True, text=True).stdout.strip()
        self.assertEqual(left, "")  # the connection command was ended too

    def test_a_transfer_whose_backup_side_is_gone_is_ended_at_once(self):
        silent = os.path.join(TMP.name, "silent-rsh-2")
        with open(silent, "w") as f:
            f.write("#!/bin/sh\nsleep 60\n")
        os.chmod(silent, 0o755)
        jobs = server.Jobs()
        jobs.progress = server.new_progress()
        old = server.CHECK_BACKUP_AFTER, server.backup_rsyncs
        server.CHECK_BACKUP_AFTER, server.backup_rsyncs = 1, lambda: []  # no rsync left on the backup
        try:
            start = time.monotonic()
            code = jobs._run_rsync(["rsync", "-a", "-e", silent, server.DATA_DIR + "/Photos/", "host:/x/"],
                                   lambda line: None, guard=True)
        finally:
            server.CHECK_BACKUP_AFTER, server.backup_rsyncs = old
        self.assertEqual(code, 30)
        self.assertLess(time.monotonic() - start, 10)  # not the 7 minutes of the general guard
        self.assertEqual(jobs.progress["backup"], "No rsync is running on the backup server.")
        self.assertTrue(any("rsync on the backup server has stopped" in e["text"] for e in server.LOG))

    def test_logging_does_not_wait_for_the_console(self):
        before = server.CONSOLE.qsize()
        server.log("test", "goes to a queue, not straight to stdout")
        self.assertEqual(server.CONSOLE.qsize(), before + 1)
        server.CONSOLE.get_nowait()


class HealthcheckTest(unittest.TestCase):
    def test_backup_health_is_read_without_connecting(self):
        script = os.path.join(APP_DIR, "healthcheck.py")
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            env = {**os.environ, "ROLE": "backup", "SSH_PORT": str(port)}
            self.assertEqual(subprocess.run([sys.executable, script], env=env).returncode, 0)
        env = {**os.environ, "ROLE": "backup", "SSH_PORT": "1"}
        self.assertEqual(subprocess.run([sys.executable, script], env=env).returncode, 1)


class BackupLoadTest(unittest.TestCase):
    def test_whole_files_can_be_switched_off(self):
        on, _ = server.validate({"host": "10.0.0.2", "folders": ["Photos"], "twoway": ["Photos"]})
        off, _ = server.validate({"host": "10.0.0.2", "folders": ["Photos"], "twoway": ["Photos"], "whole_file": False})
        self.assertIn("--whole-file", server.rsync_base(on, "Photos"))
        self.assertNotIn("--whole-file", server.rsync_base(off, "Photos"))
        self.assertNotIn("--whole-file", server.build_lsyncd_conf(off, ["Photos"]))
        self.assertNotIn("-rsync=false", server.build_unison_cmd(off, ["Photos"]))

    def test_unison_pauses_and_continues(self):
        def state(pid):
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0]

        daemon = server.Unison()
        daemon.proc = subprocess.Popen(["sleep", "30"])
        try:
            daemon.pause()
            time.sleep(0.2)
            self.assertEqual((daemon.paused, state(daemon.proc.pid)), (True, "T"))
            daemon.resume()
            time.sleep(0.2)
            self.assertEqual((daemon.paused, state(daemon.proc.pid)), (False, "S"))
            daemon.pause()
            proc = daemon.proc
            daemon.stop()  # stopping also works on a paused process
            self.assertIsNotNone(proc.poll())
        finally:
            if daemon.proc is not None:
                daemon.proc.kill()


class ParallelTest(unittest.TestCase):
    def test_files_at_once_is_for_unison_and_lsyncd_stays_at_one(self):
        s, errors = server.validate({"host": "10.0.0.2", "folders": ["Photos", "Documents"],
                                     "twoway": ["Photos"], "parallel": 2})
        self.assertEqual(errors, [])
        self.assertIn("maxProcesses = 1,", server.build_lsyncd_conf(s, ["Documents"]))
        cmd = server.build_unison_cmd(s, ["Photos"])
        self.assertEqual(cmd[cmd.index("-maxthreads") + 1], "2")
        for wrong in (0, 17, "many"):
            self.assertEqual(len(server.validate({"parallel": wrong})[1]), 1)


class CheckTest(unittest.TestCase):
    """Check runs Compare and then Count; a full sync ends with a Check."""

    class FakeUnison:
        def __init__(self, calls):
            self.calls = calls

        def pause(self):
            self.calls.append("pause")

        def resume(self):
            self.calls.append("resume")

    def setUp(self):
        self.calls = []
        self.jobs = server.Jobs()
        self.jobs.info = {"state": "running"}
        self.s, _ = server.validate({"host": "10.0.0.2", "folders": ["Documents", "Photos"]})
        calls = self.calls
        self.jobs._full = lambda s, folders, kind="full": (calls.append(f"{kind} {folders}") or (True, "Synced."))
        self.jobs._compare = lambda s, folders, synced=None: (calls.append(f"compare {folders}") or (True, "Identical: no differences found."))
        self.jobs._count = lambda s, folders, synced=None: (calls.append(f"count {folders}") or (True, "Both servers counted."))
        self.old = server.unison
        server.unison = self.FakeUnison(calls)

    def tearDown(self):
        server.unison = self.old

    def test_check_compares_then_counts(self):
        self.jobs._run("check", self.s, ["Documents"])
        self.assertEqual(self.calls, ["compare ['Documents']", "count ['Documents']"])  # Unison keeps going
        self.assertEqual(self.jobs.info["state"], "done")
        self.assertEqual(self.jobs.info["message"], "Identical: no differences found. Both servers counted.")

    def test_a_failed_count_fails_the_check_but_keeps_the_comparison(self):
        self.jobs._count = lambda s, folders, synced=None: (False, "The backup server did not answer.")
        self.jobs._run("check", self.s, ["Documents"])
        self.assertEqual(self.jobs.info["state"], "failed")
        self.assertIn("Identical", self.jobs.info["message"])
        self.assertIn("Counting failed: The backup server did not answer.", self.jobs.info["message"])

    def test_a_full_sync_ends_with_a_check_and_pauses_unison_only_while_it_syncs(self):
        self.jobs._run("full", self.s, ["Documents"])
        self.assertEqual(self.calls, ["pause", "full ['Documents']", "resume",
                                      "compare ['Documents', 'Photos']", "count ['Documents', 'Photos']"])
        self.assertEqual(self.jobs.info["message"], "Synced. Identical: no differences found. Both servers counted.")

    def test_folders_the_sync_made_identical_are_not_checked_again(self):
        def full(s, folders, kind="full"):
            self.jobs.synced = {"Documents": {"dirs": 1, "files": 2, "bytes": 3, "copied": 1, "deleted": 0}}
            return True, "Synced."

        self.jobs._full = full
        self.jobs._compare = lambda s, folders, synced=None: (self.calls.append(f"compare {folders} {sorted(synced)}") or (True, "Identical: no differences found."))
        self.jobs._count = lambda s, folders, synced=None: (self.calls.append(f"count {folders} {sorted(synced)}") or (True, "Both servers counted."))
        self.jobs._run("full", self.s, ["Documents"])
        self.assertEqual(self.calls, ["pause", "resume", "compare ['Photos'] ['Documents']", "count ['Photos'] ['Documents']"])

    def test_no_check_after_a_failed_or_scheduled_sync(self):
        self.jobs._full = lambda s, folders, kind="full": (self.calls.append(kind) or (False, "Could not sync."))
        self.jobs._run("full", self.s, ["Documents"])
        self.jobs._run("scheduled", self.s, ["Documents"])
        self.assertEqual(self.calls, ["pause", "full", "resume", "pause", "scheduled", "resume"])

    def test_the_page_can_start_a_check(self):
        self.assertIn("check", server.JOB_NAMES)


class UnisonProgressTest(unittest.TestCase):
    def test_progress_lines_are_read_and_kept_out_of_the_log(self):
        daemon = server.Unison()
        before = list(server.LOG)
        self.assertTrue(daemon.on_line("  37%  12/40  (1.59 GiB of 454.74 GiB)  48.0 MiB/s    02:50:00 ETA"))
        p = daemon.progress
        self.assertEqual((p["percent"], p["done_items"], p["items"]), (37, 12, 40))
        self.assertEqual((p["done"], p["total"], p["speed"], p["eta"]), ("1.59 GiB", "454.74 GiB", "48.0 MiB/s", "02:50:00"))
        # Before the first second there is no speed yet
        self.assertTrue(daemon.on_line("   0%  0/40  (0 B of 454.74 GiB)    --:-- ETA"))
        self.assertEqual((daemon.progress["speed"], daemon.progress["eta"]), ("", "--:--"))
        self.assertTrue(daemon.on_line("[BGN] Copying Photos/a.jpg from /data-rw to //backup-target//backup"))
        self.assertEqual(list(server.LOG), before)
        daemon.on_line("Synchronization complete at 03:01:02  (40 items transferred, 0 skipped, 0 failed)")
        self.assertIsNone(daemon.progress)

    def test_the_file_it_reads_while_looking_for_changes_is_shown_not_logged(self):
        daemon = server.Unison()
        before = list(server.LOG)
        for spinner in "-\\|/":
            self.assertTrue(daemon.on_line(f"{spinner} backup/vm/20261026_0200_vdisk1.img"))
        self.assertEqual(daemon.scanning["path"], "backup/vm/20261026_0200_vdisk1.img")
        self.assertEqual(list(server.LOG), before)
        self.assertFalse(daemon.on_line("Looking for changes"))  # other lines still go to the log
        daemon.on_line("  0%  0/2  (1.3 KiB of 454.74 GiB)  --:-- ETA")
        self.assertIsNone(daemon.scanning)  # copying now


class ScheduledTest(unittest.TestCase):
    def test_scheduled_folders_are_not_watched_live(self):
        s, errors = server.validate({
            "host": "10.0.0.2", "folders": ["Documents", "Photos", "appdata"],
            "scheduled": ["Photos", "appdata", "Elsewhere"], "twoway": ["appdata"], "schedule_hours": 12,
        })
        self.assertEqual(errors, [])
        self.assertEqual(s["scheduled"], ["Photos"])  # two-way wins, unknown folders are dropped
        self.assertEqual(server.mirror_folders(s), ["Documents"])
        self.assertEqual(server.scheduled_folders(s), ["Photos"])
        self.assertEqual(server.folder_mode(s, "Photos"), "scheduled")
        self.assertNotIn("Photos", server.build_lsyncd_conf(s, server.mirror_folders(s)))
        self.assertEqual(len(server.validate({"schedule_hours": 0})[1]), 1)

    def test_due_after_the_interval_or_soon_after_a_failure(self):
        s, _ = server.validate({"schedule_hours": 6})
        now = 1_000_000
        self.assertEqual(server.scheduled_due(s, {}, now), now)
        self.assertEqual(server.scheduled_due(s, {"last_scheduled": {"time": now, "ok": True}}, now), now + 6 * 3600)
        self.assertEqual(server.scheduled_due(s, {"last_scheduled": {"time": now, "ok": False}}, now), now + 1800)


class FullSyncProgressTest(unittest.TestCase):
    def test_progress_while_rsync_lists_the_folder_bit_by_bit(self):
        jobs = server.Jobs()
        jobs.info = {"folder": "Photos", "state": "running", "kind": "full", "phase": ""}
        jobs.progress = server.new_progress()
        before = list(server.LOG)
        jobs._on_progress("sending incremental file list")
        info = jobs.snapshot()  # always the latest count, also when rsync then goes quiet
        self.assertEqual((info["phase"], info["percent"], info["quiet"]), ("Starting", None, 0))
        for i in range(100):
            jobs._on_progress(f"@lsw@ .f          1 0 d/f{i}")
        jobs._on_progress("@lsw@ *deleting   0 0 old")
        jobs._on_progress("     1,000,000  10%   40.00MB/s    0:00:01 (xfr#1, ir-chk=10/300)")
        info = jobs.snapshot()
        # The list is still growing: no total yet, so no percent either
        self.assertEqual((info["phase"], info["items"], info["items_note"], info["checked"], info["percent"]),
                         ("Comparing and sending", 300, "so far", 100, None))
        self.assertEqual((info["bytes"], info["speed"]), (1_000_000, "40.00MB/s"))
        jobs._on_progress("     2,000,000  12%   40.00MB/s    0:00:01 (xfr#2, to-chk=9/400)")
        info = jobs.snapshot()
        self.assertEqual((info["items"], info["items_note"], info["percent"]), (400, "", 25))
        self.assertEqual(list(server.LOG), before)  # none of this goes to the log
        jobs.progress = {}
        self.assertEqual(jobs.snapshot()["phase"], "")  # after rsync, the job's own phase shows again

    def test_the_last_count_gives_an_estimate(self):
        jobs = server.Jobs()
        jobs.info = {"folder": "Photos", "state": "running", "kind": "full", "phase": ""}
        jobs.progress = server.new_progress(expected=1000)
        for i in range(250):
            jobs._on_progress(f"@lsw@ .f          1 0 d/f{i}")
        jobs._on_progress("     1,000  0%   40.00MB/s    0:00:01 (xfr#1, ir-chk=10/300)")
        info = jobs.snapshot()
        self.assertEqual((info["items"], info["items_note"], info["percent"]), (1000, "about", 25))

    def test_what_rsync_waits_for(self):
        self.assertEqual(server.waiting_on("do_select"), "the backup server")
        self.assertEqual(server.waiting_on("do_sys_poll"), "the backup server")
        self.assertEqual(server.waiting_on("fuse_dev_do_read"), "the disk or file system")
        self.assertEqual(server.waiting_on("folio_wait_bit_common"), "the disk or file system")
        self.assertEqual(server.waiting_on("0"), "")
        self.assertEqual(server.waiting_on("hrtimer_nanosleep"), "")

    def test_what_the_backup_waits_for(self):
        describe = server.describe_backup
        waiting = [["S", "do_select"]] * 10
        writing = [["D", "folio_wait_bit_common"]] * 7 + [["R", "0"]] * 3
        found = [{"cpu": 2, "waits": waiting, "file": ""},
                 {"cpu": 30, "waits": writing, "file": "/backup/Documents/Images/.raspios.img.Xy12"}]
        self.assertEqual(describe(found, "/backup"),
                         "On the backup server, rsync waits for its disk (Documents/Images/.raspios.img.Xy12).")
        self.assertIn("connection between them is stuck",
                      describe([{"cpu": 0, "waits": waiting, "file": ""}] * 2, "/backup"))
        busy = describe([{"cpu": 98, "waits": [["R", "0"]] * 10, "file": ""}, {"cpu": 1, "waits": waiting, "file": ""}],
                        "/backup")
        self.assertIn("uses 98% of one CPU core", busy)
        self.assertIn("only use one core", busy)
        self.assertEqual(describe([], "/backup"), "No rsync is running on the backup server.")

    def test_backup_probe_finds_rsync(self):
        fake = os.path.join(TMP.name, "probe", "rsync")
        os.makedirs(os.path.dirname(fake), exist_ok=True)
        with open(fake, "w") as f:
            f.write(f"#!{sys.executable}\nimport sys, time\nf = open(sys.argv[1], 'w')\ntime.sleep(5)\n")
        os.chmod(fake, 0o755)
        target = os.path.join(TMP.name, "probe", "big.img.part")
        proc = subprocess.Popen([fake, target])
        try:
            time.sleep(0.3)
            out = subprocess.run([sys.executable, "-c", server.BACKUP_PROBE], capture_output=True, text=True)
            found = [r for r in json.loads(out.stdout) if r["file"] == target]
            self.assertEqual(len(found), 1)
        finally:
            proc.kill()
            proc.wait()

    def test_where_rsync_is(self):
        folder = os.path.join(server.DATA_DIR, "Documents", "2024")
        proc = subprocess.Popen([sys.executable, "-c", "import os, sys, time; fd = os.open(sys.argv[1], os.O_RDONLY); time.sleep(5)", folder])
        try:
            time.sleep(0.3)
            self.assertEqual(server.rsync_activity(proc.pid)["now_at"], "Documents/2024")
        finally:
            proc.kill()
            proc.wait()

    def test_expected_items_come_from_the_last_count(self):
        os.makedirs(server.CONFIG_DIR, exist_ok=True)
        server.update_state(counts={"folders": {"A": {"main": {"dirs": 9, "files": 90}}}})
        try:
            self.assertEqual((server.Jobs._expected_items("A"), server.Jobs._expected_items("B")), (100, 0))
        finally:
            server.update_state(counts=None)


class TwoWayTest(unittest.TestCase):
    def test_twoway_must_be_a_selected_folder(self):
        s, errors = server.validate({"folders": ["Documents", "Photos"], "twoway": ["Photos", "Elsewhere"]})
        self.assertEqual((s["twoway"], errors), (["Photos"], []))

    def test_twoway_needs_write_access(self):
        old = server.DATA_RW_DIR
        server.DATA_RW_DIR = "/does/not/exist"
        try:
            _, errors = server.validate({"folders": ["Photos"], "twoway": ["Photos"]})
        finally:
            server.DATA_RW_DIR = old
        self.assertEqual(len(errors), 1)
        self.assertIn("/mnt-rw", errors[0])

    def test_twoway_folders_are_left_out_of_lsyncd(self):
        s, _ = server.validate({"host": "10.0.0.2", "folders": ["Documents", "Photos"], "twoway": ["Photos"]})
        self.assertEqual(server.mirror_folders(s), ["Documents"])
        self.assertEqual(server.twoway_folders(s), ["Photos"])
        conf = server.build_lsyncd_conf(s, server.mirror_folders(s))
        self.assertIn("Documents", conf)
        self.assertNotIn("Photos", conf)

    def test_unison_command(self):
        s, _ = server.validate({
            "host": "10.0.0.2", "folders": ["Photos"], "twoway": ["Photos"],
            "excludes": ["*.tmp", "cache/", "/Downloads/", "a/b"],
        })
        cmd = server.build_unison_cmd(s, ["Photos"])
        self.assertEqual(cmd[:3], ["unison", server.DATA_RW_DIR, "ssh://backup-target//backup"])
        self.assertEqual(cmd[cmd.index("-path") + 1], "Photos")
        for flag in ("-batch", "-copyonconflict", "-times", "-numericids"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("-repeat") + 1], "watch+86400")
        self.assertIn("-ignorelocks", cmd)  # locks left by an interrupted run must not stop it
        self.assertIn("-ignoreinodenumbers=true", cmd)  # Unraid's user shares do not keep inode numbers
        self.assertEqual(cmd[cmd.index("-maxthreads") + 1], "4")
        self.assertIn("-rsync=false", cmd)
        self.assertNotIn("false", cmd)  # never a loose argument, Unison would take it for a root
        self.assertEqual(cmd[cmd.index("-prefer") + 1], "newer")
        self.assertEqual(cmd[cmd.index("-sshcmd") + 1], server.SSH_WRAPPER)
        ignores = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-ignore"]
        self.assertEqual(ignores, ["Name *.tmp", "Name cache", "Path Photos/Downloads", "Path Photos/a/b"])
        self.assertNotIn("-follow", cmd)


class ShortcutTest(unittest.TestCase):
    def test_browse_follows_relative_shortcuts(self):
        entries = {d["name"]: d for d in server.browse("")["dirs"]}
        self.assertEqual(entries["appdata"]["link"], "../cache/appdata/")
        self.assertFalse(entries["appdata"]["broken"])
        self.assertTrue(entries["appdata"]["children"])
        self.assertTrue(entries["gone"]["broken"])
        self.assertNotIn("link", entries["Photos"])
        self.assertEqual([d["name"] for d in server.browse("appdata")["dirs"]], ["plex"])

    def test_shortcut_can_be_selected_and_counted(self):
        s, errors = server.validate({"folders": ["appdata"]})
        self.assertEqual((s["folders"], errors), (["appdata"], []))
        with open(os.path.join(TMP.name, "cache", "appdata", "plex", "library.db"), "w") as f:
            f.write("x")
        counted = count.count_tree(server.source_dir("appdata"))
        self.assertEqual((counted["dirs"], counted["files"]), (1, 1))

    def test_broken_shortcut_explains_the_fix(self):
        _, errors = server.validate({"folders": ["gone"]})
        self.assertIn("shortcut to ../nopool/gone/", errors[0])
        self.assertIn("/mnt", errors[0])

    def test_unison_follows_a_shortcut(self):
        s, _ = server.validate({"host": "10.0.0.2", "folders": ["appdata"], "twoway": ["appdata"]})
        cmd = server.build_unison_cmd(s, ["appdata"])
        self.assertEqual(cmd[cmd.index("-follow") + 1], "Path appdata")

    def test_first_dir_prefers_an_existing_candidate(self):
        os.environ.pop("LSYNCD_WEBUI_TEST_DIR", None)
        self.assertEqual(server.first_dir("LSYNCD_WEBUI_TEST_DIR", ["/does/not/exist", TMP.name]), TMP.name)
        self.assertEqual(server.first_dir("LSYNCD_WEBUI_TEST_DIR", ["/nope1", "/nope2"]), "/nope2")
        os.environ["LSYNCD_WEBUI_TEST_DIR"] = "/chosen"
        try:
            self.assertEqual(server.first_dir("LSYNCD_WEBUI_TEST_DIR", [TMP.name]), "/chosen")
        finally:
            del os.environ["LSYNCD_WEBUI_TEST_DIR"]


class TransferTest(unittest.TestCase):
    def test_full_sync_reports_sent_files_without_logging_them(self):
        jobs = server.Jobs()
        jobs.info = {"folder": "Photos"}
        jobs.progress = server.new_progress()
        before = list(server.LOG)
        jobs._on_progress("@lsw@ <f+++++++++ 1234 1234 2024/img 1.jpg")
        jobs._on_progress("@lsw@ cd+++++++++ 0 0 2024/")
        jobs._on_progress("@lsw@ *deleting   0 0 old.jpg")
        self.assertEqual(list(server.LOG), before)
        last = server.transfer.last_file
        self.assertEqual((last["path"], last["size"], last["direction"]), ("Photos/2024/img 1.jpg", 1234, "to backup"))

    def test_lsyncd_lines_name_their_folder(self):
        daemon = server.Lsyncd()
        daemon.synced = ["Documents", "Photos"]
        self.assertTrue(daemon.on_line("@lsw@1 <f.st...... 10 3 a.txt"))
        self.assertEqual(server.transfer.last_file["path"], "Photos/a.txt")
        self.assertFalse(daemon.on_line("Normal: Calling rsync with filter-list of new/modified files/dirs"))

    def test_unison_reports_direction(self):
        daemon = server.Unison()
        daemon.on_line("[BGN] Copying Photos/x y.jpg from //backup-target//backup to /data-rw")
        daemon.on_line("[END] Copying Photos/x y.jpg")
        self.assertEqual(server.transfer.last_file["path"], "Photos/x y.jpg")
        self.assertEqual(server.transfer.last_file["direction"], "to main")
        daemon.on_line("[BGN] Updating file Photos/z from /data-rw to //backup-target//backup")
        daemon.on_line("[END] Updating file Photos/z")
        self.assertEqual(server.transfer.last_file["direction"], "to backup")

    def test_speed_counts_what_ssh_writes(self):
        # A process named ssh that writes what it reads, like ssh writes to the network.
        # A script, not a link to cat: multi-call coreutils (uutils) refuse to run under another name.
        fake = os.path.join(TMP.name, "bin", "ssh")
        os.makedirs(os.path.dirname(fake), exist_ok=True)
        with open(fake, "w") as f:
            f.write(f"#!{sys.executable}\nimport os\nout = os.open(os.devnull, os.O_WRONLY)\n"
                    "while data := os.read(0, 1 << 16):\n    os.write(out, data)\n")
        os.chmod(fake, 0o755)
        monitor = server.Transfer()
        monitor.sample()
        proc = subprocess.Popen([fake], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        try:
            monitor.sample()
            proc.stdin.write(bytes(5 << 20))
            proc.stdin.flush()
            time.sleep(0.3)
            monitor.sample()
        finally:
            proc.stdin.close()
            proc.wait()
        self.assertGreaterEqual(monitor.total, 5 << 20)
        self.assertGreater(monitor.speed(), 0)


class SpeedTestTest(unittest.TestCase):
    def test_each_link_is_measured(self):
        self.assertGreater(speedtest.network(run_here, "127.0.0.1", seconds=0.3)["bps"], 0)
        self.assertGreater(speedtest.ssh_pipe(run_here, "aes128-gcm@openssh.com", seconds=0.3)["bps"], 0)
        with tempfile.TemporaryDirectory() as target:
            disk = speedtest.remote_disk(run_here, target, size_mb=8)
            self.assertEqual(disk["bytes"], 8 << 20)
            self.assertGreater(disk["bps"], 0)
            self.assertEqual(os.listdir(target), [])
        self.assertIn("error", speedtest.remote_disk(run_here, "/does/not/exist", size_mb=1))

    def test_failures_are_reported(self):
        failing = lambda command, options=(): ["sh", "-c", "echo 'no matching cipher found' >&2; exit 255"]
        self.assertEqual(speedtest.ssh_pipe(failing, "x", seconds=0.3)["error"], "no matching cipher found")
        self.assertIn("error", speedtest.network(failing, "127.0.0.1", seconds=0.3))

    def test_verdict(self):
        self.assertEqual(speedtest.verdict(110e6, 100e6, 30e6), "disk")
        self.assertEqual(speedtest.verdict(110e6, 40e6, 200e6), "encryption")
        self.assertEqual(speedtest.verdict(25e6, 24e6, 200e6), "network")
        self.assertEqual(speedtest.verdict(None, 24e6, None), "network")
        self.assertEqual(speedtest.verdict(110e6, 40e6, 200e6, encrypted=False), "transport")

    def test_fastest_cipher_goes_into_the_ssh_config(self):
        os.makedirs(server.SSH_DIR, exist_ok=True)
        s, _ = server.validate({"host": "10.0.0.2"})
        try:
            server.update_state(speedtest={"cipher": "aes128-gcm@openssh.com"})
            server.write_ssh_config(s)
            with open(server.SSH_CONFIG) as f:
                self.assertIn("    Ciphers ^aes128-gcm@openssh.com\n", f.read())
            server.update_state(speedtest={"cipher": "x\n    ProxyCommand evil"})
            server.write_ssh_config(s)
            with open(server.SSH_CONFIG) as f:
                text = f.read()
            self.assertNotIn("Ciphers", text)
            self.assertNotIn("ProxyCommand", text)
        finally:
            server.update_state(speedtest=None)


class PlainTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(dir=TMP.name)
        for name in ("good", "bad"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", os.path.join(cls.dir, name)], check=True)
        with open(os.path.join(cls.dir, "good.pub")) as f:
            good = f.read().strip()
        signers = os.path.join(cls.dir, "signers")
        with open(signers, "w") as f:
            f.write(plain.allowed_signers(['from="10.0.0.1" ' + good]))
        cls.server = plain.Server(0, signers, log=lambda message: None)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.key = os.path.join(cls.dir, "good")
        cls.conf = os.path.join(cls.dir, "plain.json")
        with open(cls.conf, "w") as f:
            f.write('{"host": "127.0.0.1", "port": %d, "key": "%s"}' % (cls.server.port, cls.key))

    def client(self, *args, data=b""):
        return subprocess.run([sys.executable, os.path.join(APP_DIR, "plain.py"), "client", self.conf, *args],
                              input=data, capture_output=True, timeout=30)

    def test_command_is_found_like_ssh_does(self):
        cases = [
            (["-F", "cfg", "backup-target", "rsync", "--server", "."], "rsync --server ."),
            (["-l", "root", "-p2222", "backup-target", "-e", "none", "unison", "-server"], "unison -server"),
            (["-c", "aes128-gcm@openssh.com", "-o", "Compression=no", "-q", "backup-target", "cat > /dev/null"], "cat > /dev/null"),
            (["backup-target", "--", "ls"], "ls"),
            (["-v", "backup-target"], ""),
        ]
        for args, command in cases:
            self.assertEqual(plain.command_from_ssh_args(args), command, args)

    def test_a_busy_reader_is_not_a_dead_connection(self):
        sock = plain.connect("127.0.0.1", self.server.port, self.key, "true")
        with sock:
            self.assertEqual(sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 1)
            if hasattr(socket, "TCP_USER_TIMEOUT"):  # would end a connection whose reader is busy scanning
                self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT), 0)

    def test_output_errors_and_exit_code_come_back(self):
        code, out, err = plain.call("127.0.0.1", self.server.port, self.key, "echo connected; echo oops >&2; exit 3")
        self.assertEqual((code, out, err), (3, "connected\n", "oops\n"))

    def test_only_the_allowed_key_gets_in(self):
        with self.assertRaises(plain.PlainError) as caught:
            plain.call("127.0.0.1", self.server.port, os.path.join(self.dir, "bad"), "echo hi")
        self.assertIn("AUTHORIZED_KEY", str(caught.exception))

    def test_closed_port_is_explained(self):
        with self.assertRaises(plain.PlainError) as caught:
            plain.call("127.0.0.1", 1, self.key, "echo hi")
        self.assertIn("up to date", str(caught.exception))

    def test_client_passes_input_through_like_ssh(self):
        result = self.client("-F", "x", "backup-target", "wc", "-c", data=b"x" * 3_000_000)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, b"3000000"))
        self.assertEqual(self.client("backup-target", "exit 24").returncode, 24)
        self.assertEqual(self.client("backup-target", "head -c 5000000 /dev/zero").stdout, bytes(5_000_000))

    def test_a_slow_reader_does_not_get_the_command_stopped(self):
        # rsync on the backup makes its input non-blocking. Its input is the connection itself,
        # so the backup side's own writes to that connection then fail with "try again" when
        # the main server reads slowly. That must mean wait, not "connection lost, stop rsync".
        command = ("python3 -c 'import os, sys; os.set_blocking(0, False); "
                   "sys.stdout.buffer.write(bytes(30_000_000))'")
        sock = plain.connect("127.0.0.1", self.server.port, self.key, command)
        received, code = 0, None
        with sock:
            time.sleep(2)  # the main server is busy and does not read for a moment
            sock.settimeout(20)
            try:
                while code is None:
                    kind, data = plain.recv_frame(sock)
                    if kind == b"O":
                        received += len(data)
                    elif kind == b"X":
                        code = plain.struct.unpack(">i", data)[0]
            except (EOFError, OSError):
                pass
        self.assertEqual((received, code), (30_000_000, 0))

    def test_sending_waits_and_gives_up_only_when_told(self):
        a, b = socket.socketpair()
        with a, b:
            a.setblocking(False)  # as rsync leaves the shared connection
            calls = []

            def give_up():
                calls.append(1)
                return len(calls) > 2  # nobody reads b; keep waiting twice, then give up

            with self.assertRaises(TimeoutError):
                plain.send_frame_waiting(a, b"O", bytes(20_000_000), give_up)
            self.assertEqual(len(calls), 3)

    def test_client_ends_when_the_connection_breaks(self):
        # A backup side that logs in, takes some input and then drops the connection hard
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]

        def backup():
            conn, _ = server.accept()
            plain.send_frame(conn, b"H", b"nonce")
            plain.recv_frame(conn)
            plain.send_frame(conn, b"K")
            conn.recv(100_000)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, plain.struct.pack("ii", 1, 0))
            conn.close()  # reset, no exit code
            server.close()

        threading.Thread(target=backup, daemon=True).start()
        conf = os.path.join(self.dir, "drop.json")
        with open(conf, "w") as f:
            f.write('{"host": "127.0.0.1", "port": %d, "key": "%s"}' % (port, self.key))
        with open("/dev/zero", "rb") as endless:
            start = time.monotonic()
            result = subprocess.run([sys.executable, os.path.join(APP_DIR, "plain.py"), "client", conf,
                                     "backup-target", "cat > /dev/null"], stdin=endless,
                                    capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 255)
        self.assertLess(time.monotonic() - start, 15)
        self.assertIn(b"connection to the backup server was lost", result.stderr)

    def test_non_blocking_pipes_like_rsync_hands_out(self):
        # A slow reader on a non-blocking stdout, and input that arrives in pieces on a non-blocking stdin
        out_r, out_w = os.pipe()
        in_r, in_w = os.pipe()
        os.set_blocking(out_w, False)
        os.set_blocking(in_r, False)
        proc = subprocess.Popen([sys.executable, os.path.join(APP_DIR, "plain.py"), "client", self.conf,
                                 "backup-target", "wc -c; head -c 3000000 /dev/zero"], stdin=in_r, stdout=out_w)
        os.close(out_w)
        os.close(in_r)
        for _ in range(3):
            time.sleep(0.2)
            os.write(in_w, b"x" * 1000)
        os.close(in_w)
        time.sleep(0.5)  # let the output pile up first
        received = b""
        while chunk := os.read(out_r, 1 << 16):
            received += chunk
        os.close(out_r)
        self.assertEqual(proc.wait(timeout=30), 0)
        self.assertEqual(received, b"3000\n" + bytes(3_000_000))

    def test_wrapper_uses_plain_only_when_switched_on(self):
        s, _ = server.validate({"host": "127.0.0.1", "encryption": "none", "plain_port": self.server.port})
        server.ensure_key()
        server.write_ssh_config(s)
        try:
            with open(server.PLAIN_CONFIG) as f:
                self.assertEqual(f.read().count(str(self.server.port)), 1)
            result = subprocess.run(["ssh", "backup-target", "echo", "via", "plain"], capture_output=True, text=True, timeout=30,
                                    env={**os.environ, "LSYNCD_WEBUI_REAL_SSH": "/bin/false"})
            # The wrapper signs with the container's own key, which this test server does not know
            self.assertIn("AUTHORIZED_KEY", result.stderr)
            self.assertEqual(server.check_plain(s)[:31], "Encryption was not turned off. ")
        finally:
            server.write_ssh_config(server.validate({"host": "127.0.0.1"})[0])
        self.assertFalse(os.path.exists(server.PLAIN_CONFIG))

    def test_settings(self):
        s, errors = server.validate({"encryption": "none", "plain_port": 70000})
        self.assertEqual((s["encryption"], s["plain_port"], len(errors)), ("none", 2223, 1))
        self.assertEqual(server.validate({"encryption": "rot13"})[0]["encryption"], "ssh")

    def test_transfer_monitor_sees_the_plain_client(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)", "plain.py", "client"])
        try:
            time.sleep(0.2)
            self.assertIn(str(proc.pid), [pid for pid, _ in server.transport_counters()])
        finally:
            proc.kill()
            proc.wait()


class CountTest(unittest.TestCase):
    def test_counts_respect_excludes(self):
        with tempfile.TemporaryDirectory() as root:
            for d in ("a", "a/cache", "b"):
                os.makedirs(os.path.join(root, d))
            for f, size in (("top.txt", 3), ("a/keep.txt", 5), ("a/skip.tmp", 7), ("a/cache/x", 1), ("b/y", 2)):
                with open(os.path.join(root, f), "w") as fh:
                    fh.write("x" * size)
            everything = count.count_tree(root)
            self.assertEqual((everything["dirs"], everything["files"], everything["bytes"]), (3, 5, 18))
            filtered = count.count_tree(root, ["*.tmp", "cache/", "/top.txt"])
            self.assertEqual((filtered["dirs"], filtered["files"], filtered["bytes"]), (2, 2, 7))

    def test_missing_folder(self):
        self.assertEqual(count.count_tree("/does/not/exist"), {"missing": True})


if __name__ == "__main__":
    unittest.main()
