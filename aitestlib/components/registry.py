"""配方加载与匹配：纯数据驱动，加一个组件 = 加一份 YAML。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent / "recipes"


def user_dir() -> Path:
    home = os.environ.get("AITEST_HOME") or str(Path.home() / ".aitest")
    return Path(home) / "components" / "recipes"


@dataclass(frozen=True)
class Recipe:
    component: str
    library: str
    match: dict
    root: dict
    steps: list
    verify: dict
    family: str = ""
    description: str = ""
    pitfalls: list[str] = field(default_factory=list)
    path: str = ""

    @property
    def name(self) -> str:
        return f"{self.library}/{self.component}"

    @property
    def specificity(self) -> int:
        """match 里声明的判据组数：越多越具体，用来在同分时优先。"""
        return sum(1 for key in ("any_class", "any_role", "any_attr", "any_tag")
                   if self.match.get(key))


def recipe_from_dict(data: dict, path: str = "<draft>") -> Recipe:
    """把 lab 生成的草案 dict 变成可执行的 Recipe。"""
    for key in ("component", "match", "steps"):
        if key not in data:
            raise ValueError(f"配方缺 {key}：{path}")
    return Recipe(
        component=str(data["component"]),
        library=str(data.get("library") or "generic"),
        family=str(data.get("family") or ""),
        description=str(data.get("description") or ""),
        match=data["match"] if isinstance(data["match"], dict) else {},
        root=data.get("root") if isinstance(data.get("root"), dict) else {},
        steps=data["steps"],
        verify=data.get("verify") if isinstance(data.get("verify"), dict) else {},
        pitfalls=[str(item) for item in (data.get("pitfalls") or [])],
        path=path,
    )


def _load_file(path: Path) -> Recipe:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配方必须是映射：{path}")
    for key in ("component", "match", "steps"):
        if key not in data:
            raise ValueError(f"配方缺 {key}：{path}")
    if not isinstance(data["steps"], list) or not data["steps"]:
        raise ValueError(f"配方的 steps 必须是非空列表：{path}")
    return Recipe(
        component=str(data["component"]),
        library=str(data.get("library") or "generic"),
        family=str(data.get("family") or ""),
        description=str(data.get("description") or ""),
        match=data["match"] if isinstance(data["match"], dict) else {},
        root=data.get("root") if isinstance(data.get("root"), dict) else {},
        steps=data["steps"],
        verify=data.get("verify") if isinstance(data.get("verify"), dict) else {},
        pitfalls=[str(item) for item in (data.get("pitfalls") or [])],
        path=str(path),
    )


def _iter_yaml(directory: Path):
    if directory.is_dir():
        yield from sorted(directory.rglob("*.yaml"))


def load_all(extra_dirs=None) -> list[Recipe]:
    """加载包内基线配方 + 用户目录（同名 later 覆盖）+ 显式目录。"""
    recipes: dict[str, Recipe] = {}
    for directory in [PACKAGE_DIR, user_dir(), *[Path(d) for d in (extra_dirs or [])]]:
        for path in _iter_yaml(directory):
            try:
                recipe = _load_file(path)
            except (OSError, ValueError, yaml.YAMLError):
                continue
            recipes[recipe.name] = recipe
    return list(recipes.values())


def match_score(recipe: Recipe, info: dict) -> int:
    """每个判据组都要命中才返回分数；命中越多越具体。"""
    groups = 0
    hit = 0
    classes = [str(c).lower() for c in (info.get("classes") or [])]
    role = str(info.get("role") or "").lower()
    tag = str(info.get("tag") or "").lower()
    aria = info.get("aria") or {}

    if wanted := recipe.match.get("any_class"):
        groups += 1
        if any(any(str(tok).lower() in cls for cls in classes) for tok in wanted):
            hit += 1
    if wanted := recipe.match.get("any_role"):
        groups += 1
        # 组件根常常把 role 交给内部输入框，所以根和内部 role 都算。
        roles = {role, *[str(item).lower() for item in (info.get("innerRoles") or [])]}
        if roles & {str(item).lower() for item in wanted}:
            hit += 1
    if wanted := recipe.match.get("any_attr"):
        groups += 1
        if any(str(item).lower() in {key.lower() for key in aria} for item in wanted):
            hit += 1
    if wanted := recipe.match.get("any_tag"):
        groups += 1
        if tag in [str(item).lower() for item in wanted]:
            hit += 1
    if not groups:
        return -1
    return hit if hit == groups else -1


def find_recipe(recipes: list[Recipe], component: str, info: dict) -> Recipe | None:
    best: tuple[int, int] | None = None
    chosen: Recipe | None = None
    for recipe in recipes:
        if component and recipe.component != component:
            continue
        score = match_score(recipe, info)
        if score < 0:
            continue
        rank = (score, recipe.specificity)
        if best is None or rank > best:
            best, chosen = rank, recipe
    return chosen


def _class_token_len(recipe: Recipe, info: dict) -> int:
    classes = [str(name).lower() for name in (info.get("classes") or [])]
    sizes = [len(str(token).lower()) for token in (recipe.match.get("any_class") or [])
             if any(str(token).lower() in name for name in classes)]
    return max(sizes, default=0)


def rank_all(recipes: list[Recipe], info: dict) -> list[tuple[int, Recipe]]:
    """给 inspect 用：按匹配度倒序；同分时类名 token 更长的（更具体）优先。"""
    scored = [(match_score(recipe, info), recipe) for recipe in recipes]
    return sorted([(score, recipe) for score, recipe in scored if score >= 0],
                  key=lambda item: (item[0], _class_token_len(item[1], info), item[1].specificity),
                  reverse=True)


def describe(info: dict) -> str:
    """把结构特征压成一行，报错和 inspect 都用它。"""
    if not info:
        return "（没读到控件结构）"
    classes = ".".join((info.get("classes") or [])[:3])
    role = info.get("role") or ""
    tag = info.get("tag") or "?"
    extra = f" role={role}" if role else ""
    return f"<{tag}{'.' + classes if classes else ''}{extra}>"
