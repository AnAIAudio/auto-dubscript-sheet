"""Target language of a show's dubbing (profile.json "lang"). Spanish (Mexico) is the original; every other step is shared.

The prompts were written for Mexican Spanish. For another language `adapt()` swaps the language-specific phrases by a
fixed table and appends an output-language note, so Spanish prompts stay byte-identical (their caches keep working)
and a new language needs no second copy of every prompt. Rules (style guide, forbidden words, song text, role
letters) live per language: rules/ for Spanish, rules/<lang>/ for the others.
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

# capital letters a role code may use in any of the languages (MESERO 1, GARÇOM 1, ATENDENTE 2)
UPPER = "A-ZÁÉÍÓÚÑÂÊÔÃÕÇÀÜ"
LETTER = "ÁÉÍÓÚÑÂÊÔÃÕÇÀÜáéíóúñâêôãõçàü"

_PHRASES = {
    "pt-BR": [
        # Spanish prompts (longest first)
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
        # Korean prompts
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
    """The language asked for, else the current show's (a show without "lang" is Spanish)."""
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
    """Only the phrase table (for short texts shown to people or Codex)."""
    for old, new in _PHRASES.get(code(lang), []):
        text = text.replace(old, new)
    return text


def adapt(text, lang=None):
    """A prompt written for Mexican Spanish → the same prompt for this language (unchanged for Spanish)."""
    lang = code(lang)
    if lang == DEFAULT:
        return text
    return swap(text, lang) + _NOTE.get(lang, "")


def ko(lang=None):
    """Korean name of the language for messages (스페인어 / 포르투갈어)."""
    return info(lang)["ko"]


def choices():
    return [{"code": k, "label": v["label"]} for k, v in LANGS.items()]
