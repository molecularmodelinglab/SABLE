"""Deployment defaults for current HEALER skills, resolved before execution.

Values live in config/healer.yml, not in Python fallback dictionaries. Read on
each new operation so queued jobs retain their resolved payload and provenance.
"""
import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
import yaml


CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config' / 'healer.yml'
Mode = Literal['MoleculeHEALER', 'SiteHEALER', 'FragmentHEALER']
SiteProperty = Literal['MW', 'HBD', 'HBA', 'TPSA', 'RotB', 'Rings', 'ArRings', 'Chiral']
Text = Annotated[str, Field(min_length=1)]


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class SharedDefaults(Settings):
    stock: Text
    mode: Mode
    reaction_tags: Annotated[list[Annotated[Text, Field(max_length=64)]], Field(min_length=1, max_length=16)]
    max_total_products: Annotated[int, Field(ge=1, le=100000)]
    n_compositions: Annotated[int, Field(ge=1, le=1000)]
    max_bbs_per_frag: Annotated[int, Field(ge=-1, le=100)]
    seed: Annotated[int, Field(ge=-1, le=2147483647)]
    max_evals_per_comp: Annotated[int, Field(ge=1)]
    max_products_per_comp: Annotated[int, Field(ge=1)] | None
    shuffle_bb_order: bool
    sim_threshold: Annotated[float, Field(ge=0, le=1)]
    randomize_compositions: bool
    retro_tree_depth: Annotated[int, Field(ge=0)]
    min_frag_size: Annotated[int, Field(ge=1)]
    site_rules: dict[SiteProperty, Annotated[list[int], Field(min_length=2, max_length=2)]]
    site_struct_rules: list[Text]

    @model_validator(mode='after')
    def ordered_ranges(self):
        if any(low > high for low, high in self.site_rules.values()):
            raise ValueError('site_rules minimum must not exceed maximum')
        return self


class Limits(Settings):
    max_total_products: Annotated[int, Field(ge=1, le=100000)]


class LocalDefaults(Settings):
    min_similarity: Annotated[float, Field(ge=0, le=1)]
    verbose: Annotated[int, Field(ge=0)]


class HealerConfig(Settings):
    defaults: SharedDefaults
    limits: Limits
    local: LocalDefaults

    @model_validator(mode='after')
    def within_ceiling(self):
        if self.defaults.max_total_products > self.limits.max_total_products:
            raise ValueError('default max_total_products exceeds the deployment ceiling')
        return self


def load_healer_config():
    """Reject missing/unknown/invalid settings instead of silently substituting."""
    path = Path(os.environ.get('SABLE_HEALER_CONFIG') or CONFIG_PATH)
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f'Cannot read HEALER configuration at {path}') from exc
    return HealerConfig.model_validate(data)
