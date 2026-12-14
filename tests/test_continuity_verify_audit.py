import json
import os
import sqlite3
from pathlib import Path

import pytest

from continuity_desktop import migration_key, transcript_digest
from continuity_knowledge import evidence
from continuity_verify import verify_destination


def receipts(root, names):
    directory = root / "desktop" / migration_key(root, "tester@example.org")
    directory.mkdir(parents=True)
    records = {
        sid: {
            "title": "Shared title",
            "conversation_id": "source-" + sid,
            "leaf": sid,
            "turns": 1,
            "digest": transcript_digest([("user", "Hello")]),
        }
        for sid in names
    }
    (directory / "journal.json").write_text(
        json.dumps(
            {
                "profile": str(Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").resolve()),
                "threads": {sid: "native-" + sid for sid in names},
                "receipts": records,
            }
        )
    )


def chat(cid, text):
    return {
        "id": cid,
        "title": "Shared title",
        "current_node": "u",
        "mapping": {
            "u": {
                "parent": None,
                "message": {"author": {"role": "user"}, "content": {"parts": [text]}},
            }
        },
    }


def test_journaled_thread_cannot_be_replaced_by_matching_copy(tmp_path):
    receipts(tmp_path, ["one"])
    destination = tmp_path / "destination.json"
    destination.write_text(json.dumps([chat("native-one", "Changed"), chat("copy", "Hello")]))
    result = verify_destination(tmp_path, destination, "tester@example.org")
    assert not result["complete"]
    assert result["checks"][0]["status"] == "changed"
    assert result["checks"][0]["destination_ids"] == ["native-one"]


def test_distinct_journaled_ids_disambiguate_identical_chats(tmp_path):
    receipts(tmp_path, ["one", "two"])
    destination = tmp_path / "destination.json"
    destination.write_text(json.dumps([chat("native-one", "Hello"), chat("native-two", "Hello")]))
    result = verify_destination(tmp_path, destination, "tester@example.org")
    assert result["complete"]
    assert all(c["matched_by"] == "thread_id" for c in result["checks"])


def test_reject_contradictory_destination_records(tmp_path):
    receipts(tmp_path, ["one"])
    destination = tmp_path / "destination.json"
    destination.write_text(json.dumps([chat("native-one", "Hello"), chat("native-one", "Changed")]))
    with pytest.raises(ValueError, match="Duplicate destination conversation ID"):
        verify_destination(tmp_path, destination, "tester@example.org")


def test_user_evidence_ignores_hidden_structured_and_quoted_records():
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE evidence(kind TEXT,cid TEXT,node TEXT,project TEXT,observed REAL,passage TEXT)"
    )
    author = {"role": "user"}
    msgs = [
        {
            "author": author,
            "metadata": {"is_visually_hidden_from_conversation": True},
            "content": {"parts": ["I prefer hidden instructions"]},
        },
        {
            "author": author,
            "content": {
                "content_type": "user_editable_context",
                "text": "I prefer output in English",
            },
        },
        {
            "author": author,
            "content": {
                "content_type": "multimodal_text",
                "parts": [
                    {"text": "I prefer scanned transcripts"},
                    "> I prefer quotations\n```markdown\nWe decided inside a code block\n```\nDecision: choose small lots\nI’m reading The Goal",
                ],
            },
        },
    ]
    for i, msg in enumerate(msgs):
        evidence(db, "conversation", str(i), msg, "project")
    assert db.execute("SELECT kind,node,passage FROM evidence ORDER BY rowid").fetchall() == [
        ("decision", "2", "Decision: choose small lots"),
        ("reading", "2", "I’m reading The Goal"),
    ]


def test_distinct_exported_paragraphs_cannot_collapse_to_original(tmp_path):
    receipts(tmp_path, ["one"])
    altered = chat("native-one", "Hello")
    altered["mapping"]["u"]["message"]["content"]["parts"] = ["He", "llo"]
    destination = tmp_path / "destination.json"
    destination.write_text(json.dumps([altered]))
    assert (
        verify_destination(tmp_path, destination, "tester@example.org")["checks"][0]["status"]
        == "changed"
    )


def test_native_web_copy_requires_new_id_and_complete_prefix(tmp_path, capsys):
    from continuity import main
    from continuity_archive import prepare

    bundle = tmp_path / "bundle"
    source = Path("examples/conversations.json")
    prepare(source, bundle)
    original = json.loads(source.read_text())[0]
    dest = tmp_path / "destination.json"
    args = ["verify-destination", str(bundle), str(dest), "--web-copy", original["id"]]
    dest.write_text(json.dumps([original]))
    assert main(args) == 1
    capsys.readouterr()
    copy = {**original, "id": "new", "title": "Renamed branch"}
    dest.write_text(json.dumps([original, copy]))
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0]["destination_ids"] == ["new"]
    dest.write_text(json.dumps([copy, {**copy, "id": "duplicate"}]))
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["checks"][0]["status"] == "ambiguous"
    copy["mapping"]["answer"]["message"]["content"]["parts"] = ["changed"]
    dest.write_text(json.dumps([copy]))
    assert main(args) == 1


def test_web_all_inventory_and_later_replies(tmp_path, capsys):
    from continuity import main
    from continuity_archive import prepare

    def conversation(cid, answer):
        detail = chat(cid, "A shared opening")
        detail["mapping"]["a"] = {
            "parent": "u",
            "message": {"author": {"role": "assistant"}, "content": {"parts": [answer]}},
        }
        detail["current_node"] = "a"
        return detail

    source = tmp_path / "conversations.json"
    originals = [
        conversation("first", "A résumé — 日本語"),
        conversation("second", "different"),
        conversation("third", "duplicated"),
        chat("one-sided", "Hello"),
    ]
    source.write_text(json.dumps(originals))
    bundle = tmp_path / "bundle"
    prepare(source, bundle)
    copy = conversation("new", "A résumé — 日本語")
    copy["mapping"]["later"] = {
        "parent": "a",
        "message": {"author": {"role": "user"}, "content": {"parts": ["Continue"]}},
    }
    copy.update(title="New title", current_node="later")
    target = tmp_path / "destination.json"
    target.write_text(
        json.dumps(
            [
                *originals,
                copy,
                conversation("dup1", "duplicated"),
                conversation("dup2", "duplicated"),
            ]
        )
    )
    assert main(["verify-destination", str(bundle), str(target), "--web-all"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == {"verified": 1, "missing": 1, "ambiguous": 1, "manual_review": 1}
    checks = {item["conversation_id"]: item for item in report["checks"]}
    assert checks["first"]["destination_ids"] == ["new"]
    assert checks["second"]["status"] == "missing"
    assert checks["third"]["status"] == "ambiguous"
    assert checks["one-sided"]["status"] == "manual_review"
    assert "shared opening" not in str(report)
