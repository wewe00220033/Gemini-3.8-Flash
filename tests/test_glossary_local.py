# -*- coding: utf-8 -*-
"""T-245: كلمات المالك من البوت بتعيش بعد Restart. كل Restart بيرجّع glossary.json لنسخة Git (Reset to FETCH_HEAD)."""
import json
import os
import zipfile

import pytest

import glossary

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)


class Bot:
    """بوت على فولدر: restart() بيعمل اللي السيرفر بيعمله، نسخة Git فوق اللي على القرص وعملية جديدة."""

    def __init__(self, root):
        self.path = os.path.join(str(root), "glossary.json")
        self.local = os.path.join(str(root), "state", "glossary_local.json")
        with open(os.path.join(ROOT, "glossary.json"), "rb") as f:
            self.git = f.read()
        self.restart()

    def restart(self):
        with open(self.path, "wb") as f:
            f.write(self.git)
        self.g = glossary.Glossary(self.path)
        return self.g

    def push(self, edit):
        doc = json.loads(self.git)
        edit(doc["entries"])
        self.git = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        return self.restart()

    def file(self):
        with open(self.local, encoding="utf-8") as f:
            return json.load(f)

    def say(self, text):
        return self.g.apply(text, "polished", False)[0]


@pytest.fixture
def bot(tmp_path):
    return Bot(tmp_path)


def by(entries, eid):
    return next(e for e in entries if e["id"] == eid)


def test_nothing_changes_without_bot_edits(bot):
    assert not os.path.exists(bot.local)
    assert [e["id"] for e in bot.g.entries(False)] == [e["id"] for e in json.loads(bot.git)["entries"]]


def test_add_survives_restart_and_never_touches_the_git_file(bot):
    e, created = bot.g.add("زعبوط", "FooTool", kind="spelling")
    assert created and e["id"] == "u_001" and bot.say("شغّل زعبوط") == "شغّل FooTool"
    e, created = bot.g.add("زعابيط", "FooTool", kind="spelling")
    assert not created and e["id"] == "u_001"
    with open(bot.path, "rb") as f:
        assert f.read() == bot.git
    for _ in range(2):
        bot.restart()
        assert bot.say("زعبوط وزعابيط") == "FooTool و FooTool"
    assert bot.g.add("تاني", "BarTool")[0]["id"] == "u_002"


def test_a_pattern_added_to_a_git_word_survives(bot):
    e, created = bot.g.add("دوكتو", "Doko", kind="spelling")
    assert not created and e["id"] == "g_182" and "دوكو" in e["patterns"]
    bot.restart()
    assert bot.say("دوكتو ودوكو") == "Doko و Doko" and len([e for e in bot.g.entries() if e["replacement"] == "Doko"]) == 1


def test_remove_survives_and_a_new_word_never_gets_an_old_id(bot):
    bot.g.add("زعبوط", "FooTool")
    assert bot.g.remove("زعبوط")["id"] == "u_001" and bot.g.remove("g_182")["replacement"] == "Doko"
    bot.restart()
    assert bot.say("زعبوط ودوكو") == "زعبوط ودوكو" and bot.g.find("Doko") is None
    assert bot.g.add("زعبوط", "FooTool")[0]["id"] == "u_002"


def test_removing_a_default_word_stays_removed(bot):
    bot.g.remove("g_008")
    bot.restart()
    assert bot.g.find("g_008") is None and "g_008" in bot.g.doc["tombstones"] and bot.say("غيّر موديل") == "غيّر موديل"


def test_confirm_survives(bot):
    bot.push(lambda es: es.append({"id": "g_900", "patterns": ["زعبوط"], "replacement": "?", "kind": "alias", "scope": "both", "status": "pending", "context_rules": [], "note": "?"}))
    assert bot.g.confirm("g_900") is None and bot.g.confirm("g_900", "FooTool")["status"] == "confirmed"
    bot.g.add("زعابيط", "FooTool")
    bot.restart()
    assert bot.say("زعبوط زعابيط") == "FooTool FooTool"
    bot.g.confirm("g_900", "BarTool")                             # غيّر رأيه: اللفظين يمشوا مع بعض
    bot.restart()
    assert bot.say("زعبوط زعابيط") == "BarTool BarTool"


