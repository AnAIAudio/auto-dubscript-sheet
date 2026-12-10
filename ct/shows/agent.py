"""New-show agent, part 1 · materials → show card draft → person approves → shows/<slug>/ is live.

    shows/<slug>/materials/   what the person gave: links.txt, notes.txt, files (xlsx/pdf/docx/txt/srt/html)
    shows/<slug>/agent/       read.json (text per source, or why it could not be read), research.json (web findings),
                              draft.json (Claude's draft)
    shows/<slug>/profile.json + style.md + checks.json   written only on approval

Order: 1 read the person's materials · 2 research the web for what they do not cover (three Claude researchers with
web search, one subject each, every finding with its URL) · 2-2 cross-check the findings that decide codes, names and
tú/usted on a second site · 3 draft. The person's materials win over the web; a conflict becomes a question.
Every cast member and key fact carries where it came from; anything unsupported is asked, never guessed.
Episodes of a show can only run after its card is approved.
Speaker codes: variety → the person's own name; drama → the character's name (romanised, upper case).
"""

import hashlib
import re
import time
import zipfile
from pathlib import Path

import requests

from ct.core.util import dump, load
from ct.services import claude_cli
from ct.shows.show import SHOWS
from ct.translation import lang

MAX_SOURCE_CHARS = 60_000  # per source
MAX_TOTAL_CHARS = 240_000
USER_AGENT = "Mozilla/5.0 (compatible; dubbing-sheet-tool/1.0)"
TEXT_EXT = {".txt", ".md", ".srt", ".csv", ".tsv"}
MODEL = "opus"  # once per show, accuracy matters more than speed
RESEARCH_MODEL = "sonnet"
RESEARCH_MAX_TURNS = 40  # hard cap per researcher / checker (was 58-77); the prompt asks for at most 28 tool calls
RESEARCH_BUDGET = 28  # many searches; sonnet is quick and reliable with sources
PROMPT_VERSION = 6  # draft prompt
RESEARCH_VERSION = 5  # research + cross-check prompts (own cache, so a draft change does not redo the web)


class MaterialError(RuntimeError):
    pass


def slug_for(name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or time.strftime("show-%Y%m%d-%H%M")


def folders(slug):
    base = SHOWS / slug
    return base, base / "materials", base / "agent"


# ---------- reading materials ----------


def _html_text(content):
    import lxml.html

    doc = lxml.html.fromstring(content)
    for bad in doc.xpath("//script|//style|//noscript|//nav|//footer|//header"):
        bad.drop_tree()
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", doc.text_content())).strip()


def read_link(url, session=requests):
    try:
        response = session.get(
            url,
            timeout=25,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ko,en;q=0.8"},
        )
    except requests.RequestException as error:
        raise MaterialError(f"연결 실패 ({type(error).__name__})")
    if response.status_code != 200:
        raise MaterialError(f"사이트가 거절함 (HTTP {response.status_code})")
    text = _html_text(response.content)
    if len(text) < 300:
        raise MaterialError("내용이 거의 없음 (로그인·자동 접속 차단 페이지일 수 있음)")
    return text


def read_file(path):
    path = Path(path)
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return path.read_text("utf-8", errors="replace")
    if ext in (".html", ".htm"):
        return _html_text(path.read_bytes())
    if ext == ".xlsx":
        from openpyxl import load_workbook

        book = load_workbook(path, read_only=True, data_only=True)
        parts = []
        for sheet in book.worksheets:
            parts.append(f"## 시트: {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if c is None else str(c).strip() for c in row]
                if any(cells):
                    parts.append("\t".join(cells).rstrip())
        book.close()
        return "\n".join(parts)
    if ext == ".pdf":
        from pypdf import PdfReader

        return "\n".join(
            (page.extract_text() or "") for page in PdfReader(str(path)).pages
        )
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        return re.sub(r"<[^>]+>", "", xml)
    raise MaterialError(
        f"읽을 수 없는 형식 ({ext or '확장자 없음'}) · 내용을 글로 붙여 넣어 주세요"
    )


def read_materials(slug, session=requests):
    """Read every material once (cached by name + size + mtime / URL). Returns the list for the screen and the prompt."""
    _, materials, agent = folders(slug)
    cache = load(agent / "read.json", {})
    sources = []
    links = (
        (materials / "links.txt").read_text("utf-8").split()
        if (materials / "links.txt").is_file()
        else []
    )
    for url in dict.fromkeys(u for u in links if u.startswith("http")):
        sources.append(("link", url, None))
    if (materials / "notes.txt").is_file() and (materials / "notes.txt").read_text(
        "utf-8"
    ).strip():
        sources.append(("notes", "붙여 넣은 글", materials / "notes.txt"))
    for path in sorted(materials.iterdir()) if materials.is_dir() else []:
        if (
            path.name not in ("links.txt", "notes.txt")
            and path.is_file()
            and not path.name.startswith(".")
        ):
            sources.append(("file", path.name, path))
    out = []
    for kind, name, path in sources:
        key = (
            name
            if kind == "link"
            else f"{name}|{path.stat().st_size}|{path.stat().st_mtime}"
        )
        hit = cache.get(key)
        if not hit:
            try:
                text = read_link(name, session) if kind == "link" else read_file(path)
                hit = {
                    "ok": True,
                    "text": text[:MAX_SOURCE_CHARS],
                    "chars": len(text),
                    "cut": len(text) > MAX_SOURCE_CHARS,
                }
            except MaterialError as error:
                hit = {"ok": False, "error": str(error)}
            except Exception as error:  # a broken file must not stop the others
                hit = {"ok": False, "error": f"읽기 실패 ({type(error).__name__})"}
            cache[key] = hit
        out.append({"id": f"S{len(out) + 1}", "kind": kind, "name": name, **hit})
    dump(agent / "read.json", cache)
    return out


# ---------- web research (split workers, then cross-check) ----------
#
# Three narrow researchers run side by side, each on one subject, so none runs out of searches on the cast and skips
# the rest: people & relations · official spellings & titles · format & recurring terms. Then a checker looks at the
# findings that decide speaker codes, names and tú/usted: is the fact on a second, independent site? A fact found on
# one site only stays "확인 못함"; two sites saying different things become "다름". The draft turns both into questions.

RESEARCH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["findings", "searched"],
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["topic", "fact_ko", "url", "source_kind", "confidence"],
                "properties": {
                    "topic": {"type": "string"},
                    "fact_ko": {"type": "string"},
                    "url": {"type": "string"},
                    "source_kind": {
                        "type": "string",
                        "enum": ["공식", "방송사·OTT", "위키", "기사", "기타"],
                    },
                    "confidence": {"type": "string", "enum": ["높음", "보통", "낮음"]},
                },
            },
        },
        "searched": {"type": "array", "items": {"type": "string"}},
    },
}

