"""BayBE molecule recommendations shared by skills and legacy adapters.

The caller owns random-seed isolation and any environment-based defaults.
Scientific dependencies are imported only when a recommendation is requested.
"""
from typing import Any


def recommend_molecules(
    *,
    targets: list[Any],
    batch_size: float,
    encoding: str,
    search_space: dict[str, str],
    search_space_id_column: str = "Molecule_ID",
    measurement_data: list[dict[str, Any]] | str | None = None,
    optimizer_strategy: str = "pareto",
    normalize_targets: bool = False,
) -> list[str]:
    """Recommend molecule IDs, raising scientific/input errors to the caller."""
    try:
        from baybe import Campaign
        from baybe.objectives import SingleTargetObjective, DesirabilityObjective, ParetoObjective
        from baybe.parameters import SubstanceParameter
        from baybe.searchspace import SearchSpace
        from baybe.targets import NumericalTarget
        from baybe.utils.chemistry import get_canonical_smiles
    except ImportError as error:
        raise ImportError(
            "The 'baybe' library is required for this tool but is not installed. "
            "Please install it using 'pip install baybe'."
        ) from error
    import pandas as pd

    canonical_search_space = {
        molecule_id: get_canonical_smiles(smiles) for molecule_id, smiles in search_space.items()
    }
    substance_param = SubstanceParameter(
        name=search_space_id_column,
        data=canonical_search_space,
        encoding=encoding,
        kwargs_fingerprint={"radius": 3, "fp_size": 2048} if encoding == "ECFP" else {},
    )
    searchspace = SearchSpace.from_product(parameters=[substance_param])

    # Preserve the legacy target-object contract as well as plain dictionaries.
    if len(targets) == 1 and not isinstance(targets[0], dict):
        targets[0].transformation = None

    baybe_targets = []
    strategy = optimizer_strategy.lower()
    for target in targets:
        name = _target_value(target, "name")
        mode = _normalize_mode(_target_value(target, "mode"))
        bounds = _target_value(target, "bounds")
        if normalize_targets and mode in {"MAX", "MIN"}:
            if not bounds or len(bounds) != 2 or bounds[0] >= bounds[1]:
                raise ValueError("Normalized targets require increasing bounds")
            baybe_targets.append(NumericalTarget.normalized_ramp(
                name=name, cutoffs=bounds, descending=mode == "MIN"))
        elif mode == "MAX":
            baybe_targets.append(NumericalTarget(name=name, minimize=False))
        elif mode == "MIN":
            baybe_targets.append(NumericalTarget(name=name, minimize=True))
        elif mode == "MATCH":
            baybe_targets.append(NumericalTarget.match_triangular(
                name=name, match_value=(bounds[0] + bounds[1]) / 2,
                cutoffs=(bounds[0], bounds[1])))

    if len(baybe_targets) == 1:
        objective = SingleTargetObjective(target=baybe_targets[0])
    elif strategy == "pareto":
        objective = ParetoObjective(targets=baybe_targets)
    else:
        weights = [_target_value(target, "weight", 1.0) for target in targets]
        objective = DesirabilityObjective(
            targets=baybe_targets, weights=weights, require_normalization=normalize_targets)
    campaign = Campaign(searchspace=searchspace, objective=objective)

    if measurement_data:
        campaign.add_measurements(pd.DataFrame(measurement_data))
    recommendations = campaign.recommend(batch_size=int(batch_size))
    return recommendations[search_space_id_column].tolist()


def _target_value(target: Any, field_name: str, default: Any = None) -> Any:
    value = target.get(field_name, default) if isinstance(target, dict) else getattr(target, field_name, default)
    return value.value if hasattr(value, "value") else value


def _normalize_mode(mode: Any) -> str:
    value = mode.value if hasattr(mode, "value") else str(mode)
    value = value.rsplit(".", 1)[-1].upper()
    return {"MAXIMIZE": "MAX", "MINIMIZE": "MIN"}.get(value, value)
