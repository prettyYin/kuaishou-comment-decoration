"""Local, line-delimited inference workers shared by backfill and rendering."""
import json
import os
from pathlib import Path
import subprocess
import threading

ROOT = Path(__file__).resolve().parents[2]


def child_env():
    # Do not forward service, database or developer credentials to inference tools.
    names = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE", "APPDATA",
             "LOCALAPPDATA", "PROGRAMDATA", "COMSPEC", "SYSTEMDRIVE", "HOMEPATH", "HOMEDRIVE",
             "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in names}
    return dict(env, PYTHONUTF8="1", PYTHONUNBUFFERED="1")


class Processor:
    def __init__(self, binary, module, *params):
        self.command = [str(binary), "-B", "-m", module, *params]
        self.proc = None
        self.lock = threading.Lock()

    def run(self, payload):
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                self.proc = subprocess.Popen(self.command, cwd=ROOT, env=child_env(),
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                             text=True, encoding="utf8")
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
            response = self.proc.stdout.readline().strip()
            if not response:
                raise RuntimeError("本地处理进程中断")
            return response

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