CHECK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["checks"],
    "properties": {
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "status", "url", "note_ko"],
                "properties": {
                    "id": {"type": "string"},
                    "status": {"type": "string", "enum": ["확인", "다름", "못 찾음"]},
                    "url": {"type": "string"},
                    "note_ko": {"type": "string"},
                },
            },
        }
    },
}

RESEARCH_HEAD = """너는 한국 프로그램을 멕시코 스페인어로 더빙하는 팀의 자료 조사원이야. 더빙 시트의 화자 칸(누가 말하는지)과
번역 말투를 정확하게 만들기 위한 정보를 인터넷에서 찾아. 다른 조사원들이 다른 주제를 맡았으니, 너는 아래 주제만 깊게 찾아.

작품: "{title}" ({kind})
사용자가 이미 준 자료의 요약 (이건 다시 찾을 필요 없음, 빠진 것과 확인할 것만 찾아):
{known}

"""

RESEARCH_RULES = """
검색 예산 (꼭 지켜): 검색(WebSearch)과 페이지 열기(WebFetch)를 합쳐 최대 {budget}번. 횟수는 줄이되 정확도는 그대로:
- 시작 전에 이 주제에서 채울 항목을 머릿속으로 정하고, 한 페이지에서 여러 항목을 얻는 곳부터 열어
  (방송사·OTT 공식 소개, 나무위키, 위키백과, 회차 목록이 있는 페이지). 검색 결과 요약만 보고 같은 걸 또 검색하지 마.
- 같은 검색어를 표현만 바꿔 반복하지 마. 한 항목에 두 번 시도해도 안 나오면 그 항목은 비워 두고 넘어가.
- 사용자 자료에 이미 있는 건 찾지 마.
- 예산이 거의 찼으면 더 찾지 말고 지금까지 확인한 것으로 답을 써.

규칙:
- 찾은 사실마다 실제로 열어 본 페이지 URL을 붙여. 검색 결과 요약만 보고 쓰지 말고, 확실하지 않으면 confidence를 낮춰.
- 사실 하나에 한 줄. 출처끼리 다르면 둘 다 따로 적어 (fact_ko에 "출처마다 다름" 표시).
- 같은 사실을 다른 사이트에서도 봤으면 그 사이트도 한 줄로 따로 적어 (교차 확인에 쓰여).
- 추측은 쓰지 마. 못 찾은 건 안 쓰면 돼.
- searched: 실제로 검색한 검색어 목록.
"""

