# Dragons Den: [dd_tool T<n>] per-hotend sections
#
# Copyright (C) 2026  ABG3D
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""Klipper loads a section from the module named by its first word, so the
per-hotend [dd_tool T0]..[dd_tool Tn] sections need this module. The
settings themselves are handled by dragons_den.ToolParams."""
try:
    from . import dragons_den
except ImportError:  # imported outside klippy/extras (unit tests)
    import dragons_den


def load_config_prefix(config):
    return dragons_den.ToolParams.from_config(config)
