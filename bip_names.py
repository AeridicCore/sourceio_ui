"""``bip_`` bone names for SFM, by the pattern of ReVAmped's ``bip_ify.qci``.

Which bones: on a rig with ``DEF-`` bones (Rigify) only those, named without
the prefix; on any other rig every bone, except names already ``bip_``/``hlp_``.

Spine, limb, toe and finger bones get Valve biped names, from Rigify names
(``forearm.L`` → ``bip_lowerArm_L``; its twist segment ``forearm.L.001`` →
``hlp_forearm_L``) and from older ReVAmped ones (``LeftForearm``, ``Spine1``,
``LeftFinger21``). Every other bone follows one rule::

    <stem>[.<qualifier>…][.L|.R][.NNN]  →  bip_<stem>[_<qualifier>…][_n][_L|_R]

- The side is ``.L``/``.R``, a last ``_L``/``_R``, or a ``Left``/``Right`` word
  (``PussyFrontLeft`` → ``bip_pussy_front_L``); lower-case ``l``/``r`` too.
- ``.NNN`` (Blender's chain suffix) gives ``n = NNN + 1``. The chain's first
  bone gets ``_1`` when the rig has more of its chain (``tail`` →
  ``bip_tail_1``), a lone bone gets no number (``cheek.L`` → ``bip_cheek_L``).
- Digits in the stem stay in front of the qualifiers (``lid1.B.L`` →
  ``bip_lid_1_B_L``), except on lips, where they continue the chain
  (``lip1.T.L`` is ``lip.T.L.001``: ``bip_lip_T_2_L``).
- CamelCase is split and lower-cased (``UpperTeeth`` → ``upper_teeth``,
  ``Inn`` → ``inn``); all-caps words stay (``NL``, ``T``, ``B``).
"""

import re

#: Rigify limb stem → (bip_ name, hlp_ name of its ``.001`` twist segment).
LIMBS = {'shoulder': ('collar', None), 'upper_arm': ('upperArm', 'upperarm'),
         'forearm': ('lowerArm', 'forearm'), 'hand': ('hand', None),
         'thigh': ('hip', 'hip'), 'shin': ('knee', 'knee'), 'foot': ('foot', 'foot')}
#: The same for the older ReVAmped names (``LeftShoulder`` is the upper arm).
LEGACY_LIMBS = {'Clavicle': ('collar', None), 'Shoulder': ('upperArm', 'upperarm'),
                'Forearm': ('lowerArm', 'forearm'), 'Hand': ('hand', None),
                'Thigh': ('hip', 'hip'), 'Calf': ('knee', 'knee'), 'Ham': ('calf', 'calf'),
                'Foot': ('foot', None), 'Toes': ('toe', None)}
#: ``spine``, ``spine.001`` … ``spine.006``; ``Spine1`` … ``Spine4`` are 1 … 4.
SPINE = ('pelvis', 'spine_0', 'spine_1', 'spine_2', 'spine_3', 'neck', 'head')
#: ``LeftFinger<finger><bone>``: finger 1 … 5; ``palm.01`` … ``.04`` carry fingers 2 … 5.
FINGERS = ('thumb', 'index', 'middle', 'ring', 'pinky')
#: Stems bip_ify.qci renames outright.
STEMS = {'vag': 'pussy', 'jaw_master': 'jaw', 'nose_master': 'nose', 'jiggle_hair': 'hair'}
#: Numbered even when alone: bip_ify.qci names them after Rigify's face chains.
ALWAYS_NUMBERED = {'chin', 'temple', 'nose'}
SIDES = ('L', 'R', 'l', 'r')

