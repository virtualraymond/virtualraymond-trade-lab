#!/usr/bin/env python3
"""Trade Lab log capture. Polls the game's rotating debug*.log / error*.log every 2 s and appends every
Trade Lab runtime line (debug_log lines tagged ' tl ' / ' tli ') plus non-warning error lines that mention our files
to logs/tl_capture.log, so log rotation (512 KB x 6, flooded by reload warnings) cannot lose evidence.
Run detached: pythonw tools/tl_capture.py [logs_dir]. Single instance via a lock file (logs/tl_capture.lock, holds the pid).
Hardened 8 Dec 2026 (review): it no longer stops after 12 idle hours; duplicates are checked against the tail of the
capture file and the lines now in the game's logs (not the whole file in memory); a failed write is retried at the next
poll; logs/tl_capture.heartbeat is rewritten every minute (pid, time, lines written) so "is it running" is one look;
at ROLL_BYTES the file is renamed tl_capture_<date>.log and a new tl_capture.log starts."""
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

HEART = os.path.join(LOGS, "tl_capture.heartbeat")
TAIL_BYTES = 32 * 1024 * 1024      # the game's logs hold at most ~6 MB, so anything they can still show is within this tail
ROLL_BYTES = 1536 * 1024 * 1024    # tl_capture.log is renamed at this size (tools take the log path as an argument)

def tail_lines(path, nbytes):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - nbytes))
            data = f.read()
    except OSError:
        return set()
    lines = data.decode("utf-8", errors="replace").split("\n")
    if size > nbytes:
        lines = lines[1:]   # first piece is a cut line
    return set(l.rstrip("\r") for l in lines)

def heartbeat(written, pending):
    try:
        with open(HEART, "w", encoding="utf-8") as f:
            f.write("pid=%d time=%s lines_written=%d waiting=%d\n" % (os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S"), written, pending))
    except OSError:
        pass

def main():
    # single instance: lock holds a pid; stale if that pid is gone
    if os.path.exists(LOCK):
        try:
            pid = int(open(LOCK).read().strip())
            if pid != os.getpid() and pid_alive(pid):
                return  # already running
        except Exception:
            pass
    open(LOCK, "w").write(str(os.getpid()))
    seed = tail_lines(OUT, TAIL_BYTES)   # lines already captured that the game's logs may still show
    infile = {}                          # path -> set of our lines in that file at its last read
    stamp = {}
    pending = []                         # lines not yet written (a write failed, e.g. the file was locked by a sync)
    written, beat = 0, 0
    try:
        while True:
            new, fresh = [], set()
            seen_now = set().union(*infile.values()) if infile else set()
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
                mine = set()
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
                        mine.add(l)
                        if l not in seed and l not in seen_now and l not in fresh:
                            fresh.add(l)
                            new.append(l)
                except OSError:
                    stamp[p] = None
                    continue
                infile[p] = mine
            pending.extend(new)
            if pending:
                try:
                    if os.path.exists(OUT) and os.path.getsize(OUT) > ROLL_BYTES:
                        os.replace(OUT, os.path.join(LOGS, "tl_capture_%s.log" % time.strftime("%Y%m%d_%H%M%S")))
                    with open(OUT, "a", encoding="utf-8") as f:
                        f.write("\n".join(pending) + "\n")
                    written += len(pending)
                    seed.update(pending)     # stays small: trimmed below
                    pending = []
                except OSError:
                    pass                     # retried at the next poll; the lines stay in pending
            if len(seed) > 600000:           # keep memory flat: the tail of the file is all that can repeat
                seed = tail_lines(OUT, TAIL_BYTES) | set(pending)
            if time.time() - beat >= 60:
                heartbeat(written, len(pending))
                beat = time.time()
            time.sleep(2)
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass

if __name__ == "__main__":
    main()
