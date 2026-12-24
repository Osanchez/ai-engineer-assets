#!/usr/bin/env python3
"""memguard: run a heavy command under a physical-footprint memory watchdog (macOS).

ulimit -v / RLIMIT_AS are not enforced on macOS, so this polls the physical
footprint (proc_pid_rusage ri_phys_footprint, which includes compressed and
swapped pages) of the command's whole process tree every 0.1 s and stops the
tree when it passes --max-gb or when system-wide available memory gets low.

Usage: python3 memguard.py [--max-gb N] [--need-free-gb N] [--wait S]
                           [--exclusive NAME] -- command args...
Exit codes: the command's own code; 75 = not started (low memory / lock busy /
footprint unreadable); 137 = stopped by the guard.
"""
import argparse
import ctypes
import fcntl
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

GB = 1024 ** 3
EX_TEMPFAIL = 75
EX_KILLED = 137
POLL_S = 0.1
FAST_POLL_S = 0.005
SYSTEM_FLOOR_GB = 4.0
SYSTEM_CHECK_EVERY_S = 1.0

_libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
_RUSAGE_INFO_V2 = 2
_PHYS_FOOTPRINT_OFFSET = 16 + 7 * 8  # uuid[16], then 7 uint64 before ri_phys_footprint
_PROC_PGRP_ONLY = 2


def footprint(pid):
    """Physical footprint in bytes, or None if it cannot be read."""
    buf = ctypes.create_string_buffer(512)
    if _libc.proc_pid_rusage(int(pid), _RUSAGE_INFO_V2, buf) != 0:
        return None
    return int.from_bytes(buf.raw[_PHYS_FOOTPRINT_OFFSET:_PHYS_FOOTPRINT_OFFSET + 8], "little")


def _pid_list(fn, *args):
    n = 256
    while True:
        arr = (ctypes.c_int * n)()
        got = fn(*args, arr, ctypes.sizeof(arr))
        if got <= 0:
            return []
        count = got // ctypes.sizeof(ctypes.c_int) if fn is _libc.proc_listpids else got
        if count < n:
            return [p for p in arr[:count] if p > 0]
        n *= 4


def tree_pids(root, pgid):
    """root + all descendants (by parent links) + anything still in its process group."""
    seen = {root}
    stack = [root]
    while stack:
        for c in _pid_list(_libc.proc_listchildpids, ctypes.c_int(stack.pop())):
            if c not in seen:
                seen.add(c)
                stack.append(c)
    for p in _pid_list(_libc.proc_listpids, ctypes.c_uint32(_PROC_PGRP_ONLY), ctypes.c_uint32(pgid)):
        seen.add(p)
    return seen


def proc_name(pid):
    buf = ctypes.create_string_buffer(256)
    if _libc.proc_name(int(pid), buf, 256) > 0:
        return buf.value.decode(errors="replace")
    return "pid %d" % pid


def available_bytes():
    """free + inactive + speculative + purgeable pages from vm_stat."""
    out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, check=True).stdout
    page = int(re.search(r"page size of (\d+) bytes", out).group(1))
    vals = {k.strip(): int(v) for k, v in re.findall(r"^(Pages [^:]+):\s+(\d+)\.", out, re.M)}
    keys = ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable")
    return sum(vals.get(k, 0) for k in keys) * page


def swap_used_bytes():
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage"], capture_output=True, text=True).stdout
        m = re.search(r"used = ([\d.]+)M", out)
        return float(m.group(1)) * 1024 ** 2 if m else 0.0
    except OSError:
        return 0.0


def top_processes(n=5):
    out = subprocess.run(["/bin/ps", "-axo", "pid=,rss="], capture_output=True, text=True).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            pid = int(parts[0])
            fp = footprint(pid)  # None for other users' processes: fall back to RSS
            rows.append((fp if fp is not None else int(parts[1]) * 1024, pid))
    rows.sort(reverse=True)
    return ["  %-30s %6.1f GB" % (proc_name(p), b / GB) for b, p in rows[:n]]


def say(msg):
    sys.stderr.write("memguard: %s\n" % msg)
    sys.stderr.flush()


def acquire_lock(name, wait_s):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    path = os.path.join(tempfile.gettempdir(), "memguard-%s.lock" % safe)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode())
            return fd  # kernel drops the flock when this process dies, even on kill -9
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.25)


def wait_for_memory(need, wait_s, reader):
    deadline = time.monotonic() + wait_s
    while True:
        avail = reader()
        if avail >= need:
            return True, avail
        if time.monotonic() >= deadline:
            return False, avail
        time.sleep(1.0)


