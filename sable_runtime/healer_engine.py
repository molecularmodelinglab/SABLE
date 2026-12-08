"""Local HEALER execution with settings resolved from config/healer.yml.

Callers supply every deployment setting explicitly. Structure-specific query
options can be omitted. HEALER loads only when creating an enumerator.
"""
from typing import Any


def create_enumerator(
    *,
    healer_mode: str,
    bb_source: str,
    reaction_tags: list[str],
    sim_threshold: float,
    max_bbs_per_frag: int,
    verbose: int,
    site_rules: dict[str, list[int]],
    site_struct_rules: list[str],
    shuffle_bb_order: bool,
) -> Any:
    import healer.utils.rdkit_monkey_patch as rdkit_monkey_patch
    from healer import MoleculeHEALER, SiteHEALER, FragmentHEALER
    from healer.domain import get_repository

    _ = rdkit_monkey_patch
    tags = "all" if reaction_tags == ["all"] else reaction_tags
    if healer_mode == "MoleculeHEALER":
        return MoleculeHEALER(
            bb_source=bb_source, reaction_tags=tags, sim_threshold=sim_threshold,
            verbose=verbose, max_bbs_per_frag=max_bbs_per_frag,
            bb_repository=get_repository(bb_source), shuffle_bb_order=shuffle_bb_order)
    if healer_mode == "FragmentHEALER":
        return FragmentHEALER(
            bb_source=bb_source, reaction_tags=tags, max_bbs_per_frag=max_bbs_per_frag,
            sim_threshold=sim_threshold, verbose=verbose,
            bb_repository=get_repository(bb_source), shuffle_bb_order=shuffle_bb_order)
    if healer_mode == "SiteHEALER":
        return SiteHEALER(
            bb_source=bb_source, reaction_tags=tags,
            rules={name: tuple(bounds) for name, bounds in site_rules.items()},
            struct_rules=site_struct_rules,
            verbose=verbose, bb_repository=get_repository(bb_source), shuffle_bb_order=shuffle_bb_order)
    raise ValueError(
        f"Invalid HEALER mode. Got {healer_mode}, need one of MoleculeHEALER, FragmentHEALER or SiteHEALER")


def enumerate_molecules(
    enumerator: Any,
    *,
    healer_mode: str,
    bb_source: str,
    molecule: str,
    max_total_products: int,
    n_compositions: int,
    max_evals_per_comp: int,
    randomize_compositions: bool,
    random_seed: int,
    retro_tree_depth: int,
    min_frag_size: int,
    min_similarity: float,
    max_products_per_comp: int | None,
    custom_split_sites: list[list[tuple[int, int]]] | None = None,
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
        max_evals_per_comp=max_evals_per_comp,
        **({'max_products_per_comp': max_products_per_comp} if max_products_per_comp is not None else {}))
    results = enumerator.get_results(calc_similarity=True, calc_properties=False)
    results.drop_duplicates(subset='Product', inplace=True)
    if bb_source != "test":
        results = results[results['Similarity_to_query'] >= min_similarity]
    if results.empty:
        return {}
    return {f"mol_{index}": smiles for index, smiles in enumerate(results['Product'].to_list())}
