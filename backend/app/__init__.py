"""Solid Engine v2 backend package."""

from app import addon_env

# An installed app's add-ons live in its data folder; every process has to find them.
addon_env.add_to_path()
