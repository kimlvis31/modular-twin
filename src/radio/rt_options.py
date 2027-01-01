"""Shared path solver parameters for the event controller, scan CLI and Qt."""
import argparse

SWITCHES = {
    "los": ("Line of Sight", True),
    "specular": ("Specular Reflection", True),
    "diffuse": ("Diffuse Reflection", False),
    "transmission": ("Transmission", False),
    "diffraction": ("Diffraction", False),
    "edge_diffraction": ("Edge Diffraction", False),
    "diffraction_lit_region": ("Lit Region Diffraction", True),
    "deterministic": ("Deterministic", False),
}
NUMBERS = {
    "depth": ("Max Depth", 2, 0),
    "rays": ("Rays per Source", 10000, 1),
    "max_paths": ("Max Paths per Source", 10000, 1),
    "seed": ("Random Seed", 31, 0),
}
DEFAULTS = {key:spec[1] for key,spec in (SWITCHES | NUMBERS).items()}
DIFFRACTION_OPTIONS = ("edge_diffraction","diffraction_lit_region")


def flag(key, prefix="rt_", enabled=True):
    return ("--" if enabled else "--no-") + (prefix+key).replace("_","-")


def add_arguments(parser, prefix="rt_"):
    group = parser.add_argument_group("Sionna RT")
    for key,(label,default) in SWITCHES.items():
        group.add_argument(flag(key,prefix),action=argparse.BooleanOptionalAction,
                           default=None,help=f"{label} (default {'on' if default else 'off'})")
    for key,(label,default,minimum) in NUMBERS.items():
        group.add_argument(flag(key,prefix),type=int,help=f"{label} (minimum {minimum}, default {default})")


def overrides(args, prefix="rt_"):
    return {key:value for key in DEFAULTS if (value:=getattr(args,prefix+key,None)) is not None}


def validate(parser, args, prefix="rt_"):
    values = overrides(args,prefix)
    for key,(_,_,minimum) in NUMBERS.items():
        if key in values and values[key]<minimum:
            parser.error(f"{flag(key,prefix)} must be at least {minimum}")
    if not values.get("diffraction") and any(k in values for k in DIFFRACTION_OPTIONS):
        parser.error(f"Diffraction options require {flag('diffraction',prefix)}")
    return values


def selected(args, prefix="rt_"):
    return DEFAULTS | overrides(args,prefix)


def normalized(settings):
    """Earlier journals omitted disabled effects and tied the path limit to samples."""
    return DEFAULTS | {"max_paths":max(10000,settings.get("rays",10000))} | settings
