"""장면 목록(scene_index): LoL 이벤트·드라마 컷 → 같은 칸의 장면, 값 목록 검사."""
import unittest

from pipeline import scene_index

PLAYERS = {"red_bot": {"team": "HLE", "name": "Gumayusi", "champion": "애쉬", "champion_en": "Ashe"},
           "blue_bot": {"team": "GEN", "name": "Ruler", "champion": "징크스", "champion_en": "Jinx"}}


def lol(clips=()):
    ev = [{"id": 1, "t": 100.0, "type": "kill", "subtype": None, "team": "red", "killer": "red_bot", "victims": ["blue_bot"],
           "assists": [], "tags": ["teamfight:2", "first_blood"], "lines": [{"text": "퍼블!"}], "game_time": "03:00"},
          {"id": 2, "t": 200.0, "type": "objective", "subtype": "dragon:chemtech", "team": "blue", "killer": "blue_bot",
           "victims": [], "assists": [], "tags": [], "lines": []}]
    return {"header": {"players": PLAYERS, "shorts": {"clips": list(clips)}},
            "segments": [{"type": "phase", "fields": {}, "children": [
                {"type": "cut", "fields": {"events": ev}}, {"type": "cut", "fields": {"events": ev[:1]}}]}]}


class SceneIndexTest(unittest.TestCase):
    def test_lol_events(self):
        idx = scene_index.build(lol([{"event_id": 1, "start_sec": 95.5, "end_sec": 103.0}]), "lol")
        a, b = idx["scenes"]
        self.assertEqual(len(idx["scenes"]), 2)  # 같은 이벤트가 두 컷에 있어도 한 번
        self.assertEqual((a["start"], a["end"]), (95.5, 103.0))  # 숏폼 클립 구간
        self.assertEqual((b["start"], b["end"]), (194.0, 204.0))  # 클립이 없으면 장르 정의 앞뒤 여유 6초 · 4초
        self.assertEqual([(p["name"], p["role"], p["side"]) for p in a["people"]],
                         [("Gumayusi", "killer", "red"), ("Ruler", "victim", "blue")])
        self.assertEqual((a["tags"], a["group"], a["text"]), (["teamfight", "first_blood", "red"], "teamfight-2", "퍼블!"))
        self.assertEqual(b["tags"], ["blue", "dragon"])
        self.assertEqual(idx["invalid"], 0)

    def test_drama_cuts(self):
        d = {"header": {}, "segments": [{"id": "cut-001", "type": "cut", "fields": {
            "from_sec": 1.0, "to_sec": 3.0, "characters": [{"id": "char-1", "name": "이가경"}, {"id": "char-2", "name": None}],
            "vision": {"desc": "가경이 걷는다", "action": "walk", "emotion": "tension", "intensity": 2}},
            "children": [{"type": "line", "fields": {"text": "안녕", "speaker": {"id": "char-3", "name": "강은호"}}},
                         {"type": "line", "fields": {"text": "응", "speaker": None}}]}]}
        d["segments"].append({"id": "cut-002", "type": "cut", "fields": {"from_sec": 3.0, "to_sec": 4.0, "characters": [],
                              "vision": {"desc": "금서희가 문틈으로 본다", "action": "look"}}, "children": []})
        s, t = scene_index.build(d, "drama", cast=[{"role": "이가경 / 금서희", "actor": "김유정"}])["scenes"]
        self.assertEqual(s["people"], [{"name": "이가경", "role": "on_screen"}, {"name": "강은호", "role": "speaker"}])
        self.assertEqual(t["people"], [{"name": "이가경", "role": "on_screen", "from": "desc"}])  # 얼굴은 못 찾았지만 설명에 (다른 이름)
        self.assertEqual((s["action"], s["tags"], s["text"]), ("walk", ["tension", "intense"], "가경이 걷는다 안녕 응"))

    def test_check_finds_unknown_values(self):
        bad = [{"id": "x", "start": 2, "end": 1, "people": [{"name": "a", "role": "boss"}], "action": "dance", "tags": ["wow"]}]
        self.assertEqual({k for _, k, _ in scene_index.check("drama", bad)}, {"action", "role", "tag", "time"})


if __name__ == "__main__":
    unittest.main()
