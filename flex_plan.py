"""Shape-key names → flex controllers and rules (pure, no ``bpy``).

Naming conventions, as used by ReVAmped and Blender Source Tools:

- ``X.L`` / ``X.R``: one stereo controller ``X`` driving both sides.
- ``P1_P2[_...]``: a corrective, every ``_`` part being another shape key of
  the same mesh. It has no controller of its own; its weight is the product of
  its parts' controllers. In a one-sided corrective (``A.L_B``) a sided part
  stands for that side of stereo controller ``A`` (``left_A * B``), so mono
  parts stay mono.
- ``=== ... ===``: a divider key, never exported.

A shape-key name muted on any mesh is skipped on every mesh. Flexes muted in the
panel (by controller name) are skipped too, with every corrective they drive, but
only for the export: the plan lists those keys in ``run_mutes`` instead of
``to_mute``.
"""

import re
from dataclasses import dataclass
from typing import Sequence

HLMV_FLEX_CONTROLLER_LIMIT = 128
_DIVIDER = re.compile(r'^\s*=+.*=+\s*$')
_SIDES = {'.L': '.R', '.R': '.L'}


class PlanError(ValueError):
    """The scene cannot be turned into a consistent SourceIO setup."""


@dataclass(frozen=True)
class MeshShapes:
    """Shape keys of one mesh: ``(name, muted)`` pairs, Basis excluded."""
    object_name: str
    shapes: tuple[tuple[str, bool], ...]


@dataclass(frozen=True)
class Controller:
    """One SFM slider; a stereo controller becomes ``left_``/``right_``."""
    name: str
    stereo: bool


@dataclass(frozen=True)
class ShapeRule:
    """A shape key driven directly by one controller."""
    object_name: str
    shape: str
    controller: str


@dataclass(frozen=True)
class StereoRule:
    """A ``.L``/``.R`` key pair driven by one stereo controller."""
    object_name: str
    left: str
    right: str
    controller: str


@dataclass(frozen=True)
class CorrectiveRule:
    """A corrective key driven by the product of ``drivers``."""
    object_name: str
    shape: str
    drivers: tuple[str, ...]


@dataclass(frozen=True)
class SidedRule:
    """A one-sided key driven by the product of side-qualified ``factors``.

    Covers one-sided correctives (``A.L_B``) and a lone ``X.L`` whose stereo
    pair lives on another mesh. ``factors`` name controllers as studiomdl
    sees them after SourceIO splits stereo controllers, e.g.
    ``('MouthOpen', 'left_MouthGrin')``. Driving it through a Stereo rule
    instead would make SourceIO split the mono parts too.
    """
    object_name: str
    shape: str
    factors: tuple[str, ...]


Rule = ShapeRule | StereoRule | CorrectiveRule | SidedRule


@dataclass(frozen=True)
class FlexPlan:
    """Everything the flex graph needs, plus what the panel reports."""
    controllers: tuple[Controller, ...]
    rules: tuple[Rule, ...]
    skipped_names: frozenset[str]
    to_mute: tuple[tuple[str, str], ...]
    renamed: tuple[tuple[str, str], ...]
    #: ``(controller, source)``: the shape key a controller is named after (a stereo one: the stem).
    sources: tuple[tuple[str, str], ...] = ()
    #: ``(object, shape)`` keys left out by panel mutes: muted on the mesh only while SourceIO runs.
    run_mutes: tuple[tuple[str, str], ...] = ()

    @property
    def slider_count(self) -> int:
        """Sliders shown in SFM (a stereo pair is one slider)."""
        return len(self.controllers)

    @property
    def mdl_count(self) -> int:
        """Flex controllers in the compiled model (stereo counts twice)."""
        return sum(2 if c.stereo else 1 for c in self.controllers)


def identifier(name: str) -> str:
    """Controller name SourceIO accepts: symbols become ``_``."""
    name = re.sub(r'[^A-Za-z0-9_]', '_', name.strip())
    return '_' + name if name and name[0].isdigit() else name


def _side(name: str) -> str:
    return name[-2:] if name[-2:] in _SIDES else ''


def _mirror(name: str) -> str:
    return name[:-2] + _SIDES[name[-2:]]


def rule_shapes(rule: Rule) -> tuple[str, ...]:
    """The shape keys ``rule`` drives on its mesh."""
    return (rule.left, rule.right) if isinstance(rule, StereoRule) else (rule.shape,)


