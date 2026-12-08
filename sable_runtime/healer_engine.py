"""Local HEALER enumeration shared by skills and legacy adapters.

Deployment defaults, HTTP execution, result serialization, and legacy errors
belong to callers. HEALER itself is loaded only when creating an enumerator.
"""
from typing import Any


def create_enumerator(
    *,
    healer_mode: str = "MoleculeHEALER",
    bb_source: str = "combined_stock",
    reaction_tags: list[str] | None = None,
    sim_threshold: float = 0.5,
    max_bbs_per_frag: int = 10,
) -> Any:
    import healer.utils.rdkit_monkey_patch as rdkit_monkey_patch
    from healer import MoleculeHEALER, SiteHEALER, FragmentHEALER
    from healer.domain import get_repository

    _ = rdkit_monkey_patch
    tags = reaction_tags or ["all"]
    tags = "all" if tags == ["all"] else tags
    if healer_mode == "MoleculeHEALER":
        return MoleculeHEALER(
            bb_source=bb_source, reaction_tags=tags, sim_threshold=sim_threshold,
            verbose=2, max_bbs_per_frag=max_bbs_per_frag,
            bb_repository=get_repository(bb_source))
    if healer_mode == "FragmentHEALER":
        return FragmentHEALER(
            bb_source=bb_source, reaction_tags=tags, max_bbs_per_frag=max_bbs_per_frag,
            sim_threshold=sim_threshold, verbose=2,
            bb_repository=get_repository(bb_source))
    if healer_mode == "SiteHEALER":
        return SiteHEALER(
            bb_source=bb_source, reaction_tags=tags,
            rules={
                'MW': (0, 500), 'HBD': (0, 5), 'HBA': (0, 10), 'TPSA': (0, 200),
                'RotB': (0, 10), 'Rings': (0, 10), 'ArRings': (0, 5), 'Chiral': (0, 5),
            },
            struct_rules=[], verbose=2, bb_repository=get_repository(bb_source))
    raise ValueError(
        f"Invalid HEALER mode. Got {healer_mode}, need one of MoleculeHEALER, FragmentHEALER or SiteHEALER")


def enumerate_molecules(
    enumerator: Any,
    *,
    healer_mode: str,
    bb_source: str,
    molecule: str,
    max_total_products: int = 10_000,
    n_compositions: int | None = 100,
    max_evals_per_comp: int | None = 10_000_000,
    randomize_compositions: bool | None = True,
    random_seed: int | None = 42,
    custom_split_sites: list[tuple] | None = None,
    retro_tree_depth: int | None = 2,
    min_frag_size: int | None = 3,
    reactive_sites: list[int] | None = None,
) -> dict[str, str]:
    """Return unique products, or an empty mapping when filtering removes all."""
    if healer_mode == "MoleculeHEALER":
        enumerator.set_query_mol(
            query_mol=molecule, n_compositions=n_compositions,
            randomize_compositions=randomize_compositions, random_seed=random_seed,
            custom_split_sites=custom_split_sites, retro_tree_depth=retro_tree_depth,
            min_frag_size=min_frag_size)
    elif healer_mode == "FragmentHEALER":
        enumerator.set_query_mol(query_mol=molecule)
    elif healer_mode == "SiteHEALER":
        enumerator.set_query_mol(query_mol=molecule, reactive_sites=reactive_sites)

    enumerator.enumerate(
        optimizer=None, max_total_products=max_total_products,
        max_evals_per_comp=max_evals_per_comp)
    results = enumerator.get_results(calc_similarity=True, calc_properties=False)
    results.drop_duplicates(subset='Product', inplace=True)
    if bb_source != "test":
        results = results[results['Similarity_to_query'] >= 0.25]
    if results.empty:
        return {}
    return {f"mol_{index}": smiles for index, smiles in enumerate(results['Product'].to_list())}
