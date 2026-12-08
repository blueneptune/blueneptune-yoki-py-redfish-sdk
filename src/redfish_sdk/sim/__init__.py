"""Simulated iDRACs (8, 9 and 10) for tests and demos: see server.py."""

from .model import GENERATIONS, SCENARIOS, build
from .server import SimulatedIdrac, fleet, serve

__all__ = ["GENERATIONS", "SCENARIOS", "SimulatedIdrac", "build", "fleet", "serve"]
