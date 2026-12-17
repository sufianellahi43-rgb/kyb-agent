"""Reads config.toml once so every module uses the same settings."""

import tomllib
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent / "config.toml"

with open(CONFIG_PATH, "rb") as f:
    CONFIG = tomllib.load(f)

SANCTIONS = CONFIG["sanctions"]
RISK = CONFIG["risk"]
