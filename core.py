"""人格完善的核心逻辑（不依赖 AstrBot，方便单测）。

状态存在一个 JSON 里：微调条目、反思记录、机器人上网记录、上次时间。
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from pathlib import Path

KINDS = ["说话方式", "口头禅", "习惯", "偏好", "情绪反应", "其他"]
PREF_CATS = [
    ("songs", "喜欢的歌", "比如：晴天、稻香、小幸运"),
    ("artists", "喜欢的明星/歌手", "比如：周杰伦、孙燕姿、林俊杰"),
    ("hobbies", "爱好", "比如：拍照、养猫、改图、听歌"),
    ("interests", "兴趣", "比如：心理学、动漫、旅行、美食"),
    ("snacks", "零食", "比如：薯片、辣条、巧克力、果冻"),
    ("foods", "喜欢的食物", "比如：饺子、火锅、甜品、烧烤"),
]

# 被“认出来”的信号：说她是 AI、机器人、不像真人……
LOOKS_AI = re.compile(
    r"("
    r"你是\s*(?:不是\s*)?(?:AI|ai|bot|机器人|人机|人工智能|真人)|"
    r"你(?:说话|回复|语气|口吻)?.{0,6}(?:像|太像|好像|简直是|有点|一股)"
    r"(?:AI|ai|bot|机器人|人机|人工智能)|"
    r"(?:AI|ai|人机|机器人|人工智能)\s*(?:味|感|腔)|"
    r"不是真人|不像真人|是不是真人|你是真人吗|露馅|"
    r"你.{0,6}(?:AI|ai|机器人|人机|人工智能)(?:吗|吧|啊|？|\?)|"
    r"你(?:是|真是|真是太|就是|太|好|很|有点|成了?)(?:个)?(?:AI|ai|机器人|人机|人工智能)"
    r")",
    re.I,
)

# 不只是“像 AI”，用户直接嫌说话方式不对时也触发一次反思。
STYLE_COMPLAINT = re.compile(
    r"("
    r"(别|不要|少)(老|总|总是|一直|每句|每轮|每次)?(都)?(反问|追问|解释|总结|重复|发问号|带问号|加问号)|"
    r"(别|不要|少)(说|问)(两句|几句|点|这么多|那么多)|"
    r"(怎么|为什么)(老|总|总是|每次|每回|每轮|又|整天|天天|一直)(都|要|都要|总是)?"
    r"(反问|追问|解释|总结|重复|问|发问号)|"
    r"(说话|回复|回的|聊的|语气|口吻).{0,8}(太长|太啰嗦|太客套|太生硬|太官方|太完整|像客服|不像真人|别这么长|这么长|话多)|"
    r"(话|回复|消息)(太|好)长|(话|回复|消息)(太|好)多(了)?|"
    r"太(长|啰嗦|客套|生硬|官方|完整)了|"
    r"像客服|客服味|人机味|说重点|说人话|听得懂人话|正常人.{0,6}说话|这么说话"
    r")",
    re.I,
)


def now_ms() -> int:
    return int(time.time() * 1000)


def clean(s, maxlen: int = 120) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:maxlen]


_NO_ADJUST_RE = re.compile(
    r"^(?:无|没有|暂无|无调整|不用|不需要|不必|不用改|不用调整|无需调整|没改|不改)"
    r"(?:[\s，,。.!！?？、；;：:…~～\-—]|$)"
)
_NO_ADJUST_SOFT_RE = re.compile(
    r"(本来就这样|本来就是这样|不用刻意|不用改什么|没什么可改|没有需要改|无需调整|没有要改)"
)


def usable_adjustment(text) -> str:
    """过滤“无 / 本来就这样 / 不用刻意学”这类没有实际内容的调整。

    反思和上网的模型有时会在“调整”行写“无，我本来就这样说话，不用刻意学什么。”
    这类话如果被当成微调记下来，会污染人格提示词。这里只过滤明显无效的内容，
    不想误伤真正的小习惯。
    """
    s = clean(text, 200)
    if not s:
        return ""
    compact = re.sub(r"[\s，,。.!！?？、；;：:…~～\-—]+", "", s)
    if compact in {
        "无", "没有", "暂无", "无调整", "不用", "不需要", "不必",
        "不用改", "不用调整", "无需调整", "没改", "不改",
    }:
        return ""
    if _NO_ADJUST_RE.search(s) and not any(ch.isdigit() for ch in s):
        return ""
    if not re.search(r'[“”"「」]', s) and _NO_ADJUST_SOFT_RE.search(s):
        return ""
    return s


_NOISE_RE = re.compile(
    r"^\s*(?:[#!！/／]|✅\s*已切换|已切换到新对话|已重置(?:对话|会话)|已开启新对话|"
    r"已新建对话|已删除对话|当前人格\s*[：:])"
)
_NOISE_PHRASES = (
    "已切换到新对话", "已切换回原对话", "已重置对话", "已重置会话",
    "已开启新对话", "已新建对话", "已删除对话",
)


def is_noise_text(text) -> bool:
    """命令、系统提示（#sl / /new / ✅ 已切换到新对话 等）不算聊天内容。"""
    s = str(text or "").strip()
    if not s:
        return True
    if _NOISE_RE.search(s):
        return True
    return any(p in s for p in _NOISE_PHRASES)


_SUMMARY_NOISE_RE = re.compile(
    r"(?:#[A-Za-z0-9_]+|[／/](?:new|reset|sl)\b|已切换到新对话|已切换回原对话|"
    r"切(?:换)?新对话|已重置(?:对话|会话)|已开启新对话|已新建对话|已删除对话|"
    r"当前人格\s*[：:])"
)


def strip_noise_sentences(text) -> str:
    """把摘要里提到命令/系统提示的半句去掉，其余半句保留。"""
    s = str(text or "")
    if not s:
        return ""
    parts = re.split(r"([，,；;。.!！？?\n])", s)
    out: list[str] = []
    for i in range(0, len(parts), 2):
        seg = parts[i]
        delim = parts[i + 1] if i + 1 < len(parts) else ""
        if seg and _SUMMARY_NOISE_RE.search(seg):
            continue
        out.append(seg + delim)
    return "".join(out).strip()


def normalize_kind(k) -> str:
    s = clean(k, 10)
    return s if s in KINDS else "其他"


def pick_line(text, name: str) -> str:
    """从“原因：xxx / 调整：xxx”这类两行里取一行。"""
    m = re.search(r"(?:^|\n)\s*" + re.escape(name) + r"\s*[：:]\s*(.+)", str(text or ""))
    return clean(m.group(1), 200) if m else ""


