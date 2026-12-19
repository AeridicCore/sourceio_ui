"""Jiggle Bones presets: what a chain is (hair, ears, tail …) → its row values, and which preset
a bone's name asks for.

A preset sets every value: the fields it doesn't list go back to their defaults (studiomdl's).
Hair, Tail, Cloth, Breasts and Butt are the owner's values tuned on ReVAmped_v5_sekhmet
(DEF-hair.L.001, DEF-tail.002, DEF-dress, DEF-breast.L, DEF-butt.B.L); Ponytail, Ears and
Dangling are starting points, to be tuned in SourceIO's compiled preview.
"""

import re


def _spring(stiffness, damping, weight, looser_tip, bend):
    """A Spring chain; ``stiffness`` and ``damping`` are ``(side, up/down)``."""
    return {'motion': 'SPRING', 'side_stiffness': stiffness[0], 'updown_stiffness': stiffness[1],
            'side_damping': damping[0], 'updown_damping': damping[1], 'weight': weight, 'looser_tip': looser_tip,
            'use_bend_limit': True, 'bend_limit': bend}


#: Bounce only, no swing; no up/down travel.
_BOUNCE = {'motion': 'OFF', 'bounce': True, 'bounce_stiffness': 700.0, 'bounce_damping': 15.0, 'bounce_mass': 0.0,
           'bounce_range_left': (-1.5, 1.5), 'bounce_range_up': (0.0, 0.0), 'bounce_range_forward': (-1.5, 1.5)}

PRESETS = {
    'hair': ('Hair', _spring((400.0, 200.0), (15.0, 15.0), 20.0, 0.2, 30.0)),
    'ponytail': ('Ponytail', _spring((40.0, 40.0), (4.0, 4.0), 40.0, 0.6, 60.0)),
    'ears': ('Ears', _spring((150.0, 150.0), (12.0, 12.0), 0.0, 0.2, 20.0)),
    'tail': ('Tail', _spring((200.0, 400.0), (15.0, 15.0), 0.0, 0.7, 70.0)),
    # Up/down only: a skirt mustn't swing into the legs; side limits are the user's call.
    'cloth': ('Cloth', {**_spring((200.0, 200.0), (10.0, 10.0), 30.0, 0.3, 45.0),
                        'use_updown_limit': True, 'updown_limit': (-30.0, 0.0)}),
    'breasts': ('Breasts', _BOUNCE),
    'butt': ('Butt', _BOUNCE),
    'dangling': ('Dangling', {'motion': 'SWING', 'weight': 60.0, 'use_bend_limit': True, 'bend_limit': 50.0,
                              'side_friction': 5.0, 'updown_friction': 5.0}),
}

#: ``(preset, word pattern)``: a bone name with a matching word asks for that preset; the first
#: pair that matches wins (Ponytail before Tail). Whole words only: ``forearm`` has no ear.
_NAME_WORDS = tuple((key, re.compile(pattern)) for key, pattern in (
    ('ponytail', r'ponytails?|pigtails?|twintails?|braids?'),
    ('hair', r'hair\w*|bangs?|fringe'),
    ('tail', r'tails?'),
    ('ears', r'ears?'),
    ('breasts', r'breasts?|boobs?|bust'),
    ('butt', r'butt|buttocks?|glutes?'),
    ('cloth', r'dress|skirt|cloth|cape|cloak|coat|scarf|sleeves?'),
    ('dangling', r'earrings?|pendants?|tassels?|charms?'),
))


def preset_for(name: str) -> str | None:
    """The preset ``name``'s words ask for (``DEF-hair.L.001``, ``LeftEarTip``), or ``None``."""
    words = [word.lower() for word in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])', name)]
    return next((key for key, pattern in _NAME_WORDS if any(pattern.fullmatch(word) for word in words)), None)


ITEMS = [(key, label, f'Replace this chain\'s values with {label}') for key, (label, _) in PRESETS.items()]

#: Row fields a preset leaves alone: which chain it is, and whether its nodes were edited.
_KEPT = {'uid', 'start_bone', 'node_edited', 'name', 'rna_type'}


def chain_values(row) -> dict:
    """Every value of ``row`` a preset sets (all but which chain it is), as plain data."""
    return {prop.identifier: (tuple(value) if hasattr(value, '__len__') and not isinstance(value, str) else value)
            for prop in row.bl_rna.properties if prop.identifier not in _KEPT and not prop.is_readonly
            for value in (getattr(row, prop.identifier),)}


def apply_preset(row, key):
    """Set every value of ``row`` from preset ``key``; the ones it doesn't list to their defaults."""
    for prop in row.bl_rna.properties:
        if prop.identifier not in _KEPT and not prop.is_readonly:
            row.property_unset(prop.identifier)
    for name, value in PRESETS[key][1].items():
        setattr(row, name, value)
    row.preset = key
