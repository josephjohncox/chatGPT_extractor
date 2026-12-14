import json
import shutil

import pytest

import continuity
import continuity_native as native


def profiles(tmp_path, monkeypatch):
    source = tmp_path / "source"
    dest = tmp_path / "dest"
    dest.mkdir()
    path = source / "sessions/2025/rollout-test.jsonl"
    path.parent.mkdir(parents=True)
    events = [{"type": "session_meta", "payload": {"id": "test", "cwd": "/project"}}]
    for role in ("user", "assistant"):
        events.append(
            {
                "type": "response_item",
                "timestamp": "2025-01-02T03:04:05Z",
                "payload": {
                    "type": "message",
                    "role": role,
                    "content": [{"text": f"local {role}"}],
                },
            }
        )
    path.write_text("".join(json.dumps(row) + "\n" for row in events))
    (source / "auth.json").write_text("excluded")
    (source / "session_index.jsonl").write_text(json.dumps({"id": "test", "thread_name": "Title"}))
    for name in ("memories", "memories_v2"):
        folder = source / name
        folder.mkdir()
        (folder / "MEMORY.md").write_text("Local memory\n")
        (folder / "scope.json").write_text(json.dumps({"cwd": "/project"}))
        (folder / "external.md").symlink_to(source / "auth.json")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CONTINUITY_DEST", "test")
    monkeypatch.setenv(
        "CONTINUITY_DESTINATIONS",
        f"""
[test]
source_codex_home="{source}"
codex_home="{dest}"
account="test@example.org"
native_snapshot="{tmp_path / "capture"}"
memories=true
""",
    )
    assert continuity.main(["discover"]) == 0
    assert continuity.main(["snapshot"]) == 0
    assert continuity.main(["diff"]) == 0
    return source, dest, tmp_path / "capture"


def test_native_conflict_checksums_and_scope(tmp_path, monkeypatch):
    source, dest, capture = profiles(tmp_path, monkeypatch)
    assert not (capture / "source/auth.json").exists()
    assert not (capture / "source/memories/external.md").exists()
    assert continuity.main(["snapshot"]) == 1
    assert continuity.main(["verify", "--native"]) == 1
    shutil.copytree(source / "sessions", dest / "sessions")
    report = native.compare(capture, dest, "test@example.org")[0]
    assert report["present"] == ["test"] and report["pending_memories"] == 1
    path = next((dest / "sessions").rglob("*.jsonl"))
    path.write_text(path.read_text().replace("local user", "changed"))
    assert native.compare(capture, dest, "test@example.org")[0]["conflicts"] == ["test"]
    (capture / "source/memories/MEMORY.md").write_text("bad")
    with pytest.raises(ValueError, match="verification failed"):
        native.inspect_snapshot(capture)


@pytest.fixture
def authenticated_desktop(monkeypatch):
    original = native.Desktop.call

    async def call(self, method, params):
        if method == "account/read":
            return {"account": {"type": "chatgpt", "email": "test@example.org"}}
        return await original(self, method, params)

    monkeypatch.setattr(native.Desktop, "call", call)


@pytest.mark.skipif(not shutil.which("codex"), reason="requires desktop runtime")
def test_restore_and_read_back(tmp_path, monkeypatch, authenticated_desktop):
    source, dest, capture = profiles(tmp_path, monkeypatch)
    for _ in range(2):
        assert continuity.main(["restore"]) == 0
        assert continuity.main(["verify", "--native"]) == 0
    rollouts = list(dest.rglob("rollout*.jsonl"))
    assert len(rollouts) == 1
    assert "local assistant" in rollouts[0].read_text()
    assert "2025-01-02" in rollouts[0].read_text()
    assert next(dest.rglob("MEMORY.md")).read_text() == "Local memory\n"
    rollouts[0].write_text(rollouts[0].read_text().replace("local assistant", "edited"))
    assert continuity.main(["verify", "--native"]) == 1


@pytest.mark.skipif(not shutil.which("codex"), reason="requires desktop runtime")
def test_memory_without_prior_session(tmp_path, monkeypatch, authenticated_desktop):
    _, dest, capture = profiles(tmp_path, monkeypatch)
    (tmp_path / "source/sessions/2025/rollout-test.jsonl").unlink()
    assert continuity.main(["snapshot", str(tmp_path / "memory-only")]) == 0
    assert continuity.main(["restore", str(tmp_path / "memory-only")]) == 0
    assert next(dest.rglob("MEMORY.md")).read_text() == "Local memory\n"
    assert not list(dest.rglob("rollout*.jsonl"))


def test_native_chatgpt_reference(tmp_path, monkeypatch):
    _, _, capture = profiles(tmp_path, monkeypatch)
    assert continuity.main(["chatgpt", "--native", "--memories"]) == 0
    output = capture.with_name("capture-chatgpt")
    assert json.loads((output / "memories.json").read_text()) == ["Local memory\n"]
    from chatgpt_exporter import load_archive
    from continuity_archive import Archive, prepare

    path = output / "conversations.json"
    (record,) = load_archive(path)
    assert record["title"] == "Title"
    assert record["conversation_id"] == record["id"] == "test"
    assert record["create_time"] == record["update_time"] == 1735787045
    nodes = record["mapping"]
    answer = nodes[record["current_node"]]
    question = nodes[answer["parent"]]
    assert nodes[question["parent"]]["children"] == [question["id"]]
    assert question["children"] == [answer["id"]]
    assert question["message"]["author"]["role"] == "user"
    assert answer["message"]["author"]["role"] == "assistant"
    assert answer["message"]["content"]["parts"] == ["local assistant"]
    assert answer["message"]["metadata"]["codex_timestamp"] == "2025-01-02T03:04:05Z"
    assert answer["children"] == []
    bundle = tmp_path / "roundtrip"
    prepare(output, bundle)
    assert Archive(bundle).get("test") == record
    assert continuity.main(["project", "--native", "--dry-run"]) == 0