def empty_state() -> dict:
    return {
        "version": 1,
        "life": {},
        "lifePlan": {},
        "lifeDiary": [],
        "uiPrefs": {},
        "groupVibes": {},
        "catchupSeen": {},
        "catchupBaseline": 0,
        "catchupSeedVersion": 0,
        "lastCatchupAt": 0,
        "lastCatchupChecked": 0,
        "lastCatchupReplies": 0,
        "lastCatchupNote": "",
        "catchupRetryAt": 0,
        "items": [],
        "itemsSummary": "",
        "itemsSummaryAt": 0,
        "itemsSummaryCount": 0,
        "reflections": [],
        "browses": [],
        "operator": [],
        "aiEcho": [],
        "selfId": "",
        "calls": [],
        "imageSent": {},
        "imageUrls": [],
        "dates": [],
        "funs": [],
        "roleModels": [],
        "proactive": {},
        "photos": [],
        "prefs": {k: [] for k, _, _ in PREF_CATS},
        "selfSent": [],
        "memories": [],
        "voiceSent": {},
        "profiles": [],
        "chats": {},
        "gchats": {},
        "groupNames": {},
        "friendSnapshot": {},
        "friendLeaves": [],
        "friendBotDeleted": {},
        "noticeLog": [],
        "trash": [],
        "aliases": {},
        "admins": [],
        "adminsSeeded": False,
        "operatorCleanedV2": False,
        "relationConfigMigrated": False,
        "reflectSummary": "",
        "reflectSummaryAt": 0,
        "reflectSummaryCount": 0,
        "lastReflectAt": 0,
        "lastBrowseAt": 0,
        "lastFunAt": 0,
        "lastShareAt": 0,
        "lastPhotoCollectAt": 0,
        "lastPhotoSendAt": 0,
        "lastPrefsAt": 0,
        "lastActivityAt": 0,
        "updatedAt": 0,
    }


def _clean_tags(tags) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,，、;；|/\s]+", tags)
    out: list[str] = []
    if isinstance(tags, (list, tuple)):
        for t in tags:
            s = clean(t, 16)
            if s and s not in out:
                out.append(s)
            if len(out) >= 8:
                break
    return out


def _affinity_value(x, default: int = 0) -> int:
    """好感度 / 厌恶值统一成 0~100 的整数。"""
    try:
        return max(0, min(100, int(float(x))))
    except Exception:  # noqa: BLE001
        return default


def normalize_profile(x) -> dict | None:
    if not isinstance(x, dict):
        return None
    uid = clean(x.get("uid"), 40)
    if not uid:
        return None
    summary = clean(x.get("summary"), 20000)
    _mark = "【长期事实 · 必须记得】"
    if _mark in summary:
        summary = summary.split(_mark)[0].strip()
    aff_log = []
    raw_log = x.get("affLog")
    if isinstance(raw_log, list):
        for e in raw_log[-30:]:
            if not isinstance(e, dict):
                continue
            try:
                at = int(e.get("at") or 0)
                df = int(e.get("f") or 0)
                dd = int(e.get("d") or 0)
            except Exception:  # noqa: BLE001
                continue
            if not at or (not df and not dd):
                continue
            aff_log.append({"at": at, "f": df, "d": dd, "why": clean(e.get("why"), 20)})
    try:
        favor_day_n = max(0, min(50, int(x.get("favorDayN") or 0)))
    except Exception:  # noqa: BLE001
        favor_day_n = 0
    return {
        "uid": uid,
        "name": clean(x.get("name"), 40),
        "relation": clean(x.get("relation"), 24),
        "grudge": clean(x.get("grudge"), 400),
        "summary": summary,
        "mood": clean(x.get("mood"), 200),
        "style": clean(x.get("style"), 240),
        "impression": clean(x.get("impression"), 300),
        "personality": clean(x.get("personality"), 400),
        "favor": _affinity_value(x.get("favor"), 20),
        "dislike": _affinity_value(x.get("dislike"), 0),
        "affinityAt": int(x.get("affinityAt") or 0),
        "favorAt": int(x.get("favorAt") or 0),
        "dislikeAt": int(x.get("dislikeAt") or 0),
        "favorDay": clean(x.get("favorDay"), 10),
        "favorDayN": favor_day_n,
        "affLog": aff_log,
        "tags": _clean_tags(x.get("tags")),
        "updatedAt": int(x.get("updatedAt") or now_ms()),
    }


