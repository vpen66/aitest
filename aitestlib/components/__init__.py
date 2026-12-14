"""组件能力库：把「这类组件怎么操作」从代码搬进可回放的配方（YAML）。

- recipe 只描述：怎么识别、点哪、怎么选、怎么校验。
- 执行走 engine 现有的鼠标/键盘/回读能力，不引入新的浏览器协议。
- 识别失败或配方执行失败一律回退到旧启发式，并把 miss 记下来供后续学习。
"""
from .registry import Recipe, describe, find_recipe, load_all, rank_all
from .runner import RecipeError, run

__all__ = ["Recipe", "RecipeError", "describe", "find_recipe", "load_all", "rank_all", "run"]
