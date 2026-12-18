"""First-parent branch ancestry for the history graph and diff baselines."""

import subprocess


def first_parent_lineage(oid, parents_by_oid):
    """Follow a branch through the receiving side of each merge."""
    while oid in parents_by_oid:
        parents = parents_by_oid[oid]
        yield oid, parents
        oid = parents[0] if parents else None


def default_diff_base(directory):
    """Return the current topic branch's tip before its most recent merge."""
    try:
        branch = subprocess.run(
            ["git", "-C", str(directory), "symbolic-ref", "--quiet", "HEAD"],
            check=True, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout.strip()
        if branch in ("refs/heads/main", "refs/heads/master"):
            return None
        history = subprocess.run(
            ["git", "-C", str(directory), "rev-list", "--first-parent",
             "--parents", "HEAD"], check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        return None
    parents_by_oid = {
        oid: parents for oid, *parents in (line.split() for line in history)
    }
    return next((
        parents[0] for _, parents in first_parent_lineage(
            next(iter(parents_by_oid), None), parents_by_oid,
        ) if len(parents) > 1
    ), None)