WORKERS = {
    "people": (
        "인물·관계",
        """맡은 주제: 인물과 관계
1. 출연자/등장인물 전체 목록: 한국어 이름, 예능이면 출연자 본명·활동명, 드라마면 배역 이름과 맡은 배우.
   고정 출연자와 자주 나오는 게스트·조연까지. 고정인지 한두 회만 나오는지.
2. 나이·출생연도(생일까지 있으면 생일), 서로의 관계(친구, 형·동생, 선후배, 직장 상하, 가족, 연인).
3. 서로 부르는 호칭과 별명, 존댓말/반말 (방송에서 실제로 쓰는 것).
""",
    ),
    "names": (
        "표기·제목",
        """맡은 주제: 공식 표기와 제목
1. 출연자/인물 이름의 공식 로마자 표기: OTT(Netflix, Disney+, Viki 등) 영어·스페인어 소개, 소속사·공식 SNS 표기.
   사이트마다 표기가 다르면 사이트별로 따로 적어.
2. 작품의 영어·스페인어 공식 제목, 어느 OTT에서 어느 나라에 나오는지, 방송사·방송 기간·회차 수.
3. 자주 나오는 장소·코너 이름의 공식 영어 표기가 있으면.
""",
    ),
    "format": (
        "형식·용어",
        """맡은 주제: 형식과 용어
1. 장르, 분위기, 회차 구성 (예능: 여행지·미션·게임·벌칙·내기, 드라마: 배경·직장·시대).
2. 고정 코너·게임·미션 이름, 자주 나오는 장소·용어·유행어·구호.
3. 내레이션이나 자막 해설 유무, MC·패널·제작진(PD) 목소리가 나오는지, 가이드·통역 같은 비출연자가 자주 말하는지.
""",
    ),
}

CHECK_PROMPT = """너는 한국 프로그램 더빙팀의 사실 확인 담당이야. 다른 조사원이 작품 "{title}"에 대해 찾은 사실 중
화자 코드·이름 표기·존댓말을 정하는 데 쓰이는 것들이야. 각 사실이 맞는지 다른 사이트에서 확인해.

- 확인: 원래 출처와 다른 사이트(다른 도메인)에서 같은 내용을 봤다. url = 그 다른 사이트 주소.
  목록 안의 다른 사실이 다른 사이트에서 이미 같은 말을 하고 있으면 검색하지 말고 그 주소를 써도 돼.
- 다름: 다른 믿을 만한 사이트가 다르게 말한다. url = 그 사이트, note_ko = 무엇이 어떻게 다른지.
- 못 찾음: 다른 사이트에서 확인할 수 없었다. url = "".
실제로 열어 본 페이지만 근거로 써. 모든 id에 하나씩 답해.
검색 예산 (꼭 지켜): 검색과 페이지 열기를 합쳐 최대 {budget}번. 여러 사실을 한 번에 확인할 수 있는 페이지(나무위키, 위키백과,
방송사·OTT 소개)부터 열고, 아래 '다른 사실'의 주소가 이미 같은 말을 하면 검색하지 말고 그 주소를 써. 예산이 거의 찼으면
남은 id는 "못 찾음"으로 답해.

## 확인할 사실
{facts}

## 참고: 같은 조사에서 나온 다른 사실
{others}
"""

CHECK_MAX = 36  # facts sent to the checker (lowest confidence first)
CHECK_BATCH = 18
TRUSTED_KINDS = {
    "공식",
    "방송사·OTT",
}  # an official page with high confidence needs no second site


def domain(url):
    from urllib.parse import urlparse

    host = urlparse(url).netloc.lower()
    host = re.sub(r"^(www|m|en|ko|es)\.", "", host)
    return host


def _cached_ask(agent, name, prompt, schema, ask, tools):
    key = hashlib.sha256(
        f"{RESEARCH_VERSION}|{RESEARCH_MODEL}|{prompt}".encode()
    ).hexdigest()[:20]
    path = agent / "research" / f"{name}-{key}.json"
    hit = load(path)
    if hit:
        return hit["answer"], hit["meta"], True
    began = time.monotonic()
    answer, meta = ask(
        prompt, schema, model=RESEARCH_MODEL, tools=tools, max_turns=RESEARCH_MAX_TURNS
    )
    meta = {**(meta or {}), "seconds": round(time.monotonic() - began)}
    dump(path, {"answer": answer, "meta": meta})
    return answer, meta, False


def _to_check(findings):
    """Findings that decide codes, names or tú/usted (people + names workers), weakest first."""
    rank = {"낮음": 0, "보통": 1, "높음": 2}
    out = [
        f
        for f in findings
        if f["worker"] in ("people", "names")
        and not (f["source_kind"] in TRUSTED_KINDS and f["confidence"] == "높음")
    ]
    return sorted(out, key=lambda f: rank[f["confidence"]])[:CHECK_MAX]


