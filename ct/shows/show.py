"""Show profiles: everything that differs between programmes lives in shows/<slug>/.

    shows/<slug>/profile.json   cast (code, names, caption aliases), roles, prompt texts, output name
    shows/<slug>/style.md       translation style guide (the show part; rules/common_style.md is shared)
    shows/<slug>/checks.json    forbidden words, spellings (merged over rules/common_checks.json)
    shows/<slug>/voices/        voice bank, samples, exam lines, thresholds — never shared between shows
    jobs/<slug>/EPxx/           episodes of that show

The pipeline asks show.current() at call time. ct.pipeline.run sets it for the whole process from --show (so its
worker threads see it too); the web server sets it per request (a ContextVar, so two requests never mix).
"""

import json
from contextvars import ContextVar
from functools import cache
from pathlib import Path

from ct.core.util import JOBS, ROOT
from ct.translation import lang as _lang

SHOWS = ROOT / "shows"
RULES = ROOT / "rules"
DEFAULT = "sample-show"
_current = ContextVar("show", default=None)  # per request (web)
_process = {
    "slug": DEFAULT
}  # per process (ct.pipeline.run); also seen by worker threads


class Show:
    def __init__(self, slug):
        self.slug = slug
        self.dir = SHOWS / slug
        self.profile = json.loads((self.dir / "profile.json").read_text("utf-8"))

    # cast
    @property
    def cast(self):
        return tuple(c["code"] for c in self.profile["cast"])

    @property
    def old_codes(self):
        """Codes renamed earlier (MJ → M.J): episodes made before the rename keep them, so checks accept them."""
        return self.profile.get("old_codes", {})

    @property
    def known(self):
        """Current cast codes + old ones (for checking finished episodes, never for new speaker choices)."""
        return self.cast + tuple(c for c in self.old_codes if c not in self.cast)

    @property
    def names(self):
        return {c["code"]: c["display"] for c in self.profile["cast"]}

    @property
    def aliases(self):
        """Names a caption or line may use for each member: the Korean name first, then nicknames."""
        return {
            c["code"]: list(
                dict.fromkeys(
                    [n for n in [c.get("name_ko", "")] + c.get("aliases", []) if n]
                )
            )
            for c in self.profile["cast"]
        }

    @property
    def roles(self):
        """Caption words for people outside the cast → role code (직원 → STAFF)."""
        return self.profile.get("caption_roles", {})

    @property
    def guide_code(self):
        return self.profile.get("guide_code") or _lang.info(self.lang)["guide"]

    @property
    def lang(self):
        """Dubbing language: "es-MX" (default, the original) or "pt-BR"."""
        return _lang.code(self.profile.get("lang") or _lang.DEFAULT)

    # places
    @property
    def voices(self):
        return self.dir / "voices"

    @property
    def jobs(self):
        return JOBS / self.slug

    def job(self, ep):
        return self.jobs / f"EP{ep:02d}"

    @property
    def style_path(self):
        return self.dir / "style.md"

    def style(self):
        """Shared rules of the show's language + this show's guide (what the translation prompt reads)."""
        common = (_lang.rules_dir(self.lang) / "common_style.md").read_text("utf-8")
        own = self.style_path.read_text("utf-8") if self.style_path.is_file() else ""
        return common.rstrip() + "\n\n" + own

    def checks(self):
        merged = json.loads(
            (_lang.rules_dir(self.lang) / "common_checks.json").read_text("utf-8")
        )
        path = self.dir / "checks.json"
        own = json.loads(path.read_text("utf-8")) if path.is_file() else {}
        for key, value in own.items():
            if isinstance(value, list):
                merged[key] = sorted(set(merged.get(key, [])) | set(value), key=str)
            elif isinstance(value, dict):
                merged[key] = {**merged.get(key, {}), **value}
            else:
                merged[key] = value
        merged["cast_codes"] = list(self.known)
        merged["guide_code"] = self.guide_code
        return merged

    # texts
    def text(self, key, default=""):
        return self.profile.get(key, default)

    @property
    def title(self):
        return self.profile.get("title", self.slug)

    @property
    def file_prefix(self):
        return self.profile.get("file_prefix") or self.slug.replace("-", "_").title()


@cache
def _load(slug, mtime):
    return Show(slug)


def get(slug):
    path = SHOWS / slug / "profile.json"
    if not path.is_file():
        raise KeyError(f"작품 '{slug}'이(가) 없어요 (shows/{slug}/profile.json).")
    return _load(slug, path.stat().st_mtime)  # a changed profile is re-read


def current():
    return get(_current.get() or _process["slug"])


def use(slug, process=False):
    """process=True (ct.pipeline.run): the whole process works on this show, worker threads included.
    Otherwise (web request): only this request's context; threads it starts must use contextvars.copy_context().
    """
    get(slug)  # fail early on an unknown show
    if process:
        _process["slug"] = slug
    return _current.set(slug)


def of_job(job):
    """jobs/<slug>/EPxx → <slug>."""
    return Path(job).resolve().parent.name


def use_job(job):
    return use(of_job(job))


def all_slugs():
    return sorted(p.parent.name for p in SHOWS.glob("*/profile.json"))


# short forms used across the pipeline
def cast():
    return current().cast


def known():
    return current().known


def names():
    return current().names


def voices():
    return current().voices