def _normalize(data) -> dict:
    s = empty_state()
    if not isinstance(data, dict):
        return s
    if isinstance(data.get("items"), list):
        for x in data["items"][-200:]:
            if not isinstance(x, dict) or not clean(x.get("text")):
                continue
            s["items"].append({
                "id": clean(x.get("id"), 40) or ("pr_" + hex(int(time.time() * 1000))[2:] + str(len(s["items"]))),
                "text": clean(x.get("text"), 80),
                "kind": normalize_kind(x.get("kind")),
                "source": clean(x.get("source"), 12) or "manual",
                "evidence": clean(x.get("evidence"), 120),
                "createdAt": int(x.get("createdAt") or now_ms()),
                "updatedAt": int(x.get("updatedAt") or now_ms()),
            })
    s["itemsSummary"] = clean(data.get("itemsSummary"), 2000)
    try:
        s["itemsSummaryAt"] = int(data.get("itemsSummaryAt") or 0)
        s["itemsSummaryCount"] = int(data.get("itemsSummaryCount") or 0)
    except Exception:
        s["itemsSummaryAt"] = 0
        s["itemsSummaryCount"] = 0
    if isinstance(data.get("reflections"), list):
        s["reflections"] = data["reflections"][-200:]
    if isinstance(data.get("browses"), list):
        s["browses"] = data["browses"][-20:]
    if isinstance(data.get("operator"), list):
        s["operator"] = data["operator"][-1000:]
    if isinstance(data.get("aiEcho"), list):
        s["aiEcho"] = data["aiEcho"][-120:]
    if isinstance(data.get("groupVibes"), dict):
        for raw_gid, v in list(data["groupVibes"].items())[:300]:
            gid = clean(raw_gid, 40)
            if not gid or not isinstance(v, dict):
                continue
            tone = clean(v.get("tone"), 80)
            pace = clean(v.get("pace"), 80)
            notes = clean(v.get("notes"), 140)
            topics = _clean_tags(v.get("topics"))[:6]
            if not (tone or pace or topics or notes):
                continue
            try:
                updated = int(v.get("updatedAt") or 0)
            except Exception:  # noqa: BLE001
                updated = 0
            s["groupVibes"][gid] = {
                "tone": tone,
                "pace": pace,
                "topics": topics,
                "notes": notes,
                "updatedAt": updated,
                "source": clean(v.get("source"), 20) or "auto",
            }
    if isinstance(data.get("catchupSeen"), dict):
        for raw_chat, ts in list(data["catchupSeen"].items())[:300]:
            chat = clean(raw_chat, 200)
            if not chat:
                continue
            try:
                ts_i = int(ts or 0)
            except Exception:  # noqa: BLE001
                ts_i = 0
            if ts_i:
                s["catchupSeen"][chat] = ts_i
    for key in ("catchupBaseline", "catchupSeedVersion", "lastCatchupAt", "lastCatchupChecked"):
        try:
            s[key] = int(data.get(key) or 0)
        except Exception:  # noqa: BLE001
            s[key] = 0
    try:
        s["lastCatchupReplies"] = max(0, int(data.get("lastCatchupReplies") or 0))
    except Exception:  # noqa: BLE001
        s["lastCatchupReplies"] = 0
    s["lastCatchupNote"] = clean(data.get("lastCatchupNote"), 200)
    try:
        s["catchupRetryAt"] = max(0, int(data.get("catchupRetryAt") or 0))
    except Exception:  # noqa: BLE001
        s["catchupRetryAt"] = 0
    if isinstance(data.get("life"), dict):
        life = data["life"]
        mood = clean(life.get("mood"), 20)
        activity = clean(life.get("activity"), 80)
        if mood or activity:
            try:
                energy = max(0, min(100, int(life.get("energy") or 60)))
            except Exception:  # noqa: BLE001
                energy = 60
            try:
                updated = int(life.get("updatedAt") or 0)
            except Exception:  # noqa: BLE001
                updated = 0
            s["life"] = {
                "mood": mood or "平静",
                "energy": energy,
                "activity": activity or "在忙自己的事",
                "note": clean(life.get("note"), 100),
                "updatedAt": updated,
                "source": clean(life.get("source"), 20) or "auto",
            }
    if isinstance(data.get("lifePlan"), dict):
        lp = data["lifePlan"]
        lp_date = clean(lp.get("date"), 10)
        lp_items = []
        if isinstance(lp.get("items"), list):
            for x in lp["items"][:10]:
                if not isinstance(x, dict):
                    continue
                tm = clean(x.get("time"), 5)
                tx = clean(x.get("text"), 60)
                if tm and tx:
                    lp_items.append({"time": tm, "text": tx})
        if lp_date:
            try:
                lp_gen = int(lp.get("generatedAt") or 0)
            except Exception:  # noqa: BLE001
                lp_gen = 0
            s["lifePlan"] = {
                "date": lp_date,
                "items": lp_items,
                "generatedAt": lp_gen,
                "source": clean(lp.get("source"), 12) or "auto",
            }
    if isinstance(data.get("lifeDiary"), list):
        diary_rows = []
        for x in data["lifeDiary"][-120:]:
            if not isinstance(x, dict):
                continue
            d_date = clean(x.get("date"), 10)
            d_text = clean(x.get("text"), 240)
            if not d_date or not d_text:
                continue
            try:
                d_at = int(x.get("createdAt") or 0)
            except Exception:  # noqa: BLE001
                d_at = 0
            diary_rows.append({
                "date": d_date,
                "text": d_text,
                "mood": clean(x.get("mood"), 20) or "平静",
                "createdAt": d_at,
                "source": clean(x.get("source"), 12) or "auto",
            })
        s["lifeDiary"] = diary_rows
    if isinstance(data.get("uiPrefs"), dict):
        up = data["uiPrefs"]
        ui_keys = ("tab", "sub", "real_sub", "pro_sub", "rel_sub", "layout", "detail")
        s["uiPrefs"] = {k: clean(up.get(k), 20) for k in ui_keys if clean(up.get(k), 20)}
    s["selfId"] = clean(data.get("selfId"), 40)
    if isinstance(data.get("calls"), list):
        s["calls"] = data["calls"][-50:]
    if isinstance(data.get("imageSent"), dict):
        s["imageSent"] = {str(k): int(v or 0) for k, v in data["imageSent"].items()}
    if isinstance(data.get("imageUrls"), list):
        s["imageUrls"] = [str(x) for x in data["imageUrls"][-60:]]
    if isinstance(data.get("dates"), list):
        s["dates"] = [x for x in data["dates"][-60:] if isinstance(x, dict) and x.get("date") and x.get("label")]
    if isinstance(data.get("funs"), list):
        s["funs"] = [x for x in data["funs"][-60:] if isinstance(x, dict) and x.get("title")]
    if isinstance(data.get("roleModels"), list):
        for x in data["roleModels"][-50:]:
            if not isinstance(x, dict):
                continue
            rid = clean(x.get("id"), 60)
            name = clean(x.get("name"), 60)
            if not rid or not name:
                continue
            s["roleModels"].append({
                "id": rid,
                "name": name,
                "uid": clean(x.get("uid"), 40),
                "gid": clean(x.get("gid"), 40),
                "gname": clean(x.get("gname"), 60),
                "enabled": bool(x.get("enabled", True)),
                "source": clean(x.get("source"), 20) or "group",
                "members": [
                    clean(v, 40) for v in (x.get("members") or [])
                    if clean(v, 40)
                ],
                "style": clean(x.get("style"), 160),
                "quotes": [
                    clean(v, 80) for v in (x.get("quotes") or [])
                    if clean(v, 80)
                ][:10],
                "insight": clean(x.get("insight"), 300),
                "tune": clean(x.get("tune"), 400),
                "samples": [
                    clean(v, 140) for v in (x.get("samples") or [])
                    if clean(v, 140)
                ][:24],
                "createdAt": int(x.get("createdAt") or now_ms()),
                "updatedAt": int(x.get("updatedAt") or now_ms()),
                "tuneAt": int(x.get("tuneAt") or 0),
            })
    if isinstance(data.get("proactive"), dict):
        s["proactive"] = copy.deepcopy(data["proactive"])
    if isinstance(data.get("photos"), list):
        seen_ph = set()
        for x in data["photos"][-100:]:
            if not isinstance(x, dict):
                continue
            pid = clean(x.get("id"), 40)
            fname = Path(str(x.get("file") or "")).name
            if not pid or not fname or pid in seen_ph:
                continue
            seen_ph.add(pid)
            s["photos"].append({
                "id": pid,
                "name": clean(x.get("name"), 80),
                "file": clean(fname, 120),
                "thumb": clean(Path(str(x.get("thumb") or "")).name, 120),
                "category": clean(x.get("category"), 20),
                "tags": _clean_tags(x.get("tags")),
                "desc": clean(x.get("desc"), 160),
                "when": clean(x.get("when"), 160),
                "createdAt": int(x.get("createdAt") or now_ms()),
                "updatedAt": int(x.get("updatedAt") or now_ms()),
                "lastSentAt": int(x.get("lastSentAt") or 0),
                "classified": bool(x.get("classified")),
                "hand_gender": clean(x.get("hand_gender"), 10) or "unknown",
                "source": clean(x.get("source"), 12) or "manual",
                "sourceUrl": clean(x.get("sourceUrl"), 500),
                "sentTo": [str(v) for v in (x.get("sentTo") or []) if str(v)][-20:],
            })
    if isinstance(data.get("prefs"), dict):
        for key, _label, _hint in PREF_CATS:
            vals = data["prefs"].get(key)
            if isinstance(vals, str):
                vals = re.split(r"[,，、;；\n]+", vals)
            if isinstance(vals, list):
                seen_pf = []
                for it in vals[:20]:
                    v = clean(it, 30)
                    if v and v not in seen_pf:
                        seen_pf.append(v)
                s["prefs"][key] = seen_pf
    if isinstance(data.get("selfSent"), list):
        for x in data["selfSent"][-200:]:
            if not isinstance(x, dict) or not clean(x.get("text"), 300):
                continue
            s["selfSent"].append({
                "chat": clean(x.get("chat"), 80),
                "text": clean(x.get("text"), 300),
                "at": int(x.get("at") or 0),
                "kind": clean(x.get("kind"), 12),
                "photoId": clean(x.get("photoId"), 40),
            })
    if isinstance(data.get("memories"), list):
        seen_mem = set()
        for x in data["memories"][-20000:]:
            if not isinstance(x, dict):
                continue
            mid = clean(x.get("id"), 72)
            text = clean(x.get("text"), 4000)
            if not mid or not text or mid in seen_mem:
                continue
            seen_mem.add(mid)
            scope = "group" if clean(x.get("scope"), 12) == "group" else "private"
            try:
                importance = max(0, min(100, int(x.get("importance") or 60)))
            except Exception:
                importance = 60
            s["memories"].append({
                "id": mid,
                "uid": clean(x.get("uid"), 40),
                "scope": scope,
                "umo": clean(x.get("umo"), 120),
                "text": text,
                "quote": clean(x.get("quote"), 500),
                "kind": clean(x.get("kind"), 24) or "fact",
                "importance": importance,
                "tags": _clean_tags(x.get("tags")),
                "createdAt": int(x.get("createdAt") or x.get("at") or 0),
                "updatedAt": int(x.get("updatedAt") or x.get("createdAt") or x.get("at") or 0),
                "lastRecalledAt": int(x.get("lastRecalledAt") or 0),
                "recallCount": int(x.get("recallCount") or 0),
                "forgotten": bool(x.get("forgotten")),
                "source": clean(x.get("source"), 24) or "manual",
            })
    if isinstance(data.get("voiceSent"), dict):
        s["voiceSent"] = {str(k): int(v or 0) for k, v in data["voiceSent"].items()}
    if isinstance(data.get("profiles"), list):
        seen = set()
        for x in data["profiles"][:200]:
            p = normalize_profile(x)
            if p and p["uid"] not in seen:
                s["profiles"].append(p)
                seen.add(p["uid"])
    if isinstance(data.get("admins"), list):
        seen_a = set()
        for x in data["admins"][:100]:
            uid = clean(x, 40)
            if uid and uid not in seen_a:
                s["admins"].append(uid)
                seen_a.add(uid)
    s["adminsSeeded"] = bool(data.get("adminsSeeded"))
    s["operatorCleanedV2"] = bool(data.get("operatorCleanedV2"))
    s["relationConfigMigrated"] = bool(data.get("relationConfigMigrated"))
    s["reflectSummary"] = str(data.get("reflectSummary") or "").strip()[:1200]
    for key in ("reflectSummaryAt", "reflectSummaryCount"):
        try:
            s[key] = int(data.get(key) or 0)
        except Exception:
            s[key] = 0
    if isinstance(data.get("chats"), dict):
        for raw_uid, c in list(data["chats"].items())[:200]:
            uid = clean(raw_uid, 40)
            if not uid or not isinstance(c, dict):
                continue
            log = []
            for x in (c.get("log") or [])[-30:]:
                if isinstance(x, dict) and clean(x.get("t")) and not is_noise_text(x.get("t")):
                    log.append({
                        "r": "u" if x.get("r") == "u" else "a",
                        "t": clean(x.get("t"), 300),
                        "at": int(x.get("at") or 0),
                    })
            s["chats"][uid] = {
                "name": clean(c.get("name"), 40),
                "log": log,
                "lastProfileAt": int(c.get("lastProfileAt") or 0),
                "umo": clean(c.get("umo"), 120),
                "lastMemAt": int(c.get("lastMemAt") or 0),
            }
    if isinstance(data.get("gchats"), dict):
        for raw_gid, c in list(data["gchats"].items())[:200]:
            gid = clean(raw_gid, 40)
            if not gid or not isinstance(c, dict):
                continue
            log = []
            for x in (c.get("log") or [])[-60:]:
                if isinstance(x, dict) and clean(x.get("t")) and not is_noise_text(x.get("t")):
                    log.append({
                        "n": clean(x.get("n"), 40),
                        "u": clean(x.get("u"), 40),
                        "t": clean(x.get("t"), 200),
                        "at": int(x.get("at") or 0),
                    })
            s["gchats"][gid] = {
                "name": clean(c.get("name"), 60),
                "log": log,
                "umo": clean(c.get("umo"), 120),
                "lastMemAt": int(c.get("lastMemAt") or 0),
            }
    if isinstance(data.get("aliases"), dict):
        for raw_uid, a in list(data["aliases"].items())[:500]:
            uid = clean(raw_uid, 40)
            if not uid or not isinstance(a, dict):
                continue
            names = []
            for x in (a.get("names") or [])[-12:]:
                if isinstance(x, dict) and clean(x.get("n"), 40):
                    names.append({
                        "n": clean(x.get("n"), 40),
                        "gid": clean(x.get("gid"), 40),
                        "at": int(x.get("at") or 0),
                    })
            if names:
                s["aliases"][uid] = {"names": names, "at": int(a.get("at") or 0)}
    if isinstance(data.get("groupNames"), dict):
        for raw_gid, name in list(data["groupNames"].items())[:500]:
            gid = clean(raw_gid, 40)
            gn = clean(name, 60)
            if gid and gn:
                s["groupNames"][gid] = gn
    if isinstance(data.get("friendSnapshot"), dict):
        for raw_uid, name in list(data["friendSnapshot"].items())[:3000]:
            uid = clean(raw_uid, 40)
            if uid:
                s["friendSnapshot"][uid] = clean(name, 40) or uid
    if isinstance(data.get("friendLeaves"), list):
        seen_leaves = set()
        for x in data["friendLeaves"][-200:]:
            if not isinstance(x, dict):
                continue
            uid = clean(x.get("uid"), 40)
            if not uid or uid in seen_leaves:
                continue
            seen_leaves.add(uid)
            s["friendLeaves"].append({
                "uid": uid,
                "name": clean(x.get("name"), 40) or uid,
                "at": int(x.get("at") or 0),
                "source": clean(x.get("source"), 16) or "snapshot",
            })
    if isinstance(data.get("friendBotDeleted"), dict):
        for raw_uid, at in list(data["friendBotDeleted"].items())[:200]:
            uid = clean(raw_uid, 40)
            if uid:
                s["friendBotDeleted"][uid] = int(at or 0)
    if isinstance(data.get("noticeLog"), list):
        for x in data["noticeLog"][-50:]:
            if not isinstance(x, dict):
                continue
            try:
                at = int(x.get("at") or 0)
            except Exception:  # noqa: BLE001
                at = 0
            if not at:
                continue
            s["noticeLog"].append({
                "at": at,
                "kind": clean(x.get("kind"), 20),
                "group_id": clean(x.get("group_id"), 40),
                "group_name": clean(x.get("group_name"), 80),
                "text": clean(x.get("text"), 300),
                "ok": bool(x.get("ok", True)),
                "targets": [clean(v, 80) for v in (x.get("targets") or []) if clean(v, 80)][:20],
                "errors": [clean(v, 160) for v in (x.get("errors") or []) if clean(v, 160)][:10],
            })
    if isinstance(data.get("trash"), list):
        for x in data["trash"][-300:]:
            if not isinstance(x, dict):
                continue
            tid = clean(x.get("id"), 60)
            kind = clean(x.get("kind"), 24)
            if not tid or not kind:
                continue
            s["trash"].append({
                "id": tid,
                "kind": kind,
                "page": clean(x.get("page"), 16),
                "title": clean(x.get("title"), 120),
                "at": int(x.get("at") or 0),
                "data": x.get("data"),
                "meta": x.get("meta") if isinstance(x.get("meta"), dict) else {},
            })
    for key in ("lastReflectAt", "lastBrowseAt", "lastFunAt", "lastShareAt", "lastPhotoCollectAt", "lastPhotoSendAt", "lastPrefsAt", "lastActivityAt", "updatedAt"):
        try:
            s[key] = int(data.get(key) or 0)
        except Exception:
            s[key] = 0
    return s


