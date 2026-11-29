"""Cancellation + progress plumbing shared by long-running steps."""
import subprocess
import threading

_local = threading.local()


class Cancelled(Exception):
    pass


def bind(job):
    _local.job = job


def current():
    return getattr(_local, "job", None)


def checkpoint():
    j = current()
    if j is not None and j.cancel_event.is_set():
        raise Cancelled("Cancelled")


def progress(pct, stage=None):
    j = current()
    if j is not None:
        j.progress = max(j.progress, int(pct))
        if stage:
            j.stage = stage
    checkpoint()


def run(cmd, **kw):
    """subprocess.run that the job's Cancel button can kill."""
    j = current()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=kw.pop("text", False), **{k: v for k, v in kw.items() if k in ("env", "cwd")})
    if j is not None:
        j.procs.add(p)
    try:
        out, err = p.communicate(timeout=kw.get("timeout"))
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
    finally:
        if j is not None:
            j.procs.discard(p)
    checkpoint()
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)
