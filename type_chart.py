"""Pokemon type chart for the Pokemon-type language.

Every "attack" on the rules sheet (assignment, operators, type comparisons)
is decided by one number: how effective the attacker's Pokemon type is
against the defender's Pokemon type.

For dual types every attacking type hits every defending type and the
multipliers are multiplied together, exactly like the sheet's worked examples:

    grass/fire attacks water/normal
        grass -> water  = 2
        fire  -> water  = 0.5
        grass -> normal = 1
        fire  -> normal = 1
        Attack: 2 * 0.5 * 1 * 1 = 1   (neutral)
"""

SUPER_EFFECTIVE = 2.0
NEUTRAL = 1.0
NOT_VERY_EFFECTIVE = 0.5
NO_EFFECT = 0.0

# TYPE_CHART[attacking type][defending type] -> multiplier.
# Only the non-neutral matchups are listed; anything missing is 1 (neutral).
# This is the standard 18-type chart (generation 6 onwards).
TYPE_CHART = {
    "normal": {
        "rock": NOT_VERY_EFFECTIVE, "ghost": NO_EFFECT, "steel": NOT_VERY_EFFECTIVE,
    },
    "fire": {
        "fire": NOT_VERY_EFFECTIVE, "water": NOT_VERY_EFFECTIVE, "grass": SUPER_EFFECTIVE,
        "ice": SUPER_EFFECTIVE, "bug": SUPER_EFFECTIVE, "rock": NOT_VERY_EFFECTIVE,
        "dragon": NOT_VERY_EFFECTIVE, "steel": SUPER_EFFECTIVE,
    },
    "water": {
        "fire": SUPER_EFFECTIVE, "water": NOT_VERY_EFFECTIVE, "grass": NOT_VERY_EFFECTIVE,
        "ground": SUPER_EFFECTIVE, "rock": SUPER_EFFECTIVE, "dragon": NOT_VERY_EFFECTIVE,
    },
    "grass": {
        "fire": NOT_VERY_EFFECTIVE, "water": SUPER_EFFECTIVE, "grass": NOT_VERY_EFFECTIVE,
        "poison": NOT_VERY_EFFECTIVE, "ground": SUPER_EFFECTIVE, "flying": NOT_VERY_EFFECTIVE,
        "bug": NOT_VERY_EFFECTIVE, "rock": SUPER_EFFECTIVE, "dragon": NOT_VERY_EFFECTIVE,
        "steel": NOT_VERY_EFFECTIVE,
    },
    "electric": {
        "water": SUPER_EFFECTIVE, "grass": NOT_VERY_EFFECTIVE, "electric": NOT_VERY_EFFECTIVE,
        "ground": NO_EFFECT, "flying": SUPER_EFFECTIVE, "dragon": NOT_VERY_EFFECTIVE,
    },
    "ice": {
        "fire": NOT_VERY_EFFECTIVE, "water": NOT_VERY_EFFECTIVE, "grass": SUPER_EFFECTIVE,
        "ice": NOT_VERY_EFFECTIVE, "ground": SUPER_EFFECTIVE, "flying": SUPER_EFFECTIVE,
        "dragon": SUPER_EFFECTIVE, "steel": NOT_VERY_EFFECTIVE,
    },
    "fighting": {
        "normal": SUPER_EFFECTIVE, "ice": SUPER_EFFECTIVE, "poison": NOT_VERY_EFFECTIVE,
        "flying": NOT_VERY_EFFECTIVE, "psychic": NOT_VERY_EFFECTIVE, "bug": NOT_VERY_EFFECTIVE,
        "rock": SUPER_EFFECTIVE, "ghost": NO_EFFECT, "dark": SUPER_EFFECTIVE,
        "steel": SUPER_EFFECTIVE, "fairy": NOT_VERY_EFFECTIVE,
    },
    "poison": {
        "grass": SUPER_EFFECTIVE, "poison": NOT_VERY_EFFECTIVE, "ground": NOT_VERY_EFFECTIVE,
        "rock": NOT_VERY_EFFECTIVE, "ghost": NOT_VERY_EFFECTIVE, "steel": NO_EFFECT,
        "fairy": SUPER_EFFECTIVE,
    },
    "ground": {
        "fire": SUPER_EFFECTIVE, "grass": NOT_VERY_EFFECTIVE, "electric": SUPER_EFFECTIVE,
        "poison": SUPER_EFFECTIVE, "flying": NO_EFFECT, "bug": NOT_VERY_EFFECTIVE,
        "rock": SUPER_EFFECTIVE, "steel": SUPER_EFFECTIVE,
    },
    "flying": {
        "grass": SUPER_EFFECTIVE, "electric": NOT_VERY_EFFECTIVE, "fighting": SUPER_EFFECTIVE,
        "bug": SUPER_EFFECTIVE, "rock": NOT_VERY_EFFECTIVE, "steel": NOT_VERY_EFFECTIVE,
    },
    "psychic": {
        "fighting": SUPER_EFFECTIVE, "poison": SUPER_EFFECTIVE, "psychic": NOT_VERY_EFFECTIVE,
        "dark": NO_EFFECT, "steel": NOT_VERY_EFFECTIVE,
    },
    "bug": {
        "fire": NOT_VERY_EFFECTIVE, "grass": SUPER_EFFECTIVE, "fighting": NOT_VERY_EFFECTIVE,
        "poison": NOT_VERY_EFFECTIVE, "flying": NOT_VERY_EFFECTIVE, "psychic": SUPER_EFFECTIVE,
        "ghost": NOT_VERY_EFFECTIVE, "dark": SUPER_EFFECTIVE, "steel": NOT_VERY_EFFECTIVE,
        "fairy": NOT_VERY_EFFECTIVE,
    },
    "rock": {
        "fire": SUPER_EFFECTIVE, "ice": SUPER_EFFECTIVE, "fighting": NOT_VERY_EFFECTIVE,
        "ground": NOT_VERY_EFFECTIVE, "flying": SUPER_EFFECTIVE, "bug": SUPER_EFFECTIVE,
        "steel": NOT_VERY_EFFECTIVE,
    },
    "ghost": {
        "normal": NO_EFFECT, "psychic": SUPER_EFFECTIVE, "ghost": SUPER_EFFECTIVE,
        "dark": NOT_VERY_EFFECTIVE,
    },
    "dragon": {
        "dragon": SUPER_EFFECTIVE, "steel": NOT_VERY_EFFECTIVE, "fairy": NO_EFFECT,
    },
    "dark": {
        "fighting": NOT_VERY_EFFECTIVE, "psychic": SUPER_EFFECTIVE, "ghost": SUPER_EFFECTIVE,
        "dark": NOT_VERY_EFFECTIVE, "fairy": NOT_VERY_EFFECTIVE,
    },
    "steel": {
        "fire": NOT_VERY_EFFECTIVE, "water": NOT_VERY_EFFECTIVE, "electric": NOT_VERY_EFFECTIVE,
        "ice": SUPER_EFFECTIVE, "rock": SUPER_EFFECTIVE, "steel": NOT_VERY_EFFECTIVE,
        "fairy": SUPER_EFFECTIVE,
    },
    "fairy": {
        "fire": NOT_VERY_EFFECTIVE, "fighting": SUPER_EFFECTIVE, "poison": NOT_VERY_EFFECTIVE,
        "dragon": SUPER_EFFECTIVE, "dark": SUPER_EFFECTIVE, "steel": NOT_VERY_EFFECTIVE,
    },
}


def single_effectiveness(attacking_type, defending_type):
    """Multiplier for one attacking type hitting one defending type."""
    return TYPE_CHART[attacking_type].get(defending_type, NEUTRAL)


def effectiveness(attacking_types, defending_types):
    """Multiplier for an attacker (one or two types) hitting a defender (one or two types).

    Both arguments are tuples of type names, for example ("grass", "poison").
    """
    multiplier = NEUTRAL
    for attacking_type in attacking_types:
        for defending_type in defending_types:
            multiplier *= single_effectiveness(attacking_type, defending_type)
    return multiplier


def format_poke_types(poke_types):
    """("grass", "poison") -> "grass/poison", the way cry() and errors show it."""
    return "/".join(poke_types)


def format_multiplier(multiplier):
    """0.5 -> "0.5x", 0.0 -> "0x", 0.25 -> "0.25x"."""
    return f"{multiplier:g}x"


def describe_failed_attack(multiplier):
    """Wording the sheet uses when an assignment loses the type battle."""
    if multiplier == NO_EFFECT:
        return f"no effect ({format_multiplier(multiplier)})"
    return f"not very effective ({format_multiplier(multiplier)})"
