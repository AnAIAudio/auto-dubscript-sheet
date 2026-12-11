"""작품의 더빙 대상 언어는 profile.json의 lang으로 정한다. 최초 지원 언어는 멕시코 스페인어이며 다른 언어도 같은 처리 단계를 사용한다.

adapt()는 고정 대응표로 기존 멕시코 스페인어 프롬프트의 언어별 문구를 바꾸고 출력 언어 안내를 덧붙인다. 스페인어는 바이트 단위로 원문을 유지해
기존 캐시를 쓰며, 새 언어마다 전체 프롬프트를 복제할 필요가 없다. 스타일 지침·금칙어·노래 문구·역할 코드 문자는 스페인어의 경우 rules/, 다른
언어는 rules/<lang>/에서 관리한다.
"""

from ct.core.util import ROOT

DEFAULT = "es-MX"
RULES = ROOT / "rules"

LANGS = {
    "es-MX": {
        "label": "스페인어 (멕시코)",
        "ko": "스페인어",
        "rules": "",
        "guide": "GUÍA",
        "song": "(Canción de fondo)",
    },
    "pt-BR": {
        "label": "포르투갈어 (브라질)",
        "ko": "포르투갈어",
        "rules": "pt-BR",
        "guide": "GUIA",
        "song": "(Música de fundo)",
    },
}

# 지원 언어의 역할 코드에 쓸 수 있는 대문자(예: MESERO 1, GARÇOM 1, ATENDENTE 2)
UPPER = "A-ZÁÉÍÓÚÑÂÊÔÃÕÇÀÜ"
LETTER = "ÁÉÍÓÚÑÂÊÔÃÕÇÀÜáéíóúñâêôãõçàü"

_PHRASES = {
    "pt-BR": [
        # 스페인어 프롬프트 문구(긴 문구부터)
        ("al español de México", "al portugués de Brasil"),
        ("español de México", "portugués de Brasil"),
        ("al español", "al portugués de Brasil"),
        ("en español", "en portugués de Brasil"),
        ("del español", "del portugués"),
        ("el español", "el portugués"),
        ("español", "portugués"),
        ("de México", "de Brasil"),
        ("en México", "en Brasil"),
        ("México", "Brasil"),
        ("(Canción de fondo)", "(Música de fundo)"),
        ("MESERO", "GARÇOM"),
        ("ENFERMERA", "ENFERMEIRA"),
        ("POLICÍA", "POLICIAL"),
        ("GUÍA", "GUIA"),
        ("usted/tú", "o senhor/você"),
        ("tú/usted", "você/o senhor"),
        ("siempre tú", "siempre você"),
        ("quién habla de usted", 'quién trata a quién de "o senhor/a senhora"'),
        ("¡Wow, esto está bien rico!", "Uau, isso tá muito bom!"),
        # 한국어 프롬프트 문구
        ("멕시코 스페인어", "브라질 포르투갈어"),
        ("스페인어", "포르투갈어"),
        ("멕시코", "브라질"),
    ],
}

_NOTE = {
    "pt-BR": """

## Idioma de salida (obligatorio) · 출력 언어
Este programa se dobla al PORTUGUÉS DE BRASIL, no al español. Todo texto doblado, guía de estilo, grafía, nota y
nombre de rol que devuelvas va en portugués de Brasil natural, como se habla en el doblaje brasileño (você, a gente;
nunca "vós" ni palabras de Portugal). Los campos llamados "es" o con sufijo "_es" conservan ese nombre solo por
compatibilidad: su contenido va en portugués de Brasil. Códigos de rol en MAYÚSCULAS en portugués con número
(GARÇOM 1, MOTORISTA 1, ATENDENTE 1), GUIA para guías, NARRADOR para la voz en off. Música de fondo: "(Música de fundo)".
""",
}


def code(lang=None):
    """지정한 언어를 반환한다. 생략하면 현재 작품의 언어를 사용하고 lang이 없으면 스페인어로 처리한다."""
    if lang:
        return lang if lang in LANGS else DEFAULT
    from ct.shows import show

    return show.current().lang


def info(lang=None):
    return LANGS[code(lang)]


def rules_dir(lang=None):
    sub = info(lang)["rules"]
    return RULES / sub if sub else RULES


def swap(text, lang=None):
    """사람이나 Codex에 보여 줄 짧은 문구에는 대응표의 치환만 적용한다."""
    for old, new in _PHRASES.get(code(lang), []):
        text = text.replace(old, new)
    return text


def adapt(text, lang=None):
    """멕시코 스페인어용 프롬프트를 대상 언어에 맞춘다. 스페인어는 원문 그대로 반환한다."""
    lang = code(lang)
    if lang == DEFAULT:
        return text
    return swap(text, lang) + _NOTE.get(lang, "")


def ko(lang=None):
    """메시지에 표시할 한국어 언어명(스페인어 또는 포르투갈어)."""
    return info(lang)["ko"]


def choices():
    return [{"code": k, "label": v["label"]} for k, v in LANGS.items()]
