"""思考预算登记处：一个模型有哪些思考预算档位、没人选过时用哪档、存下的档位它没有时实际跑哪档，只在这里定。

档位的来源是各 Harness 的模型目录：后端的 ``model_catalog`` 报 ``supported_reasoning_levels``，
app/launch_models.py ``refresh_catalog`` 用 ``register`` 把它整理成登记（档位从低到高、默认档），存进
``<状态目录>/launch-models/<harness>.json``，按 Harness、供应商、模型 ID 查（``lookup``；供应商由模型 ID 定，
core/providers.py ``provider_of``）。启动卡、换配置卡、代答卡、
网页的设置（管家、负责人、新话题默认、辅助模型）和开新话题、辅助模型和管家的后台调用，以及每轮提交前的检查，都从这里读：同一个 Harness 下同一个模型，
哪里列出的档位、顺序和默认档都一样。

存下的档位各处同一个处理（``runs``），界面上画的就是实际跑的：没人选过（存的是空）跑默认档；旧话题的绑定、以前的
设置、旧卡上的点击这个模型现在没有的档位，跑它下面最近的一档（下面没有就跑最低一档）；存的值不改，模型以后又报出
这一档时照原来存的跑，不用重选。模型不在目录里（目录还没读到）时原样交给 Harness。
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from covey.core.defaults import EFFORT_ORDER, ORCHESTRATION_MODES, RECOMMENDED

# Option values a card or page saved before they were retired (docs/ui.md 13 U5): 推荐 and 模型原生默认, drawn as the
# level 推荐 names now (default).
RETIRED_OPTIONS = frozenset({RECOMMENDED, "default"})


@dataclasses.dataclass(frozen=True)
class Budgets:
    """One model's 思考预算: ``levels`` from the lowest up (empty: the model manages its own, 模型自动管理) and ``default``,
    the level a choice nobody made starts at ('' without levels). ``known``: the model is in its Harness's catalog;
    a model that is not (a catalog not read yet, a model gone from it) has nothing to check a saved level against."""
    levels: tuple = ()
    default: str = ""
    known: bool = True

    def runs(self, saved) -> str:
        """The level a job runs, and every 思考预算 row draws chosen, for the saved budget ``saved``: on a model not in the
        catalog the saved one as it is; on a model without levels none; a level the model offers, that one; none saved
        (nobody chose), or 推荐 or 模型原生默认 saved by an older card, its default; any other level the highest one
        it offers below it, else its lowest (never more than was asked)."""
        saved = str(saved or "")
        if not self.known or saved in self.levels:
            return saved
        if not self.levels:
            return ""
        if not saved or saved in RETIRED_OPTIONS or saved not in EFFORT_ORDER:
            return self.default
        below = [level for level in self.levels if level in EFFORT_ORDER
                 and EFFORT_ORDER.index(level) < EFFORT_ORDER.index(saved)]
        return below[-1] if below else self.levels[0]


def ladder(levels) -> tuple:
    """``levels`` once each, from the lowest up (core/defaults.py EFFORT_ORDER); one EFFORT_ORDER does not name keeps
    its catalog place after those (still offered, never dropped unseen). A catalog's "default" (an ACP agent's plain
    variant) is the model's own default, which every model has and no card names (RETIRED_OPTIONS), not a level."""
    unique = [level for level in dict.fromkeys(levels) if isinstance(level, str) and level and level not in RETIRED_OPTIONS]
    return (*sorted((level for level in unique if level in EFFORT_ORDER), key=EFFORT_ORDER.index),
            *(level for level in unique if level not in EFFORT_ORDER))


def default_level(levels, recommended="") -> str:
    """The level a choice nobody made starts at: the one the backend recommends (``recommended_reasoning_effort``)
    where the model offers it, else the next to the highest when that is xhigh or deeper (Opus at xhigh, not max),
    else the highest (never silently a level below xhigh while the model has one); an orchestration mode on top
    counts for neither, nor does a level EFFORT_ORDER does not name. '' without levels."""
    levels = ladder(levels)
    if recommended in levels:
        return recommended
    plain = [level for level in levels if level in EFFORT_ORDER and level not in ORCHESTRATION_MODES]
    if not plain:
        return levels[0] if levels else ""
    return plain[-2] if len(plain) > 1 and plain[-2] in {"xhigh", "max"} else plain[-1]


def register(levels, recommended="") -> dict:
    """A catalog row's 思考预算 as app/launch_models.py ``refresh_catalog`` stores it with the model: ``levels`` from the
    lowest up and the ``recommended`` level, the default (default_level)."""
    ordered = ladder(levels)
    return {"levels": list(ordered), "recommended": default_level(ordered, recommended)}


def of(entry) -> Budgets:
    """The 思考预算 of a menu entry (app/launch_models.py available_models, or a cached catalog row); None or {} is a
    model not in the catalog."""
    if not entry:
        return Budgets(known=False)
    levels = ladder(entry.get("levels") or ())
    return Budgets(levels, default_level(levels, str(entry.get("recommended") or "")))


def lookup(state_dir, harness, model) -> Budgets:
    """The registered 思考预算 of ``harness``'s ``model``, read from its cached catalog (no backend asked): what a job
    and a background call check a saved budget against. Not ``known`` when the catalog has no such model or cannot
    be read; the reason is in the catalog refresh's own log line."""
    try:
        rows = json.loads((Path(state_dir) / "launch-models" / f"{harness}.json").read_text(encoding="utf-8"))["models"]
        entry = rows.get(model) if isinstance(rows, dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        entry = None
    if not isinstance(entry, dict):
        return Budgets(known=False)
    budgets = of(entry)
    family = entry.get("family")
    if isinstance(family, dict) and family:
        # A budget-preset model's preset row lists only its own level; the job's preset switch (backend
        # preset_for_effort) picks the one for the saved level, so this does not narrow it.
        return Budgets(known=False)
    return budgets
