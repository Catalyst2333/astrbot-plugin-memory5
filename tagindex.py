# -*- coding: utf-8 -*-
"""tagindex.py —— 记忆条目的标签 / 备注 / 归属，以及 天-人-项目 三层索引。

设计参考 dsh-session-navigator 的 sidecar 做法：
  · 每个条目只多三个字段：tags（2~3 个）、note（一句话）、who（这是谁的事）
  · 索引与正文分离：chain.json 存条目，index/ 下存"哪些 id 属于哪一层"
  · 新条目一进来就归位，不靠全库重算

命令行：
  python tagindex.py backfill 10          # 给最近 10 条没标签的补上（试运行）
  python tagindex.py rebuild             # 按现有条目重建三层索引
  python tagindex.py demo "上次那个插件"  # 对比：旧打分 vs 标签粗筛后打分
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("MEMORY_DIR", "memory5_data"))
CHAIN = ROOT / "L2" / "chain.json"
IDX = ROOT / "L2" / "index"

# ---------------------------------------------------------------- 标签词表
# 检索加分权重：调低过一次（原来是 6.0 / 2.0）。
# 6.0 会让她每轮都捞出同一条记忆，回答像照着念——标签只该负责"捞进候选"，
# 排序还是交给语义和时效。
TAG_HIT_BONUS = 3.0
NOTE_HIT_BONUS = 0.8

# 项目层：命中即作为 project 维度归档（顺序即优先级）
PROJECTS: list[tuple[str, tuple[str, ...]]] = [
    ("QQBot", ("qqbot", "astrbot", "qq 机器人", "qq机器人", "插件目录")),
    ("记忆插件", ("记忆插件", "memory5", "记忆库", "链式记忆", "记忆星图", "召回", "检索")),
    ("DSH", ("dsh", "harness", "挂件", "whale-widget", "侧边栏", "工作台")),
    ("外观", ("立绘", "自拍", "发色", "三视图", "生图", "壁纸")),
    ("日记", ("日记", "周记", "自述", "selfnote")),
]

# 主题层：topic（英文）→ 中文标签
TOPIC_TAGS = {
    "work": "工作",
    "feeling": "情绪",
    "promise": "约定",
    "memory": "记忆",
    "social": "社交",
    "game": "游戏",
    "pet": "宠物",
    "nickname": "称呼",
    "food": "吃",
    "sleep": "作息",
    "health": "身体",
}

KIND_TAGS = {"fact": "事实", "preference": "偏好", "promise": "约定"}

# 人层：这是谁的事
OWNER_WORDS = ("他", "主人", "你")
SELF_WORDS = ("我", "自己")
OTHER_WORDS = ("群友", "别人", "有人", "他们")


def _clip(s: str, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def derive_project(text: str, topic: str | None) -> str:
    low = (text or "").lower()
    for name, words in PROJECTS:
        for w in words:
            if w in low:
                return name
    if topic and topic in TOPIC_TAGS:
        return "日常"
    return "杂项"


def derive_who(text: str, scope: str) -> str:
    t = text or ""
    if any(w in t for w in OTHER_WORDS):
        return "other"
    if any(w in t for w in SELF_WORDS):
        return "self"
    if any(w in t for w in OWNER_WORDS):
        return "owner"
    return "owner" if str(scope or "private") == "private" else "other"


def derive_tags(text: str, topic: str | None, kind: str, project: str) -> list[str]:
    """2~3 个短标签：项目一个 + 主题一个 + （可选）属性一个。不用形容词。"""
    tags: list[str] = []
    if project not in ("日常", "杂项"):
        tags.append(project)
    t = TOPIC_TAGS.get(str(topic or ""))
    if t and t not in tags:
        tags.append(t)
    k = KIND_TAGS.get(str(kind or ""))
    if k and k not in tags and len(tags) < 3:
        tags.append(k)
    if not tags:
        tags.append(project)
    return tags[:3]


def derive_note(text: str, limit: int = 36) -> str:
    """一句话备注：取第一个分句，写完不再改。"""
    t = (text or "").strip()
    if not t:
        return ""
    parts = re.split(r"[，。；;！!？?\n]", t)
    head = next((p.strip() for p in parts if p.strip()), t)
    return _clip(head, limit)


def enrich(node: dict) -> dict:
    """给单条记忆补上 tags / note / who / project（就地返回）。"""
    text = str(node.get("text", ""))
    topic = node.get("topic")
    kind = str(node.get("kind", "event"))
    scope = str(node.get("scope") or "private")

    project = node.get("project") or derive_project(text, topic)
    node["project"] = project
    if not node.get("who"):
        node["who"] = derive_who(text, scope)
    if not node.get("tags"):
        node["tags"] = derive_tags(text, topic, kind, project)
    if not node.get("note"):
        node["note"] = derive_note(text)
    return node


# ---------------------------------------------------------------- 钩子
# 条目里只留钩子，整句和语气都不写死——语气是活的，写死就只能照着背。
TONE_WORDS = (
    "嘴上", "心里", "其实", "还是", "硬着头皮", "没撂挑子", "撂挑子", "抱怨", "吐槽",
    "急了", "急得", "哭着", "哭", "慌", "笑", "撒娇", "生气", "烦", "开心", "难过",
    "放心", "得意", "委屈", "无语", "默默", "悄悄", "一边", "反而", "倒是", "居然",
    "有点", "挺", "特别", "真的", "确实", "总算", "偏偏", "白白", "硬是",
)
HOOK_STOP = (
    "他", "她", "我", "你", "用户", "自己", "这个", "那个", "这", "那", "了", "的",
    "着", "过", "把", "被", "给", "对", "跟", "和", "在", "是", "也", "都", "就",
    "又", "还", "很", "太", "而且", "然后", "所以", "因为", "但是", "不过",
)


def distill_hook(text: str, limit: int = 14) -> str:
    """把一句话压成钩子：名词/数字/专名优先，去掉主语、语气词、评价。

    钩子只负责"钩住"，后面怎么长由她自己决定。
    """
    t = (text or "").strip()
    if not t:
        return ""
    # 引号里的专名往往就是最好的钩子
    quoted = re.findall(r"[「『“\"]([^」』”\"]{2,12})[」』”\"]", t)
    ascii_terms = re.findall(r"[A-Za-z][A-Za-z0-9_\-.]{2,}", t)
    nums = re.findall(r"[0-9]+(?:\.[0-9]+)?(?:秒|分钟|块钱|元|次|条|字|%|天)?", t)

    core = t
    for w in TONE_WORDS:
        core = core.replace(w, "")
    core = re.sub(r"[「『“\"][^」』”\"]*[」』”\"]", "", core)
    clauses = [c.strip(" ，,。；;、！!？?…—") for c in re.split(r"[，,。；;！!？?\n]", core)]
    clauses = [c for c in clauses if len(c) >= 3]
    for w in HOOK_STOP:
        clauses = [c.replace(w, "") for c in clauses]
    clauses = [c for c in clauses if len(c) >= 3]

    parts: list[str] = []
    for q in quoted[:1]:
        parts.append(q)
    for a in ascii_terms[:1]:
        parts.append(a)
    for n in nums[:1]:
        parts.append(n)
    if clauses:
        parts.append(max(clauses, key=len))
    hook = "·".join(p for p in parts if p)
    return _clip(hook or t, limit)


def ensure_hook(node: dict) -> dict:
    if not node.get("hook"):
        node["hook"] = distill_hook(str(node.get("text", "")))
    return node


def _astrbot_data_dirs() -> list[Path]:
    """猜 AstrBot 的 data 目录：环境变量优先，其次从插件自身位置往上找。"""
    out: list[Path] = []
    env = os.environ.get("ASTRBOT_DATA_DIR", "").strip()
    if env:
        out.append(Path(env))
    for parent in Path(__file__).resolve().parents[:4]:
        out.append(parent)
    out += [Path("data"), Path(".")]
    return out


def _deepseek_key() -> str:
    seen: set[str] = set()
    for d in _astrbot_data_dirs():
        for p in (d / "cmd_config.json", d / "config" / "cmd_config.json"):
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            try:
                # 这份配置可能带 BOM，用 utf-8 直接读会解析失败
                cfg = json.loads(p.read_text(encoding="utf-8-sig"))
                return cfg["provider_sources"][0]["key"][0]
            except Exception:
                continue
    return ""


def llm_hooks(items: list[tuple[str, str]]) -> dict[str, str]:
    """让模型把条目压成钩子：3~12 字、名词优先、不带语气和评价。

    items: [(id, text)]，一次最多 25 条，返回 {id: hook}
    """
    key = _deepseek_key()
    if not key or not items:
        return {}
    import urllib.request

    listing = "\n".join(f"{i + 1}. {t}" for i, (_, t) in enumerate(items))
    sys_prompt = (
        "你把记忆条目压成「钩子」。规则：\n"
        "1. 3~12 个汉字（专名、数字、单位可保留），不要整句；\n"
        "2. 只留名词和动作，例如“记忆插件·180秒门槛”“自拍·嘴里叼纸片”；\n"
        "3. 不要主语（他/我/你）、不要语气词、不要评价和情绪（嘴上、其实、硬着头皮、抱怨、急了都去掉）；\n"
        "4. 用中点 · 连接两个词，不加其他标点；\n"
        "5. 钩子要让人一看就想起具体那件事。\n"
        '只输出 JSON：{"hooks":[{"i":1,"hook":"..."}]}'
    )
    body = {
        "model": "deepseek-flash",
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": listing},
        ],
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        "https://api.deepseek.com/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    data = json.loads(payload["choices"][0]["message"]["content"])
    out: dict[str, str] = {}
    for row in data.get("hooks", []):
        try:
            idx = int(row.get("i")) - 1
            hook = str(row.get("hook", "")).strip()
        except Exception:
            continue
        if 0 <= idx < len(items) and 2 <= len(hook) <= 20:
            out[items[idx][0]] = hook
    return out


def _day_of(node: dict) -> str:
    ts = float(node.get("createdAt") or node.get("created") or 0)
    if not ts:
        return "unknown"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _write(path: Path, ids: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = {"version": 1, "updated": int(time.time()), "ids": ids}
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def rebuild(nodes: list[dict]) -> dict[str, int]:
    """按现有标签重建三层索引。

    ⚠ 只读不写：绝不在这里给条目补标签。
    这里如果顺手 enrich，一次 rebuild 就会把全库 2000+ 条全打上标签，
    而这应该是一条条手动贴的——踩过一次，留个记号。
    """
    buckets: dict[tuple[str, str], list[str]] = {}
    skipped = 0
    for n in nodes:
        nid = str(n.get("id") or "")
        if not nid:
            continue
        if not n.get("tags"):
            skipped += 1
            continue
        buckets.setdefault(("day", _day_of(n)), []).append(nid)
        buckets.setdefault(("who", str(n.get("who") or "owner")), []).append(nid)
        buckets.setdefault(("project", str(n.get("project") or "杂项")), []).append(nid)

    stats: dict[str, int] = {}
    for (layer, key), ids in buckets.items():
        safe = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", key)
        _write(IDX / layer / f"{safe}.json", sorted(set(ids)))
    stats["buckets"] = len(buckets)
    stats["indexed"] = sum(len(v) for v in buckets.values())
    stats["skipped_untagged"] = skipped
    return stats


def index_one(node: dict, nodes: list[dict]) -> None:
    """新条目进来：只更新它落的那三个桶，不重算全库。"""
    enrich(node)
    nid = str(node.get("id") or "")
    if not nid:
        return
    for layer, key in (("day", _day_of(node)), ("who", str(node.get("who"))), ("project", str(node.get("project")))):
        safe = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", key)
        path = IDX / layer / f"{safe}.json"
        ids = []
        if path.exists():
            try:
                ids = json.loads(path.read_text(encoding="utf-8")).get("ids", [])
            except Exception:
                ids = []
        if nid not in ids:
            ids.append(nid)
        _write(path, sorted(set(ids)))


# ---------------------------------------------------------------- 检索粗筛
def _bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s or "")
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _tag_hit(q: str, tag: str) -> bool:
    """标签命中：整词互相包含，或者查询里的任一 2 字片段落在标签里。

    「上次那个插件」→ 标签「记忆插件」算命中（“插件”这个片断在标签里）。

    项目标签还会用自己的近义词表再匹配一次：
    「上次那个项目」→ 标签「工作」算命中（项目名是这类话题的关键词之一），
    否则只有备注能兜住，标签就白打了。
    """
    t = (tag or "").strip().lower()
    if not q or not t:
        return False
    if q in t or t in q:
        return True
    if any(g in t for g in _bigrams(q) if len(g) >= 2):
        return True
    for name, words in PROJECTS:
        if t == name.lower():
            # 只拿查询去比关键词；拿标签本身比会永远命中自己
            if any(w in q for w in words):
                return True
    return False


def tag_bonus(query: str, node: dict) -> float:
    """标签/备注命中的加分。

    权重刻意压低：标签只负责"把候选捞进来"，不该压过语义匹配，
    否则每轮都捞出同一条，她就会照着念，像背台词。
    标签 3.0（等于一次完整话题命中），备注 0.8（只算一点提示）。
    """
    q = (query or "").strip().lower()
    if not q:
        return 0.0
    for tag in node.get("tags") or []:
        if _tag_hit(q, str(tag)):
            return TAG_HIT_BONUS
    note = str(node.get("note") or "").lower()
    if note and any(g in note for g in _bigrams(q)):
        return NOTE_HIT_BONUS
    return 0.0


def prefilter(query: str, nodes: list[dict]) -> set[str] | None:
    """先按标签粗筛：有命中就返回候选 id 集合；一个都没命中返回 None（退回全量）。"""
    q = (query or "").strip().lower()
    if not q:
        return None
    grams = _bigrams(q)
    hit: set[str] = set()
    for n in nodes:
        tags = [str(t).lower() for t in (n.get("tags") or [])]
        if any(_tag_hit(q, t) for t in tags):
            hit.add(str(n.get("id")))
            continue
        note = str(n.get("note") or "").lower()
        if note and any(g in note for g in grams):
            hit.add(str(n.get("id")))
    return hit or None


def tagged_ratio(nodes: list[dict]) -> float:
    if not nodes:
        return 0.0
    return sum(1 for n in nodes if n.get("tags")) / len(nodes)


# ---------------------------------------------------------------- 旧打分（做对比用）
def legacy_score(query: str, nodes: list[dict]) -> list[tuple[float, dict]]:
    q = (query or "").strip().lower()
    out = []
    for n in nodes:
        text = str(n.get("text", "")).lower()
        base = 20 if q and q in text else sum(1 for g in _bigrams(q) if g in text)
        out.append((float(base), n))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def new_score(query: str, nodes: list[dict]) -> list[tuple[float, dict]]:
    q = (query or "").strip().lower()
    cand = prefilter(query, nodes)
    # 标签还没铺开时，粗筛只会误伤：覆盖率不足 40% 就不做减分，只加命中分
    hard = tagged_ratio(nodes) >= 0.4
    out = []
    for n in nodes:
        text = str(n.get("text", "")).lower()
        base = 20 if q and q in text else sum(1 for g in _bigrams(q) if g in text)
        score = float(base) + tag_bonus(query, n)
        if hard and cand and str(n.get("id")) not in cand:
            score -= 3.0          # 粗筛外的条目降权，但不直接丢
        out.append((score, n))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


# ---------------------------------------------------------------- CLI
def load_chain() -> dict:
    return json.loads(CHAIN.read_text(encoding="utf-8"))


def save_chain(doc: dict) -> None:
    backup = CHAIN.with_suffix(".json.bak-tag")
    backup.write_text(CHAIN.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = CHAIN.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, CHAIN)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    doc = load_chain()
    nodes = doc.get("nodes", [])

    if cmd == "backfill":
        k = int(argv[2]) if len(argv) > 2 else 10
        todo = [n for n in nodes if not n.get("tags")]
        todo.sort(key=lambda n: float(n.get("createdAt") or 0), reverse=True)
        for n in todo[:k]:
            enrich(n)
            index_one(n, nodes)
            print(f"+ {str(n.get('id')):>16}  tags={n.get('tags')}  who={n.get('who')}  project={n.get('project')}")
            print(f"  note: {n.get('note')}")
        save_chain(doc)
        print(f"\n已补 {min(k, len(todo))} 条，chain.json 已保存（备份 chain.json.bak-tag）")
        return 0

    if cmd == "rebuild":
        stats = rebuild(nodes)
        save_chain(doc)
        print("重建完成:", stats)
        return 0

    if cmd == "hooks":
        k = int(argv[2]) if len(argv) > 2 else 20
        todo = [n for n in nodes if n.get("tags") and not n.get("hook")]
        todo.sort(key=lambda n: float(n.get("createdAt") or 0), reverse=True)
        todo = todo[:k]
        if not todo:
            print("没有需要补钩子的条目（只处理已打标签的）")
            return 0
        items = [(str(n.get("id")), str(n.get("text", ""))[:200]) for n in todo]
        got = llm_hooks(items)
        for n in todo:
            nid = str(n.get("id"))
            if nid in got:
                n["hook"] = got[nid]
                print(f"+ {nid:>16}  {got[nid]}")
            else:
                n["hook"] = distill_hook(str(n.get("text", "")))
                print(f"~ {nid:>16}  {n['hook']}   （规则兜底）")
        save_chain(doc)
        print(f"\n已补 {len(todo)} 条钩子，chain.json 已保存")
        return 0

    if cmd == "demo":
        q = argv[2] if len(argv) > 2 else "上次那个插件"
        active = [n for n in nodes if n.get("active") and not n.get("display_only")]
        print(f"查询：{q}   （活跃条目 {len(active)} 条）\n")
        print("旧：纯文本 bigram")
        for sc, n in legacy_score(q, active)[:5]:
            print(f"  {sc:5.1f}  {_clip(str(n.get('text')), 46)}")
        print("\n新：标签粗筛 + 备注加分")
        cand = prefilter(q, active)
        print(f"  粗筛命中 {len(cand) if cand else 0} 条")
        for sc, n in new_score(q, active)[:5]:
            print(f"  {sc:5.1f}  [{','.join(n.get('tags') or [])}] {_clip(str(n.get('text')), 40)}")
        return 0

    print("未知命令:", cmd)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
