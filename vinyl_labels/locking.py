"""Serialize rendering and printing for one collection, including confirmation."""

import fcntl
import sys
from contextlib import contextmanager
from functools import wraps

from .db import database_path


def artifact_lock(function):
    @wraps(function)
    def locked(arguments=None):
        if "--dry-run" in (sys.argv[1:] if arguments is None else arguments):
            return function(arguments)
        with collection_artifact_lock():
            return function(arguments)
    return locked


@contextmanager
def collection_artifact_lock():
    path = database_path().parent / ".artifacts.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
