"""9단계. LLM 호출 없이 금칙어, 이름 표기, 화자 값, 빈칸, 대사 길이를 검사한다.

납품 전에 error는 0건이어야 하며 먼저 Claude 자동 수정을 한 번 시도한다. review는 사람의 확인 목록에 올린다(예: 농담에 꼭 필요할
때만 허용하는 ‘usted’).
"""

import re
from functools import cache

from ct.shows import show
from ct.translation import lang


def _word(word):
    return re.compile(
        rf"(?<![\w{lang.LETTER}-])" + re.escape(word) + rf"(?![\w{lang.LETTER}-])",
        re.IGNORECASE,
    )


@cache
def _compiled(slug, stamp):
    rules = show.get(slug).checks()
    # ‘vaya’는 감탄사로는 금지하지만 ‘que te vaya bien’, ‘no vaya a ser’ 같은 동사 ir의 활용형은 허용한다.
    return {
        "rules": rules,
        "forbidden": [(w, _word(w)) for w in rules["forbidden"]],
        "interjection": [(w, None) for w in rules["forbidden_interjection"]],
        "review": [(w, _word(w)) for w in rules["review_words"]],
        "wrong": [(w, fix, _word(w)) for w, fix in rules["wrong_names"].items()],
        "foreign": [
            (w, fix, _word(w))
            for w, fix in sorted(
                rules.get("foreign", {}).items(), key=lambda x: -len(x[0])
            )
        ],
        "role": re.compile(rules["role_pattern"]),
        # 이니셜 코드(M.J, S.Y)는 화자 열에서만 사용하고 대사에서는 이름을 풀어 쓴다.
        "initials": [
            (
                cc["code"],
                _code_pattern(cc["code"]),
                cc.get("es") or cc.get("name_ko", ""),
            )
            for cc in show.get(slug).profile["cast"]
            if "." in cc["code"]
        ],
    }


def _code_pattern(code):
    return re.compile(
        rf"(?<![\w{lang.LETTER}.])" + re.escape(code) + rf"(?![\w{lang.LETTER}])"
    )


ENGLISH = {
    "the",
    "you",
    "is",
    "are",
    "it",
    "to",
    "my",
    "this",
    "that",
    "what",
    "i",
    "we",
    "go",
    "let",
    "lets",
    "thank",
    "so",
    "very",
    "good",
    "yes",
    "please",
    "and",
    "of",
    "for",
    "with",
    "your",
    "me",
    "do",
    "don",
    "can",
    "here",
    "there",
    "come",
    "look",
    "really",
    "right",
    "now",
    "let's",
    "nice",
    "great",
}


def _letters(text):
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def compiled():
    current = show.current()
    stamps = [
        p.stat().st_mtime
        for p in (
            current.dir / "checks.json",
            current.dir / "profile.json",
            lang.rules_dir(current.lang) / "common_checks.json",
        )
        if p.is_file()
    ]
    return _compiled(current.slug, tuple(stamps))


CAPTION_ONLY = re.compile(
    r"\s*(?:\([^()]*\)[\s,.;]*)+"
)  # ‘(Día 1)’, ‘(A), (B)’ 등은 발화하지 않는 화면 문구다.


def caption_only(text):
    return bool(text and CAPTION_ONLY.fullmatch(text))


def spoken(text):
    """실제로 발화하는 부분을 구한다. 괄호 안의 화면 문구는 읽지 않으므로 대사 길이에서 제외한다."""
    return re.sub(
        r"^[\s,.;]+|[\s,;]+$", "", re.sub(r"\([^()]*\)", " ", text or "")
    ).strip()


def caption_prefix(text):
    """'(A), (B), speech'를 ('(A), (B), ', 'speech')로 나눈다. 화면 문구가 행의 다른 위치에 있으면 None이다."""
    m = re.fullmatch(r"((?:\s*\([^()]*\)[\s,.;]*)*)([^()]*)", text or "")
    return (m.group(1), m.group(2)) if m else None


def valid_speaker(code, text):
    c = compiled()
    if (
        code in c["rules"]["cast_codes"]
        or code == c["rules"]["guide_code"]
        or code in c["rules"].get("extra_codes", [])
        or c["role"].fullmatch(code or "")
    ):
        return True
    other_songs = {v["song"] for v in lang.LANGS.values()} - {
        c["rules"]["song_text"]
    }  # 다른 언어로 된 노래 문구가 섞인 경우
    return code == "" and (
        text.strip() == c["rules"]["song_text"]
        or (caption_only(text) and text.strip() not in other_songs)
    )