def kill_group(pgid, proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return
        if sig == signal.SIGTERM:
            try:
                proc.wait(timeout=2.0)
                return
            except subprocess.TimeoutExpired:
                pass


def main(argv=None, available_reader=available_bytes):
    ap = argparse.ArgumentParser(prog="memguard", description=__doc__.split("\n\n")[0])
    ap.add_argument("--max-gb", type=float, default=12.0, help="footprint limit for the whole process tree (default 12)")
    ap.add_argument("--need-free-gb", type=float, default=None, help="available memory needed to start (default: --max-gb)")
    ap.add_argument("--wait", type=float, default=0.0, help="seconds to wait for memory or the lock (default 0)")
    ap.add_argument("--exclusive", metavar="NAME", help="only one job with this NAME runs at a time")
    ap.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("no command given (put it after --)")
    need = (a.need_free_gb if a.need_free_gb is not None else a.max_gb) * GB
    limit = a.max_gb * GB

    if footprint(os.getpid()) is None:
        say("cannot read process footprint (proc_pid_rusage); refusing to run unguarded")
        return EX_TEMPFAIL

    lock_fd = None
    if a.exclusive:
        lock_fd = acquire_lock(a.exclusive, a.wait)
        if lock_fd is None:
            say("another '%s' job holds the lock; not started" % a.exclusive)
            return EX_TEMPFAIL

    ok, avail = wait_for_memory(need, a.wait, available_reader)
    if not ok:
        say("only %.1f GB available (need %.1f GB, swap in use %.1f GB); not started. Largest processes:"
            % (avail / GB, need / GB, swap_used_bytes() / GB))
        for line in top_processes():
            sys.stderr.write(line + "\n")
        return EX_TEMPFAIL

    tty_fd = None
    try:
        if os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp():
            tty_fd = 0
    except OSError:
        pass

    start = time.monotonic()
    proc = subprocess.Popen(cmd, process_group=0) if sys.version_info >= (3, 11) else \
        subprocess.Popen(cmd, preexec_fn=lambda: os.setpgid(0, 0))
    pgid = proc.pid
    old_ttou = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    if tty_fd is not None:
        try:
            os.tcsetpgrp(tty_fd, pgid)  # child gets the terminal: stdin and Ctrl-C go straight to it
        except OSError:
            tty_fd = None

    def forward(signum, _frame):
        try:
            os.killpg(pgid, signum)
        except ProcessLookupError:
            pass
    handlers = {s: signal.signal(s, forward) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)}

    peak, reason, last_total = 0, None, 0
    next_sys = 0.0
    try:
        while proc.poll() is None:
            total, big, big_pid = 0, -1, None
            for p in tree_pids(proc.pid, pgid):
                fp = footprint(p)
                if fp is None:
                    continue
                total += fp
                if fp > big:
                    big, big_pid = fp, p
            if total > peak:
                peak = total
            if total > limit:
                reason = "footprint %.2f GB over limit %.2f GB; largest: %s (pid %d, %.2f GB)" % (
                    total / GB, a.max_gb, proc_name(big_pid), big_pid, big / GB)
                break
            now = time.monotonic()
            if now >= next_sys:
                next_sys = now + SYSTEM_CHECK_EVERY_S
                try:
                    sa = available_reader()
                except Exception:
                    sa = None
                if sa is not None and sa < SYSTEM_FLOOR_GB * GB:
                    reason = "system available memory %.1f GB under %.0f GB floor; largest in job: %s (%.2f GB)" % (
                        sa / GB, SYSTEM_FLOOR_GB, proc_name(big_pid) if big_pid else "?", max(big, 0) / GB)
                    break
            # fast follow-up while near the limit or growing fast; 0.1 s otherwise
            fast = now - start < 1.0 or total > 0.5 * limit or total - last_total > 0.05 * limit
            last_total = total
            try:
                proc.wait(timeout=FAST_POLL_S if fast else POLL_S)
            except subprocess.TimeoutExpired:
                pass
        if reason:
            kill_group(pgid, proc)
            proc.wait()
            rc = EX_KILLED
        else:
            rc = proc.returncode
            try:
                os.killpg(pgid, signal.SIGKILL)  # leftover background members of the job
            except (ProcessLookupError, PermissionError):
                pass
    finally:
        if tty_fd is not None:
            try:
                os.tcsetpgrp(tty_fd, os.getpgrp())
            except OSError:
                pass
        signal.signal(signal.SIGTTOU, old_ttou)
        for s, h in handlers.items():
            signal.signal(s, h)
        if lock_fd is not None:
            os.close(lock_fd)

    if reason:
        say("STOPPED: " + reason)
    if rc < 0:
        rc = 128 - rc
    say("peak %.2f GB, run time %.1f s, exit %d" % (peak / GB, time.monotonic() - start, rc))
    return rc


if __name__ == "__main__":
    sys.exit(main())
