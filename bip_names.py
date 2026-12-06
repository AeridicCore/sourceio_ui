"""``bip_`` bone names for SFM, by the pattern of ReVAmped's ``bip_ify.qci``.

Rigify's spine, limb, toe and finger bones get Valve biped names
(``DEF-forearm.L`` → ``bip_lowerArm_L``; its twist segment ``DEF-forearm.L.001``
→ ``hlp_forearm_L``). Every other ``DEF-`` bone follows one rule::

    DEF-<stem>[.<qualifier>…][.L|.R][.NNN]  →  bip_<stem>[_<qualifier>…][_n][_L|_R]

- ``.NNN`` (Blender's chain suffix) gives ``n = NNN + 1``. The chain's first
  bone gets ``_1`` when the rig has more of its chain (``DEF-tail`` →
  ``bip_tail_1``), a lone bone gets no number (``DEF-cheek.L`` → ``bip_cheek_L``).
- Digits in the stem stay in front of the qualifiers (``DEF-lid1.B.L`` →
  ``bip_lid_1_B_L``), except on lips, where they continue the chain
  (``DEF-lip1.T.L`` is ``DEF-lip.T.L.001``: ``bip_lip_T_2_L``).
- CamelCase is split and lower-cased (``ThighGap`` → ``thigh_gap``, ``Inn`` →
  ``inn``); all-caps words stay (``NL``, ``T``, ``B``).

Bones without the ``DEF-`` prefix (``root``, ``ORG-``/``MCH-``) keep their names.
"""

import re

#: Rigify limb stem → (bip_ name, hlp_ name of its ``.001`` twist segment).
LIMBS = {'shoulder': ('collar', None), 'upper_arm': ('upperArm', 'upperarm'),
         'forearm': ('lowerArm', 'forearm'), 'hand': ('hand', None),
         'thigh': ('hip', 'hip'), 'shin': ('knee', 'knee'), 'foot': ('foot', 'foot')}
#: ``DEF-spine``, ``DEF-spine.001`` … ``DEF-spine.006``.
SPINE = ('pelvis', 'spine_0', 'spine_1', 'spine_2', 'spine_3', 'neck', 'head')
#: ``DEF-palm.01`` … ``DEF-palm.04``: the finger each palm bone belongs to.
PALMS = ('index', 'middle', 'ring', 'pinky')
#: Stems bip_ify.qci renames outright.
STEMS = {'vag': 'pussy', 'jaw_master': 'jaw', 'nose_master': 'nose', 'jiggle_hair': 'hair'}
#: Numbered even when alone: bip_ify.qci names them after Rigify's face chains.
ALWAYS_NUMBERED = {'chin', 'temple', 'nose'}

_SPINE = re.compile(r'spine(?:\.(\d{3}))?')
_FINGER = re.compile(r'(palm|thumb|f_(index|middle|ring|pinky))\.(0[1-9])\.([LR])')
_SIDED = re.compile(r'(\w+)\.([LR])(?:\.(\d{3}))?')
_CHAIN = re.compile(r'\d{3}')
_TOKEN = re.compile(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+')


def _case(word):
    """All-caps words (``NL``, ``T``) stay; the rest is lower-cased."""
    return word if word.isupper() else word.lower()


def _rigify(name):
    """Valve biped name of a Rigify spine, finger, toe or limb bone, else ``None``."""
    if match := _SPINE.fullmatch(name):
        index = int(match[1] or 0)
        return f'bip_{SPINE[index]}' if index < len(SPINE) else None
    if match := _FINGER.fullmatch(name):
        bone, finger, number, side = match[1], match[2], int(match[3]), match[4]
        if finger:
            return f'bip_{finger}_{number}_{side}'
        if bone == 'thumb':
            return f'bip_thumb_{number - 1}_{side}'
        return f'bip_{PALMS[number - 1]}_0_{side}' if number <= len(PALMS) else None
    match = _SIDED.fullmatch(name)
    if match is None:
        return None
    stem, side, segment = match[1], match[2], int(match[3] or 0)
    if stem == 'toe':
        # toe.L.001 … .010: two bones per toe, five toes
        return (f'bip_toe_{(segment + 1) // 2}_{2 - segment % 2}_{side}' if segment
                else f'bip_toe_{side}')
    if stem in LIMBS:
        main, helper = LIMBS[stem]
        if not segment:
            return f'bip_{main}_{side}'
        if segment == 1 and helper:
            return f'hlp_{helper}_{side}'
    return None


def _parse(name):
    """A ``DEF-`` name without its prefix → (stem, stem numbers, stem number,
    qualifiers, chain number, side); the numbers are ``None`` when absent."""
    parts = name.split('.')
    chain = int(parts.pop()) + 1 if len(parts) > 1 and _CHAIN.fullmatch(parts[-1]) else None
    side = parts.pop() if len(parts) > 1 and parts[-1] in ('L', 'R') else None
    words, numbers, quals = [], [], []
    for token in (token for piece in parts[0].split('_') for token in _TOKEN.findall(piece)):
        if token.isdigit():
            numbers.append(int(token))
        elif len(token) == 1 and token.isupper():
            quals.append(token)  # NL_T_1: T is a qualifier, like lid1.T
        else:
            words.append(_case(token))
    stem = '_'.join(words)
    stem = STEMS.get(stem, stem)
    number = numbers.pop() if numbers else None
    if stem == 'lip' and number is not None and chain is None:
        number, chain = None, number + 1
    return stem, tuple(numbers), number, tuple(quals + [_case(q) for q in parts[1:]]), chain, side


def bip_names(bones):
    """``{bone: exported name}`` for every name in ``bones`` (all of one rig's bones,
    so a chain's first bone can tell it has a chain)."""
    parsed = {bone: _parse(bone[4:]) for bone in bones if bone.startswith('DEF-')}
    chained = {(s, ns, q, side) for s, ns, n, q, c, side in parsed.values() if c is not None}
    numbered = {(s, ns, q, side) for s, ns, n, q, c, side in parsed.values() if n is not None}
    names = {}
    for bone in bones:
        if bone not in parsed:
            names[bone] = bone
            continue
        if rigify := _rigify(bone[4:]):
            names[bone] = rigify
            continue
        stem, numbers, number, quals, chain, side = parsed[bone]
        if number is None and chain is None:
            family = (stem, numbers, quals, side)
            if family in chained or stem in ALWAYS_NUMBERED:
                chain = 1
            elif family in numbered:
                number = 1
        pieces = ['bip', stem, *map(str, numbers)]
        pieces += [str(number)] if number is not None else []
        pieces += quals
        pieces += [str(chain)] if chain is not None else []
        pieces += [side] if side else []
        names[bone] = '_'.join(pieces)
    return names