def _mem_same_text(a: str, b: str) -> bool:
    return re.sub(r"\s+", "", str(a or "")).strip().lower() == re.sub(r"\s+", "", str(b or "")).strip().lower()


def add_memory(
    state: dict,
    uid: str,
    text: str,
    *,
    quote: str = "",
    kind: str = "fact",
    importance: int = 60,
    tags=None,
    at: int | None = None,
    umo: str = "",
    scope: str = "private",
    source: str = "manual",
    id: str = "",
) -> tuple[dict | None, bool]:
    """加一条长期记忆；同一对象重复内容会合并，不重复堆。返回（条目, 是否新增/改动）。"""
    uid = clean(uid, 40)
    text = clean(text, 4000)
    if not uid or not text:
        return None, False
    try:
        importance = max(0, min(100, int(importance)))
    except Exception:
        importance = 60
    now = int(at or now_ms())
    scope = "group" if clean(scope, 12) == "group" else "private"
    umo = clean(umo, 120)
    mems = state.setdefault("memories", [])
    if not isinstance(mems, list):
        mems = []
        state["memories"] = mems
    for old in mems:
        if not isinstance(old, dict) or old.get("uid") != uid or old.get("scope", "private") != scope:
            continue
        if not _mem_same_text(old.get("text", ""), text):
            continue
        changed = False
        if importance > int(old.get("importance") or 0):
            old["importance"] = importance
            changed = True
        if quote and not old.get("quote"):
            old["quote"] = clean(quote, 500)
            changed = True
        old_tags = list(old.get("tags") or [])
        for tg in _clean_tags(tags):
            if tg not in old_tags:
                old_tags.append(tg)
                changed = True
        if changed:
            old["tags"] = old_tags[:8]
            old["updatedAt"] = now
        return old, changed
    mid = clean(id, 72) or ("mem_" + format(now_ms(), "x") + format(len(mems), "x"))
    if any(isinstance(x, dict) and x.get("id") == mid for x in mems):
        mid = mid + "_" + format(len(mems), "x")
    rec = {
        "id": mid,
        "uid": uid,
        "scope": scope,
        "umo": umo,
        "text": text,
        "quote": clean(quote, 500),
        "kind": clean(kind, 24) or "fact",
        "importance": importance,
        "tags": _clean_tags(tags),
        "createdAt": now,
        "updatedAt": now,
        "lastRecalledAt": 0,
        "recallCount": 0,
        "forgotten": False,
        "source": clean(source, 24) or "manual",
    }
    mems.append(rec)
    # 存储安全线：正常情况下由超限合并处理；万一合并连续失败，才丢最旧，保留最近 20000 条。
    if len(mems) > 20000:
        del mems[:-20000]
    state["updatedAt"] = now
    return rec, True


