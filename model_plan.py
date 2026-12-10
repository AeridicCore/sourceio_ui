"""Mesh rows and bodygroups → ``$model`` entries and ``$bodygroup`` blocks
(pure, no ``bpy``).

Each bodygroup lists its member meshes in choice order, then blank if it allows
it. Members that are no longer ``BODYGROUP`` rows are left out; a group left
empty is not written.
"""

import re
from dataclasses import dataclass
from typing import Sequence

from .flex_plan import PlanError

_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')


@dataclass(frozen=True)
class MeshRow:
    """One scanned mesh: ``key`` is the object name, ``name`` the QC name
    (unused for ``BODYGROUP`` rows: their group has the name)."""
    key: str
    name: str
    role: str

    @property
    def file(self) -> str:
        """Mesh file name: a bodygroup choice's comes from its object."""
        return default_entry_name(self.key) if self.role == 'BODYGROUP' else self.name


@dataclass(frozen=True)
class Parts:
    """Resolved QC structure: bodygroups are ``(name, choices, blank)``."""
    models: tuple[MeshRow, ...]
    bodygroups: tuple[tuple[str, tuple[MeshRow, ...], bool], ...]


def resolve_parts(rows: Sequence[MeshRow],
                  groups: Sequence[tuple[str, Sequence[str], bool]] = ()) -> Parts:
    """Combine ``rows`` with ``groups`` of ``(name, member keys, blank)`` into
    model entries and bodygroups; raises :class:`PlanError`."""
    exported = [row for row in rows if row.role != 'SKIP']
    switchable = {row.key: row for row in exported if row.role == 'BODYGROUP'}
    bodygroups = []
    owner: dict[str, str] = {}
    for name, keys, blank in groups:
        choices = tuple(switchable[key] for key in keys if key in switchable)
        for row in choices:
            if row.key in owner:
                raise PlanError(f'{row.key} is in bodygroups {owner[row.key]!r} and '
                                f'{name!r}: remove it from one')
            owner[row.key] = name
        if choices:
            bodygroups.append((name, choices, blank))
    loose = [key for key in switchable if key not in owner]
    if loose:
        raise PlanError(f'{", ".join(loose)}: pick its bodygroup in Models, or Scan again')

    # QC names: one per $model / eye row and one per written bodygroup.
    qc_names = ([row.name for row in exported if row.role != 'BODYGROUP']
                + [name for name, _, _ in bodygroups])
    for name in qc_names:
        if not _NAME.match(name):
            raise PlanError(f'{name!r} is not a valid name: use letters, '
                            'digits, "_", "." and "-", starting with a letter '
                            'or digit')
    for name in set(qc_names):
        if qc_names.count(name) > 1:
            raise PlanError(f'Name {name!r} is used twice')
    files: dict[str, str] = {}
    for row in exported:
        if row.file in files:
            raise PlanError(f'{files[row.file]} and {row.key} both export as '
                            f'{row.file!r}: rename one of the objects')
        files[row.file] = row.key

    models = tuple(row for row in exported if row.role == 'MODEL')
    return Parts(models, tuple(bodygroups))


def default_entry_name(object_name: str) -> str:
    """Short QC name for an object: ``ReVAmped_head_Loona.001`` → ``head_loona``."""
    name = re.sub(r'\.\d{3}$', '', object_name)
    name = re.sub(r'(?i)^revamped_', '', name)
    return re.sub(r'[^A-Za-z0-9_.-]', '_', name).lower()


def in_folder(material_dir: str, file_name: str) -> str:
    """``file_name`` in folder ``material_dir`` (under ``materials/``), with forward slashes."""
    folder = material_dir.replace('\\', '/').strip('/')
    return f'{folder}/{file_name}' if folder else file_name


def material_file_name(material_name: str) -> str:
    """``material_name`` as a Source file stem: dots become underscores. Source cuts a path
    at its last dot (``eyeball.L_shell`` → ``eyeball``), so the model would look for a
    material that doesn't exist and show the missing-texture checker."""
    return material_name.replace('.', '_')


def vmt_path(material_dir: str, material_name: str) -> str:
    """VMT path under ``materials/`` named after the Blender material."""
    return in_folder(material_dir, material_file_name(material_name) + '.vmt')


def vtf_path(material_dir: str, material_name: str, suffix: str = '') -> str:
    """VTF path under ``materials/``: ``<dir>/<material><suffix>.vtf``."""
    return in_folder(material_dir, material_file_name(material_name) + suffix + '.vtf')