def cross_check(findings, title, agent, ask, log=print):
    """Adds f["check"] = {status, url, note_ko} to each finding. Pure bookkeeping on top of the checker's answers:
    "확인" only counts when the second URL is on another site than the first."""
    for f in findings:
        if f["source_kind"] in TRUSTED_KINDS and f["confidence"] == "높음":
            f["check"] = {"status": "공식", "url": "", "note_ko": ""}
        elif f["worker"] == "format":
            f["check"] = {"status": "안 함", "url": "", "note_ko": ""}
    todo = _to_check(findings)
    for f in findings:
        if "check" not in f:
            f["check"] = {"status": "안 함", "url": "", "note_ko": "확인 개수 초과"}
    if not todo:
        return {"checked": 0}
    log(f"  교차 확인 {len(todo)}건")
    by_id = {f["id"]: f for f in findings}
    others = "\n".join(
        f"{f['id']}. {f['fact_ko']} ({f['url']})" for f in findings if f not in todo
    )[:8000]
    batches = [todo[i : i + CHECK_BATCH] for i in range(0, len(todo), CHECK_BATCH)]
    from concurrent.futures import ThreadPoolExecutor

    def one(k, batch):
        facts = "\n".join(
            f"{f['id']}. [{f['topic']}] {f['fact_ko']} (원래 출처: {f['url']})"
            for f in batch
        )
        prompt = (
            CHECK_PROMPT.replace("{budget}", str(RESEARCH_BUDGET))
            .replace("{title}", title)
            .replace("{facts}", facts)
            .replace("{others}", others or "(없음)")
        )
        answer, _, _ = _cached_ask(
            agent, f"check{k}", prompt, CHECK_SCHEMA, ask, ("WebSearch", "WebFetch")
        )
        return answer.get("checks", [])

    with ThreadPoolExecutor(len(batches)) as pool:
        answers = [
            c for got in pool.map(one, range(len(batches)), batches) for c in got
        ]
    for c in answers:
        f = by_id.get(c["id"])
        if not f or f not in todo:
            continue
        url = c["url"] if c["url"].startswith("http") else ""
        status = c["status"]
        if status == "확인" and (not url or domain(url) == domain(f["url"])):
            status, c = "못 찾음", {**c, "note_ko": "같은 사이트만 있음"}
        if status == "다름" and not url:
            status = "못 찾음"
        f["check"] = {
            "status": status,
            "url": url if status != "못 찾음" else "",
            "note_ko": c["note_ko"],
        }
    for f in todo:
        if f["check"]["status"] == "안 함":
            f["check"] = {"status": "못 찾음", "url": "", "note_ko": "답이 없음"}
    counts = {}
    for f in todo:
        counts[f["check"]["status"]] = counts.get(f["check"]["status"], 0) + 1
    return {"checked": len(todo), **counts}