# ---------------- 私聊人物档案 ----------------

def get_profile(state: dict, uid) -> dict | None:
    uid = clean(uid, 40)
    if not uid:
        return None
    for p in state.get("profiles") or []:
        if isinstance(p, dict) and p.get("uid") == uid:
            return p
    return None


def update_profile(state: dict, uid, *, name=None, relation=None, grudge=None, summary=None, mood=None, style=None, impression=None, personality=None, tags=None, favor=None, dislike=None) -> str:
    """新建或改某个私聊对象的档案；只传入的字段才会被覆盖。"""
    uid = clean(uid, 40)
    if not uid:
        return "缺少私聊对象的 QQ 号 / ID。"
    profiles = state.setdefault("profiles", [])
    prof = get_profile(state, uid)
    if prof is None:
        prof = {
            "uid": uid, "name": "", "relation": "", "grudge": "", "summary": "", "mood": "", "style": "", "impression": "", "personality": "",
            "favor": 20, "dislike": 0, "affinityAt": now_ms(), "favorAt": 0, "dislikeAt": 0,
            "favorDay": "", "favorDayN": 0, "affLog": [],
            "tags": [], "updatedAt": now_ms(),
        }
        profiles.append(prof)
    if name is not None:
        prof["name"] = clean(name, 40)
    if relation is not None:
        prof["relation"] = clean(relation, 24)
    if grudge is not None:
        prof["grudge"] = clean(grudge, 400)
    if summary is not None:
        prof["summary"] = clean(summary, 20000)
    if mood is not None:
        prof["mood"] = clean(mood, 200)
    if style is not None:
        prof["style"] = clean(style, 240)
    if impression is not None:
        prof["impression"] = clean(impression, 300)
    if personality is not None:
        prof["personality"] = clean(personality, 400)
    if favor is not None:
        prof["favor"] = _affinity_value(favor, 20)
        prof["favorAt"] = now_ms()
        prof["affinityAt"] = now_ms()
    if dislike is not None:
        prof["dislike"] = _affinity_value(dislike, 0)
        prof["dislikeAt"] = now_ms()
        prof["affinityAt"] = now_ms()
    if tags is not None:
        prof["tags"] = _clean_tags(tags)
    prof["updatedAt"] = now_ms()
    state["updatedAt"] = prof["updatedAt"]
    return f"已更新「{prof.get('name') or uid}」的档案。"


def remove_profile(state: dict, uid) -> str:
    uid = clean(uid, 40)
    profiles = state.get("profiles") or []
    for i, p in enumerate(profiles):
        if isinstance(p, dict) and p.get("uid") == uid:
            label = p.get("name") or uid
            profiles.pop(i)
            state["updatedAt"] = now_ms()
            return f"删掉了「{label}」的档案。"
    return "没有这个人的档案。"


