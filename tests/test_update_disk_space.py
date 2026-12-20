"""Exercise the updater's disk-space block without updating the host.

Run with: python3 -m unittest discover -s tests -v
BusyBox cases are skipped when busybox is not installed.
"""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


class UpdateDiskSpaceTest(unittest.TestCase):
    def extract_block(self, script):
        # Never execute an expanded block if either boundary moves.
        start = "# Find largest log file and remove\n"
        end = 'echo "Starting update'
        self.assertEqual(script.count(start), 1)
        self.assertEqual(script.count(end), 1)
        block, marker, _ = script.split(start, 1)[1].partition(end)
        self.assertTrue(marker and block.strip())
        return block

    def test_extraction_boundaries(self):
        start = "# Find largest log file and remove\n"
        end = 'echo "Starting update'
        for text in (start, end, end + start, start + end, start + start + end,
                     start + end + end):
            with self.subTest(text=text), self.assertRaises(AssertionError):
                self.extract_block(text)

    def run_check(self, df_body, available=None):
        script = (Path(__file__).resolve().parents[1]
                  / "update/service-runner-update.sh").read_text()
        block = self.extract_block(script)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, body in {
                "df": df_body,
                # Never run sudo, find or truncate against real log files.
                "sudo": 'printf "%s\\n" "$*" >> "$CALL_LOG"\n'
                        'if [ "$1" = find ]; then printf "100\\t/fake/log\\n"; fi\n',
            }.items():
                path = root / name
                path.write_text("#!/bin/sh\n" + body)
                path.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       CALL_LOG=str(root / "calls"), LC_ALL="C",
                       BLOCK_SIZE="1M", POSIXLY_CORRECT="1")
            result = subprocess.run(
                ["bash", "-c", block + '\nprintf "AVAILABLE=%s\\n" "$varlog_available"'],
                env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = (root / "calls").read_text() if (root / "calls").exists() else ""
            if available is not None:
                self.assertIn(f"AVAILABLE={available}\n", result.stdout)
            return result, calls

    def check_real_df(self, command):
        # Compare with the exact same reading, even on a nearly full host.
        with tempfile.TemporaryDirectory() as directory:
            reading = Path(directory) / "reading"
            output = shlex.quote(str(reading))
            body = ('[ "$*" = "-Pk /var/log" ] && [ "$LC_ALL" = C ] && '
                    '[ -z "$POSIXLY_CORRECT" ] || exit 2\n'
                    + shlex.join(command) + f' "$@" > {output} || exit 1\n'
                    f'cat {output}\n')
            result, calls = self.run_check(body)
            self.assertEqual(result.stderr, "")
            fields = reading.read_text().splitlines()[-1].split()
        if len(fields) == 6:
            self.assertIn(f"AVAILABLE={fields[3]}\n", result.stdout)
            self.assertEqual("truncate -s 0 /fake/log" in calls, int(fields[3]) < 1024)
        else:
            self.assertIn("AVAILABLE=\n", result.stdout)
            self.assertEqual(calls, "")

    def test_gnu_df_with_non_default_block_size(self):
        self.check_real_df([shutil.which("df")])

    @unittest.skipUnless(shutil.which("busybox"), "BusyBox not installed")
    def test_busybox_df(self):
        self.check_real_df([shutil.which("busybox"), "df"])

    def test_free_space_threshold(self):
        for free in (0, 1023, 1024, 2048):
            with self.subTest(free=free):
                # -P prevents long filesystem names wrapping onto two lines.
                body = ('[ "$1" = -Pk ] || exit 2\n'
                        "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n"
                        f"/a/very/long/filesystem/name 4096 2048 {free} 50%% /var/log\\n'\n")
                result, calls = self.run_check(body, str(free))
                self.assertEqual(result.stderr, "")
                self.assertEqual("truncate -s 0 /fake/log" in calls, free < 1024)

    def test_unreliable_measurements_do_not_trigger_cleanup(self):
        low = "/dev/root 9000 8988 12 99% /"
        for row, status in (("/dev/two words 9000 77 8192 1% /", 0),
                            (low, 1), (low + "\n" + low, 0),
                            ("/dev/root 9000 77 - 1% /", 0),
                            ("/dev/root 9000 77 12 1%", 0),
                            ("/dev/root bad 77 12 1% /", 0),
                            ("/dev/root 9000 77 12 bad /", 0)):
            with self.subTest(row=row, status=status):
                data = "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                body = "printf '%s' " + shlex.quote(data + row + "\n") + f"\nexit {status}\n"
                result, calls = self.run_check(body, "")
                self.assertEqual(result.stderr, "")
                self.assertEqual(calls, "")

    def test_df_failure_does_not_truncate_or_compare_an_empty_value(self):
        result, calls = self.run_check('echo "df: cannot read filesystem" >&2\nexit 1\n', "")
        self.assertIn("df: cannot read filesystem", result.stderr)
        self.assertNotIn("integer expression expected", result.stderr)
        self.assertEqual(calls, "")


if __name__ == "__main__":
    unittest.main()
