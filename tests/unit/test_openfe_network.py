"""Offline contracts for protocol routing, network results, and stable references."""

from copy import deepcopy
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from schemas.openfe import OPENFE_PROPERTIES, prompt_protocol, route_openfe_targets
from schemas.tool_schemas import CharacterizationRequest
from tools.openfe_tool import OpenFEError, OpenFETool


def make_tool():
    return OpenFETool(base_url="https://openfe.example", session=Mock())


def request_for(protocol_name="rbfe", **options):
    return CharacterizationRequest(
        smiles={"ref": "CCO", "candidate": "CCCO"},
        search_space={"ref": "CCO", "candidate": "CCCO"},
        molecule_ids=["ref", "candidate"], properties=[OPENFE_PROPERTIES[protocol_name]],
        tool_options={
            "reference": "ref", "campaign_name": "series",
            "ligands": [{"name": "ref", "smiles": "CCO", "structure": "bound.cif", "selector": {"chain": "B"}},
                        {"name": "candidate", "smiles": "CCCO"}],
            **options,
        },
    )


def network_result():
    return {
        "edges": [{"edge": "ref_candidate", "ligand_a": "ref", "ligand_b": "candidate",
                   "ddg": -2.0, "uncertainty": 0.2, "uncertainty_kind": "sem",
                   "quality": "unknown", "note": None}],
        "ligands": [{"ligand": "ref", "dg_relative": 1.0, "uncertainty": 0.1, "edges": 1},
                    {"ligand": "candidate", "dg_relative": -1.0, "uncertainty": 0.1, "edges": 1}],
        "cycles": [], "unreachable": [],
        "checks": [{"name": "cycle_closure", "status": "unknown", "detail": "No cycles"}],
    }


def status(state="done", repeats=3, protocol="rbfe"):
    return {"protocol": protocol, "last_operation": {"operation": "submit", "status": "done"},
            "runs": [{"name": "ref_candidate", "state": state, "repeats": repeats}]}


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_native_payload_and_reference_rebasing(protocol):
    tool = make_tool()
    tool.submit_campaign = Mock()
    network = network_result()
    tool.wait_for_network = Mock(return_value=network)
    result = tool.characterize(request_for(protocol))
    payload = tool.submit_campaign.call_args.args[0]
    assert payload["protocol"] == protocol
    assert payload["network"] == {"method": "radial", "central_ligand": "ref"}
    assert payload["alignment"] == {"pose": "mcs"}
    assert "neutralize_ligands" not in payload and "complexes" not in payload
    assert result.results == {"ref": {OPENFE_PROPERTIES[protocol]: 0.0},
                              "candidate": {OPENFE_PROPERTIES[protocol]: -2.0}}
    assert result.metadata["network"] == network
    assert result.metadata["openfe"]["candidate"]["uncertainty_scope"] == "network_mean_fit_not_reference_difference"
    assert result.metadata["openfe"]["candidate"]["uncertainty"] == 0.1


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
@pytest.mark.parametrize("environment,expected", [
    (None, "local"), ("", "local"), ("   ", "local"),
    ("local", "local"), (" gpu-profile ", "gpu-profile"),
])
def test_network_execution_profile_comes_only_from_environment(protocol, environment, expected, monkeypatch):
    monkeypatch.delenv("OPENFE_EXECUTION_PROFILE", raising=False)
    if environment is not None:
        monkeypatch.setenv("OPENFE_EXECUTION_PROFILE", environment)
    tool = make_tool()
    tool.submit_campaign = Mock()
    tool.wait_for_network = Mock(return_value=network_result())
    request = request_for(protocol, execution={"profile": "ignored-per-run", "repeats": 5})
    original = deepcopy(request.tool_options)
    tool.characterize(request)
    assert tool.submit_campaign.call_args.args[0]["execution"] == {"profile": expected, "repeats": 5}
    assert request.tool_options == original
    tool.wait_for_network.assert_called_once_with("series", protocol=protocol, expected_repeats=5)


