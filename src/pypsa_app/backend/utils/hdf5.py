"""The process-wide reentrant lock around every HDF5 read, which is not thread-safe."""

import threading

__all__ = ["HDF5_LOCK"]

HDF5_LOCK = threading.RLock()
