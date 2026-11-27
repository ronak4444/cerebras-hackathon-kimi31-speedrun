"""Timestamped progress lines on stdout."""
import time


def log(*parts):
    print(time.strftime("%H:%M:%S"), *parts, flush=True)