def research(
    slug,
    title,
    kind_hint,
    sources,
    ask=claude_cli.ask,
    log=print,
    stage=lambda name: None,
    progress=lambda name, info: None,
    language=None,
):
    """Web findings for what the person's materials leave open, cross-checked. Each worker and check is cached on its
    own, so a retry after a limit only redoes what did not finish."""
    _, _, agent = folders(slug)
    known = (
        "\n".join(f"- {s['name']}: {s['text'][:1500]}" for s in sources if s["ok"])
        or "(없음)"
    )
    head = (
        lang.swap(RESEARCH_HEAD, language)
        .replace("{title}", title)
        .replace("{kind}", kind_hint or "종류 모름")
        .replace("{known}", known[:12000])
    )
    note = lang.adapt("", language)  # the output-language note ("" for Spanish)
    rules = RESEARCH_RULES.replace("{budget}", str(RESEARCH_BUDGET))
    prompts = {
        name: head + lang.swap(body, language) + rules + note
        for name, (_, body) in WORKERS.items()
    }
    # The key leaves out the person's materials: answering the agent's questions (notes.txt) must not redo the whole
    # web research, only the card draft (which reads the answers directly). A new title, kind or prompt redoes it.
    key = hashlib.sha256(
        f"{RESEARCH_VERSION}|{RESEARCH_MODEL}|{CHECK_PROMPT}|{title}|{kind_hint}|{language}|"
        f"{WORKERS}|{RESEARCH_RULES}".encode()
    ).hexdigest()[:20]
    cached = load(agent / "research.json")
    if cached and cached.get("key") == key:
        for name, info in cached.get(
            "workers", {}
        ).items():  # the screen shows the stored result, not an old failure
            progress(
                name,
                {
                    "label": info.get("label", name),
                    "state": "failed" if info.get("error") else "done",
                    "findings": info.get("findings", 0),
                },
            )
        return cached
    log(f"  인터넷 조사 중 (Claude 웹 검색 · {len(WORKERS)}명이 나눠서)")
    began = time.monotonic()
    from concurrent.futures import ThreadPoolExecutor, as_completed

    with ThreadPoolExecutor(len(WORKERS)) as pool:
        futures = {
            name: pool.submit(
                _cached_ask,
                agent,
                name,
                prompt,
                RESEARCH_SCHEMA,
                ask,
                ("WebSearch", "WebFetch"),
            )
            for name, prompt in prompts.items()
        }
        done, errors = {}, {}
        for name in futures:
            progress(name, {"label": WORKERS[name][0], "state": "running"})
        names = {future: name for name, future in futures.items()}
        for future in as_completed(names):
            name = names[future]
            try:
                done[name] = future.result()
                got = [
                    f
                    for f in done[name][0].get("findings", [])
                    if f["url"].startswith("http")
                ]
                progress(
                    name,
                    {
                        "label": WORKERS[name][0],
                        "state": "done",
                        "findings": len(got),
                        "searched": len(done[name][0].get("searched", [])),
                    },
                )
            except (
                Exception
            ) as error:  # one worker failing (limit, timeout) must not lose the others
                errors[name] = str(error)[:300]
                progress(name, {"label": WORKERS[name][0], "state": "failed"})
    if not done:
        raise RuntimeError(
            "인터넷 조사가 모두 실패했어요: " + " / ".join(errors.values())
        )
    findings, searched, workers = [], [], {}
    for name in WORKERS:
        if name not in done:
            workers[name] = {"label": WORKERS[name][0], "error": errors[name]}
            continue
        answer, meta, _ = done[name]
        got = [f for f in answer.get("findings", []) if f["url"].startswith("http")]
        findings += [{**f, "worker": name} for f in got]
        searched += answer.get("searched", [])
        workers[name] = {
            "label": WORKERS[name][0],
            "findings": len(got),
            "seconds": meta.get("seconds"),
            "turns": meta.get("turns"),
        }
    for i, f in enumerate(findings, 1):
        f["id"] = f"W{i}"
    stage("check")
    try:
        check = cross_check(findings, title, agent, ask, log)
    except (
        Exception
    ) as error:  # no check is better than no card: everything stays unconfirmed
        check = {"error": str(error)[:300]}
        for f in findings:
            f.setdefault(
                "check", {"status": "안 함", "url": "", "note_ko": "확인 실패"}
            )
    result = {
        "key": key if not errors and "error" not in check else None,
        "findings": findings,
        "searched": list(dict.fromkeys(searched)),
        "workers": workers,
        "check": check,
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    dump(agent / "research.json", result)
    return result


CHECK_LABEL = {
    "확인": "다른 사이트에서도 확인",
    "다름": "다른 사이트는 다르게 말함",
    "못 찾음": "출처 1곳뿐 · 확인 못함",
    "공식": "공식 출처",
    "안 함": "",
}


def research_material(found):
    """Web findings as one material block for the draft (ids W1, W2… so the screen can link them)."""
    lines = []
    for i, f in enumerate(found["findings"], 1):
        check = f.get("check") or {}
        mark = CHECK_LABEL.get(check.get("status"), "")
        if check.get("status") == "다름":
            mark += f": {check['note_ko']} ({check['url']})"
        elif check.get("status") == "확인":
            mark += f" ({check['url']})"
        lines.append(
            f"W{i}. [{f['topic']}] {f['fact_ko']} (출처: {f['source_kind']}, 확신 {f['confidence']}, {f['url']})"
            + (f" [교차 확인: {mark}]" if mark else "")
        )
    return "\n".join(lines)


# ---------- drafting the show card ----------


def _schema():
    cast_item = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "code",
            "name_ko",
            "aliases",
            "es",
            "description_ko",
            "main",
            "sources",
            "confidence",
        ],
        "properties": {
            "code": {"type": "string"},
            "name_ko": {"type": "string"},
            "aliases": {"type": "array", "items": {"type": "string"}},
            "es": {"type": "string"},
            "description_ko": {"type": "string"},
            "main": {"type": "boolean"},
            "sources": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "string", "enum": ["alta", "media", "baja"]},
        },
    }
    pair = {
        "type": "object",
        "additionalProperties": False,
        "required": ["ko", "es"],
        "properties": {"ko": {"type": "string"}, "es": {"type": "string"}},
    }
    strings = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "kind",
            "identity_ko",
            "title_ko",
            "title_es",
            "summary_ko",
            "program_es",
            "cast",
            "relations_es",
            "relations_ko",
            "non_cast_es",
            "guide_code",
            "tone_ko",
            "style_md",
            "spellings",
            "asr_terms",
            "caption_roles",
            "questions_ko",
        ],
        "properties": {
            "kind": {"type": "string", "enum": ["variety", "drama", "other"]},
            "identity_ko": {"type": "string"},
            "title_ko": {"type": "string"},
            "title_es": {"type": "string"},
            "summary_ko": {"type": "string"},
            "program_es": {"type": "string"},
            "cast": {"type": "array", "items": cast_item},
            "relations_es": {"type": "string"},
            "relations_ko": {"type": "string"},
            "non_cast_es": {"type": "string"},
            "guide_code": {"type": "string"},
            "tone_ko": {"type": "string"},
            "style_md": {"type": "string"},
            "spellings": {"type": "array", "items": pair},
            "asr_terms": strings,
            "caption_roles": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["word", "code"],
                    "properties": {
                        "word": {"type": "string"},
                        "code": {"type": "string"},
                    },
                },
            },
            "questions_ko": strings,
        },
    }