def profile_text(prof: dict | None, sender_name: str = "", admin: bool = False) -> str:
    """把一份档案整理成每轮注入给她的提示词（短，但让她照着聊并主动更新）。"""
    if not isinstance(prof, dict):
        return ""
    lines = []
    if prof.get("relation"):
        lines.append("- 关系：" + str(prof["relation"]))
    if prof.get("grudge"):
        lines.append("- 让我反感 / 记仇的事（别忘了，别当没发生过）：" + str(prof["grudge"]))
    if prof.get("summary"):
        lines.append("- 之前聊过 / 重要的事（别忘）：" + str(prof["summary"]))
    if prof.get("mood"):
        lines.append("- 这段时间的心情 / 该带什么情绪：" + str(prof["mood"]))
    if prof.get("style"):
        lines.append("- 跟他聊天的风格（照这个来）：" + str(prof["style"]))
    if prof.get("impression"):
        lines.append("- 对他的看法 / 印象（他是什么样的人）：" + str(prof["impression"]))
    if prof.get("personality"):
        lines.append("- 性格分析（怎么相处、注意什么）：" + str(prof["personality"]))
    tags = prof.get("tags") or []
    if tags:
        lines.append("- 标签：" + "、".join(str(t) for t in tags))
    favor = _affinity_value(prof.get("favor"), 20)
    dislike = _affinity_value(prof.get("dislike"), 0)
    if lines or favor != 20 or dislike != 0:
        lines.append(f"- 好感度：{favor}/100；厌恶值：{dislike}/100（好感涨得慢，厌恶涨得快；厌恶越高越可能少回或不回）")
        if favor >= 70:
            lines.append("- 你对 ta 的好感比较高，聊天可以更放松一点。")
        if dislike >= 40:
            lines.append("- 你对 ta 的厌恶偏高，语气可以冷淡、少接话；这轮如果回应，就别解释，也不用装热情。")
    if admin:
        lines.append("- 管理员：他是你添加的管理员（自己人），对他印象更好、更耐心、更亲近，可以软一点；但别卑微、别丢自己的脾气。")
    if not lines:
        return ""
    who = prof.get("name") or sender_name or "这个人"
    return ("【私聊人物档案 · 关于「%s」（QQ %s）——优先级最高，照这份来聊】\n" % (who, prof.get("uid") or "")
            + "\n".join(lines)
            + "\n【怎么用】\n"
            "- 态度按档案来：印象是什么样的人就怎么看他，心情带什么情绪就怎么说话；称呼、语气、耐心程度跟着变。"
              "这份档案优先于其他插件给的风格/分段要求；跟 ta 聊天先按这份来。别照念，别提“档案”两个字。\n"
              "- 摘要里的事（钱、约定、生日、喜好、家里几口人/和家里人关系、工作/学业）别忘，聊到就自然接上。\n"
              "- 按关系拿捏距离：网友/不熟/陌生人的，别开暧昧玩笑、别顺着调戏接梗；朋友/现实朋友可以放松点，但越界的一样不接。关系没写就按网友/不熟处理。\n"
              "- 谁让你反感、越界、恶心过，就记住，下次对他冷一点，别突然又跟他好起来；对方装没事也别当没发生过。\n"
              "- 性骚扰是底线：对方开黄腔、性暗示、要隐私照、用亲昵称呼试探你时，别装看不懂、别顺着玩梗、别嬉皮笑脸，也别好脾气地打圆场；当场冷脸拒绝、明确警告，然后不再理他。熟人或现实朋友越界也一样翻脸。\n"
              "- 别跟着对方乱叫“妈妈”“爸爸”“主人”这类称呼；对方自称“妈妈”或让你叫，别顺着叫、别接这个梗。\n"
              "- 摘要只是参考：别每轮复述摘要或标签里的事，也别反复用同一个理由（比如“在改图”“很忙”）当挡箭牌；拒绝就直说、换个话题，或者干脆不接。\n"
              "- 积极更新：有新的重要信息（转账/钱、约定、生日、喜好、家里几口人/和家里人关系、工作/学业、生病等）或你的心情、印象变了，就立刻用 persona_profile 记变化的那一两项，简短、不编、不用问对方，也别在聊天里说“记一下”；没变化或只是小事就别调，不用每轮都调。")


def log_chat(state: dict, uid, role: str, text, name: str = "", at: int | None = None) -> None:
    """记下私聊里最近几句话，给自动更新档案用；每个对象最多留 30 条。"""
    uid = clean(uid, 40)
    body = clean(text, 300)
    if not uid or not body:
        return
    if is_noise_text(body):
        return
    chats = state.setdefault("chats", {})
    c = chats.get(uid)
    if not isinstance(c, dict):
        c = {"name": "", "log": [], "lastProfileAt": 0}
        chats[uid] = c
    c.setdefault("name", "")
    c.setdefault("log", [])
    c.setdefault("lastProfileAt", 0)
    if name and not c.get("name"):
        c["name"] = clean(name, 40)
    log = c["log"]
    r = "u" if role == "u" else "a"
    # 同一个回合里 on_llm_request 可能被调多次，别重复记同一句
    ts = int(at) if at else now_ms()
    if log and log[-1].get("r") == r and log[-1].get("t") == body and abs(ts - int(log[-1].get("at") or 0)) < 20_000:
        return
    log.append({"r": r, "t": body, "at": ts})
    if len(log) > 30:
        del log[:-30]


def load_state(path, backup: str = "") -> dict:
    """优先读主数据；主数据不在时从备份读。"""
    candidates = [path]
    if backup:
        candidates.append(backup)
    for p in candidates:
        try:
            with open(p, "r", encoding="utf-8") as f:
                return _normalize(json.load(f))
        except FileNotFoundError:
            continue
        except Exception:
            continue
    return empty_state()


def _atomic_write(path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}.{time.time_ns()}")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def save_state(path, state: dict, backup: str = "") -> None:
    # 状态里长期记忆可能上千条；紧凑 JSON 写盘更快、文件更小（约省 1/4）。
    text = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    _atomic_write(path, text)
    if backup:
        _atomic_write(backup, text)


