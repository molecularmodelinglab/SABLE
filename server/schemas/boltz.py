"""Boltz options shared by account settings and legacy run requests."""
from typing import Literal, TypeAlias


BoltzExecutionPreference: TypeAlias = Literal["auto", "prediction", "library_screen"]
BoltzMetric: TypeAlias = Literal[
    "binding_affinity",
    "boltz_binding_confidence",
    "boltz_optimization_score",
    "boltz_structure_confidence",
]
