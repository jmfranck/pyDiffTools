import os
import subprocess
from unittest.mock import Mock

import pytest

from pydifftools.git_ancestry import default_diff_base


@pytest.fixture
def merged_topic(tmp_path):
    def git(*args, date=978307200, input=None):
        timestamp = f"{date} +0000"
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], input=input, text=True,
            env=dict(os.environ, GIT_AUTHOR_NAME="Test",
                     GIT_AUTHOR_EMAIL="test@example.com",
                     GIT_AUTHOR_DATE=timestamp,
                     GIT_COMMITTER_NAME="Test",
                     GIT_COMMITTER_EMAIL="test@example.com",
                     GIT_COMMITTER_DATE=timestamp),
        ).strip()

    git("init", "-qb", "topic")
    tree = git("mktree", input="")

    def commit(subject, *parents, date=978307200):
        return git("commit-tree", tree, "-m", subject,
                   *(arg for parent in parents for arg in ("-p", parent)),
                   date=date)

    root = commit("root")
    c = commit("C", root)
    g = commit("G", root)
    side = commit("side", root)
    # Clock skew makes the merge on the incoming branch look newer than D.
    h = commit("H", g, side, date=978307300)
    d = commit("D", c, h)
    e = commit("E", d)
    git("update-ref", "refs/heads/topic", e)
    git("update-ref", "refs/heads/master", commit("J", h))
    source = tmp_path / "nested"
    source.mkdir()
    return source, c, d, e


def test_default_diff_base_follows_receiving_branch(merged_topic):
    directory, before_merge, merge, head = merged_topic
    assert default_diff_base(directory) == before_merge
    for branch, oid in (("topic", merge), ("main", head), ("master", head),
                        ("unmerged", before_merge)):
        subprocess.run(
            ["git", "-C", str(directory), "checkout", "-qB", branch, oid],
            check=True,
        )
        assert default_diff_base(directory) == (
            before_merge if branch == "topic" else None
        )
    subprocess.run(
        ["git", "-C", str(directory), "checkout", "-q", "--detach", head],
        check=True,
    )
    assert default_diff_base(directory) is None


@pytest.mark.parametrize("explicit", [None, "HEAD"])
def test_preview_commands_use_the_pre_merge_base(
    merged_topic, monkeypatch, explicit,
):
    from pydifftools import continuous
    from pydifftools.flowchart import watch_graph

    directory, before_merge, _, head = merged_topic
    assert default_diff_base(directory.parent.parent) is None
    markdown = directory / "notes.md"
    markdown.write_text("Some prose.\n")
    yaml = directory / "plan.yaml"
    yaml.write_text("nodes: {}\n")

    server = Mock()
    server.getsockname.return_value = (continuous.FORWARD_SEARCH_HOST,
                                       continuous.FORWARD_SEARCH_PORT)
    monkeypatch.setattr(continuous, "bind_cpb_server", lambda address: server)
    monkeypatch.setattr(continuous, "serve_forward_search", Mock())
    monkeypatch.setattr(continuous, "zotero_notice", Mock())
    monkeypatch.setattr(continuous, "prepare_comment_source", Mock())
    build = Mock(side_effect=RuntimeError("build captured"))
    monkeypatch.setattr(continuous, "run_pandoc", build)
    with pytest.raises(RuntimeError, match="build captured"):
        continuous.cpb(str(markdown), diff=explicit)
    assert build.call_args.kwargs["diff"] == (explicit or before_merge)
    assert build.call_args.kwargs["allow_missing_git_ref"] == (
        explicit is None
    )

    build.reset_mock()
    monkeypatch.setattr(watch_graph, "build_graph", build)
    with pytest.raises(RuntimeError, match="build captured"):
        watch_graph.wgrph(str(yaml), diff_base=explicit)
    comparison = build.call_args.kwargs["comparison"]
    assert comparison.commit == (head if explicit else before_merge)
    assert comparison.data == {"nodes": {}}


def test_cpb_treats_a_new_file_as_empty_only_with_automatic_base(
    merged_topic, monkeypatch,
):
    from pydifftools import wrap_sentences

    directory, before_merge, _, _ = merged_topic
    source = directory / "new.md"
    source.write_text("This file is new.\n")
    cleanup = Mock(side_effect=lambda content, *_args: content)
    monkeypatch.setattr(wrap_sentences, "_diff_prose_cleanup", cleanup)
    wrap_sentences.autofix_markdown_file(
        source, git_index=True, git_ref=before_merge,
        allow_missing_git_ref=True,
    )
    assert cleanup.call_args.args[1] == ""
    with pytest.raises(RuntimeError, match="Cannot read diff-lint"):
        wrap_sentences.autofix_markdown_file(source, git_ref=before_merge)
