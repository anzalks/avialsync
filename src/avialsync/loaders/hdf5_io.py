"""Shared read-only HDF5 opener with raw-data chunk caching and lock-free fallback.

Multi-frame compressed imaging datasets (NWB ``TwoPhotonSeries``, generic HDF5
stacks, and zebrafish ``mc_data``) frequently use chunks larger than libhdf5's
1 MiB default ``rdcc_nbytes``, which silently disables HDF5 chunk caching and
forces full chunk decompression on every single frame read. Read-only network
shares and external drives can also refuse advisory file locks unless
``locking=False`` is requested.

Opening read-only HDF5 files and streams through :func:`open_readonly_hdf5`
applies both settings consistently across every built-in loader.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import h5py

#: Raw-data chunk cache ceiling (128 MiB; allocated lazily by libhdf5 as chunks are read).
DEFAULT_HDF5_RDCC_NBYTES = 128 * 1024 * 1024
#: Prime hash-slot count recommended by libhdf5 for multi-chunk caches.
DEFAULT_HDF5_RDCC_NSLOTS = 10007
#: Preemption policy favouring eviction of fully read chunks while retaining active chunks.
DEFAULT_HDF5_RDCC_W0 = 0.75


def open_readonly_hdf5(
    source: Path | str | Any,
    *,
    chunk_cache_bytes: int = DEFAULT_HDF5_RDCC_NBYTES,
) -> h5py.File:
    """Open *source* read-only with chunk caching and ``locking=False`` where supported."""
    rdcc_kwargs: dict[str, Any] = {
        "rdcc_nbytes": max(1024 * 1024, int(chunk_cache_bytes)),
        "rdcc_nslots": DEFAULT_HDF5_RDCC_NSLOTS,
        "rdcc_w0": DEFAULT_HDF5_RDCC_W0,
    }
    if isinstance(source, (Path, str)):
        try:
            return h5py.File(source, "r", locking=False, **rdcc_kwargs)
        except (TypeError, ValueError):
            return h5py.File(source, "r", **rdcc_kwargs)
    return h5py.File(source, "r", **rdcc_kwargs)
