"""작품의 이후 회차에서 사용할 화자 코드를 바꾼다(예: MJ → M.J).

docker compose exec app python -m ct.shows.rename_codes sample-show MJ=M.J SY=S.Y

먼저 shows/<slug>/backup_codes_<time>/에 작품 카드와 음성 자료를 백업한다. 이후 profile.json, style.md,
voices/의 JSON 키와 값, .npz 라벨 배열, refs/<code>.flac를 갱신한다. 기존 jobs/ 회차는 보존한다. PAPI_0073
같은 클립 ID는 이름일 뿐이며 실제 코드는 옆에 저장하므로 접두사를 유지한다.
"""

import json
import re
import shutil
import sys
import time

import numpy as np

from ct.core import workspace
from ct.shows.show import SHOWS


def _word(code):
    return re.compile(rf"(?<![A-Za-z0-9.]){re.escape(code)}(?![A-Za-z0-9])")


def _swap(value, mapping):
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_swap(v, mapping) for v in value]
    if isinstance(value, dict):
        return {mapping.get(k, k): _swap(v, mapping) for k, v in value.items()}
    return value


def _text(text, mapping):
    for old, new in mapping.items():
        text = _word(old).sub(new, text)
    return text


def rename(slug, mapping, log=print):
    base = workspace.show_dir(SHOWS, slug)
    profile_path = base / "profile.json"
    profile = json.loads(profile_path.read_text("utf-8"))
    codes = [c["code"] for c in profile["cast"]]
    missing = [old for old in mapping if old not in codes]
    clash = [new for old, new in mapping.items() if new in codes and new not in mapping]
    if missing or clash:
        raise ValueError(f"없는 코드 {missing} / 이미 있는 코드 {clash}")
    backup = base / time.strftime("backup_codes_%Y%m%d-%H%M%S")
    backup.mkdir()
    for name in ("profile.json", "style.md", "checks.json"):
        if (base / name).is_file():
            shutil.copy2(base / name, backup / name)
    if (base / "voices").is_dir():
        shutil.copytree(base / "voices", backup / "voices")
    log(f"  백업: {backup.relative_to(SHOWS.parent)}")

    for c in profile["cast"]:
        c["code"] = mapping.get(c["code"], c["code"])
    # 변경 전 회차는 예전 코드를 유지하므로 검사에서도 허용한다.
    old = {k: mapping.get(v, v) for k, v in profile.get("old_codes", {}).items()}
    profile["old_codes"] = {**old, **mapping}
    for key in ("relations", "non_cast", "program"):
        if isinstance(profile.get(key), str):
            profile[key] = _text(profile[key], mapping)
    profile_path.write_text(
        json.dumps(profile, ensure_ascii=False, indent=1) + "\n", "utf-8"
    )
    if (base / "style.md").is_file():
        (base / "style.md").write_text(
            _text((base / "style.md").read_text("utf-8"), mapping), "utf-8"
        )

    voices = base / "voices"
    changed = 0
    for path in voices.rglob("*.json") if voices.is_dir() else []:
        data = json.loads(path.read_text("utf-8"))
        new = _swap(data, mapping)
        if new != data:
            path.write_text(
                json.dumps(new, ensure_ascii=False, indent=1) + "\n", "utf-8"
            )
            changed += 1
    for path in voices.glob("*.npz") if voices.is_dir() else []:
        with np.load(path, allow_pickle=False) as z:
            arrays = {k: z[k] for k in z.files}
        touched = False
        for k, a in arrays.items():
            if a.dtype.kind == "U":
                swapped = np.array([mapping.get(x, x) for x in a.tolist()])
                if swapped.tolist() != a.tolist():
                    arrays[k] = swapped
                    touched = True
        if touched:
            np.savez(path, **arrays)
            changed += 1
    for old, new in mapping.items():
        for ref in (
            (voices / "refs").glob(f"{old}.*") if (voices / "refs").is_dir() else []
        ):
            ref.rename(ref.with_name(new + ref.suffix))
    log(f"  코드 바꿈 {mapping} · 목소리 파일 {changed}개 갱신")
    return backup


if __name__ == "__main__":
    pairs = dict(p.split("=", 1) for p in sys.argv[2:])
    rename(sys.argv[1], pairs)
