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
TL = re.compile(r": tli? [A-Z]")   # S3 3.6.0: also the tracker lines (tli DEC / W / HIST / WEEK / SCAN)
ERR_OURS = re.compile(r"tli?_|trade_lab")
TS = re.compile(r"^\[(\d\d:\d\d:\d\d)\]")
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
                        raw = f.readlines()
                    if raw and not raw[-1].endswith("\n"):   # S3 3.14.2: a line the game is still writing is taken on the next poll
                        raw.pop()
                        stamp[p] = None
                    flines = [x.rstrip("\r\n") for x in raw]
                    for i, l in enumerate(flines):
                        if is_err:
                            if not ERR_OURS.search(l) or WARN.search(l):
                                continue
                            if TS.match(l):
                                l = "ERRLOG " + l
                            else:
                                # continuation line (e.g. "Script location: ..."): keep up to 3 previous non-empty lines + nearest timestamp
                                prev, j = [], i - 1
                                while j >= 0 and len(prev) < 3:
                                    if flines[j].strip():
                                        prev.insert(0, flines[j].strip())
                                    j -= 1
                                ts, j = "", i - 1
                                while j >= 0 and not ts:
                                    m = TS.match(flines[j])
                                    if m:
                                        ts = m.group(1)
                                    j -= 1
                                if any(WARN.search(x) for x in prev):
                                    continue
                                l = "ERRLOG %s [%s] %s" % (os.path.basename(p), ts or "?", " | ".join(prev + [l.strip()]))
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
