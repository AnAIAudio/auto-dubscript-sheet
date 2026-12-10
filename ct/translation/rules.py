"""Step 9 · rule check by code (no LLM): forbidden words, name spellings, speaker values, blanks, length.

Levels: "error" must be zero before delivery (one automatic Claude fix pass is tried first);
"review" goes to the person's check list (e.g. "usted", which is fine only when the joke needs it).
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
    # "vaya" is forbidden as an exclamation; as the verb ir ("que te vaya bien", "no vaya a ser") it is fine.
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
        # initials codes (M.J, S.Y) belong in the speaker column only; in the line the name is spelled out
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
)  # "(Día 1)" · "(A), (B)": on-screen text, nobody says it


def caption_only(text):
    return bool(text and CAPTION_ONLY.fullmatch(text))


def spoken(text):
    """The part of a line that is said: on-screen text in parentheses is not read aloud, so it does not count for length."""
    return re.sub(
        r"^[\s,.;]+|[\s,;]+$", "", re.sub(r"\([^()]*\)", " ", text or "")
    ).strip()


def caption_prefix(text):
    """'(A), (B), speech' → ('(A), (B), ', 'speech'); None when on-screen text is elsewhere in the line."""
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
    }  # another language's song line slipped in
    return code == "" and (
        text.strip() == c["rules"]["song_text"]
        or (caption_only(text) and text.strip() not in other_songs)
    )


def check_row(row, template_row=None):
    """row: {n, speaker, es}; template_row: {start_ms, end_ms} for the length check."""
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
    ):  # same as the English line AND really English words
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
