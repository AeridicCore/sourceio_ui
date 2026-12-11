"""Jiggle Bones presets: what a chain is (hair, ears, tail …) → its row values.

A preset sets every value: the fields it doesn't list go back to their defaults (studiomdl's).
The numbers are starting points, to be tuned in SourceIO's compiled preview, which re-simulates
the jiggle bones as the panel changes.
"""

def _spring(stiffness, damping, weight, looser_tip, bend):
    return {'motion': 'SPRING', 'side_stiffness': stiffness, 'updown_stiffness': stiffness,
            'side_damping': damping, 'updown_damping': damping, 'weight': weight, 'looser_tip': looser_tip,
            'use_bend_limit': True, 'bend_limit': bend}


PRESETS = {
    'hair': ('Hair', _spring(60.0, 6.0, 20.0, 0.5, 40.0)),
    'ponytail': ('Ponytail', _spring(40.0, 4.0, 40.0, 0.6, 60.0)),
    'ears': ('Ears', _spring(150.0, 12.0, 0.0, 0.2, 20.0)),
    'tail': ('Tail', _spring(70.0, 5.0, 10.0, 0.6, 70.0)),
    'cloth': ('Cloth', _spring(40.0, 10.0, 30.0, 0.3, 45.0)),
    'breasts': ('Breasts', {'motion': 'OFF', 'bounce': True, 'bounce_stiffness': 80.0, 'bounce_damping': 8.0,
                            'bounce_mass': 10.0, 'bounce_range_left': (-1.5, 1.5), 'bounce_range_up': (-1.5, 1.5),
                            'bounce_range_forward': (-1.5, 1.5)}),
    'dangling': ('Dangling', {'motion': 'SWING', 'weight': 60.0, 'use_bend_limit': True, 'bend_limit': 50.0,
                              'side_friction': 5.0, 'updown_friction': 5.0}),
}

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
