#!/usr/bin/env python3
"""Trade Lab log capture. Polls the game's rotating debug*.log / error*.log every 2 s and appends every
Trade Lab runtime line (debug_log lines tagged ' tl ') plus non-warning error lines that mention our files
to logs/tl_capture.log, so log rotation (512 KB x 6, flooded by reload warnings) cannot lose evidence.
Run detached: pythonw tools/tl_capture.py [logs_dir]. Single instance via a lock file; stops after 12 h idle."""
import glob, os, re, sys, time

LOGS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.expanduser("~"), "OneDrive", "Documents", "Paradox Interactive", "Victoria 3", "logs")
OUT = os.path.join(LOGS, "tl_capture.log")
LOCK = os.path.join(LOGS, "tl_capture.lock")
TL = re.compile(r": tl [A-Z]")
ERR_OURS = re.compile(r"tl_|trade_lab")
WARN = re.compile(r"is (used|set) but is never (set|used)")

def pid_alive(pid):
    """Read-only liveness test (never os.kill: on Windows it terminates the process)."""
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def main():
    # single instance: lock holds a pid; stale if that pid is gone
    if os.path.exists(LOCK):
        try:
            pid = int(open(LOCK).read().strip())
            if pid_alive(pid):
                return  # already running
        except Exception:
            pass
    open(LOCK, "w").write(str(os.getpid()))
    seen = set()
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8", errors="replace") as f:
            seen.update(l.rstrip("\n") for l in f)
    stamp = {}
    last_new = time.time()
    try:
        while time.time() - last_new < 12 * 3600:
            new = []
            for p in sorted(glob.glob(os.path.join(LOGS, "debug*.log")) + glob.glob(os.path.join(LOGS, "error*.log"))):
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                key = (st.st_size, st.st_mtime)
                if stamp.get(p) == key:
                    continue
                stamp[p] = key
                is_err = os.path.basename(p).startswith("error")
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        for l in f:
                            l = l.rstrip("\n")
                            if is_err:
                                if not ERR_OURS.search(l) or WARN.search(l):
                                    continue
                                l = "ERRLOG " + l
                            elif not TL.search(l):
                                continue
                            if l not in seen:
                                seen.add(l)
                                new.append(l)
                except OSError:
                    continue
            if new:
                last_new = time.time()
                with open(OUT, "a", encoding="utf-8") as f:
                    f.write("\n".join(new) + "\n")
            time.sleep(2)
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass

if __name__ == "__main__":
    main()
