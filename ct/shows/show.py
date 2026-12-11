"""작품별 설정은 shows/<slug>/에서 관리한다.

profile.json에는 출연자 코드·이름·자막 별칭, 역할, 프롬프트 문구, 출력 파일명이 있다.
style.md에는 rules/common_style.md에 더할 작품별 번역 지침이 있다.
checks.json에는 rules/common_checks.json에 우선하는 금칙어와 표기가 있다.
voices/에는 작품별 음성 자료, 견본, 평가 행, 판정 임계값이 있다. 작품 간에 공유하지 않는다.
jobs/<slug>/EPxx/에는 해당 작품의 회차를 저장한다.

파이프라인은 호출 시점에 show.current()로 작품을 확인한다. ct.pipeline.run은 --show를 프로세스 전체에 설정해 작업 스레드와
공유한다. 웹 서버는 ContextVar로 요청별 작품을 분리한다.
"""

import json
from contextvars import ContextVar
from functools import cache
from pathlib import Path

from ct.core import workspace
from ct.core.util import JOBS, ROOT
from ct.translation import lang as _lang

SHOWS = ROOT / "shows"
RULES = ROOT / "rules"
DEFAULT = "sample-show"
_current = ContextVar("show", default=None)  # 웹 요청별 작품
_process = {
    "slug": DEFAULT
}  # ct.pipeline.run 프로세스와 그 작업 스레드가 공유하는 작품


class Show:
    def __init__(self, slug, directory, jobs):
        self.slug = slug
        self.dir = directory
        self.jobs = jobs
        self.profile = json.loads((self.dir / "profile.json").read_text("utf-8"))

    # 출연자
    @property
    def cast(self):
        return tuple(c["code"] for c in self.profile["cast"])

    @property
    def old_codes(self):
        """이미 변경한 화자 코드(예: MJ → M.J). 이전 회차를 검수할 수 있도록 예전 코드도 허용한다."""
        return self.profile.get("old_codes", {})

    @property
    def known(self):
        """현재 코드와 과거 코드를 반환한다. 과거 코드는 완료된 회차 검수에만 쓰고 새 화자를 선택할 때는 쓰지 않는다."""
        return self.cast + tuple(c for c in self.old_codes if c not in self.cast)

    @property
    def names(self):
        return {c["code"]: c["display"] for c in self.profile["cast"]}

    @property
    def aliases(self):
        """자막이나 대사에서 부르는 출연자별 이름을 한국어 이름, 별칭 순으로 반환한다."""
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
        """고정 출연자가 아닌 사람의 자막 이름을 역할 코드에 대응시킨다(직원 → STAFF)."""
        return self.profile.get("caption_roles", {})

    @property
    def guide_code(self):
        return self.profile.get("guide_code") or _lang.info(self.lang)["guide"]

    @property
    def lang(self):
        """더빙 언어. 기본값은 es-MX이고 pt-BR도 지원한다."""
        return _lang.code(self.profile.get("lang") or _lang.DEFAULT)

    # 경로
    @property
    def voices(self):
        return self.dir / "voices"

    def job(self, ep):
        return self.jobs / f"EP{ep:02d}"

    @property
    def style_path(self):
        return self.dir / "style.md"

    def style(self):
        """번역 프롬프트가 읽는 언어별 공통 규칙과 작품별 지침을 합친다."""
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

    # 문구
    def text(self, key, default=""):
        return self.profile.get(key, default)

    @property
    def title(self):
        return self.profile.get("title", self.slug)

    @property
    def file_prefix(self):
        return self.profile.get("file_prefix") or self.slug.replace("-", "_").title()


@cache
def _load(slug, directory, jobs, mtime):
    return Show(slug, directory, jobs)


def get(slug):
    directory = workspace.show_dir(SHOWS, slug)
    path = directory / "profile.json"
    if not path.is_file():
        raise KeyError(f"작품 '{slug}'이(가) 없어요 (shows/{slug}/profile.json).")
    return _load(slug, directory, workspace.root(JOBS) / slug, path.stat().st_mtime_ns)


def current():
    return get(_current.get() or _process["slug"])


def use(slug, process=False):
    """process=True이면 작업 스레드를 포함한 ct.pipeline.run 프로세스 전체에 작품을 설정한다.
    웹에서는 현재 요청에만 적용한다. 요청에서 시작한 스레드에는 contextvars.copy_context()로 문맥을 전달해야 한다.
    """
    get(slug)  # 등록되지 않은 작품은 즉시 오류를 낸다.
    if process:
        _process["slug"] = slug
    return _current.set(slug)


def of_job(job):
    """jobs/<slug>/EPxx 경로에서 작품 식별자 <slug>를 구한다."""
    return Path(job).resolve().parent.name


def use_job(job):
    return use(of_job(job))


def all_slugs():
    return sorted(p.parent.name for p in workspace.root(SHOWS).glob("*/profile.json"))


# 파이프라인 전반에서 쓰는 짧은 호출 이름
def cast():
    return current().cast


def known():
    return current().known


def names():
    return current().names


def voices():
    return current().voices