@pytest.mark.parametrize("alignment", [{}, {"n_conformers": 25}, {"pose": "keep", "n_conformers": 25}])
@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_network_pose_defaults_preserve_explicit_overrides(protocol, alignment):
    tool = make_tool()
    tool.submit_campaign = Mock()
    tool.wait_for_network = Mock(return_value=network_result())
    request = request_for(protocol, alignment=alignment)
    request.tool_options["ligands"][1].update(pose="keep", path="candidate.sdf")
    original = deepcopy(request.tool_options)
    tool.characterize(request)
    campaign = tool.submit_campaign.call_args.args[0]
    assert campaign["alignment"] == {"pose": "mcs", **alignment}
    assert campaign["ligands"] == original["ligands"]
    assert request.tool_options == original


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_network_with_no_execution_options_submits_local_profile(protocol, monkeypatch):
    monkeypatch.delenv("OPENFE_EXECUTION_PROFILE", raising=False)
    tool = make_tool()
    tool.submit_campaign = Mock()
    tool.wait_for_network = Mock(return_value=network_result())
    tool.characterize(request_for(protocol))
    assert tool.submit_campaign.call_args.args[0]["execution"] == {"profile": "local"}


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_payload_validates_against_updated_reference_schema(protocol, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "reference_code" / "src"
    if not source.is_dir() or sys.version_info < (3, 12):
        pytest.skip("Optional updated OpenFE reference source is not installed")
    monkeypatch.syspath_prepend(str(source))
    validate_request = pytest.importorskip("openfe_api.schema.request").validate_request

    tool = make_tool()
    tool.submit_campaign = Mock()
    tool.wait_for_network = Mock(return_value=network_result())
    tool.characterize(request_for(protocol))
    native = validate_request(tool.submit_campaign.call_args.args[0])
    assert native.protocol == protocol
    assert native.reference == "ref"


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_series_multipart_roundtrip_with_reference_service(protocol, tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "reference_code" / "src"
    if not source.is_dir() or sys.version_info < (3, 12):
        pytest.skip("Optional updated OpenFE reference source is not installed")
    monkeypatch.syspath_prepend(str(source))
    service = pytest.importorskip("openfe_api.service")
    from fastapi.testclient import TestClient
    from openfe_api.campaign import Campaign
    from openfe_api.config import ServiceSettings
    import requests

    protein, ligand = tmp_path / "protein.pdb", tmp_path / "reference.mol2"
    protein.write_bytes(b"protein coordinates")
    ligand.write_bytes(b"ligand coordinates")
    campaign = {"name": "roundtrip", "protocol": protocol, "reference": "ref",
                "protein": {"path": str(protein)},
                "ligands": [{"name": "ref", "smiles": "CCO", "path": str(ligand)},
                            {"name": "candidate", "smiles": "CCCO"}],
                "network": {"method": "radial", "central_ligand": "ref"}}
    tool = make_tool()
    root = tmp_path / "campaigns"
    with TestClient(service.create_app(ServiceSettings(root=root))) as client:
        def send(method, url, **kwargs):
            prepared = requests.Request(method, url, headers=kwargs["headers"],
                                        data=kwargs["data"], files=kwargs["files"]).prepare()
            return client.request(method, "/campaigns/upload", headers=dict(prepared.headers), content=prepared.body)
        tool.session.request.side_effect = send
        assert tool.upload_campaign(campaign)["name"] == "roundtrip"
    stored = Campaign.open(root / "roundtrip").manifest.request
    assert stored.protocol == protocol
    assert stored.protein.path.read_bytes() == protein.read_bytes()
    assert stored.reference_ligand().path.read_bytes() == ligand.read_bytes()
    assert stored.ligands[1].smiles == "CCCO"


def test_gathered_fit_waits_for_all_repeats_and_refreshes_status():
    tool = make_tool()
    tool.status = Mock(side_effect=[status("running"), status("running"), status("running"), status()])
    tool.network = Mock(return_value=network_result())
    tool._pause = Mock()
    assert tool.wait_for_network("series", protocol="rbfe") == network_result()
    assert tool.network.call_count == 2
    assert tool.status.call_count == 4
    tool._pause.assert_called_once()


@pytest.mark.parametrize("summary,match", [
    (status(protocol="septop"), "protocol"),
    (status(state="failed"), "runs failed"),
    (status(repeats=1), "fewer repeats"),
    ({**status(), "runs": []}, "no network edges"),
    ({**status(), "runs": [{"name": "missing", "state": "done", "repeats": 3}]}, "every planned edge"),
])
def test_network_completion_rejects_invalid_campaign(summary, match):
    tool = make_tool()
    tool.status = Mock(return_value=summary)
    tool.network = Mock(return_value=network_result())
    with pytest.raises(OpenFEError, match=match):
        tool.wait_for_network("series", protocol="rbfe")


@pytest.mark.parametrize("collection,field,value", [
    ("edges", "ddg", float("nan")), ("edges", "uncertainty", -1),
    ("ligands", "dg_relative", float("inf")), ("ligands", "uncertainty", None),
    ("edges", "ligand_b", "ref"),
])
def test_network_rejects_invalid_values(collection, field, value):
    network = network_result()
    network[collection][0][field] = value
    with pytest.raises(OpenFEError):
        OpenFETool._validate_network_values(network)


def test_network_rejects_duplicate_fit_names():
    network = network_result()
    network["ligands"].append(deepcopy(network["ligands"][0]))
    with pytest.raises(OpenFEError, match="duplicate"):
        OpenFETool._validate_network_values(network)


@pytest.mark.parametrize("failure", ["quality", "checks", "dropped", "disconnected"])
def test_no_silent_partial_or_failed_quality_batch(failure):
    tool = make_tool()
    network = network_result()
    if failure == "quality":
        network["edges"][0]["quality"] = "fail"
    elif failure == "checks":
        network["checks"][0]["status"] = "fail"
    elif failure == "dropped":
        network["ligands"].pop()
        network["unreachable"] = ["candidate"]
    else:
        network["edges"] = []
    tool.wait_for_network = Mock(return_value=network)
    tool.submit_campaign = Mock()
    with pytest.raises(OpenFEError, match="quality|disconnected"):
        tool.characterize(request_for(resume=True, allow_failed_quality=False))
    tool.submit_campaign.assert_not_called()


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_failed_quality_error_identifies_edges_checks_and_resume(protocol):
    tool = make_tool()
    network = network_result()
    network["edges"][0].update(quality="fail", note="repeat spread exceeds threshold")
    network["checks"] = [{"name": "cycle_closure", "status": "fail", "detail": "closure is 4 kcal/mol"}]
    tool.wait_for_network = Mock(return_value=network)
    tool.submit_campaign = Mock()
    with pytest.raises(OpenFEError) as caught:
        tool.characterize(request_for(protocol, resume=True, allow_failed_quality=False))
    message = str(caught.value)
    for detail in ("after execution completed", "ref_candidate", "repeat spread exceeds threshold",
                   "cycle_closure", "closure is 4 kcal/mol", "/campaigns/series/network",
                   "resume=true", "allow_failed_quality=true"):
        assert detail in message
    tool.submit_campaign.assert_not_called()


def test_failed_edge_without_details_does_not_invent_cause():
    network = network_result()
    network["edges"][0]["quality"] = "fail"
    assert OpenFETool._network_quality_failures(network) == [
        "edge 'ref_candidate' failed quality (service did not provide per-edge check details)"
    ]


def test_optional_edge_checks_include_failed_details_only():
    network = network_result()
    network["edges"][0]["checks"] = [
        {"name": "mbar_overlap", "status": "fail", "detail": "overlap 0.002"},
        {"name": "repeat_spread", "status": "pass", "detail": "spread 0.1"},
    ]
    assert OpenFETool._network_quality_failures(network) == [
        "edge 'ref_candidate' failed quality (mbar_overlap: overlap 0.002)"
    ]


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
def test_failed_quality_override_preserves_verdict(protocol):
    tool = make_tool()
    network = network_result()
    network["edges"][0]["quality"] = "fail"
    network["checks"] = [{"name": "cycle_closure", "status": "fail", "detail": "closure is 4 kcal/mol"}]
    original = deepcopy(network)
    tool.wait_for_network = Mock(return_value=network)
    tool.submit_campaign = Mock()
    result = tool.characterize(request_for(protocol, resume=True, allow_failed_quality=True))
    assert result.metadata["network"] == original
    assert len(result.metadata["quality_warnings"]) == 2
    assert "ref_candidate" in result.metadata["quality_warnings"][0]
    assert "cycle_closure" in result.metadata["quality_warnings"][1]
    assert result.results["candidate"][OPENFE_PROPERTIES[protocol]] == -2.0
    tool.submit_campaign.assert_not_called()


@pytest.mark.parametrize("quality", ["pass", "unknown"])
def test_acceptable_network_does_not_add_quality_warnings(quality):
    tool = make_tool()
    network = network_result()
    network["edges"][0]["quality"] = quality
    network["edges"][0]["checks"] = None
    tool.wait_for_network = Mock(return_value=network)
    result = tool.characterize(request_for(resume=True))
    assert result.metadata["quality_warnings"] == []


@pytest.mark.parametrize("failure", ["disconnected", "invalid", "incomplete", "execution"])
def test_quality_override_does_not_bypass_other_validation(failure):
    tool = make_tool()
    network = network_result()
    network["edges"][0]["quality"] = "fail"
    summary = status()
    if failure == "disconnected":
        network["unreachable"] = ["candidate"]
    elif failure == "invalid":
        network["edges"][0]["ddg"] = float("nan")
    elif failure == "incomplete":
        summary = status(repeats=1)
    else:
        summary = status(state="failed")
    tool.status = Mock(return_value=summary)
    tool.network = Mock(return_value=network)
    with pytest.raises(OpenFEError, match="disconnected|invalid|fewer repeats|runs failed"):
        tool.characterize(request_for(resume=True, allow_failed_quality=True))


def test_upload_series_traverses_all_inputs_and_deduplicates(tmp_path):
    paths = {}
    for name in ["protein.pdb", "reference.mol2", "candidate.sdf", "cofactor.mol"]:
        paths[name] = tmp_path / name
        paths[name].write_bytes(name.encode())
    campaign = {"name": "series", "protocol": "septop", "reference": "ref",
                "protein": {"path": str(paths["protein.pdb"])},
                "cofactors": [{"path": str(paths["cofactor.mol"])}],
                "ligands": [{"name": "ref", "path": str(paths["reference.mol2"])},
                            {"name": "candidate", "path": str(paths["candidate.sdf"])},
                            {"name": "third", "structure": str(paths["protein.pdb"])}]}
    original = deepcopy(campaign)
    handles = []

    def receive(method, url, **kwargs):
        payload = json.loads(kwargs["data"]["campaign"])
        filenames = {part[1][0] for part in kwargs["files"]}
        referenced = {payload["protein"]["path"], payload["cofactors"][0]["path"],
                      *(ligand.get("path") or ligand["structure"] for ligand in payload["ligands"])}
        assert filenames == referenced and len(filenames) == 4
        assert any(name.endswith(".mol2") for name in filenames)
        handles.extend(part[1][1] for part in kwargs["files"])
        return Mock(status_code=201, json=Mock(return_value={"name": "series"}))

    tool = make_tool()
    tool.session.request.side_effect = receive
    tool.upload_campaign(campaign)
    assert all(handle.closed for handle in handles)
    assert campaign == original


@pytest.mark.parametrize("prompt,protocol", [
    ("ABFE", "abfe"), ("absolute binding free energy", "abfe"),
    ("RBFE", "rbfe"), ("relative binding free energy", "rbfe"),
    ("SepTop relative binding free energy", "septop"), ("separated topologies", "septop"),
    ("sep-top", "septop"), ("openfe_septop", "septop"),
])
def test_prompt_protocol_keywords(prompt, protocol):
    assert prompt_protocol(prompt) == protocol
    targets = route_openfe_targets([
        {"property_name": "binding_affinity"}, {"property_name": "openfe_absolute_binding_free_energy"},
        {"property_name": "qed", "optimization_mode": "MAX"},
    ], prompt)
    assert [target["property_name"] for target in targets] == ["qed", OPENFE_PROPERTIES[protocol]]
    assert targets[-1]["optimization_mode"] == "MIN"


def test_explicit_separate_affinity_and_conflicting_protocols():
    targets = route_openfe_targets([{"property_name": "binding_affinity"}], "SepTop and binding affinity")
    assert len(targets) == 2
    with pytest.raises(ValueError, match="one OpenFE protocol"):
        prompt_protocol("ABFE and RBFE")


@pytest.mark.parametrize("protocol,options", [("rbfe", {"screening": {}}),
                                               ("septop", {"charges": {}}),
                                               ("rbfe", {"protocol": "abfe"})])
def test_protocol_options_must_agree(protocol, options):
    with pytest.raises(OpenFEError):
        make_tool().characterize(request_for(protocol, **options))


def partial_request(protocol="rbfe", **options):
    request = request_for(protocol, resume=True, **options)
    request.molecule_ids.append("dropped")
    request.search_space["dropped"] = "CCCCO"
    request.tool_options["ligands"].append({"name": "dropped", "smiles": "CCCCO"})
    return request


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
@pytest.mark.parametrize("failure", ["missing", "disconnected", "unreachable"])
def test_partial_network_preserves_valid_results_and_reports_exclusions(protocol, failure):
    tool = make_tool()
    network = network_result()
    if failure != "missing":
        network["ligands"].append({"ligand": "dropped", "dg_relative": -100.0, "uncertainty": 0.1})
    if failure == "unreachable":
        network["unreachable"] = ["dropped"]
    tool.wait_for_network = Mock(return_value=network)
    tool.submit_campaign = Mock()
    result = tool.characterize(partial_request(protocol, reference_aliases=["alias"]))
    assert result.failed_molecules == ["dropped"]
    assert "reference 'ref'" in result.metadata["failed_molecules"]["dropped"]
    assert result.results == {"ref": {OPENFE_PROPERTIES[protocol]: 0.0},
                              "candidate": {OPENFE_PROPERTIES[protocol]: -2.0},
                              "alias": {OPENFE_PROPERTIES[protocol]: 0.0}}
    assert "dropped" not in result.metadata["openfe"]
    assert result.metadata["network"] == network
    tool.submit_campaign.assert_not_called()


@pytest.mark.parametrize("failure", ["missing", "unreachable"])
def test_partial_network_requires_reference(failure):
    tool = make_tool()
    network = network_result()
    if failure == "missing":
        network["ligands"].pop(0)
    else:
        network["unreachable"] = ["ref"]
    tool.wait_for_network = Mock(return_value=network)
    with pytest.raises(OpenFEError, match="reference 'ref'.*missing or disconnected"):
        tool.characterize(partial_request())


@pytest.mark.parametrize("protocol", ["rbfe", "septop"])
@pytest.mark.parametrize("include_failed_edge", [False, True])
def test_failed_network_run_does_not_discard_completed_edges(protocol, include_failed_edge):
    tool = make_tool()
    summary = status(protocol=protocol)
    summary["runs"].append({"name": "ref_dropped", "state": "failed", "repeats": 3})
    network = network_result()
    if include_failed_edge:
        network["edges"].append({"edge": "ref_dropped", "ligand_a": "ref", "ligand_b": "dropped",
                                 "ddg": None, "uncertainty": None, "quality": "fail"})
    original = deepcopy(network)
    tool.status = Mock(return_value=summary)
    tool.network = Mock(return_value=network)
    result = tool.characterize(partial_request(protocol))
    assert result.failed_molecules == ["dropped"]
    assert result.results["candidate"][OPENFE_PROPERTIES[protocol]] == -2.0
    assert result.metadata["network"]["failed_runs"] == ["ref_dropped"]
    assert len(result.metadata["network"]["edges"]) == 1
    assert network == original


def test_partial_batch_still_waits_for_other_running_edges():
    tool = make_tool()
    running = status(state="running")
    running["runs"].append({"name": "ref_dropped", "state": "failed", "repeats": 3})
    done = deepcopy(running)
    done["runs"][0]["state"] = "done"
    tool.status = Mock(side_effect=[running, running, running, done])
    tool.network = Mock(return_value=network_result())
    tool._pause = Mock()
    result = tool.characterize(partial_request())
    assert result.failed_molecules == ["dropped"]
    tool._pause.assert_called_once()


def test_failed_edge_partial_estimate_cannot_contaminate_accepted_fit():
    tool = make_tool()
    summary = status()
    summary["runs"].append({"name": "ref_dropped", "state": "failed", "repeats": 3})
    network = network_result()
    network["edges"].append({"edge": "ref_dropped", "ligand_a": "ref", "ligand_b": "dropped",
                             "ddg": -100.0, "uncertainty": 0.1})
    tool.status = Mock(return_value=summary)
    tool.network = Mock(return_value=network)
    with pytest.raises(OpenFEError, match="partial estimates"):
        tool.characterize(partial_request())


def test_campaign_operation_failure_is_still_fatal():
    tool = make_tool()
    summary = status()
    summary["last_operation"]["status"] = "failed"
    tool.status = Mock(return_value=summary)
    with pytest.raises(OpenFEError, match="submit failed"):
        tool.characterize(partial_request())