def test_when_git_takes_the_word_the_newer_review_wins_later(bot):
    bot.g.add("زعبوط", "FooTool", kind="spelling")
    new = {"id": "g_900", "patterns": ["زعبوط"], "replacement": "FooTool", "kind": "spelling", "scope": "both", "status": "confirmed", "context_rules": []}
    bot.push(lambda es: es.append(new))
    assert bot.g.find("زعبوط")["id"] == "g_900" and bot.file()["added"] == [] and bot.file()["moved"][0]["replacement"] == "FooTool"
    bot.push(lambda es: by(es, "g_900").update(replacement="BarTool"))
    assert bot.say("زعبوط") == "BarTool"


def test_git_changing_a_confirmed_word_wins(bot):
    bot.g.confirm("g_182", "DokoBot")
    bot.restart()
    assert bot.say("دوكو") == "DokoBot"
    bot.push(lambda es: by(es, "g_182").update(replacement="Duck.ai"))
    assert bot.say("دوكو") == "Duck.ai" and len(bot.file()["moved"]) == 1


def test_counters_follow_bot_words(bot):
    bot.g.add("زعبوط", "FooTool")
    bot.g.apply("زعبوط زعبوط", "polished")
    bot.g.add("تاني", "BarTool")                                  # تعديل بعد العد مايصفّرش
    bot.restart()
    assert bot.g.find("FooTool")["hits"] == 2


def test_corrupt_local_file_is_kept_and_words_stay_while_running(bot, tmp_path):
    bot.g.add("زعبوط", "FooTool")
    with open(bot.local, "w", encoding="utf-8") as f:
        f.write('{"next": 1, "added": [{}]')
    bot.g.maybe_reload(force=True)
    bot.g.add("تاني", "BarTool")
    assert bot.say("زعبوط تاني") == "FooTool BarTool" and len(bot.file()["added"]) == 2
    assert [n for n in os.listdir(tmp_path / "state") if n.startswith("glossary_local.json.corrupt-")]


def test_corrupt_local_file_at_boot_is_loud(bot, tmp_path):
    os.makedirs(tmp_path / "state", exist_ok=True)
    with open(bot.local, "w", encoding="utf-8") as f:
        f.write('{"next": 1, "added": [{"id": "u_001"}], "confirmed": [], "removed": [], "moved": []}')
    said = []
    g = glossary.Glossary(bot.path, on_corrupt=said.append)
    assert said and "corrupt" in said[0] and len(g.entries()) == len(json.loads(bot.git)["entries"])


def test_corrupt_git_file_does_not_drop_bot_edits(bot):
    bot.g.remove("g_182")
    bot.g.add("دوكتو", "OtherTool")
    with open(bot.path, "w", encoding="utf-8") as f:
        f.write("{تالف")
    glossary.Glossary(bot.path)
    bot.restart()
    assert bot.g.find("g_182") is None and bot.say("دوكتو") == "OtherTool" and not bot.file()["moved"]


@pytest.mark.parametrize("cmd", ["/add_word زعبوط = FooTool", "/del_word g_182 confirm", "/confirm_word g_182 = DokoBot"])
def test_full_disk_tells_the_owner_and_changes_nothing(fresh_env, monkeypatch, cmd):
    import telegram_bot as tb
    from config import Config
    bot = Bot(os.path.dirname(Config.GLOSSARY_FILE))
    said, before = [], json.dumps(bot.g.doc, sort_keys=True)
    monkeypatch.setattr(tb.glossary_mod, "get_glossary", lambda: bot.g)
    monkeypatch.setattr(tb, "send_telegram_message", lambda t, c, text, **k: said.append(text))
    monkeypatch.setattr(glossary.store, "atomic_write_json", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "disk")))
    tb.handle_text("T", "1", {"message_id": 1}, cmd)
    assert said == [said[0]] and said[0].startswith("❌") and "ماتحفظش" in said[0] and json.dumps(bot.g.doc, sort_keys=True) == before


def test_backup_export_and_guard_cover_bot_words(fresh_env):
    import backup
    import state_guard
    from config import Config
    import io
    bot = Bot(os.path.dirname(Config.GLOSSARY_FILE))
    bot.g.add("زعبوط", "FooTool")
    blob, names = backup.build_public_backup()
    assert "state/glossary_local.json" in names and b"FooTool" in zipfile.ZipFile(io.BytesIO(blob)).read("state/glossary_local.json")
    assert "FooTool" in bot.g.export_bytes().decode("utf-8")
    state_guard.check()
    os.remove(bot.local)
    assert "state/glossary_local.json" in state_guard.check()


def test_gate_sees_bot_words_with_the_git_file(bot, tmp_path):
    from test_glossary_gate import gate
    bot.g.add("دوكو", "OtherTool", kind="spelling")
    assert any(k == "clash" and "u_001" in i for k, i, _w in gate.check(bot.path, bot.local))
