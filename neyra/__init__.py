"""Neyra — local desktop voice assistant."""
import os

# Must run before NumPy loads: OpenBLAS reserves about 30 MB per thread, and Neyra barely uses it.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
