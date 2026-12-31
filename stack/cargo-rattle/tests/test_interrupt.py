# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

"""Tests for Ctrl+C in `doctor`, `bench` and `test --doc`: one word, exit status 130, and nothing left running.

Each test runs the real script in a session of its own and sends SIGINT to its group, as a terminal does.
The compiler is a shell script that writes its process id and then waits, and it ignores the signal: what runs has to be stopped.

Run: python3 -m unittest discover -s tests -v
"""

import concurrent.futures
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from test_cargo_rattle import cargo_rattle

SCRIPT = Path(__file__).resolve().parent.parent / "cargo-rattle"
MANIFEST = '{"name": "tiny", "version": "0.1.0", "crates": {"tiny": {"path": ".", "deps": ["std"]}}}'


def runs(pid):
    """Whether the process still runs. One that has ended and waits for its parent (`Z`) does not."""
    state = subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


@unittest.skipIf(os.name == "nt" or shutil.which("ps") is None, "needs a POSIX shell, process groups and ps")
class Interrupt(unittest.TestCase):
    def setUp(self):
        # Of a job in the background (`&`) too, which starts with SIGINT ignored: a test that waits for it would never end.
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.started = self.tmp / "started"
        self.compiler = self.tmp / "compiler"
        (self.compiler / "std").mkdir(parents=True)
        for name in ("core", "alloc", "std"):
            (self.compiler / "std" / (name + ".rti")).write_bytes(b"")
        exe = self.compiler / "rattle"
        exe.write_text('#!/bin/sh\n[ "$1" = build ] || { echo usage; exit 0; }\ntrap "" INT\necho $$ >> "%s"\nexec sleep 60\n' % self.started, encoding="utf-8")
        exe.chmod(0o755)
        self.package = self.tmp / "tiny"
        for name in ("benches", "fuzz/fuzz_targets", "src"):
            (self.package / name).mkdir(parents=True)
        (self.package / "Rattle.json").write_text(MANIFEST, encoding="utf-8")
        (self.package / "benches" / "slow.rt").write_text("fn main() {}\n", encoding="utf-8")
        (self.package / "fuzz" / "fuzz_targets" / "slow.rt").write_text("fn main() {}\n", encoding="utf-8")
        example = "/// ```\n/// assert!(true);\n/// ```\npub fn f%d() {}\n"
        (self.package / "src" / "lib.rt").write_text("".join(example % i for i in range(3)), encoding="utf-8")

    def pids(self):
        text = self.started.read_text(encoding="utf-8") if self.started.is_file() else ""
        return [int(line) for line in text.splitlines(keepends=True) if line.endswith("\n")]

    def interrupted(self, *argv):
        """Runs the command, sends Ctrl+C when the compiler works, and returns what the command said last."""
        env = dict(os.environ, RATTLE_COMPILER=str(self.compiler), HOME=str(self.tmp))
        # A shell starts what it runs in the background (`&`) with SIGINT ignored, and a child would keep that.
        run = subprocess.Popen([sys.executable, str(SCRIPT), *argv], cwd=self.package, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(run.stdout.close)
        self.addCleanup(run.stderr.close)
        try:
            end = time.monotonic() + 60
            while not self.pids():
                self.assertIsNone(run.poll(), "it ended before it started the compiler")
                self.assertLess(time.monotonic(), end, "the compiler was not started")
                time.sleep(0.02)
            os.killpg(run.pid, signal.SIGINT)
            _, said = run.communicate(timeout=30)
        finally:
            if run.poll() is None:
                run.kill()
            for pid in self.pids():
                self.addCleanup(self.kill, pid)
        self.assertNotIn("Traceback", said)
        self.assertEqual((run.returncode, said.splitlines()[-1:]), (130, ["interrupted"]))
        # The system may take a moment to end what was stopped. What was forgotten sleeps for a minute.
        end = time.monotonic() + 10
        while any(runs(pid) for pid in self.pids()) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual([pid for pid in self.pids() if runs(pid)], [])

    @staticmethod
    def kill(pid):
        if runs(pid):
            os.kill(pid, signal.SIGKILL)

    def test_doctor_stops_its_trial_build(self):
        self.interrupted("doctor")

    def test_bench_says_one_word(self):
        self.interrupted("bench")

    def test_fuzz_stops_its_build(self):
        self.interrupted("fuzz", "run", "slow")

    def test_ctrl_c_while_a_program_is_started_ends_it(self):
        popen, started = subprocess.Popen, []

        def interrupted_popen(_, **options):
            """Starts a program, and gets a Ctrl+C before anybody knows its process."""
            started.append(popen(["/bin/sh", "-c", 'trap "" INT; exec sleep 60'], **options))
            os.kill(os.getpid(), signal.SIGINT)
            return started[-1]

        compiler = types.SimpleNamespace(exe=self.compiler / "rattle")
        for name, start in (
                ("build", lambda: cargo_rattle.run_compiler(["rattle"], self.tmp)),
                ("a run of bench", lambda: cargo_rattle._run_once("slow", self.tmp)),
                ("a run of fuzz", lambda: cargo_rattle.fuzz_run_input("slow", self.tmp, b"", 60)),
                ("doctor", lambda: cargo_rattle._doctor_step(["build"], self.tmp, compiler))):
            with self.subTest(name):
                before = signal.getsignal(signal.SIGINT)
                with mock.patch.object(cargo_rattle.subprocess, "Popen", interrupted_popen):
                    self.assertRaises(KeyboardInterrupt, start)
                self.addCleanup(self.kill, started[-1].pid)
                self.assertFalse(runs(started[-1].pid))
                self.assertIs(signal.getsignal(signal.SIGINT), before)

    def test_ctrl_c_just_before_a_wait_ends_the_wait(self):
        never = concurrent.futures.Future()
        # A signal that another thread takes does not wake the main one, as if it had come just before the wait.
        thread = threading.Timer(0.2, lambda: signal.pthread_kill(threading.get_ident(), signal.SIGINT))
        in_time = threading.Timer(20, never.set_result, [None])
        self.addCleanup(in_time.cancel)
        with self.assertRaises(KeyboardInterrupt):  # on a busy machine it can come before the loop
            in_time.start()
            thread.start()
            for _ in cargo_rattle.each_done([never]):
                pass
        self.assertFalse(never.done())

    def test_ctrl_c_just_before_the_wait_for_a_program_ends_it(self):
        thread = threading.Timer(0.5, lambda: signal.pthread_kill(threading.get_ident(), signal.SIGINT))
        start = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            thread.start()
            cargo_rattle.run_program(["/bin/sh", "-c", 'trap "" INT; exec sleep 20'], 60, stderr=subprocess.PIPE)
        self.assertLess(time.monotonic() - start, 10)

    def test_a_program_that_writes_slowly_is_read_to_its_end(self):
        """`run_program` reads in short waits: none of them may lose a part."""
        script = "for i in 1 2 3; do echo out$i; echo err$i >&2; sleep 0.4; done; exit 3"
        done = cargo_rattle.run_program(["/bin/sh", "-c", script], 60, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (3, "out1\nout2\nout3\n", "err1\nerr2\nerr3\n"))
        with self.assertRaises(subprocess.TimeoutExpired):
            cargo_rattle.run_program(["/bin/sh", "-c", "exec sleep 20"], 0.7, stdout=subprocess.PIPE)

    def test_ctrl_c_just_before_test_waits_ends_the_tests(self):
        program = self.tmp / "tests"
        program.write_text('#!/bin/sh\ntrap "" INT\nexec sleep 20\n', encoding="utf-8")
        program.chmod(0o755)
        job = types.SimpleNamespace(project=types.SimpleNamespace(folder=self.tmp))
        run = cargo_rattle._TestRun(job, None, types.SimpleNamespace(threads=2), False)
        run.one = lambda test: (run.process(program, test, None), "", "")
        thread = threading.Timer(0.5, lambda: signal.pthread_kill(threading.get_ident(), signal.SIGINT))
        start = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            thread.start()
            run.run([("a", "a", "passes"), ("b", "b", "passes"), ("c", "c", "passes")])
        self.assertLess(time.monotonic() - start, 10)

    def test_ctrl_c_in_a_wait_gives_the_locks_back(self):
        """Else the thread that ends the future waits for its lock, and the command never ends."""
        future, enter, sent = concurrent.futures.Future(), threading.Condition.__enter__, []

        def interrupted_enter(condition):
            result = enter(condition)
            if not sent:
                sent.append(True)
                os.kill(os.getpid(), signal.SIGINT)
            return result

        with mock.patch.object(threading.Condition, "__enter__", interrupted_enter), self.assertRaises(KeyboardInterrupt):
            list(cargo_rattle.each_done([future]))
        thread = threading.Thread(target=future.set_result, args=[None], daemon=True)
        thread.start()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())

    def test_the_time_limit_of_an_example_holds_when_its_child_goes_on(self):
        start = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            cargo_rattle._DocProcesses().run(["/bin/sh", "-c", "sleep 20 & sleep 20"], 0.5)
        self.assertLess(time.monotonic() - start, 10)

    def test_doc_tests_that_wait_do_not_run(self):
        self.interrupted("test", "--doc", "--jobs", "1")


if __name__ == "__main__":
    unittest.main()