PROMPT = """Preparas la ficha de una serie para un equipo que dobla programas coreanos al español de México
(las voces se generan con IA línea por línea, así que la hoja de hablantes y textos debe ser exacta).
Usa SOLO los materiales de abajo: los de la persona (S1, S2…) y los hallazgos de internet (W1, W2…).
Los materiales de la persona mandan; si un hallazgo de internet los contradice, sigue a la persona y anótalo
en questions_ko. Un dato que solo viene de internet con confianza baja también va a questions_ko.
Si algo no está en ningún material, no lo inventes: ponlo como pregunta en questions_ko.
Cada hallazgo W trae su "교차 확인": "다른 사이트에서도 확인" y "공식 출처" son seguros; "출처 1곳뿐 · 확인 못함" no lo es:
úsalo, pero si decide un código, un nombre, una grafía, una edad o el trato (tú/usted, 형/동생), pregúntalo en questions_ko;
"다른 사이트는 다르게 말함" es un conflicto: elige la versión más oficial y pregúntalo citando ambos W.

Datos que dio la persona: título "{title}", tipo "{kind_hint}".

Devuelve:
- kind: variety (예능/reality) o drama (decídelo tú por los materiales si la persona no lo dijo).
- identity_ko: UNA línea en coreano para que la persona confirme que es el programa correcto (puede haber títulos iguales,
  temporadas o remakes): canal o plataforma · año de emisión · temporada si hay · elenco fijo.
  Ej.: "채널 · 2026 · 시즌 1 · 써니, 김민준, 토토킹, 이서연". Si los materiales mezclan dos programas, dilo aquí y en questions_ko.
- title_ko, title_es (título con el que se conoce en español o, si no hay, el romanizado), summary_ko (2-3 frases en coreano).
- program_es: frase corta para el traductor, p. ej. "un programa de variedades coreano de viajes" o "un drama coreano de romance en una oficina".
- cast: los hablantes que aparecen de forma recurrente (elenco fijo, MC, personajes principales y secundarios con nombre).
  NO metas en cast a quien sale en un solo episodio (un invitado, un lugareño, un guía de un día): va por su papel según
  non_cast_es; si no sabes si es recurrente, pregúntalo.
  * code: CORTO, en MAYÚSCULAS. En variedades sale de la PERSONA; en dramas, del PERSONAJE.
    - Si tiene un nombre artístico o apodo corto de una palabra (5 letras o menos) con el que la llaman: úsalo
      ("SUNNY", "JOY", 토토킹 → "TOTO").
    - Si no: iniciales del nombre de pila con punto: 김민준 (Min-jun) → "M.J", 이서연 (Seo-yeon) → "S.Y",
      김미소 (Mi-so) → "M.S".
    - Si dos personas quedarían con el mismo código, añade la inicial del apellido a ambas ("K.M.S", "L.M.S").
    Único por persona.
  * name_ko: nombre en coreano tal como sale en subtítulos; aliases: TODAS las formas en coreano con las que la llaman o
    la nombran, porque sirven para saber a quién se le habla en cada línea: nombre real si usa nombre artístico (박한별),
    nombre de pila y sus formas al llamarla (한별, 한별아, 한별이; 서연, 서연아), forma corta del nombre artístico (토토),
    apodos que usan los demás, "부장님" si es exclusivo de ella. NO incluyas títulos genéricos compartidos (형, 사장님 de varios).
  * es: cómo se escribe su nombre en las líneas en español. description_ko: quién es (edad, trabajo, papel) en coreano.
  * main: true para elenco fijo / protagonistas. sources: ids de material (S1, S2…, W1, W2…) que lo respaldan. confidence.
- relations_es: relaciones que deciden el trato (quién es mayor, quién llama "형/언니/오빠/선배" a quién, quién habla de usted,
  parejas, jefes). relations_ko: lo mismo en coreano para la persona.
- non_cast_es: cómo nombrar a quien no está en cast (variedades: "GUÍA si es guía; si no, su papel numerado: MESERO 1";
  dramas: personajes sin nombre por su papel numerado: "ENFERMERA 1", "POLICÍA 2"). Todo código de papel lleva número
  ("PD 1", no "PD"); sin número solo el guide_code y NARRADOR.
- guide_code: código para guías/presentadores de turno si aplica (p. ej. "GUÍA"); "" si no aplica.
- tone_ko: 2-4 frases en coreano sobre el tono (para la persona).
- style_md: guía de estilo en español en Markdown para el traductor, con secciones "## Programa y elenco", "## Tono",
  "## Trato y relaciones", "## Grafías obligatorias" (nombres, lugares, términos recurrentes) y, si hay, "## Términos y
  segmentos". No repitas reglas generales de español de México (ya existen aparte).
- spellings: pares coreano → español de nombres propios y términos recurrentes.
- asr_terms: palabras coreanas que el reconocimiento de voz debe conocer (nombres, apodos, lugares, nombres de segmentos). Máx 40.
- caption_roles: si en variedades se usan rótulos de subtítulo para gente fuera del elenco (직원, 가이드, 사장님…): palabra → código.
- questions_ko: lo que falta o no está claro para hacer bien la hoja (en coreano, concreto). Incluye fuentes que contradicen.

## Materiales
{materials}
"""