def check_row(row, template_row=None):
    """row는 {n, speaker, es}, 길이 검사에 쓰는 template_row는 {start_ms, end_ms} 형식이다."""
    issues, text, n = [], row["es"] or "", row["n"]
    c = compiled()
    RULES, FORBIDDEN, INTERJECTION, REVIEW, WRONG = (
        c["rules"],
        c["forbidden"],
        c["interjection"],
        c["review"],
        c["wrong"],
    )

    def add(level, code, message):
        issues.append({"n": n, "level": level, "code": code, "message": message})

    if not text.strip():
        add("error", "blank_text", "텍스트1 빈칸")
    if not valid_speaker(row["speaker"], text):
        add(
            "error",
            "bad_speaker",
            f"화자 값 {row['speaker']!r} (허용: 출연자 코드, 안내자, 역할명+번호, 노래 행·괄호 자막 행만 빈칸)",
        )
    for word, pattern in FORBIDDEN:
        if pattern.search(text):
            add("error", "forbidden", f"금지어 {word}")
    for word, _ in INTERJECTION:
        for match in _word(word).finditer(text):
            before = text[: match.start()].lower()
            if re.search(
                r"\b(?:que|no|se|ojalá|cuando|me|te|le|les|nos)\s+(?:\w+\s+)?$", before
            ):
                add(
                    "review",
                    "forbidden_maybe",
                    f"'{word.lower()}' 포함 (동사 ir 용법이면 괜찮음)",
                )
            else:
                add("error", "forbidden", f"금지어 {word} (감탄사)")
            break
    for word, fix, pattern in WRONG:
        if pattern.search(text) and not any(f[0] == word for f in FORBIDDEN):
            add("error", "wrong_name", f"표기 {word} → {fix}")
    for code, pattern, name in c["initials"]:
        if pattern.search(text):
            add(
                "error",
                "code_in_text",
                f"대사 안에 화자 코드 {code} → 이름으로 ({name})",
            )
    found = []
    for word, fix, pattern in c["foreign"]:
        if pattern.search(text) and not any(word.lower() in f.lower() for f in found):
            found.append(word)
            add(
                "error",
                "untranslated",
                f"외국어 그대로 '{word}' → '{fix}' (외국어 대사도 {lang.ko()}로)",
            )
    en = row.get("en") or ""
    if (
        en
        and len(_letters(text).split()) >= 3
        and _letters(text) == _letters(en)
        and ENGLISH & set(_letters(text).split())
    ):  # 영어 자막과 동일하면서 실제 영어 단어를 포함한 경우
        add(
            "error",
            "untranslated",
            f"번역 안 됨 (영어 원문 그대로) · 외국어 대사도 {lang.ko()}로",
        )
    for word, pattern in REVIEW:
        if pattern.search(text):
            add("review", "usted", f"'{word}' 사용 (의도한 개그인지 확인)")
    said = spoken(text)
    if template_row and said and text != RULES["song_text"]:
        seconds = max(0.3, (template_row["end_ms"] - template_row["start_ms"]) / 1000)
        if len(said) / seconds > RULES["max_chars_per_second"]:
            add(
                "review",
                "too_long",
                f"초당 {len(said) / seconds:.0f}자 (기준 {RULES['max_chars_per_second']}, 괄호 자막 뺀 말 부분)",
            )
    return issues


def check(rows, template_rows):
    by_n = {t["n"]: t for t in template_rows}
    issues = []
    if [r["n"] for r in rows] != [t["n"] for t in template_rows]:
        issues.append(
            {
                "n": None,
                "level": "error",
                "code": "row_mismatch",
                "message": f"행 번호가 템플릿과 다름 ({len(rows)}행 vs {len(template_rows)}행)",
            }
        )
    for row in rows:
        issues.extend(check_row(row, by_n.get(row["n"])))
    summary = {
        "errors": sum(i["level"] == "error" for i in issues),
        "review": sum(i["level"] == "review" for i in issues),
        "by_code": {
            c: sum(i["code"] == c for i in issues)
            for c in sorted({i["code"] for i in issues})
        },
    }
    return issues, summary
