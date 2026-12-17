"""Whistle's native model is process-global and cannot run concurrently."""
import threading

WHISTLE_LOCK = threading.Lock()
