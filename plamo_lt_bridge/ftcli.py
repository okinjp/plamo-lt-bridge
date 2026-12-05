"""fastText language detection via the official CLI binary.

Prototype for the fastText-lightening exploration (lab copy only).

The Python fastText package drags numpy (~61 MB with OpenBLAS) into the
image for a ~1 MB model.  The C++ CLI binary is ~0.5 MB (1.9 MB with
libstdc++ linked statically), needs no numpy, and in ``predict-prob``
mode with input ``-`` it answers one line per input line, flushing after
each line (its printPredictions uses std::endl), so it can be kept
resident as a small helper process.

Design, following the bridge's existing failure philosophy:
- A pool of N resident processes (PLAMO_LT_FASTTEXT_WORKERS, default 4,
  clamped to 1..32).  Each process serves one request at a time; callers
  borrow a free worker and return it.
- A dead worker is respawned lazily on its next use.
- Any CLI failure returns None so the caller can fall back (Python
  fastText, then the heuristic), exactly like a broken Python install.
- Empty samples are never sent: the CLI answers even an empty line with
  a spurious label, which would also break the 1:1 line correspondence.
"""
import os
import queue
import subprocess
import threading


def workers_from_env():
    raw = os.environ.get("PLAMO_LT_FASTTEXT_WORKERS", "")
    try:
        n = int(raw) if raw else 4
    except ValueError:
        n = 4
    return max(1, min(32, n))


class _Worker:
    def __init__(self, bin_path, model_path):
        self._bin = bin_path
        self._model = model_path
        self._proc = None
        self._lock = threading.Lock()

    def _spawn(self):
        self._proc = subprocess.Popen(
            [self._bin, "predict-prob", self._model, "-", "1"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def _kill(self):
        if self._proc is not None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=5)
            except Exception:
                pass
            self._proc = None

    def predict(self, sample):
        """Return (label, prob) or None on any failure."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._proc is None or self._proc.poll() is not None:
                        self._spawn()
                    self._proc.stdin.write(sample + "\n")
                    self._proc.stdin.flush()
                    line = self._proc.stdout.readline()
                    if not line:
                        raise IOError("fasttext CLI closed stdout")
                    parts = line.split()
                    if len(parts) != 2:
                        raise ValueError(f"unexpected CLI output: {line!r}")
                    return parts[0], min(1.0, float(parts[1]))
                except Exception:
                    self._kill()
                    if attempt == 2:
                        return None
            return None


class FastTextCliPool:
    def __init__(self, bin_path, model_path, workers):
        self._pool = queue.Queue()
        for _ in range(workers):
            self._pool.put(_Worker(bin_path, model_path))

    def predict(self, sample):
        if not sample:
            return None
        worker = self._pool.get()
        try:
            return worker.predict(sample)
        finally:
            self._pool.put(worker)


_pool = None
_pool_key = None
_pool_lock = threading.Lock()


def get_pool(bin_path, model_path):
    global _pool, _pool_key
    key = (bin_path, model_path)
    with _pool_lock:
        if _pool is None or _pool_key != key:
            _pool = FastTextCliPool(bin_path, model_path, workers_from_env())
            _pool_key = key
        return _pool