_SPINE = re.compile(r'spine(?:\.(\d{3}))?')
_LEGACY_SPINE = re.compile(r'Spine([1-4])')
_FINGER = re.compile(r'(palm|thumb|f_(index|middle|ring|pinky))\.(0[1-9])\.([LRlr])')
_LEGACY_FINGER = re.compile(r'Finger([1-5])(\d)')
_LEGACY_TOE = re.compile(r'Toe(\d)(\d)')
_SIDED = re.compile(r'(\w+?)[._]([LRlr])(?:\.(\d{3}))?')
_LEGACY = re.compile(r'(Left|Right)(\w+?)(?:\.(\d{3}))?')
_CHAIN = re.compile(r'\d{3}')
_TOKEN = re.compile(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+')


def _case(word):
    """All-caps words (``NL``, ``T``) stay; the rest is lower-cased."""
    return word if word.isupper() else word.lower()


def _limb(limbs, stem, side, segment):
    """``bip_``/``hlp_`` name of a limb bone or its first twist segment, else ``None``."""
    if stem not in limbs:
        return None
    main, helper = limbs[stem]
    if not segment:
        return f'bip_{main}_{side}'
    return f'hlp_{helper}_{side}' if segment == 1 and helper else None


def _biped(name):
    """Valve biped name of a spine, finger, toe or limb bone, else ``None``."""
    if match := _SPINE.fullmatch(name):
        index = int(match[1] or 0)
        return f'bip_{SPINE[index]}' if index < len(SPINE) else None
    if match := _LEGACY_SPINE.fullmatch(name):
        return f'bip_{SPINE[int(match[1])]}'
    if match := _FINGER.fullmatch(name):
        bone, finger, number, side = match[1], match[2], int(match[3]), match[4].upper()
        if finger:
            return f'bip_{finger}_{number}_{side}'
        if bone == 'thumb':
            return f'bip_thumb_{number - 1}_{side}'
        return f'bip_{FINGERS[number]}_0_{side}' if number < len(FINGERS) else None
    if match := _SIDED.fullmatch(name):
        stem, side, segment = match[1], match[2].upper(), int(match[3] or 0)
        if stem == 'toe':
            # toe.L.001 … .010: two bones per toe, five toes
            return (f'bip_toe_{(segment + 1) // 2}_{2 - segment % 2}_{side}' if segment
                    else f'bip_toe_{side}')
        return _limb(LIMBS, stem, side, segment)
    if match := _LEGACY.fullmatch(name):
        side, stem, segment = match[1][0], match[2], int(match[3] or 0)
        if finger := _LEGACY_FINGER.fullmatch(stem):
            index, bone = int(finger[1]) - 1, int(finger[2])
            return f'bip_{FINGERS[index]}_{bone - 1 if index == 0 else bone}_{side}'
        if toe := _LEGACY_TOE.fullmatch(stem):
            return f'bip_toe_{toe[1]}_{toe[2]}_{side}'
        return _limb(LEGACY_LIMBS, stem, side, segment)
    return None


def _parse(name, aliases=True):
    """A bone name (without ``DEF-``) → (stem, stem numbers, stem number,
    qualifiers, chain number, side); the numbers and side are ``None`` when absent.
    ``aliases``: stems bip_ify.qci renames (``STEMS``) take that name."""
    parts = name.split('.')
    chain = int(parts.pop()) + 1 if len(parts) > 1 and _CHAIN.fullmatch(parts[-1]) else None
    side = parts.pop().upper() if len(parts) > 1 and parts[-1] in SIDES else None
    tokens = [token for piece in parts[0].split('_') for token in _TOKEN.findall(piece)]
    if side is None and len(tokens) > 1 and tokens[-1] in SIDES:
        side = tokens.pop().upper()
    words, numbers, quals = [], [], []
    for token in tokens:
        if token.isdigit():
            numbers.append(int(token))
        elif side is None and token.lower() in ('left', 'right'):
            side = token[0].upper()
        elif len(token) == 1 and token.isupper():
            quals.append(token)  # NL_T_1: T is a qualifier, like lid1.T
        else:
            words.append(_case(token))
    stem = '_'.join(words)
    stem = STEMS.get(stem, stem) if aliases else stem
    number = numbers.pop() if numbers else None
    if stem == 'lip' and number is not None and chain is None:
        number, chain = None, number + 1
    return stem, tuple(numbers), number, tuple(quals + [_case(q) for q in parts[1:]]), chain, side


def bip_names(bones):
    """``{bone: exported name}`` for every name in ``bones`` (all of one rig's bones,
    so a chain's first bone can tell it has a chain); bones not renamed map to themselves."""
    if any(bone.startswith('DEF-') for bone in bones):
        sources = {bone: bone[4:] for bone in bones if bone.startswith('DEF-')}
    else:
        sources = {bone: bone for bone in bones if not bone.startswith(('bip_', 'hlp_'))}
    valve = {bone: biped for bone, name in sources.items() if (biped := _biped(name))}
    parsed = {bone: _parse(name) for bone, name in sources.items()}
    # Families of the bones the rule names: a Valve-named chain (spine.001 …) doesn't number DEF-spine
    chained = {(s, ns, q, side) for bone, (s, ns, n, q, c, side) in parsed.items() if c is not None
               and bone not in valve}
    numbered = {(s, ns, q, side) for bone, (s, ns, n, q, c, side) in parsed.items() if n is not None
                and bone not in valve}

    def rule(stem, numbers, number, quals, chain, side):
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
        return '_'.join(piece for piece in pieces if piece)

    ruled = {bone: rule(*fields) for bone, fields in parsed.items()}
    literal = {bone: rule(*_parse(name, aliases=False)) for bone, name in sources.items()}
    names = {bone: valve.get(bone) or ruled.get(bone, bone) for bone in bones}
    # A clash goes to the bone whose own name says it (DEF-pelvis over DEF-spine for bip_pelvis)
    return unique_names(names, (literal, ruled, valve),
                        {bone: (ruled[bone], literal[bone]) for bone in sources})


def _free(name, used):
    """``name``, or ``name_2``, ``name_3`` … when another bone exports as it."""
    number = 2
    while f'{name}_{number}' in used:
        number += 1
    return f'{name}_{number}'


def unique_names(names, claims, fallbacks):
    """``names`` (``{bone: exported name}``) with no two bones exporting alike, which SourceIO refuses.
    Of the bones sharing a name, one not renamed keeps it, else the first the first of ``claims``
    (``{bone: name}`` each) gives it, …, else the first; each other bone takes the first of its
    ``fallbacks`` (``{bone: names}``) that's free, else the last of them numbered ``_2``, ``_3`` …"""
    owners = {}
    for bone, name in names.items():
        owners.setdefault(name, []).append(bone)
    result, used = dict(names), set(names.values())
    for name, bones in owners.items():
        if len(bones) < 2:
            continue
        keeper = next((bone for bone in bones if bone == name), None) or next(
            (bone for claim in claims for bone in bones if claim.get(bone) == name), bones[0])
        for bone in bones:
            if bone != keeper:
                candidates = fallbacks.get(bone) or (name,)
                result[bone] = next((c for c in candidates if c not in used), None) or _free(candidates[-1], used)
                used.add(result[bone])
    return result