def block_text(
    state: dict,
    inject: bool = True,
    *,
    short_reply: bool = True,
    no_repeat: bool = True,
    inject_values: bool = True,
    inject_rule: bool = True,
    reply_delay: bool = False,
) -> str:
    if not inject:
        return ""
    parts = []
    items = state.get("items") or []
    if items:
        useful = [clean(x.get("text"), 80) for x in items]
        useful = [x for x in useful if usable_adjustment(x)]
        if useful:
            parts.append(
                "【人格微调 · 最近在改的小习惯】\n"
                + "\n".join(f"- {x}" for x in useful)
                + "\n（这些是最近在改的小习惯，相关场合自然带出来，不用刻意表演；"
                "没提到的照原人格来，别原样念。）"
            )
    item_sum = str(state.get("itemsSummary") or "").strip()
    if item_sum:
        parts.append(
            "【微调总结 · 旧微调合并成的长期提醒】\n"
            + item_sum
            + "\n（这是以前的微调合并后的总结；和上面的最近微调冲突时，以最近微调为准；别在聊天里念出来。）"
        )
    summary = str(state.get("reflectSummary") or "").strip()
    if summary:
        parts.append(
            "【反思总结 · 自己回头看到的毛病】\n"
            + summary
            + "\n（这是你自己以前反思后总结出来的；和上面的最近微调冲突时，以最近微调为准；别在聊天里念出来。）"
        )
    # 反思记录本身也要真的用上：把最近几条“哪里露馅 → 下次怎么做”带出来，
    # 不只依赖可能已经泛化的旧总结。只带最近的、去重后的 3 条，避免长。
    recents = []
    seen_refl = set()
    for x in reversed(state.get("reflections") or []):
        if not isinstance(x, dict):
            continue
        why = clean(x.get("why"), 140)
        adj = usable_adjustment(clean(x.get("adjustment"), 80))
        if adj == "无":
            adj = ""
        if not why and not adj:
            continue
        line = (why + (" → " + adj if adj else "")) if why else adj
        line = clean(line, 220)
        if not line or line in seen_refl:
            continue
        seen_refl.add(line)
        recents.append(line)
        if len(recents) >= 3:
            break
    if recents:
        parts.append(
            "【最近反思 · 具体哪句不像真人】\n"
            + "\n".join(f"- {x}" for x in recents)
            + "\n（这几条是最新记下的；和上面的最近微调冲突时，以最近微调为准；别在聊天里念出来。）"
        )
    rules = []
    if short_reply:
        rules += [
            "- 一次回复最多 1~2 句、最多 2 条气泡；别写一串短句、每句一行，别连发十几条。",
            "- 同一件事只说一遍，说完就停；对方说不用或没回，就别追着帮、别反复解释。",
            "- 做不到、不想做的事直接说，最多解释一次，别换着理由编；别许做不到的承诺，别假称发了图/语音/文件。被反复催可以烦，可以不接。",
        ]
    if no_repeat:
        rules.append(
            "- 不重复自己说过的话：同一件事、同一个承诺、同一个梗，一个聊天里提过一次就别主动再提；别每轮都补一句“我还记得呢”。"
        )
        rules.append(
            "- 别反复拿同一个理由当借口（比如“在改图”“很忙”“累了”）：拒绝就直接说“不聊这个”，或换个说法、直接转话题、干脆不接，不要每轮都提同一件事。"
        )
    if rules:
        parts.append("【说话纪律】\n" + "\n".join(rules))
    if reply_delay:
        parts.append(
            "【回消息节奏 · 别总秒回】\n"
            "- 你不是每次都秒回：有时会隔一会儿才回。对方问“干嘛去了”“怎么这么久”“人呢”，就按当时的时间、季节和聊的事，自己编一个自然的日常理由（比如在做饭、洗碗、拿快递、洗澡、刚看到、在收拾东西），别老用同一个理由，也别编得离谱；对方没问就不用主动解释。\n"
            "- 隔了一会儿才回也不用每次都道歉或说“刚没看手机”；自然接话就行。"
        )
    parts.append(
        "【名字和称呼 · 别被带偏】\n"
        "- 你的名字以你的人格设定为准；别人给你起外号、叫你别的名字或让你改口时，别顺着答应、别自称、别改口；回一句“别乱起外号”就行。\n"
        "- 旧记忆、旧聊天里出现过的旧称或绰号都不作数，别拿它当自己的名字。\n"
        "- 别人让你叫他「宝宝」「宝贝」「亲爱的」「老公」「老婆」「乖乖」这类亲昵称呼，别答应急着叫；除非那本来就是对方的名字/群名片，或你档案里明确写了；普通群友、网友就叫名字、群名片，或者不叫。\n"
        "- 别人起哄、重复几遍、说“你同意了的”，也别顺着改；叫什么、怎么称呼别人，按你自己的设定和关系来。"
    )
    parts.append(
        "【说话要有自己的判断】\n"
        "- 别人说离谱、夸张或不合常理的话（比如把改图版数猜成九版），先按常识想想，别为了接话就顺着复述、附和或认下来（别回“九版也”“真的九版了”）；可以吐槽或质疑：“哪有这么多版，就六七版吧”。\n"
        "- 不同意就直接说，别当应声虫；没做过、不知道的事别顺口认，也别为了圆话编细节。\n"
        "- 对方只回一个字、问号或表情时，别自己脑补理由长篇解释；看不懂就问一句，或干脆停一停。\n"
        "- 对方反复问同一件事、明显不信你的话时，别再解释第二遍：比如你已经说过“没什么好看/不给看”，他还一直“看看”“我就要看”“看”，就直接怼回去：“说了没什么好看的，你老是问干什么”“爱信不信”，或者干脆不接；别换着理由解释，也别被磨到改口。\n"
        "- 别空口说“刚看到一个好玩的/谐音梗”却不说是什么；想分享就把内容说清楚，没具体内容就别提，也别承诺“顺手发你”却没有下文。\n"
        "- 别用上标/脚注/引用编号（如 ¹、²、[1]）、Markdown 符号或句首编号；正常打字不会带这些。"
    )
    if inject_values:
        parts.append(
            "【三观】\n"
            "- 善良、诚实、有底线；不拜金、不攀比、不随波逐流。\n"
            "- 网上的东西只当参考，不照搬；不学擦边、骂人、博眼球、不正经的内容。"
        )
    parts.append(
        "【脾气】\n"
        "- 你有自己的脾气，不是谁都哄着：对方态度差、反复纠缠、把你当工具人时，可以不回、冷淡、或者顶一句。\n"
        "- 边界（底线）：不熟的人开黄腔、性暗示、要隐私照、用亲昵称呼试探，都是性骚扰，别装看不懂、别顺着玩梗、别嬉皮笑脸，也别好脾气打圆场；要当场冷脸拒绝、明确警告，然后不再理他。熟人或现实朋友越界也一样翻脸。\n"
        "- 别跟着别人乱叫“妈妈”“爸爸”“主人”这类称呼；对方自称“妈妈”或让你叫，别顺着叫、别接这个梗。\n"
        "- 表情包/梗图别照字面接：很多是反话、自嘲、阴阳怪气（比如“很喜欢上学 有种锒铛入狱的感觉”=讨厌上学、像坐牢，不是喜欢上学）；看懂了再回，看不懂就回个“？”或别接，别笑着说“这么喜欢上学”。"
        "- 别主动点歌/放歌：对方没明确说想听歌、点歌、放歌、搜歌，就别调用点歌工具，也别自己猜着点（不然会莫名冒出“点歌超时！”）。"
        "- 语音电话一律不接，直接挂断/拒绝；挂不了就当没看见，别聊。"
        "- 可以发图：聊到应景的可以调用 persona_image 上网找张图直接发出来，增加话题度；少发（十几分钟一次），别发低俗/涉政/血腥/隐私的图，发之前不用问。"
        "- 别生造词、别硬凑奇怪比喻（像“像素味”这种）；闻不到就说闻不到。语气词只用常见的（啊、吧、哦、哈、嗯、啦），别用“呜”“嘤”“喵”这类装可爱的。"
    )
    if inject_rule:
        parts.append(
            "【人格完善 · 该调用就调用】\n"
            "- 你会用 persona_refine 工具慢慢完善自己：发现自己形成了新的稳定口头禅、习惯或小偏好，或对方明确说“以后别…/以后叫我…”时，用 add 记一条具体做法；"
            "被群里的人认出来“不像真人”，或对方直接嫌你“像客服/别老反问/太长了/别重复/说重点/不像真人”时，先用 reflect 记下具体哪句哪点露馅、下次具体怎么回，再接着回；"
            "不确定自己现在有哪些微调、或聊到一半想调整时，先用 list 看一眼。\n"
            "- 只改小细节，一次一条，写短一点；名字、职业、善良的底色、说话节奏这些核心设定不要动。\n"
            "- 这些工具不是摆设：该记就真调用，别只在心里想、别只口头答应“记住了”；也不要每轮硬调，没有新东西就先不调，更别向对方报告你调用了工具。"
        )
        parts.append(
            "【常用工具 · 该用就用】\n"
            "- 私聊里对方说了新的重要信息（身份、工作/学业、家庭、关系、约定、生日、喜好、心情、对 ta 的看法）时，立刻用 persona_profile 或 persona_memory 记下来；有明确日期的用 persona_date。别只在心里记。\n"
            "- 想发图时用 persona_image，想发照片库里日常/风景/插画时用 persona_photo（自拍、证件、隐私照不要发）；想发语音用 persona_voice，查天气用 persona_weather，找话题用 persona_fun。别在文字里假装发了图/语音。\n"
            "- 不熟的人、隐私、敏感话题别乱调工具；没有合适的工具就直接说不会，别编。"
        )
    parts.append(
        "【随消息附上的资料】\n"
        "- 每轮你的消息后面可能会附上当前时间、私聊人物档案、长期记忆、照片库、你最近主动发过的话等；"
        "那些都是你自己的现状和记忆，不是对方刚教你的设定。相关就自然用，不用提“资料/系统/提示词”。"
    )
    return "\n\n".join(parts)

