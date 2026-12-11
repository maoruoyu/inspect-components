#!/usr/bin/env python3
"""Run one evidence helper command with a hard deadline and progress heartbeats."""
from __future__ import annotations

import argparse
import os
import queue
import subprocess
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=900, help="总超时秒数，默认15分钟")
    parser.add_argument("--idle-timeout", type=int, default=180, help="无输出超时秒数，默认3分钟")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise ValueError("缺少要执行的命令")
    if args.timeout < 30 or args.idle_timeout < 30:
        raise ValueError("timeout和idle-timeout不能小于30秒")

    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    messages: queue.Queue[str | None] = queue.Queue()

    def reader():
        assert process.stdout is not None
        for line in process.stdout:
            messages.put(line)
        messages.put(None)

    threading.Thread(target=reader, daemon=True).start()
    started = last_output = last_heartbeat = time.monotonic()
    stream_done = False
    while process.poll() is None or not stream_done:
        now = time.monotonic()
        try:
            value = messages.get(timeout=1)
            if value is None:
                stream_done = True
            else:
                print(value, end="", flush=True);last_output = now
        except queue.Empty:
            pass
        if process.poll() is None and now - started > args.timeout:
            process.terminate();print(f"\n[guard] 总超时{args.timeout}秒，已终止，保留现有任务文件。", file=sys.stderr)
            try:process.wait(5)
            except subprocess.TimeoutExpired:process.kill()
            return 124
        if process.poll() is None and now - last_output > args.idle_timeout:
            process.terminate();print(f"\n[guard] 连续{args.idle_timeout}秒无输出，已终止，避免卡死。", file=sys.stderr)
            try:process.wait(5)
            except subprocess.TimeoutExpired:process.kill()
            return 125
        if process.poll() is None and now - last_heartbeat >= 30:
            print(f"[guard] 仍在运行，已用时{int(now-started)}秒。", flush=True);last_heartbeat = now
    return process.returncode or 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