def rule_controllers(rule: Rule, stereo: set[str]) -> set[str]:
    """The controllers ``rule`` reads (``left_X``/``right_X`` as stereo controller ``X``)."""
    if isinstance(rule, (ShapeRule, StereoRule)):
        return {rule.controller}
    names = rule.drivers if isinstance(rule, CorrectiveRule) else rule.factors
    return {name.split('_', 1)[1] if name.startswith(('left_', 'right_')) and name.split('_', 1)[1] in stereo
            else name for name in names}


def plan_flex(meshes: Sequence[MeshShapes], muted: frozenset[str] = frozenset()) -> FlexPlan:
    """Plan controllers and rules for ``meshes``, leaving out the controllers in ``muted`` (panel
    mutes) and every rule reading them; raises :class:`PlanError`."""
    plan = _plan(meshes, frozenset())
    if not muted:
        return plan
    stereo = {controller.name for controller in plan.controllers if controller.stereo}
    names = frozenset(shape for rule in plan.rules if rule_controllers(rule, stereo) & muted
                      for shape in rule_shapes(rule))
    return _plan(meshes, names)


def _plan(meshes: Sequence[MeshShapes], panel_skipped: frozenset[str]) -> FlexPlan:
    """:func:`plan_flex` with the shape keys ``panel_skipped`` left out for the run."""
    mesh_skipped = frozenset(name for mesh in meshes for name, muted in mesh.shapes
                             if muted or _DIVIDER.match(name))
    skipped = mesh_skipped | panel_skipped
    to_mute = tuple((mesh.object_name, name) for mesh in meshes
                    for name, muted in mesh.shapes
                    if name in mesh_skipped and not muted)
    run_mutes = tuple((mesh.object_name, name) for mesh in meshes
                      for name, muted in mesh.shapes if name in panel_skipped and not muted)

    controllers: dict[str, tuple[bool, str]] = {}
    renamed: dict[str, str] = {}

    def controller(source: str, stereo: bool) -> str:
        name = identifier(source)
        known = controllers.get(name)
        if known is None:
            controllers[name] = (stereo, source)
        elif known[0] != stereo:
            raise PlanError(f'{source!r} is a stereo pair on one mesh and a '
                            f'single shape key on another')
        elif known[1] != source:
            raise PlanError(f'Shape keys {known[1]!r} and {source!r} both '
                            f'become flex controller {name!r}; rename one')
        if name != source:
            renamed[source] = name
        return name

    # Per mesh: active shapes and correctives. Stereo stems are global, so a
    # lone X.L follows a pair X.L/X.R that lives on another mesh.
    layouts = []
    for mesh in meshes:
        active = [name for name, _ in mesh.shapes if name not in skipped]
        names = set(active)
        correctives = {}
        for name in active:
            parts = name.split('_')
            if (len(parts) > 1 and len(set(parts)) == len(parts)
                    and all(part in names for part in parts)):
                correctives[name] = parts
        layouts.append((mesh.object_name, active, correctives))
    stereo_stems = {name[:-2] for _, active, correctives in layouts
                    for name in set(active) - correctives.keys()
                    if _side(name) and _mirror(name) in active}

    def sided(name: str) -> bool:
        return bool(_side(name)) and name[:-2] in stereo_stems

    def factor(part: str) -> str:
        if sided(part):
            prefix = 'left_' if part.endswith('.L') else 'right_'
            return prefix + controller(part[:-2], True)
        return controller(part, False)

    rules: list[Rule] = []
    for obj, active, correctives in layouts:
        done = set()
        for name in active:
            if name in done:
                continue
            if name in correctives:
                parts = correctives[name]
                kind = SidedRule if any(map(sided, parts)) else CorrectiveRule
                rules.append(kind(obj, name, tuple(map(factor, parts))))
            elif sided(name) and _mirror(name) in active:
                stem = name[:-2]
                rules.append(StereoRule(obj, stem + '.L', stem + '.R',
                                        controller(stem, True)))
                done.add(_mirror(name))
            elif sided(name):
                rules.append(SidedRule(obj, name, (factor(name),)))
            else:
                rules.append(ShapeRule(obj, name, controller(name, False)))

    return FlexPlan(
        controllers=tuple(Controller(name, stereo) for name, (stereo, _)
                          in sorted(controllers.items())),
        rules=tuple(rules), skipped_names=skipped, to_mute=to_mute,
        renamed=tuple(renamed.items()),
        sources=tuple((name, source) for name, (_, source) in sorted(controllers.items())),
        run_mutes=run_mutes)