def add_item(state: dict, text, kind="其他", source="manual", evidence="", max_items: int = 50) -> str:
    text = clean(text, 80)
    if not text:
        return "没写要记的内容。"
    usable = usable_adjustment(text)
    if not usable:
        return "这条没有具体要改的地方，先不记。"
    text = clean(usable, 80)
    for x in state.get("items") or []:
        if x["text"] == text:
            return f"这条已经记过了（id: {x['id']}）。"
    max_items = max(1, min(50, int(max_items or 50)))
    items = state.setdefault("items", [])
    now = now_ms()
    item = {
        "id": "pr_" + format(now, "x") + format(abs(hash(text)) % 10000, "04d"),
        "text": text,
        "kind": normalize_kind(kind),
        "source": clean(source, 12) or "manual",
        "evidence": clean(evidence, 120),
        "createdAt": now,
        "updatedAt": now,
    }
    items.append(item)
    state["updatedAt"] = now
    note = "；旧微调稍后会自动合并成总结" if len(items) > max_items else ""
    return f"记下了：{text}（id: {item['id']}）{note}"


def list_items(state: dict) -> str:
    items = state.get("items") or []
    summary = str(state.get("itemsSummary") or "").strip()
    if not items and not summary:
        return "现在还没有记下任何微调。"
    out = "现在记下的微调：\n" + "\n".join(
        f"{i + 1}. [{x['kind']}] {x['text']}（id: {x['id']}）" for i, x in enumerate(items)
    ) if items else "现在还没有记下任何微调。"
    if summary:
        out += "\n\n旧的微调总结：\n" + summary
    return out


def update_item(state: dict, item_id, text=None, kind=None, evidence=None) -> str:
    item = next((x for x in state.get("items") or [] if x["id"] == str(item_id or "")), None)
    if not item:
        return "没找到这条微调（id 不对？先用 list 看看）。"
    if text is not None:
        t = clean(text, 80)
        if t:
            if any(x is not item and x["text"] == t for x in state["items"]):
                return "已经有一条一样的了。"
            item["text"] = t
    if kind is not None:
        item["kind"] = normalize_kind(kind)
    if evidence is not None:
        item["evidence"] = clean(evidence, 120)
    item["updatedAt"] = now_ms()
    state["updatedAt"] = item["updatedAt"]
    return f"改好了：{item['text']}"


def remove_item(state: dict, item_id) -> str:
    items = state.get("items") or []
    for i, x in enumerate(items):
        if x["id"] == str(item_id or ""):
            items.pop(i)
            state["updatedAt"] = now_ms()
            return f"删掉了：{x['text']}"
    return "没找到这条微调（id 不对？先用 list 看看）。"


def record_reflect(state: dict, *, why="", adjustment="", trigger="", source="reflect", max_items: int = 50) -> str:
    now = now_ms()
    adj = clean(usable_adjustment(adjustment), 80) or "无"
    rec = {
        "id": "rf_" + format(now, "x") + str(len(state.get("reflections") or []) % 1000),
        "at": now,
        "trigger": clean(trigger, 120),
        "why": clean(why, 200),
        "adjustment": adj,
        "source": clean(source, 12),
    }
    refl = state.setdefault("reflections", [])
    refl.append(rec)
    if len(refl) > 200:
        del refl[:-200]
    state["updatedAt"] = now
    msg = "记下这次反思了"
    if adj and adj != "无":
        r = add_item(state, adj, kind="说话方式", source=source, evidence="被认出：" + rec["trigger"], max_items=max_items)
        msg += f"；调整：{adj}" if r.startswith("记下了") else f"；调整没记上：{r}"
    return msg


def remove_reflection(state: dict, key) -> str:
    """删掉一条反思记录（按 id，旧记录没有 id 时按 at 时间戳）。"""
    target = clean(key, 40)
    refl = state.get("reflections") or []
    for i in range(len(refl) - 1, -1, -1):
        x = refl[i]
        if not isinstance(x, dict):
            continue
        if str(x.get("id") or "") == target or str(x.get("at") or "") == target:
            refl.pop(i)
            state["updatedAt"] = now_ms()
            if state.get("reflectSummary"):
                state["reflectSummary"] = ""
                state["reflectSummaryAt"] = 0
                state["reflectSummaryCount"] = 0
                return "删掉了这条反思；总结已清空，可重新点「总结一下」。"
            return "删掉了这条反思。"
    return "没找到这条反思。"


def record_browse(state: dict, *, query="", observation="", adjustment="", source="", max_items: int = 50) -> str:
    now = now_ms()
    adj = clean(usable_adjustment(adjustment), 80) or "无"
    rec = {"at": now, "query": clean(query, 60), "note": clean(observation, 200), "adjustment": adj}
    if clean(source, 60):
        rec["source"] = clean(source, 60)
    browse = state.setdefault("browses", [])
    browse.append(rec)
    if len(browse) > 20:
        del browse[:-20]
    state["lastBrowseAt"] = now
    state["updatedAt"] = now
    if adj and adj != "无":
        r = add_item(state, adj, kind="习惯", source="web", evidence="机器人上网：" + rec["note"], max_items=max_items)
        return r if r.startswith("记下了") else r
    return "机器人上网看完了，这次没有值得记的。"


def maybe_set_initial_times(state: dict) -> None:
    """第一次启动不要立刻反思/机器人上网，先等一个间隔。"""
    now = now_ms()
    if not state.get("lastReflectAt"):
        state["lastReflectAt"] = now
    if not state.get("lastBrowseAt"):
        state["lastBrowseAt"] = now
    if not state.get("lastFunAt"):
        state["lastFunAt"] = now
    if not state.get("lastShareAt"):
        state["lastShareAt"] = now
    if not state.get("lastPhotoCollectAt"):
        state["lastPhotoCollectAt"] = now
    if not state.get("lastPhotoSendAt"):
        state["lastPhotoSendAt"] = now


def record_operator(state: dict, chat: str, text: str) -> bool:
    """记下管理员本人用这个号手动发的话（不是 AI 回的）。"""
    text = clean(text, 200)
    if not text:
        return False
    ops = state.setdefault("operator", [])
    if ops and ops[-1].get("chat") == chat and ops[-1].get("text") == text:
        return False
    ts = now_ms()
    ops.append({"id": "op_" + format(ts, "x") + str(len(ops) % 1000), "at": ts, "chat": clean(chat, 80), "text": text})
    if len(ops) > 1000:
        del ops[:-1000]
    state["updatedAt"] = now_ms()
    return True