def draft(slug, title, kind_hint, ask=claude_cli.ask, log=print, web=True):
    _, _, agent = folders(slug)
    status = agent / "status.json"
    language = _language(slug)

    def stage(name):
        dump(status, {**load(status, {}), "stage": name})

    def progress(name, info):  # the screen shows each researcher live
        current = load(status, {})
        dump(status, {**current, "workers": {**current.get("workers", {}), name: info}})

    stage("read")
    sources = read_materials(slug)
    usable = [s for s in sources if s["ok"]]
    found = {"findings": []}
    if web:
        stage("research")
        found = research(
            slug,
            title,
            kind_hint,
            sources,
            ask=ask,
            log=log,
            stage=stage,
            progress=progress,
            language=language,
        )
        dump(status, {**load(status, {}), "check": found.get("check", {})})
    if not usable and not found["findings"]:
        raise MaterialError(
            "읽을 수 있는 자료가 없어요. 링크가 막혔다면 내용을 글로 붙여 넣어 주세요."
        )
    stage("draft")
    budget, parts = MAX_TOTAL_CHARS, []
    for s in usable:
        text = s["text"][: max(0, budget)]
        budget -= len(text)
        parts.append(f"### {s['id']} · {s['name']}\n{text}")
    if found["findings"]:
        parts.append(
            "### W · 인터넷 조사 (사용자 자료가 우선)\n" + research_material(found)
        )
    prompt = (
        lang.adapt(PROMPT, language)
        .replace("{title}", title)
        .replace("{kind_hint}", kind_hint or "no indicado")
        .replace("{materials}", "\n\n".join(parts))
    )
    key = hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[:20]
    cached = load(agent / "draft.json")
    if cached and cached.get("prompt_key") == key and cached.get("draft"):
        return cached
    log(
        f"  자료 {len(usable)}개 ({sum(len(p) for p in parts):,}자)로 작품 카드 초안 작성 중 (Claude {MODEL})"
    )
    began = time.monotonic()
    answer, meta = ask(prompt, _schema(), model=MODEL)
    result = {
        "prompt_key": key,
        "title": title,
        "kind_hint": kind_hint,
        "draft": answer,
        "sources": [{k: v for k, v in s.items() if k != "text"} for s in sources],
        "web": [{"id": f"W{i}", **f} for i, f in enumerate(found["findings"], 1)],
        "searched": found.get("searched", []),
        "workers": found.get("workers", {}),
        "check": found.get("check", {}),
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "meta": meta,
    }
    dump(agent / "draft.json", result)
    return result


NOT_CODES = {
    "MAYÚSCULAS",
    "MAYÚSCULA",
    "MAIÚSCULAS",
    "IA",
    "OTT",
    "TV",
}  # upper-case words in non_cast_es that are not codes


def _language(slug):
    """The dubbing language chosen when the show was created (agent/status.json); Spanish if none."""
    return lang.code(
        load(folders(slug)[2] / "status.json", {}).get("lang") or lang.DEFAULT
    )


_ENDINGS = re.compile(
    r"\s*(씨|님|대원|마스터|선배|선배님|형|형님|언니|오빠|누나|대장|교관)$"
)


def _core(alias):
    """The name inside a call-name: "성주 씨" → 성주, "희철아" → 희철, "강준 대원" → 강준."""
    a = _ENDINGS.sub("", alias.strip())
    if len(a) >= 2 and a[-1] in "아야이":  # vocative ending (동현아, 준이, 훈이)
        a = a[:-1]
    return a


