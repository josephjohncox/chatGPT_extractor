import asyncio
import json
import shutil

import pytest

from continuity_archive import Archive, prepare
from continuity_desktop import Desktop, import_resources, inventory, migration_key


@pytest.mark.skipif(not shutil.which("codex"), reason="requires native app-server")
def test_non_user_first_and_non_dialogue_threads_survive_profile_switch(tmp_path, monkeypatch):
    chats = []
    for cid, roles in {
        "a": ["assistant"],
        "b": ["assistant", "user", "assistant"],
        "c": ["tool"],
        "empty": [],
    }.items():
        nodes = {}
        for i, role in enumerate(roles):
            nodes[str(i)] = {
                "parent": str(i - 1) if i else None,
                "message": {"author": {"role": role}, "content": {"parts": [f"{cid}-{i}"]}},
            }
        chats.append(
            {
                "id": cid,
                "title": cid,
                "mapping": nodes,
                "current_node": str(len(roles) - 1) if roles else None,
            }
        )
    source = tmp_path / "chats.json"
    source.write_text(json.dumps(chats))
    root = tmp_path / "bundle"
    prepare(source, root)
    archive = Archive(root)
    monkeypatch.setenv("HOME", str(tmp_path))
    profile_a, profile_b = tmp_path / "profile-a", tmp_path / "profile-b"
    profile_a.mkdir()
    profile_b.mkdir()

    async def run(profile, *, explicit=False):
        monkeypatch.setenv("CODEX_HOME", str(profile))
        async with Desktop(home=profile if explicit else None) as desktop:
            state = await import_resources(archive, desktop, destination="same@email.test")
            assert len(state["threads"]) == 4
            for sid, ident in state["threads"].items():
                thread = (
                    await desktop.call("thread/read", {"threadId": ident, "includeTurns": True})
                )["thread"]
                first = thread["turns"][0]["items"][0]
                assert first["type"] == "userMessage"
                assert first["content"][0]["text"].startswith("[Continuity import record]")
                if thread["name"] == "a":
                    assert thread["turns"][0]["items"][1]["text"] == "a-0"
            return state["threads"]

    first = asyncio.run(run(profile_a))
    second = asyncio.run(run(profile_b))
    assert not set(first.values()) & set(second.values())
    assert first == asyncio.run(run(profile_a, explicit=True))


def test_existing_native_ledger_locates_legacy_import_after_journal_loss(tmp_path, monkeypatch):
    from continuity_archive import stable

    monkeypatch.setenv("HOME", str(tmp_path))
    bundle = tmp_path / "bundle"
    profile = tmp_path / "old-custom-profile"
    profile.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(profile))
    legacy = stable(str(bundle), "old-account")
    staged = tmp_path / ".claude/projects" / ("continuity-" + legacy) / "session.jsonl"
    staged.parent.mkdir(parents=True)
    (profile / "external_agent_session_imports.json").write_text(
        json.dumps({"records": [{"source_path": str(staged), "imported_thread_id": "original"}]})
    )
    assert migration_key(bundle, "old-account") == legacy
    assert migration_key(bundle, "old-account", profile) == legacy
    assert migration_key(bundle, "old-account", tmp_path / "unrelated") != legacy


def test_setup_preserves_disabled_source_plugins(tmp_path, monkeypatch):
    class PluginServer:
        async def call(self, method, params):
            if method == "plugin/installed":
                return {
                    "marketplaces": [
                        {
                            "name": "demo",
                            "plugins": [{"name": "disabled", "enabled": False, "installed": True}],
                        }
                    ]
                }
            if method == "app/installed":
                return {"apps": []}
            pytest.fail(f"unexpected {method}")

    async def run():
        desktop = PluginServer()
        setup = await inventory(desktop)
        assert not setup["plugins"][0]["enabled"]

        # The destination lacks the plugin. Its disabled state must not activate an install.
        class Destination(PluginServer):
            async def call(self, method, params):
                if method == "plugin/installed":
                    return {"marketplaces": []}
                return await super().call(method, params)

        archive = type(
            "Bundle", (), {"root": tmp_path / "bundle", "plan": {"assets": [], "conversations": []}}
        )()
        await import_resources(archive, Destination(), destination="account", setup=setup)

    monkeypatch.setenv("HOME", str(tmp_path))
    asyncio.run(run())
