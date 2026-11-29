"""Static checks on the Azure Data Factory JSON so a broken reference is caught before import."""
import json

import pytest


@pytest.fixture(scope="module")
def adf(root):
    base = root / "azure" / "adf"
    return {kind: {p.stem: json.loads(p.read_text()) for p in (base / kind).glob("*.json")}
            for kind in ("linkedService", "pipeline", "trigger")}


def test_names_match_file_names(adf):
    for kind, items in adf.items():
        for stem, body in items.items():
            assert body["name"] == stem, f"{kind}/{stem}.json"


def test_linked_service_references_resolve(adf):
    services = set(adf["linkedService"])
    for name, ls in adf["linkedService"].items():
        for ref in json.dumps(ls).split('"referenceName": "')[1:]:
            target = ref.split('"')[0]
            assert target in services or target == "AutoResolveIntegrationRuntime", f"{name} -> {target}"
    for activity in adf["pipeline"]["pl_insurance_daily_refresh"]["properties"]["activities"]:
        assert activity["linkedServiceName"]["referenceName"] in services, activity["name"]


def test_activity_chain_is_linear_and_complete(adf):
    acts = adf["pipeline"]["pl_insurance_daily_refresh"]["properties"]["activities"]
    names = [a["name"] for a in acts]
    assert names == ["nb_01_bronze_ingest", "nb_02_silver_transform", "sf_load_staging", "sf_build_core",
                     "sf_reconcile"]
    for prev, act in zip(names, acts[1:]):
        assert act["dependsOn"] == [{"activity": prev, "dependencyConditions": ["Succeeded"]}], act["name"]


def test_notebook_paths_and_parameters_exist_in_repo(adf, root):
    pipeline = adf["pipeline"]["pl_insurance_daily_refresh"]["properties"]
    for act in pipeline["activities"]:
        if act["type"] != "DatabricksNotebook":
            continue
        rel = act["typeProperties"]["notebookPath"]["value"].split("}", 1)[1].lstrip("/")
        notebook = root / f"{rel}.py"
        assert notebook.exists(), notebook
        source = notebook.read_text()
        for param in act["typeProperties"]["baseParameters"]:
            assert f'dbutils.widgets.text("{param}"' in source, f"{rel} has no widget '{param}'"


def test_snowflake_procedures_called_exist(adf, root):
    sql = " ".join(p.read_text() for p in (root / "azure" / "snowflake").glob("*.sql"))
    for act in adf["pipeline"]["pl_insurance_daily_refresh"]["properties"]["activities"]:
        if act["type"] == "Script":
            text = act["typeProperties"]["scripts"][0]["text"]
            text = text["value"] if isinstance(text, dict) else text
            proc = text.split("CALL ", 1)[1].split("(", 1)[0]
            assert f"PROCEDURE {proc}(" in sql, proc


def test_trigger_targets_pipeline_and_starts_stopped(adf):
    trig = adf["trigger"]["tr_daily_0600"]["properties"]
    assert trig["runtimeState"] == "Stopped"
    assert trig["pipelines"][0]["pipelineReference"]["referenceName"] in adf["pipeline"]


def test_upload_script_matches_bronze_sources(root):
    import importlib.util
    spec = importlib.util.spec_from_file_location("upload", root / "azure" / "scripts" / "upload_raw_to_adls.py")
    upload = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upload)
    bronze = (root / "azure" / "databricks" / "notebooks" / "01_bronze_ingest.py").read_text()
    for folder in upload.LANDING.values():
        assert f'"{folder}"' in bronze, folder