def _too_close(a, b):
    """Name tags could be mixed up: the same name, one name inside the other (한별 / 별), or long names one letter apart."""
    import difflib

    if a == b or a in b or b in a:
        return True
    return len(a) == len(b) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def check_draft(d):
    """Problems a person must fix before approving (shown on the screen)."""
    problems = []
    codes = [c["code"].strip() for c in d["cast"]]
    if not codes:
        problems.append("출연자·인물이 한 명도 없어요.")
    for code in codes:
        if not re.fullmatch(rf"[{lang.UPPER}0-9][{lang.UPPER}0-9 .'-]*", code):
            problems.append(f"화자 코드 '{code}': 로마자 대문자로 써 주세요.")
        if re.fullmatch(r".* \d+", code):
            problems.append(
                f"화자 코드 '{code}': 끝에 숫자가 붙으면 역할명(MESERO 1)과 헷갈려요."
            )
        if len(code) > 6 and "." not in code:
            problems.append(
                f"화자 코드 '{code}': 길어요. 짧은 활동명(5자 이하)이나 이름 이니셜(M.J, S.Y)로 써 주세요."
            )
    allowed = set(codes) | {d.get("guide_code") or "GUÍA", "GUÍA", "GUIA", "NARRADOR"}
    for word in re.findall(
        rf"\b[{lang.UPPER}][{lang.UPPER}.]{{1,}}\b(?! ?\d)(?! \([{lang.UPPER}]+\))",
        d.get("non_cast_es", ""),
    ):
        if (
            word not in allowed | NOT_CODES
            and word.rstrip(".") not in allowed
            and len(word.rstrip(".")) > 1
        ):
            problems.append(
                f"출연자 외 화자 '{word}': 역할 코드에는 번호를 붙여 주세요 ({word} 1)."
            )
    # compare the names themselves, not their endings: "성주 씨" and "성회 씨" share only " 씨"
    named = list(
        dict.fromkeys(
            (c["code"], _core(a), a.strip())
            for c in d["cast"]
            for a in [c["name_ko"], *c["aliases"]]
            if _core(a)
        )
    )
    seen = set()
    for (code1, c1, a1), (code2, c2, a2) in (
        (x, y) for i, x in enumerate(named) for y in named[i + 1 :]
    ):
        if code1 == code2 or (code1, code2, c1, c2) in seen or not _too_close(c1, c2):
            continue
        seen.add((code1, code2, c1, c2))
        problems.append(
            f"호칭 '{a1}'({code1})과 '{a2}'({code2})이 너무 비슷해서 화면 이름표를 구분 못 해요. 한쪽 호칭을 빼 주세요."
        )
    dupes = sorted({c for c in codes if codes.count(c) > 1})
    if dupes:
        problems.append(f"같은 화자 코드가 여러 번 있어요: {', '.join(dupes)}")
    return problems


def approve(slug, d):
    """Write the live show card from the (possibly edited) draft."""
    problems = check_draft(d)
    if problems:
        raise ValueError(" / ".join(problems))
    base, _, agent = folders(slug)
    language = _language(slug)
    cast = [
        {
            "code": c["code"].strip(),
            "display": c["name_ko"].strip() or c["code"].strip(),
            "name_ko": c["name_ko"].strip(),
            "aliases": [a.strip() for a in c["aliases"] if a.strip()],
            "es": c["es"].strip(),
            "description": c.get("description_ko", ""),
            "main": c.get("main", True),
        }
        for c in d["cast"]
    ]
    terms = list(
        dict.fromkeys(
            [c["name_ko"] for c in cast if c["name_ko"]] + d.get("asr_terms", [])
        )
    )[:60]
    profile = {
        "slug": slug,
        "title": d["title_ko"] or slug,
        "title_es": d["title_es"],
        "kind": d["kind"],
        "file_prefix": re.sub(r"[^A-Za-z0-9]+", "_", d["title_es"] or slug).strip("_")
        or slug,
        "source": "새 작품 에이전트 초안 → 사람 승인 "
        + time.strftime("%Y-%m-%d %H:%M"),
        "lang": language,
        "cast": cast,
        "guide_code": d.get("guide_code") or lang.info(language)["guide"],
        "caption_roles": {
            r["word"]: r["code"]
            for r in d.get("caption_roles", [])
            if r["word"] and r["code"]
        },
        "asr_prompt": ", ".join(terms) + ".",
        "program": d["program_es"],
        "relations": d["relations_es"],
        "non_cast": d["non_cast_es"],
        "other_languages": "",
    }
    dump(base / "profile.json", profile)
    (base / "style.md").write_text(d["style_md"].rstrip() + "\n", "utf-8")
    dump(
        base / "checks.json",
        {
            "_source": "새 작품 에이전트 · 승인 " + time.strftime("%Y-%m-%d"),
            "forbidden": [],
            "wrong_names": {},
        },
    )
    dump(agent / "approved.json", {"at": time.strftime("%Y-%m-%d %H:%M"), "draft": d})
    return profile


def state(slug):
    base, materials, agent = folders(slug)
    status = load(agent / "status.json", {})
    return {
        "slug": slug,
        "approved": (base / "profile.json").is_file(),
        **status,
        "draft": load(agent / "draft.json"),
        "materials": (
            sorted(p.name for p in materials.iterdir()) if materials.is_dir() else []
        ),
    }


def pending():
    """Shows that have materials but no approved card yet."""
    return sorted(
        p.parent.parent.name
        for p in SHOWS.glob("*/agent/status.json")
        if not (p.parent.parent / "profile.json").is_file()
    )


__all__ = [
    "MaterialError",
    "approve",
    "check_draft",
    "draft",
    "read_materials",
    "slug_for",
    "state",
]
